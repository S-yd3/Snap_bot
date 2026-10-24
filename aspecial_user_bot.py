import logging
import os
import random
import re
import sqlite3
import string

DATABASE_PATH = os.getenv("DATABASE_PATH", "telegram_bot.db")
BOT_TOKEN = "8978535154:AAGhhHV__BFPhhd9qQ1Jb6JfiTTNaMFXg7I"
SUGGESTIONS_PER_PAGE = 12
LOGGER = logging.getLogger(__name__)

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update  # pyright: ignore[reportMissingImports]
from telegram.ext import (  # pyright: ignore[reportMissingImports]
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


def make_suggestion_view(context, style: str, base: str = "") -> tuple[str, object] | None:
    """Build a suggestion message and inline keyboard from a base word."""
    base = re.sub(r"[^a-zA-Z0-9]", "", base).lower()[:15]
    if style in ("triple", "quad"):
        length = 3 if style == "triple" else 4
        history_key = f"{style}:"
        history = context.user_data.setdefault("shown_names", {}).setdefault(
            history_key, []
        )
        shown = set(history)
        names: list[str] = []
        alphabet = string.ascii_lowercase
        while len(names) < SUGGESTIONS_PER_PAGE:
            name = "".join(random.choices(alphabet, k=length))
            if name not in shown and name not in names:
                names.append(name)
        history.extend(names)
        del history[:-120]
        context.user_data["last_generation"] = {"style": style, "base": ""}
        text = (
            f"👻 <b>أفكار يوزرات سناب من {length} أحرف</b>\n\n"
            + "\n".join(f"• <code>@{name}</code>" for name in names)
            + "\n\nهذه اقتراحات لسناب شات فقط. يوزرات سناب المعتادة من 3 إلى 15 "
            "حرفًا/رقمًا وتبدأ بحرف. التوفر غير مؤكد."
        )
        keyboard = [
            [
                InlineKeyboardButton("⭐ حفظ", callback_data=f"save:{name}"),
                InlineKeyboardButton(
                    "👻 فتح في سناب", url=f"https://www.snapchat.com/add/{name}"
                ),
            ]
            for name in names
        ]
        keyboard.append([
            InlineKeyboardButton("🔁 اقتراحات أكثر", callback_data="more"),
            InlineKeyboardButton("⬅️ القائمة الرئيسية", callback_data="home"),
        ])
        return text, InlineKeyboardMarkup(keyboard)

    if not base:
        base = random.choice(("nova", "nour", "saif", "sara", "luna", "omar"))
    if len(base) < 2 or not re.match(r"^[a-z]", base):
        return None

    suffixes = {
        "classic": ("x", "io", "hq", "01", "7", "99", "one", "it", "xo", "lab", "hub", "zone", "real", "the", "my", "its"),
        "aesthetic": ("xo", "vibe", "dream", "art", "muse", "glow", "luna", "bloom", "cloud", "wave", "echo", "mood", "soft", "angel", "daisy", "dear"),
        "gaming": ("play", "gg", "pro", "hero", "x", "fps", "win", "clutch", "main", "ace", "rank", "quest", "go", "live", "zone", "team"),
        "custom": ("x", "01", "pro", "hq", "xo", "99", "one", "it", "lab", "hub", "zone", "club", "real", "the", "my", "its"),
    }
    selected = suffixes.get(style, suffixes["custom"])
    prefixes = ("the", "its", "hey", "im", "real", "my", "its", "xo", "one", "use", "iam", "just")
    candidates: set[str] = set()
    for suffix in selected:
        candidates.add(f"{base}{suffix}")
        candidates.add(f"{base}_{suffix}")
        for prefix in prefixes:
            candidates.add(f"{prefix}{base}{suffix}")
    for prefix in prefixes:
        candidates.add(f"{prefix}_{base}")
        candidates.add(f"{prefix}{base}")
    candidates = {
        name[:15]
        for name in candidates
        if name != base
        and 3 <= len(name) <= 15
        and re.fullmatch(r"[a-z][a-z0-9]*", name[:15])
    }
    history_key = f"{style}:{base}"
    history = context.user_data.setdefault("shown_names", {}).setdefault(
        history_key, []
    )
    shown = set(history)
    remaining = list(candidates - shown)
    if not remaining:
        history.clear()
        remaining = list(candidates)
    names = random.sample(
        remaining, min(SUGGESTIONS_PER_PAGE, len(remaining))
    )
    if not names:
        return None
    history.extend(names)
    del history[:-120]

    context.user_data["last_generation"] = {"style": style, "base": base}
    text = (
        "👻 <b>اقتراحات يوزرات سناب</b>\n\n"
        + "\n".join(f"• <code>{name}</code>" for name in names)
        + "\n\nهذه الأسماء مقترحة لسناب شات. التوفر غير مؤكد؛ "
        "افتح صفحة سناب للتحقق يدويًا، فالبوت لا يستطيع تأكيد التوفر آليًا."
    )
    keyboard = [
        [
            InlineKeyboardButton(f"⭐ حفظ @{name}", callback_data=f"save:{name}"),
            InlineKeyboardButton(
                "👻 فتح في سناب", url=f"https://www.snapchat.com/add/{name}"
            ),
        ]
        for name in names
    ]
    keyboard.append([
        InlineKeyboardButton("🔁 اقتراحات أكثر", callback_data="more"),
        InlineKeyboardButton("⬅️ القائمة الرئيسية", callback_data="home"),
    ])
    return text, InlineKeyboardMarkup(keyboard)


async def show_suggestions(
    query, context: ContextTypes.DEFAULT_TYPE, style: str, base: str = ""
) -> None:
    result = make_suggestion_view(context, style, base)
    if not result:
        await query.edit_message_text(
            "ما قدرت أطلع اقتراحات من هذه الكلمة. جرّب كلمة إنجليزية من حروف أو أرقام.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ القائمة الرئيسية", callback_data="home")]]
            ),
        )
        return
    text, markup = result
    await query.edit_message_text(
        text, parse_mode="HTML", reply_markup=markup
    )


