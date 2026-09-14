"""Админ-панель: модерация заявок и фото главного меню."""

import html
import logging

#База для бота в Telegram
from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

#Наши модули
import access
import config
import db
import ui
from ui import btn

log = logging.getLogger("lostfound.admin")

router = Router(name = "admin")
# Обрабатываем только личные сообщения администратора.
router.message.filter(F.chat.type == "private", access.IsAdmin())
# Проверяем права администратора и при нажатии кнопок.
router.callback_query.filter(access.IsAdmin())


class AdminSt(StatesGroup): #группа состояний админа
    # В этом состоянии следующее сообщение содержит новый текст заявки.
    edit_text = State()
    # В этом состоянии ждём текст причины отклонения.
    reject_reason = State()
    # Здесь бот ждёт фотографию для главного меню.
    banner = State()

# Ключ хранит ID чата и заявки, значение — ID сообщений её карточки.
_cards: dict[tuple[int, int], list[int]] = {} #сообщения открытой карточки

# Префиксы кнопок описывают действие и отделяют его числовые параметры.
class AdminCB:
    """кнопки без параметров: готовые строки"""
    BACK = "a:back"
    PANEL_NEW = "a:panel_new"
    USER_MENU = "a:umenu"
    LIST = "a:list"
    LIST_NEW = "a:list_new"
    BANNER = "a:banner"
    BANNER_SHOW = "a:banner_show"
    BANNER_DEL = "a:banner_del"
    BANNER_OFF = "a:banner_off"

    # кнопки с параметрами: префиксы
    OPEN = "m:open:"
    PUBLISH = "m:pub:"
    REJECT = "m:rej:"
    REJECT_NOW = "m:rejnow:"
    EDIT = "m:edit:"
    DELETE_PHOTO = "m:delph:"
    CANCEL = "m:back:"

# После префикса разбираем ID из callback_data по двоеточиям.
def _params(cb: CallbackQuery, prefix: str) -> list[int]:
    """"m:delph:7:15" с префиксом "m:delph:" → [7, 15]"""
    return [int(x) for x in cb.data.removeprefix(prefix).split(":")]

async def _delete(bot: Bot, chat_id: int, ids: list[int]) -> None:
    """Удаляет несколько сообщений"""
    if not ids:
        return
    try:
        # Сначала пробуем удалить все сообщения одним запросом Telegram.
        await bot.delete_messages(chat_id, ids)
    except Exception:
        # Если групповое удаление не прошло, удаляем сообщения по одному.
        for mid in ids:
            try:
                await bot.delete_message(chat_id, mid)
            except Exception:
                pass


async def _edit(cb: CallbackQuery, text: str, kb: InlineKeyboardMarkup) -> None:
    """Меняет текст и кнопки сообщений"""
    try:
        await cb.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest as e:
        # Ответ «не изменилось» допустим, остальные ошибки передаём дальше.
        if "not modified" not in str(e):
            raise #если другая ошибка - пробрасываем дальше