#!/usr/bin/env python3
"""
Бот канала потеряшек вуза: предложка + админ канала.

Пользователь: «Потерял» / «Нашёл» → текст + фото → анонимно или с ником →
заявка на модерацию. Админ: предпросмотр, правка текста, удаление фото,
публикация в канал или отклонение (автору приходит уведомление), фото
главного меню.
"""
import asyncio
import logging

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import BotCommand, CallbackQuery, Message

import access
import admin
import config
import db
import ui
import user

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("lostfound")

# Общие входы в главное меню — раньше всех роутеров, чтобы работали из любого
# состояния (посреди черновика, правки текста и т.д.).
common = Router(name="common")
common.message.filter(F.chat.type == "private")

# Всё, что не поймали остальные роутеры.
fallback = Router(name="fallback")
fallback.message.filter(F.chat.type == "private")


async def open_home(bot: Bot, user_id: int, state: FSMContext) -> None:
    """Главный экран: админу — админ-панель, остальным — меню потеряшек."""
    user.drop_draft(user_id)
    await state.clear()
    if access.is_admin(user_id):
        await ui.send_admin_panel(bot, user_id)
    else:
        await ui.send_user_menu(bot, user_id)


@common.message(CommandStart())
@common.message(F.text == ui.BTN_MENU)
async def on_home(msg: Message, state: FSMContext) -> None:
    await open_home(msg.bot, msg.from_user.id, state)


@fallback.message()
async def on_unknown_message(msg: Message, state: FSMContext) -> None:
    await open_home(msg.bot, msg.from_user.id, state)


@fallback.callback_query()
async def on_stale_button(cb: CallbackQuery) -> None:
    await cb.answer("Кнопка устарела. Нажмите /start", show_alert=True)


async def main() -> None:
    config.validate()
    await db.init()
    bot = Bot(config.BOT_TOKEN,
              default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher()
    dp.include_routers(common, admin.router, user.router, fallback)
    await bot.set_my_commands([BotCommand(command="start", description="Главное меню")])
    me = await bot.get_me()
    log.info("бот @%s запущен, канал %s", me.username, config.CHANNEL_ID)
    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await db.close()
        await bot.session.close()


if __name__ == "__main__":
    asyncio.run(main())
