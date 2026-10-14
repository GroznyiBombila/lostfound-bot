"""Тексты, клавиатуры, вид публикации и главные экраны (меню / админ-панель).

Правило нижней кнопки «🏠 Главное меню»: главное меню (и админ-панель — это
главное меню админа) её снимает; любой другой экран начинается с сообщения,
которое её показывает. Подэкраны, которые меню открывает В ТОМ ЖЕ сообщении
(с инлайн-кнопкой «⬅️ Назад»), считаются частью меню."""
import html
import logging
import os

from aiogram import Bot
from aiogram.types import (
    FSInputFile, InlineKeyboardMarkup, InlineKeyboardButton, InputMediaPhoto, Message,
    ReplyKeyboardMarkup, KeyboardButton, ReplyKeyboardRemove,
)

import config
import db

log = logging.getLogger("lostfound.ui")

# Картинка меню: своя (file_id из админки) → иначе стандартный баннер из репо.
# Значение PHOTO_OFF в настройке = админ выключил картинку совсем.
DEFAULT_BANNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "banner_menu.png")
PHOTO_OFF = "off"

BTN_MENU = "🏠 Главное меню"

KINDS = {
    "lost":  {"emoji": "🔴", "title": "Потеряно", "tag": "#потеряно"},
    "found": {"emoji": "🟢", "title": "Найдено", "tag": "#найдено"},
}

# Первое знакомство — подробно; дальше главное меню без лекций.
WELCOME_TEXT = (
    "👋 Привет! Это бот канала <b>потеряшек</b> нашего вуза.\n\n"
    "<b>Как это работает</b>\n"
    "1. Нажмите «😢 Потерял» или «🙌 Нашёл».\n"
    "2. Опишите вещь: что, где и когда, и приложите фото, если есть.\n"
    "3. Выберите подпись: анонимно (по умолчанию) или с вашим ником — "
    "тогда с вами смогут связаться напрямую.\n"
    "4. Отправьте заявку. Модератор проверит её и опубликует в канале — "
    "бот сообщит, когда это произойдёт.\n\n"
    "Вернуться сюда можно кнопкой «🏠 Главное меню» или командой /start."
)
MENU_TEXT = "🏠 <b>Главное меню</b>\n\nПотеряли или нашли вещь? Выберите 👇"

ASK_TEXT = {
    "lost": ("🔴 <b>Потеряно</b>\n\n"
             "Опишите одним сообщением: что потеряли, где и когда примерно, "
             "особые приметы. Можно приложить фото."),
    "found": ("🟢 <b>Найдено</b>\n\n"
              "Опишите одним сообщением: что нашли, где и когда, где вещь "
              "сейчас и как её забрать. Можно приложить фото."),
}

STATUS_TITLE = {
    "pending": "⏳ ждёт модерации",
    "publishing": "⏳ публикуется",
    "published": "✅ опубликована",
    "rejected": "❌ отклонена",
}


# --- вид публикации -------------------------------------------------------
def author_ref(user_id: int, username: str | None, full_name: str | None) -> str:
    """@username, а если его нет — ссылка на профиль по имени."""
    if username:
        return f"@{username}"
    name = html.escape(full_name or "автор")
    return f'<a href="tg://user?id={user_id}">{name}</a>'


def channel_footer(url: str | None) -> str:
    """Подпись канала в конце поста — ссылка на канал (если ссылка известна)."""
    # Экранируем название перед вставкой в HTML-подпись канала.
    title = html.escape(config.CHANNEL_TITLE)
    return f'<a href="{url}">{title}</a>' if url else f"<b>{title}</b>"


def render_post(kind: str, text: str, anonymous: bool, user_id: int,
                username: str | None, full_name: str | None,
                footer: str | None = None) -> str:
    """Текст поста в канале (HTML). Он же — подпись к первому фото."""
    k = KINDS[kind]
    parts = [f"{k['emoji']} {k['tag']}",
             html.escape(text.strip())]
    if not anonymous:
        parts.append("👤 " + author_ref(user_id, username, full_name))
    if footer:
        parts.append(footer)
    return "\n\n".join(parts)


def render_submission(sub: dict, footer: str | None = None) -> str:
    return render_post(sub["kind"], sub["text"], bool(sub["anonymous"]),
                       sub["user_id"], sub["username"], sub["full_name"], footer)