def get_favorites(user_id: int) -> list[str]:
    with sqlite3.connect(DATABASE_PATH) as connection:
        rows = connection.execute(
            """
            SELECT username FROM favorites
            WHERE user_id = ?
            ORDER BY created_at DESC, username
            LIMIT 20
            """,
            (user_id,),
        ).fetchall()
    return [row[0] for row in rows]


async def show_favorites(query, user_id: int) -> None:
    favorites = get_favorites(user_id)
    if not favorites:
        await query.edit_message_text(
            "قائمة المفضلة فارغة حاليًا. اختر اقتراحًا واحفظه ⭐",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ القائمة الرئيسية", callback_data="home")]]
            ),
        )
        return

    keyboard = [
        [InlineKeyboardButton(f"🗑 حذف @{name}", callback_data=f"delete:{name}")]
        for name in favorites
    ]
    keyboard.append(
        [InlineKeyboardButton("⬅️ القائمة الرئيسية", callback_data="home")]
    )
    text = "⭐ <b>يوزرات سناب المفضلة</b>\n\n" + "\n".join(
        f"• <code>@{name}</code>" for name in favorites
    )
    await query.edit_message_text(
        text, parse_mode="HTML", reply_markup=InlineKeyboardMarkup(keyboard)
    )


async def show_menu(update: Update, edit: bool = False) -> None:
    """عرض القائمة الرئيسية للمستخدم."""
    text = "👻 <b>اقتراح يوزرات سناب شات فقط</b>\nاختر النمط المناسب:"
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("3️⃣ أفكار ثلاثية", callback_data="gen:triple")],
        [InlineKeyboardButton("4️⃣ أفكار رباعية", callback_data="gen:quad")],
        [InlineKeyboardButton("🎯 كلاسيكي", callback_data="gen:classic")],
        [InlineKeyboardButton("🌸 جمالي", callback_data="gen:aesthetic")],
        [InlineKeyboardButton("🎮 ألعاب", callback_data="gen:gaming")],
        [InlineKeyboardButton("✍️ كلمة مخصصة", callback_data="gen:custom")],
        [InlineKeyboardButton("⭐ المفضلة", callback_data="favorites")],
        [InlineKeyboardButton("ℹ️ التوفر", callback_data="availability")],
    ])

    if edit and update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode="HTML", reply_markup=keyboard
        )
    elif update.callback_query:
        await update.callback_query.edit_message_text(
            text, parse_mode="HTML", reply_markup=keyboard
        )
    elif update.message:
        await update.message.reply_text(
            text, parse_mode="HTML", reply_markup=keyboard
        )


