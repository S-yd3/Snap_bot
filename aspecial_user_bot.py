"""بوت اقتراح يوزرات سناب شات (نسخة مطوّرة).

التشغيل:
    export BOT_TOKEN="توكن البوت من BotFather"
    export ADMIN_IDS="123456789"          # اختياري: آيدي الأدمن (يفصل بينها بفاصلة)
    export DATABASE_PATH="telegram_bot.db" # اختياري
    export PERSISTENCE_PATH="bot_state.pkl" # اختياري: حفظ حالة المحادثة
    الأدمن يرسل: /broadcast نص الرسالة
    python aspecial_user_bot.py
"""
import html
import logging
import os
import random
import re
import sqlite3
import asyncio
import string
from contextlib import contextmanager

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, Forbidden, RetryAfter
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    PersistenceInput,
    PicklePersistence,
    filters,
)

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
)
LOGGER = logging.getLogger(__name__)

# ----------------------------------------------------------------------------
# الإعدادات (كلها من متغيرات البيئة، لا تكتب التوكن داخل الكود)
# ----------------------------------------------------------------------------
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
DATABASE_PATH = os.getenv("DATABASE_PATH", "telegram_bot.db")
ADMIN_IDS = {int(x) for x in re.findall(r"\d+", os.getenv("ADMIN_IDS", ""))}

SUGGESTIONS_PER_PAGE = 12
FAV_PAGE_SIZE = 6
MAX_FAVORITES = 200
HISTORY_LIMIT = 150

USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,15}$")


# ----------------------------------------------------------------------------
# قاعدة البيانات
# ----------------------------------------------------------------------------
@contextmanager
def db():
    connection = sqlite3.connect(DATABASE_PATH)
    try:
        yield connection
        connection.commit()
    finally:
        connection.close()