async def send_post(bot: Bot, chat_id, sub: dict,
                    photos: list[dict]) -> list[Message]:
    """Отправляет публикацию как она есть: текстом, фото с подписью или альбомом.
    Одна функция и для канала, и для предпросмотра у админа — что админ видит,
    то и уйдёт в канал."""
    text = render_submission(sub, channel_footer(config.CHANNEL_URL))
    if not photos:
        return [await bot.send_message(chat_id, text,
                                       disable_web_page_preview=True)]
    if len(photos) == 1:
        return [await bot.send_photo(chat_id, photos[0]["file_id"], caption=text)]
    media = [InputMediaPhoto(media=p["file_id"], caption=text if i == 0 else None)
             for i, p in enumerate(photos)]
    return await bot.send_media_group(chat_id, media)


def post_link(msg_id: int) -> str:
    """Ссылка на сообщение в настроенном публичном канале."""
    # Дописываем Telegram ID сообщения, которое вернула публикация.
    return f"{config.CHANNEL_URL}/{msg_id}"


def kb_menu() -> ReplyKeyboardMarkup:
    # Нажатие нижней кнопки присылает боту обычное сообщение с BTN_MENU.
    return ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_MENU)]],
                               resize_keyboard=True, is_persistent=True)


def user_menu_kb(is_admin: bool = False,
                 channel_url: str | None = None) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="😢 Потерял", callback_data="u:lost"),
             InlineKeyboardButton(text="🙌 Нашёл", callback_data="u:found")]]
    if channel_url:
        rows.append([InlineKeyboardButton(text="📢 Канал", url=channel_url)])
    if is_admin:
        rows.append([InlineKeyboardButton(text="🛠 Админ-панель",
                                          callback_data="a:panel_new")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


# --- главные экраны ------------------------------------------------------
async def remove_reply_kb(bot: Bot, chat_id: int) -> None:
    """Снимает нижнюю панель: служебное сообщение с ReplyKeyboardRemove тут же
    удаляется, а панель остаётся снятой."""
    try:
        # Скрываем нижнюю клавиатуру тихим служебным сообщением.
        m = await bot.send_message(chat_id, "⌛", reply_markup=ReplyKeyboardRemove(),
                                   disable_notification=True)
        await bot.delete_message(chat_id, m.message_id)
    except Exception as e:
        log.info("не снял панель у %s: %s", chat_id, str(e)[:120])


async def send_user_menu(bot: Bot, chat_id: int, is_admin: bool = False) -> None:
    await remove_reply_kb(bot, chat_id)
    kb = user_menu_kb(is_admin, config.CHANNEL_URL)
    # База отмечает первый показ меню, при повторном входе берём короткий текст.
    text = WELCOME_TEXT if await db.mark_seen(chat_id) else MENU_TEXT
    # Получаем Telegram file_id или локальный файл стандартного баннера.
    photo = await menu_photo()
    if photo:
        try:
            # Текст и кнопки идут в том же сообщении, что и баннер.
            await bot.send_photo(chat_id, photo, caption=text, reply_markup=kb)
            return
        except Exception as e:
            log.warning("фото меню не отправилось: %s", str(e)[:150])
    # Если баннер выключен, отсутствует или не отправился, показываем текстовое меню.
    await bot.send_message(chat_id, text, reply_markup=kb)


async def menu_photo() -> str | FSInputFile | None:
    """Что показать картинкой меню: file_id, файл баннера с диска или None."""
    custom = await db.get_setting(db.MENU_PHOTO)
    # Сохранённый режим off отключает картинку.
    if custom == PHOTO_OFF:
        return None
    # Telegram повторно отправит загруженное фото по сохранённому file_id.
    if custom:
        return custom
    # Без сохранённой настройки загружаем готовый PNG из файлов проекта.
    return FSInputFile(DEFAULT_BANNER) if os.path.exists(DEFAULT_BANNER) else None


async def menu_photo_state() -> str:
    custom = await db.get_setting(db.MENU_PHOTO)
    # Режим баннера выводится строкой в админ-панели.
    return "нет" if custom == PHOTO_OFF else "своё" if custom else "стандартный баннер"


async def admin_panel(note: str = "") -> tuple[str, InlineKeyboardMarkup]:
    # Для счётчика панели считаем заявки pending всех пользователей.
    n = await db.count_pending()
    text = (f"{note}\n\n" if note else "") + (
        "🛠 <b>Админ-панель</b>\n\n"
        f"На модерации: <b>{n}</b>\n"
        f"Фото главного меню: {await menu_photo_state()}")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [btn(f"📥 Заявки ({n})", "a:list")],
        [btn("🖼 Фото главного меню", "a:banner")],
        [btn("👁 Меню пользователя", "a:umenu")],
    ])
    return text, kb


async def send_admin_panel(bot: Bot, chat_id: int, note: str = "") -> None:
    # В главном экране админа тоже убираем нижнюю кнопку возврата.
    await remove_reply_kb(bot, chat_id)
    text, kb = await admin_panel(note)
    await bot.send_message(chat_id, text, reply_markup=kb)
