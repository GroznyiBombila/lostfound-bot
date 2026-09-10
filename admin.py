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