async def handle_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    user = update.effective_user
    if not query or not query.data or not user:
        return

    data = query.data
    if data == "home":
        context.user_data["awaiting_word"] = False
        await query.answer()
        await show_menu(update, edit=True)
    elif data == "favorites":
        await query.answer()
        await show_favorites(query, user.id)
    elif data == "availability":
        await query.answer()
        await query.edit_message_text(
            "ℹ️ هذا البوت مخصص لاقتراح يوزرات سناب شات فقط. لا يمكنه تأكيد أن "
            "اليوزر متاح أو جديد أو فعال، ولا يوفّر Snapchat واجهة عامة للبوت "
            "لفحص توفر أسماء عشوائية.\n\n"
            "يوزر سناب المعتاد يتكون من 3 إلى 15 حرفًا/رقمًا ويبدأ بحرف. "
            "افتح رابط سناب ثم تحقق من إمكانية اختيار الاسم داخل تطبيق Snapchat؛ "
            "قد تكون الاقتراحات مستخدمة بالفعل.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("⬅️ القائمة الرئيسية", callback_data="home")]]
            ),
        )
    elif data.startswith("gen:"):
        style = data.split(":", 1)[1]
        if style == "custom":
            context.user_data["awaiting_word"] = True
            await query.answer()
            await query.edit_message_text(
                "✍️ اكتب كلمة أو اسمًا <b>بالأحرف الإنجليزية</b> لأبني عليه اقتراحات.\n"
                "مثال: <code>nour</code>\n\n"
                "لإلغاء، اضغط القائمة الرئيسية.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("⬅️ إلغاء", callback_data="home")]]
                ),
            )
        elif style in ("triple", "quad", "classic", "aesthetic", "gaming"):
            context.user_data["awaiting_word"] = False
            await query.answer()
            await show_suggestions(query, context, style)
    elif data == "more":
        previous = context.user_data.get("last_generation")
        await query.answer()
        if previous:
            await show_suggestions(
                query, context, previous["style"], previous["base"]
            )
        else:
            await show_menu(update, edit=True)
    elif data.startswith("save:"):
        username = data.split(":", 1)[1]
        with sqlite3.connect(DATABASE_PATH) as connection:
            connection.execute(
                "INSERT OR IGNORE INTO favorites (user_id, username) VALUES (?, ?)",
                (user.id, username),
            )
        await query.answer("تم حفظ اليوزر في المفضلة ⭐", show_alert=False)
    elif data.startswith("delete:"):
        username = data.split(":", 1)[1]
        with sqlite3.connect(DATABASE_PATH) as connection:
            connection.execute(
                "DELETE FROM favorites WHERE user_id = ? AND username = ?",
                (user.id, username),
            )
        await query.answer("تم الحذف")
        await show_favorites(query, user.id)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text:
        return
    if not context.user_data.get("awaiting_word"):
        await update.message.reply_text(
            "اختر نمط اقتراح يوزرات سناب من الأزرار، أو ابدأ من جديد بالأمر /start",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("3️⃣ أفكار ثلاثية", callback_data="gen:triple")],
                [InlineKeyboardButton("4️⃣ أفكار رباعية", callback_data="gen:quad")],
                [InlineKeyboardButton("🎯 كلاسيكي", callback_data="gen:classic")],
                [InlineKeyboardButton("🌸 جمالي", callback_data="gen:aesthetic")],
                [InlineKeyboardButton("🎮 ألعاب", callback_data="gen:gaming")],
                [InlineKeyboardButton("✍️ كلمة مخصصة", callback_data="gen:custom")],
                [InlineKeyboardButton("⭐ المفضلة", callback_data="favorites")],
                [InlineKeyboardButton("ℹ️ التوفر", callback_data="availability")],
            ]),
        )
        return

    base = re.sub(r"[^a-zA-Z0-9]", "", update.message.text).lower()[:15]
    if len(base) < 2 or not re.match(r"[a-z]", base):
        await update.message.reply_text(
            "اكتب كلمة تبدأ بحرف إنجليزي، مثل nour أو saif."
        )
        return

    context.user_data["awaiting_word"] = False
    result = make_suggestion_view(context, "custom", base)
    if not result:
        await update.message.reply_text(
            "ما قدرت أطلع اقتراحات من هذه الكلمة. جرّب كلمة أطول."
        )
        return
    text, markup = result
    await update.message.reply_text(
        text, parse_mode="HTML", reply_markup=markup
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await show_menu(update)


def initialize_database() -> None:
    with sqlite3.connect(DATABASE_PATH) as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS favorites (
                user_id INTEGER NOT NULL,
                username TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                PRIMARY KEY (user_id, username)
            )
            """
        )


def main() -> None:
    if not BOT_TOKEN:
        raise RuntimeError(
            "عيّن متغير البيئة TELEGRAM_BOT_TOKEN قبل تشغيل البوت."
        )
    initialize_database()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", start))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    LOGGER.info("بوت اقتراح اليوزرات جاهز للتشغيل.")
    app.run_polling()


if __name__ == "__main__":
    main()