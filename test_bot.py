"""Сценарные тесты бота без Telegram: FakeBot перехватывает все вызовы Bot API,
апдейты скармливаются диспетчеру напрямую (dp.feed_update).

Запуск: python test_bot.py   (или pytest, если установлен)."""
import asyncio
import os
import sys
import tempfile
from datetime import datetime

os.environ["BOT_TOKEN"] = "123:TEST"
os.environ["CHANNEL_ID"] = "-1001234567890"
os.environ["ADMIN_IDS"] = "900"
os.environ["CHANNEL_URL"] = "https://t.me/poteryashki_test"   # load_dotenv не перетирает заданные переменные

from aiogram import Bot, Dispatcher                                  # noqa: E402
from aiogram.methods import (                                        # noqa: E402
    DeleteMessage, DeleteMessages, EditMessageReplyMarkup, EditMessageText,
    SendMediaGroup, SendMessage, SendPhoto,
)
from aiogram.types import (                                          # noqa: E402
    CallbackQuery, Chat, FSInputFile, Message, PhotoSize, ReplyKeyboardMarkup,
    ReplyKeyboardRemove, Update, User,
)

import admin                                                         # noqa: E402
import bot as bot_main                                               # noqa: E402
import db                                                            # noqa: E402
import ui                                                            # noqa: E402
import user                                                          # noqa: E402

USER, ADMIN, CHANNEL = 100, 900, -1001234567890


class FakeBot(Bot):
    """Bot, у которого каждый метод API записывается и получает фейковый ответ."""

    def __init__(self):
        super().__init__("123:TEST")
        self.calls: list = []
        self._mid = 1000

    def _msg(self, chat_id, **kw) -> Message:
        self._mid += 1
        return Message(message_id=self._mid, date=datetime.now(),
                       chat=Chat(id=chat_id, type="private"), **kw).as_(self)

    async def __call__(self, method, request_timeout=None):
        self.calls.append(method)
        if isinstance(method, SendMediaGroup):
            return [self._msg(method.chat_id) for _ in method.media]
        if isinstance(method, (SendMessage, SendPhoto)):
            return self._msg(method.chat_id)
        if isinstance(method, EditMessageText):
            return self._msg(method.chat_id)
        return True

    def sent(self, chat_id=None, kinds=(SendMessage, SendPhoto, SendMediaGroup)):
        return [c for c in self.calls if isinstance(c, kinds)
                and (chat_id is None or c.chat_id == chat_id)]

    def reset(self):
        self.calls.clear()


def _user(uid, username="student"):
    return User(id=uid, is_bot=False, first_name="Иван", username=username)


_upd = 0


def _update(**kw) -> Update:
    global _upd
    _upd += 1
    return Update(update_id=_upd, **kw)


def msg(uid, text=None, photo=None, caption=None, media_group_id=None, username="student"):
    m = Message(message_id=_upd + 1, date=datetime.now(),
                chat=Chat(id=uid, type="private"), from_user=_user(uid, username),
                text=text, caption=caption, media_group_id=media_group_id,
                photo=[PhotoSize(file_id=photo, file_unique_id=photo, width=90,
                                 height=90)] if photo else None)
    return _update(message=m)


def cb(uid, data, username="student"):
    m = Message(message_id=5, date=datetime.now(), chat=Chat(id=uid, type="private"),
                text="карточка")
    return _update(callback_query=CallbackQuery(
        id=str(_upd), from_user=_user(uid, username), chat_instance="x",
        message=m, data=data))


def _alerts(bot):
    return [c.text for c in bot.calls if type(c).__name__ == "AnswerCallbackQuery"
            and c.text]


async def _setup():
    tmp = tempfile.mkdtemp()
    await db.close()
    await db.init(os.path.join(tmp, "test.db"))
    user.drafts.clear()
    admin._cards.clear()
    dp = Dispatcher()
    dp.include_routers(bot_main.common, admin.router, user.router, bot_main.fallback)
    return dp, FakeBot()


def _detach_routers():
    # роутеры модульные: перед новым Dispatcher отвязываем от старого
    for r in (bot_main.common, admin.router, user.router, bot_main.fallback):
        r._parent_router = None


# --- чистая логика --------------------------------------------------------
def test_render_post():
    anon = ui.render_post("lost", "Чёрный <рюкзак> & ключи", True, 1, "vasya", "Вася")
    assert anon.startswith("🔴 #потеряно\n") and "&lt;рюкзак&gt; &amp;" in anon
    assert "Потеряно" not in anon, "слово без хэштега не дублируется"
    assert "vasya" not in anon
    named = ui.render_post("found", "Ключи", False, 1, "vasya", "Вася")
    assert named.endswith("👤 @vasya") and "#найдено" in named
    foot = ui.render_post("found", "Ключи", False, 1, "vasya", "Вася",
                          ui.channel_footer("https://t.me/x"))
    assert foot.endswith('👤 @vasya\n\n<a href="https://t.me/x">Потеряшки МИСИС</a>')
    nouser = ui.render_post("found", "Ключи", False, 42, None, "Вася <3")
    assert 'href="tg://user?id=42"' in nouser and "Вася &lt;3" in nouser


async def _db_lifecycle():
    await db.close()
    await db.init(os.path.join(tempfile.mkdtemp(), "t.db"))
    sid = await db.create_submission(1, "u", "U", "lost", "текст", True, ["a", "b"])
    assert await db.count_pending() == 1 and await db.count_pending(1) == 1
    photos = await db.get_photos(sid)
    assert [p["file_id"] for p in photos] == ["a", "b"]
    assert await db.delete_photo(sid, photos[0]["id"])
    assert await db.update_text(sid, "новый")
    assert await db.claim_for_publish(sid)
    assert not await db.claim_for_publish(sid), "второй клик не должен публиковать"
    await db.unclaim(sid)
    assert await db.claim_for_publish(sid)
    await db.mark_published(sid, 9, 77)
    assert not await db.update_text(sid, "поздно"), "после публикации правка закрыта"
    assert not await db.reject(sid, 9, None)
    s = await db.get_submission(sid)
    assert s["status"] == "published" and s["text"] == "новый" and s["channel_msg_id"] == 77
    await db.set_setting(db.MENU_PHOTO, "X")
    assert await db.get_setting(db.MENU_PHOTO) == "X"
    await db.set_setting(db.MENU_PHOTO, None)
    assert await db.get_setting(db.MENU_PHOTO) is None
    await db.close()   # соединение привязано к циклу asyncio.run — закрыть в нём же


def test_db_lifecycle():
    asyncio.run(_db_lifecycle())