def initialize_database() -> None:
    with db() as c:
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS favorites (
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, username)
            )
            """
        )
        # يوزرات علّمها المستخدم "مستخدمة" فما تظهر له مرة ثانية
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS rejected (
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                PRIMARY KEY (user_id, username)
            )
            """
        )
        # إحصائيات بدون تخزين أسماء أو معلومات شخصية
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                generations INTEGER NOT NULL DEFAULT 0
            )
            """
        )


def track_user(user_id: int, generated: bool = False) -> None:
    with db() as c:
        c.execute(
            """
            INSERT INTO users (user_id, generations) VALUES (?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                last_seen = CURRENT_TIMESTAMP,
                generations = generations + excluded.generations
            """,
            (user_id, 1 if generated else 0),
        )


def all_user_ids() -> list[int]:
    with db() as c:
        return [row[0] for row in c.execute("SELECT user_id FROM users").fetchall()]


def remove_user(user_id: int) -> None:
    with db() as c:
        c.execute("DELETE FROM users WHERE user_id = ?", (user_id,))


def count_favorites(user_id: int) -> int:
    with db() as c:
        return c.execute(
            "SELECT COUNT(*) FROM favorites WHERE user_id = ?", (user_id,)
        ).fetchone()[0]


def get_favorites(user_id: int, offset: int = 0, limit: int = FAV_PAGE_SIZE) -> list[str]:
    with db() as c:
        rows = c.execute(
            """
            SELECT username FROM favorites
            WHERE user_id = ?
            ORDER BY created_at DESC, username
            LIMIT ? OFFSET ?
            """,
            (user_id, limit, offset),
        ).fetchall()
    return [row[0] for row in rows]


def get_all_favorites(user_id: int) -> list[str]:
    return get_favorites(user_id, 0, MAX_FAVORITES)


def get_rejected(user_id: int) -> set[str]:
    with db() as c:
        rows = c.execute(
            "SELECT username FROM rejected WHERE user_id = ?", (user_id,)
        ).fetchall()
    return {row[0] for row in rows}


def user_stats(user_id: int) -> dict:
    with db() as c:
        row = c.execute(
            "SELECT generations, first_seen FROM users WHERE user_id = ?", (user_id,)
        ).fetchone()
        rejected = c.execute(
            "SELECT COUNT(*) FROM rejected WHERE user_id = ?", (user_id,)
        ).fetchone()[0]
    return {
        "generations": row[0] if row else 0,
        "since": (row[1] or "")[:10] if row else "",
        "favorites": count_favorites(user_id),
        "rejected": rejected,
    }


def global_stats() -> dict:
    with db() as c:
        users = c.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        active = c.execute(
            "SELECT COUNT(*) FROM users WHERE last_seen >= datetime('now', '-1 day')"
        ).fetchone()[0]
        generations = c.execute(
            "SELECT COALESCE(SUM(generations), 0) FROM users"
        ).fetchone()[0]
        favorites = c.execute("SELECT COUNT(*) FROM favorites").fetchone()[0]
    return {
        "users": users,
        "active": active,
        "generations": generations,
        "favorites": favorites,
    }


# ----------------------------------------------------------------------------
# التحقق من اليوزر وتقييمه
# ----------------------------------------------------------------------------
def validate_username(name: str) -> list[str]:
    """يرجع قائمة بمشاكل الصيغة (فاضية = الصيغة سليمة)."""
    problems: list[str] = []
    if not 3 <= len(name) <= 15:
        problems.append("الطول لازم يكون من 3 إلى 15 خانة")
    if not re.fullmatch(r"[a-z0-9._-]*", name):
        problems.append("مسموح فقط حروف إنجليزية وأرقام و ( . - _ ) بدون مسافات أو إيموجي")
    if name and name[0] not in string.ascii_lowercase:
        problems.append("لازم يبدأ بحرف إنجليزي")
    if name and not (name[-1] in string.ascii_lowercase or name[-1].isdigit()):
        problems.append("لازم ينتهي بحرف أو رقم")
    if sum(name.count(ch) for ch in "._-") > 1:
        problems.append("مسموح رمز واحد فقط من ( . - _ )")
    return problems


def rate_username(name: str) -> tuple[int, list[str]]:
    """تقييم تقريبي من 1 إلى 5 مع ملاحظات."""
    points = 0
    notes: list[str] = []

    if len(name) == 3:
        points += 2
        notes.append("ثلاثي: نادر جدًا")
    elif len(name) == 4:
        points += 2
        notes.append("رباعي: قصير ومطلوب")
    elif len(name) <= 6:
        points += 1
        notes.append("قصير وسهل الحفظ")
    elif len(name) >= 12:
        points -= 1
        notes.append("طويل شوي")

    if any(ch.isdigit() for ch in name):
        points -= 1
        notes.append("فيه أرقام (يقلل الجمال)")
    if any(ch in "._-" for ch in name):
        points -= 1
        notes.append("فيه رمز خاص")

    letters = [ch for ch in name if ch in string.ascii_lowercase]
    if letters:
        vowel_ratio = sum(ch in "aeiou" for ch in letters) / len(letters)
        if 0.25 <= vowel_ratio <= 0.6:
            points += 1
            notes.append("سهل النطق")
        else:
            points -= 1
            notes.append("صعب النطق شوي")

    if re.search(r"(.)\1\1", name):
        points -= 1
        notes.append("حرف مكرر 3 مرات متتالية")
    if len(name) == 4 and re.fullmatch(r"(.)(.)\1\2|(.)\3(.)\4|(.)(.)\6\5", name):
        points += 1
        notes.append("نمط مكرر مميز")

    stars = max(1, min(5, 3 + round(points / 2)))
    return stars, notes


# ----------------------------------------------------------------------------
# تحويل الأسماء العربية إلى إنجليزية
# ----------------------------------------------------------------------------
_AR_DIACRITICS = re.compile(r"[\u0610-\u061A\u064B-\u065F\u0670\u0640]")
_AR_NORMALIZE = str.maketrans(
    {"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"}
)


def _norm_ar(text: str) -> str:
    return _AR_DIACRITICS.sub("", text).translate(_AR_NORMALIZE)


_ARABIC_NAMES_RAW = {
    "محمد": "mohammed", "احمد": "ahmed", "علي": "ali", "عمر": "omar",
    "خالد": "khalid", "فهد": "fahad", "سعود": "saud", "سعد": "saad",
    "سلطان": "sultan", "فيصل": "faisal", "تركي": "turki", "بندر": "bandar",
    "ماجد": "majed", "سيف": "saif", "يوسف": "yousef", "ابراهيم": "ibrahim",
    "حسن": "hassan", "حسين": "hussain", "عبدالله": "abdullah",
    "عبدالرحمن": "abdulrahman", "عبدالعزيز": "abdulaziz", "ناصر": "nasser",
    "زياد": "ziyad", "راكان": "rakan", "ريان": "rayan", "نايف": "naif",
    "مشعل": "mishal", "وليد": "waleed", "طلال": "talal", "ياسر": "yasser",
    "سارة": "sara", "نورة": "noura", "نور": "nour", "ريم": "reem",
    "ليلى": "layla", "هند": "hind", "لينا": "lina", "ريما": "rima",
    "مها": "maha", "جود": "jood", "ملك": "malak", "دانة": "dana",
    "لمى": "lama", "غلا": "ghala", "جنى": "jana", "رزان": "razan",
    "شهد": "shahad", "لجين": "lujain", "وعد": "waad", "امل": "amal",
    "منى": "mona", "هيا": "haya", "العنود": "alanoud",
    "ريوف": "reef", "روان": "rawan", "ندى": "nada", "سلمى": "salma",
}
ARABIC_NAMES = {_norm_ar(k): v for k, v in _ARABIC_NAMES_RAW.items()}

_AR_LETTERS = {
    "ا": "a", "ب": "b", "ت": "t", "ث": "th", "ج": "j", "ح": "h", "خ": "kh",
    "د": "d", "ذ": "th", "ر": "r", "ز": "z", "س": "s", "ش": "sh", "ص": "s",
    "ض": "d", "ط": "t", "ظ": "z", "ع": "a", "غ": "gh", "ف": "f", "ق": "q",
    "ك": "k", "ل": "l", "م": "m", "ن": "n", "ه": "h", "و": "o", "ي": "y",
    "ء": "", "ئ": "e", "ؤ": "o",
}


def to_latin_base(text: str) -> tuple[str, str]:
    """يحوّل الإدخال إلى كلمة إنجليزية صالحة كأساس للاقتراحات.

    يرجع (الكلمة, الصيغة الإنجليزية إذا حصل تحويل من العربي وإلا نص فاضي).
    """
    text = text.strip()
    converted = ""
    if re.search(r"[\u0600-\u06FF]", text):
        parts = []
        for word in text.split():
            word = _norm_ar(word)
            if word in ARABIC_NAMES:
                parts.append(ARABIC_NAMES[word])
            else:
                parts.append("".join(_AR_LETTERS.get(ch, ch) for ch in word))
        text = "".join(parts)
        converted = re.sub(r"[^a-z0-9]", "", text.lower())[:15]
    base = re.sub(r"[^a-z0-9]", "", text.lower()).lstrip("0123456789")[:15]
    return base, converted


# ----------------------------------------------------------------------------
# توليد الاقتراحات
# ----------------------------------------------------------------------------
CONSONANTS = "bdfghjklmnprstvz"
VOWELS = "aeiou"

STYLE_TITLES = {
    "triple": "أفكار ثلاثية (3 أحرف) سهلة النطق",
    "quad": "أفكار رباعية (4 أحرف) سهلة النطق",
    "rare": "أنماط مكررة مميزة (4 أحرف)",
    "classic": "اقتراحات كلاسيكية",
    "aesthetic": "اقتراحات جمالية",
    "gaming": "اقتراحات ألعاب",
    "custom": "اقتراحات من كلمتك",
}


def pronounceable(length: int) -> str:
    patterns = {3: ("CVC", "VCV", "CVV"), 4: ("CVCV", "VCVC", "CVVC")}
    pattern = random.choice(patterns[length])
    return "".join(
        random.choice(CONSONANTS if ch == "C" else VOWELS) for ch in pattern
    )


def rare_pattern() -> str:
    a, b = random.sample(string.ascii_lowercase, 2)
    pattern = random.choice(("abab", "aabb", "abba"))
    return "".join(a if ch == "a" else b for ch in pattern)


def pick_unique(generator, count: int, exclude: set[str]) -> list[str]:
    names: list[str] = []
    for _ in range(count * 60):
        if len(names) >= count:
            break
        name = generator()
        if name not in exclude and name not in names:
            names.append(name)
    return names


SUFFIXES = {
    "classic": ("x", "io", "hq", "01", "7", "99", "one", "it", "xo", "lab", "hub", "zone", "real", "the", "my", "its"),
    "aesthetic": ("xo", "vibe", "dream", "art", "muse", "glow", "luna", "bloom", "cloud", "wave", "echo", "mood", "soft", "angel", "daisy", "dear"),
    "gaming": ("play", "gg", "pro", "hero", "x", "fps", "win", "clutch", "main", "ace", "rank", "quest", "go", "live", "zone", "team"),
    "custom": ("x", "01", "pro", "hq", "xo", "99", "one", "it", "lab", "hub", "zone", "club", "real", "the", "my", "its"),
}
PREFIXES = ("the", "its", "hey", "im", "real", "my", "xo", "one", "use", "iam", "just")


def custom_candidates(style: str, base: str) -> set[str]:
    selected = SUFFIXES.get(style, SUFFIXES["custom"])
    candidates: set[str] = set()
    for suffix in selected:
        candidates.add(f"{base}{suffix}")
        candidates.add(f"{base}_{suffix}")
        for prefix in PREFIXES:
            candidates.add(f"{prefix}{base}{suffix}")
    for prefix in PREFIXES:
        candidates.add(f"{prefix}_{base}")
        candidates.add(f"{prefix}{base}")
    result = set()
    for name in candidates:
        name = name[:15]
        if name != base and not validate_username(name):
            result.add(name)
    return result


def suggestion_markup(names: list[str]) -> InlineKeyboardMarkup:
    keyboard = [
        [
            InlineKeyboardButton(f"⭐ {name}", callback_data=f"save:{name}"),
            InlineKeyboardButton(
                "👻 فتح في سناب", url=f"https://www.snapchat.com/add/{name}"
            ),
        ]
        for name in names
    ]
    keyboard.append(
        [
            InlineKeyboardButton("🔁 اقتراحات أكثر", callback_data="more"),
            InlineKeyboardButton("⬅️ القائمة الرئيسية", callback_data="home"),
        ]
    )
    return InlineKeyboardMarkup(keyboard)


DISCLAIMER = (
    "\n\nالتوفر غير مؤكد. افتح رابط 👻 وتحقق من داخل تطبيق سناب. "
    "ولو طلع اليوزر مستخدم، احفظه ثم علّمه بـ ❌ من المفضلة وما يطلع لك مرة ثانية."
)


def make_suggestion_view(
    context: ContextTypes.DEFAULT_TYPE, user_id: int, style: str, base: str = ""
):
    rejected = get_rejected(user_id)
    history_all = context.user_data.setdefault("shown_names", {})

    if style in ("triple", "quad", "rare"):
        generator = {
            "triple": lambda: pronounceable(3),
            "quad": lambda: pronounceable(4),
            "rare": rare_pattern,
        }[style]
        history = history_all.setdefault(style, [])
        names = pick_unique(generator, SUGGESTIONS_PER_PAGE, set(history) | rejected)
        if not names:
            history.clear()
            names = pick_unique(generator, SUGGESTIONS_PER_PAGE, rejected)
        base = ""
    else:
        if not base:
            base = random.choice(("nova", "nour", "saif", "sara", "luna", "omar"))
        if len(base) < 2 or not re.match(r"^[a-z]", base):
            return None
        history = history_all.setdefault(f"{style}:{base}", [])
        candidates = custom_candidates(style, base) - rejected
        remaining = list(candidates - set(history))
        if not remaining:
            history.clear()
            remaining = list(candidates)
        names = random.sample(remaining, min(SUGGESTIONS_PER_PAGE, len(remaining)))

    if not names:
        return None
    history.extend(names)
    del history[:-HISTORY_LIMIT]
    context.user_data["last_generation"] = {"style": style, "base": base}

    text = (
        f"👻 <b>{STYLE_TITLES.get(style, 'اقتراحات')}</b>\n\n"
        + "\n".join(f"• <code>{name}</code>" for name in names)
        + DISCLAIMER
    )
    return text, suggestion_markup(names)


# ----------------------------------------------------------------------------
# واجهة المحادثة
# ----------------------------------------------------------------------------
HOME_BUTTON = [InlineKeyboardButton("⬅️ القائمة الرئيسية", callback_data="home")]
HOME_MARKUP = InlineKeyboardMarkup([HOME_BUTTON])

MENU_TEXT = (
    "👻 <b>اقتراح يوزرات سناب شات</b>\n"
    "اختر النمط، أو أرسل لي أي اسم (عربي أو إنجليزي) وأبني لك اقتراحات عليه."
)


def main_menu_markup() -> InlineKeyboardMarkup:
    b = InlineKeyboardButton
    return InlineKeyboardMarkup(
        [
            [b("3️⃣ ثلاثي", callback_data="gen:triple"), b("4️⃣ رباعي", callback_data="gen:quad")],
            [b("✨ مكرر مميز", callback_data="gen:rare"), b("🎯 كلاسيكي", callback_data="gen:classic")],
            [b("🌸 جمالي", callback_data="gen:aesthetic"), b("🎮 ألعاب", callback_data="gen:gaming")],
            [b("✍️ كلمة مخصصة", callback_data="gen:custom"), b("🔍 فحص يوزر", callback_data="check")],
            [b("⭐ المفضلة", callback_data="favs:0"), b("📊 إحصائياتي", callback_data="stats")],
            [b("ℹ️ عن التوفر", callback_data="availability")],
        ]
    )


HELP_TEXT = (
    "📖 <b>طريقة الاستخدام</b>\n\n"
    "• اختر نمطًا من القائمة، أو أرسل أي اسم مباشرة (مثل <code>نورة</code> أو <code>saif</code>).\n"
    "• ⭐ يحفظ اليوزر في مفضلتك، و👻 يفتح صفحته في سناب للتحقق.\n"
    "• ❌ في المفضلة تعني أن اليوزر مستخدم، فلا يطلع لك مرة ثانية.\n\n"
    "<b>الأوامر</b>\n"
    "/start القائمة الرئيسية\n"
    "/check <code>nour</code> فحص صيغة يوزر وتقييمه\n"
    "/favorites المفضلة\n"
    "/stats إحصائياتك\n"
    "/help هذه الرسالة"
)

AVAILABILITY_TEXT = (
    "ℹ️ <b>عن التوفر</b>\n\n"
    "البوت يقترح أسماء ويفحص <b>صيغتها</b> (الطول، الأحرف المسموحة، البداية والنهاية)، "
    "لكنه ما يقدر يعرف إن كان اليوزر محجوز أو متاح، لأن سناب ما توفر واجهة عامة لذلك.\n\n"
    "للتأكد: افتح رابط 👻 ثم جرّب اختيار الاسم من داخل تطبيق سناب. "
    "لو طلع مستخدم علّمه بـ ❌ من المفضلة."
)


async def safe_edit(query, text: str, markup=None) -> None:
    try:
        await query.edit_message_text(
            text,
            parse_mode="HTML",
            reply_markup=markup,
            disable_web_page_preview=True,
        )
    except BadRequest as exc:
        if "not modified" not in str(exc).lower():
            raise


async def send_view(update: Update, text: str, markup=None) -> None:
    """يعدّل الرسالة إذا جاء الطلب من زر، وإلا يرسل رسالة جديدة."""
    if update.callback_query:
        await safe_edit(update.callback_query, text, markup)
    elif update.effective_message:
        await update.effective_message.reply_text(
            text,
            parse_mode="HTML",
            reply_markup=markup,
            disable_web_page_preview=True,
        )


async def show_menu(update: Update) -> None:
    await send_view(update, MENU_TEXT, main_menu_markup())


async def show_suggestions(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int,
    style: str,
    base: str = "",
    note: str = "",
) -> None:
    result = make_suggestion_view(context, user_id, style, base)
    if not result:
        await send_view(
            update,
            "ما قدرت أطلع اقتراحات من هذه الكلمة. جرّب كلمة أطول أو اسم ثاني.",
            HOME_MARKUP,
        )
        return
    text, markup = result
    await send_view(update, note + text, markup)


# ----- المفضلة -----
async def show_favorites(
    update: Update, context: ContextTypes.DEFAULT_TYPE, user_id: int, page: int = 0
) -> None:
    total = count_favorites(user_id)
    if total == 0:
        await send_view(
            update, "قائمة المفضلة فارغة حاليًا. اختر اقتراحًا واحفظه ⭐", HOME_MARKUP
        )
        return

    pages = max(1, -(-total // FAV_PAGE_SIZE))
    page = max(0, min(page, pages - 1))
    context.user_data["fav_page"] = page
    names = get_favorites(user_id, page * FAV_PAGE_SIZE, FAV_PAGE_SIZE)

    keyboard = []
    for name in names:
        keyboard.append(
            [
                InlineKeyboardButton(
                    f"👻 {name}", url=f"https://www.snapchat.com/add/{name}"
                ),
                InlineKeyboardButton("❌ مستخدم", callback_data=f"taken:{name}"),
                InlineKeyboardButton("🗑", callback_data=f"delete:{name}"),
            ]
        )
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton("◀️ السابق", callback_data=f"favs:{page - 1}"))
    if page < pages - 1:
        nav.append(InlineKeyboardButton("التالي ▶️", callback_data=f"favs:{page + 1}"))
    if nav:
        keyboard.append(nav)
    keyboard.append(
        [
            InlineKeyboardButton("📋 نسخ الكل", callback_data="favs_export"),
            InlineKeyboardButton("🧹 مسح الكل", callback_data="favs_clear"),
        ]
    )
    keyboard.append(HOME_BUTTON)

    text = (
        f"⭐ <b>يوزرات سناب المفضلة</b> ({total})\n"
        f"الصفحة {page + 1} من {pages}\n\n"
        + "\n".join(f"• <code>@{name}</code>" for name in names)
    )
    await send_view(update, text, InlineKeyboardMarkup(keyboard))


# ----- الفحص -----
async def check_username(update: Update, raw: str) -> None:
    name = raw.strip().lstrip("@").lower()
    shown = html.escape(name[:30])
    again = InlineKeyboardButton("🔍 فحص يوزر آخر", callback_data="check")

    problems = validate_username(name)
    if problems:
        text = (
            f"🔍 <b>فحص</b> <code>{shown}</code>\n\n❌ الصيغة غير صالحة:\n"
            + "\n".join(f"• {p}" for p in problems)
        )
        markup = InlineKeyboardMarkup([[again], HOME_BUTTON])
    else:
        stars, notes = rate_username(name)
        text = (
            f"🔍 <b>فحص</b> <code>@{shown}</code>\n\n"
            "✅ الصيغة صحيحة\n"
            f"التقييم: {'⭐' * stars}{'▫️' * (5 - stars)}\n"
            + "\n".join(f"• {n}" for n in notes)
            + "\n\nهذا فحص للصيغة فقط. التوفر الفعلي تتأكد منه من تطبيق سناب."
        )
        markup = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("⭐ حفظ", callback_data=f"save:{name}"),
                    InlineKeyboardButton(
                        "👻 فتح في سناب", url=f"https://www.snapchat.com/add/{name}"
                    ),
                ],
                [again],
                HOME_BUTTON,
            ]
        )
    await send_view(update, text, markup)


# ----- الإحصائيات -----
async def show_stats(update: Update, user_id: int) -> None:
    s = user_stats(user_id)
    text = (
        "📊 <b>إحصائياتك</b>\n\n"
        f"• مرات توليد الاقتراحات: {s['generations']}\n"
        f"• اليوزرات المحفوظة: {s['favorites']}\n"
        f"• اليوزرات اللي علّمتها مستخدمة: {s['rejected']}\n"
    )
    if s["since"]:
        text += f"• أول استخدام: {s['since']}\n"
    if user_id in ADMIN_IDS:
        g = global_stats()
        text += (
            "\n🛠 <b>إحصائيات البوت (للأدمن)</b>\n"
            f"• المستخدمين: {g['users']}\n"
            f"• نشطين آخر 24 ساعة: {g['active']}\n"
            f"• إجمالي التوليدات: {g['generations']}\n"
            f"• إجمالي المحفوظات: {g['favorites']}\n"
        )
    await send_view(update, text, HOME_MARKUP)


# ----------------------------------------------------------------------------
# المعالجات
# ----------------------------------------------------------------------------
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user:
        track_user(update.effective_user.id)
    context.user_data.pop("mode", None)
    await show_menu(update)


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await send_view(
        update,
        HELP_TEXT,
        InlineKeyboardMarkup([[InlineKeyboardButton("📋 القائمة", callback_data="home")]]),
    )


async def check_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.args:
        await check_username(update, context.args[0])
    else:
        context.user_data["mode"] = "check"
        await send_view(
            update,
            "🔍 أرسل اليوزر اللي تبي أفحصه (مثال: <code>nour_x</code>).",
            HOME_MARKUP,
        )


async def favorites_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user:
        await show_favorites(update, context, update.effective_user.id, 0)


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user:
        await show_stats(update, update.effective_user.id)


async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user = update.effective_user
    if not user or user.id not in ADMIN_IDS or not update.message:
        return
    text = update.message.text.partition(" ")[2].strip()
    if not text:
        await update.message.reply_text("الاستخدام: /broadcast نص الرسالة")
        return
    context.user_data["pending_broadcast"] = text
    await update.message.reply_text(
        f"📢 معاينة الرسالة (ترسل لـ {len(all_user_ids())} مستخدم):\n\n{text}",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✅ إرسال", callback_data="bc_yes"),
                    InlineKeyboardButton("إلغاء", callback_data="bc_no"),
                ]
            ]
        ),
    )


async def run_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = context.user_data.pop("pending_broadcast", None)
    if not text:
        await update.callback_query.edit_message_text("ما فيه رسالة معلّقة.")
        return
    await update.callback_query.edit_message_text("⏳ جاري الإرسال...")
    sent = failed = 0
    for uid in all_user_ids():
        try:
            await context.bot.send_message(uid, text)
            sent += 1
        except RetryAfter as exc:
            await asyncio.sleep(exc.retry_after + 1)
            try:
                await context.bot.send_message(uid, text)
                sent += 1
            except Exception:  # noqa: BLE001
                failed += 1
        except Forbidden:
            remove_user(uid)  # المستخدم حظر البوت
            failed += 1
        except Exception:  # noqa: BLE001
            failed += 1
        await asyncio.sleep(0.05)
    await update.callback_query.edit_message_text(
        f"✅ انتهى البث.\nوصلت: {sent}\nما وصلت: {failed}"
    )


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not query.data or not user:
        return

    data = query.data
    generated = (data.startswith("gen:") and data != "gen:custom") or data == "more"
    track_user(user.id, generated=generated)

    if data in ("bc_yes", "bc_no"):
        if user.id not in ADMIN_IDS:
            await query.answer("للأدمن فقط", show_alert=True)
            return
        await query.answer()
        if data == "bc_yes":
            await run_broadcast(update, context)
        else:
            context.user_data.pop("pending_broadcast", None)
            await query.edit_message_text("تم إلغاء البث.")
        return

    if data == "home":
        context.user_data.pop("mode", None)
        await query.answer()
        await show_menu(update)

    elif data == "availability":
        await query.answer()
        await send_view(update, AVAILABILITY_TEXT, HOME_MARKUP)

    elif data == "stats":
        await query.answer()
        await show_stats(update, user.id)

    elif data == "check":
        context.user_data["mode"] = "check"
        await query.answer()
        await send_view(
            update,
            "🔍 أرسل اليوزر اللي تبي أفحصه (مثال: <code>nour_x</code>).",
            HOME_MARKUP,
        )

    elif data.startswith("gen:"):
        style = data.split(":", 1)[1]
        await query.answer()
        if style == "custom":
            context.user_data["mode"] = "custom"
            await send_view(
                update,
                "✍️ اكتب اسمًا أو كلمة (عربي أو إنجليزي) وأبني عليها اقتراحات.\n"
                "مثال: <code>نورة</code> أو <code>nour</code>",
                InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ إلغاء", callback_data="home")]]),
            )
        elif style in STYLE_TITLES:
            context.user_data.pop("mode", None)
            await show_suggestions(update, context, user.id, style)

    elif data == "more":
        await query.answer()
        previous = context.user_data.get("last_generation")
        if previous:
            await show_suggestions(
                update, context, user.id, previous["style"], previous["base"]
            )
        else:
            await show_menu(update)

    elif data.startswith("favs:"):
        await query.answer()
        try:
            page = int(data.split(":", 1)[1])
        except ValueError:
            page = 0
        await show_favorites(update, context, user.id, page)

    elif data == "favs_export":
        names = get_all_favorites(user.id)
        if not names:
            await query.answer("المفضلة فارغة")
            return
        await query.answer()
        await query.message.reply_text(
            "📋 <b>كل يوزراتك المحفوظة</b>\n<pre>"
            + "\n".join(f"@{n}" for n in names)
            + "</pre>",
            parse_mode="HTML",
        )

    elif data == "favs_clear":
        await query.answer()
        await send_view(
            update,
            "⚠️ متأكد تبي تمسح كل المفضلة؟ ما يمكن التراجع.",
            InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("✅ نعم، امسح", callback_data="favs_clear_yes"),
                        InlineKeyboardButton("إلغاء", callback_data="favs:0"),
                    ]
                ]
            ),
        )

    elif data == "favs_clear_yes":
        with db() as c:
            c.execute("DELETE FROM favorites WHERE user_id = ?", (user.id,))
        await query.answer("تم مسح المفضلة")
        await show_favorites(update, context, user.id, 0)

    elif data.startswith(("save:", "delete:", "taken:")):
        action, username = data.split(":", 1)
        if not USERNAME_RE.fullmatch(username):
            await query.answer("يوزر غير صالح", show_alert=True)
            return

        if action == "save":
            if count_favorites(user.id) >= MAX_FAVORITES:
                await query.answer(
                    f"وصلت الحد الأقصى ({MAX_FAVORITES}). احذف بعض اليوزرات أولًا.",
                    show_alert=True,
                )
                return
            with db() as c:
                c.execute(
                    "INSERT OR IGNORE INTO favorites (user_id, username) VALUES (?, ?)",
                    (user.id, username),
                )
            await query.answer("تم حفظ اليوزر في المفضلة ⭐")
            return

        with db() as c:
            c.execute(
                "DELETE FROM favorites WHERE user_id = ? AND username = ?",
                (user.id, username),
            )
            if action == "taken":
                c.execute(
                    "INSERT OR IGNORE INTO rejected (user_id, username) VALUES (?, ?)",
                    (user.id, username),
                )
        await query.answer(
            "تم. ما راح يظهر لك مرة ثانية" if action == "taken" else "تم الحذف"
        )
        await show_favorites(update, context, user.id, context.user_data.get("fav_page", 0))

    else:
        await query.answer()


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    user = update.effective_user
    if not message or not message.text or not user:
        return

    mode = context.user_data.pop("mode", None)

    if mode == "check":
        track_user(user.id)
        await check_username(update, message.text)
        return

    base, converted = to_latin_base(message.text)
    if len(base) < 2:
        if mode:
            context.user_data["mode"] = mode
        await message.reply_text(
            "اكتب اسمًا أو كلمة من حرفين على الأقل، مثل نورة أو saif."
        )
        return

    track_user(user.id, generated=True)
    note = ""
    if converted:
        note = (
            f"🔤 حوّلت اسمك إلى <code>{html.escape(converted)}</code>. "
            "لو تبي كتابة ثانية أرسلها بالإنجليزي.\n\n"
        )
    await show_suggestions(update, context, user.id, "custom", base, note)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    LOGGER.error("Unhandled error", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "صار خطأ غير متوقع. جرّب /start من جديد."
            )
        except Exception:  # noqa: BLE001
            pass


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands(
        [
            BotCommand("start", "القائمة الرئيسية"),
            BotCommand("check", "فحص يوزر وتقييمه"),
            BotCommand("favorites", "المفضلة"),
            BotCommand("stats", "إحصائياتي"),
            BotCommand("help", "طريقة الاستخدام"),
        ]
    )


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError(
            "عيّن متغير البيئة BOT_TOKEN بتوكن البوت قبل التشغيل "
            "(مثال: export BOT_TOKEN='...')."
        )
    initialize_database()
    persistence = PicklePersistence(
        filepath=os.getenv("PERSISTENCE_PATH", "bot_state.pkl"),
        store_data=PersistenceInput(bot_data=False, chat_data=False, callback_data=False),
    )
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .persistence(persistence)
        .post_init(post_init)
        .build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("check", check_command))
    app.add_handler(CommandHandler("favorites", favorites_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CommandHandler("broadcast", broadcast_command))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(on_error)
    LOGGER.info("بوت اقتراح اليوزرات جاهز للتشغيل.")
    app.run_polling()


if __name__ == "__main__":
    main()
