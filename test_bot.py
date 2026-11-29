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
        # Токен нужен конструктору aiogram, запросы перехватывает __call__.
        super().__init__("123:TEST")
        self.calls: list = []
        self.sent_messages: list[Message] = []
        self._mid = 1000

    def _msg(self, chat_id, **kw) -> Message:
        self._mid += 1
        # Привязка к FakeBot направляет последующие действия с сообщением в тест.
        return Message(message_id=self._mid, date=datetime.now(),
                       chat=Chat(id=chat_id, type="private"), **kw).as_(self)

    async def __call__(self, method, request_timeout=None):
        # Сохраняем запрос целиком, чтобы проверить адресата, текст и клавиатуру.
        self.calls.append(method)
        # У альбома несколько ответных сообщений, у текста и фото одно.
        if isinstance(method, SendMediaGroup):
            return [self._msg(method.chat_id) for _ in method.media]
        if isinstance(method, SendMessage):
            message = self._msg(method.chat_id, text=method.text)
            self.sent_messages.append(message)
            return message
        if isinstance(method, SendPhoto):
            return self._msg(method.chat_id, caption=method.caption)
        if isinstance(method, EditMessageText):
            return self._msg(method.chat_id)
        # Для удалений и ответов на кнопки достаточно признака успеха.
        return True

    def sent(self, chat_id=None, kinds=(SendMessage, SendPhoto, SendMediaGroup)):
        # Фильтруем исходящие запросы по типу и при необходимости по чату.
        return [c for c in self.calls if isinstance(c, kinds)
                and (chat_id is None or c.chat_id == chat_id)]

    def reset(self):
        self.calls.clear()
        self.sent_messages.clear()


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
    # Создаём входящее событие Telegram для прямой передачи в Dispatcher.
    return _update(message=m)


def cb(uid, data, username="student", message_id=None):
    # Кнопки черновика по умолчанию относятся к его актуальной карточке.
    if message_id is None and data.startswith("d:"):
        draft = user.drafts.get(uid)
        if draft is not None:
            message_id = draft.card_message_id
    m = Message(message_id=message_id or 5, date=datetime.now(),
                chat=Chat(id=uid, type="private"), text="карточка")
    return _update(callback_query=CallbackQuery(
        id=str(_upd), from_user=_user(uid, username), chat_instance="x",
        message=m, data=data))


def _alerts(bot):
    return [c.text for c in bot.calls if type(c).__name__ == "AnswerCallbackQuery"
            and c.text]


async def _setup():
    tmp = tempfile.mkdtemp()
    await db.close()
    # Для каждого сценария создаём отдельную SQLite с чистыми данными.
    await db.init(os.path.join(tmp, "test.db"))
    user.drafts.clear()
    user._card_tasks.clear()
    user._card_locks.clear()
    user._card_sending.clear()
    user._submission_locks.clear()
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
    # Анонимный пост скрывает ник и экранирует спецсимволы для HTML.
    anon = ui.render_post("lost", "Чёрный <рюкзак> & ключи", True, 1, "vasya", "Вася")
    assert anon.startswith("🔴 #потеряно\n") and "&lt;рюкзак&gt; &amp;" in anon
    assert "Потеряно" not in anon, "слово без хэштега не дублируется"
    assert "vasya" not in anon
    # При открытом авторстве пост содержит хэштег и ник.
    named = ui.render_post("found", "Ключи", False, 1, "vasya", "Вася")
    assert named.endswith("👤 @vasya") and "#найдено" in named
    # Ссылка на канал идёт после подписи автора.
    foot = ui.render_post("found", "Ключи", False, 1, "vasya", "Вася",
                          ui.channel_footer("https://t.me/x"))
    assert foot.endswith('👤 @vasya\n\n<a href="https://t.me/x">Потеряшки МИСИС</a>')
    # Для автора без ника ссылка собирается по Telegram ID.
    nouser = ui.render_post("found", "Ключи", False, 42, None, "Вася <3")
    assert 'href="tg://user?id=42"' in nouser and "Вася &lt;3" in nouser


async def _db_lifecycle():
    await db.close()
    await db.init(os.path.join(tempfile.mkdtemp(), "t.db"))
    # Новая заявка попадает в очередь, а фотографии сохраняют порядок.
    sid = await db.create_submission(1, "u", "U", "lost", "текст", True, ["a", "b"])
    assert await db.count_pending() == 1 and await db.count_pending(1) == 1
    photos = await db.get_photos(sid)
    assert [p["file_id"] for p in photos] == ["a", "b"]
    # Пока заявка в очереди, разрешены удаление фото и правка текста.
    assert await db.delete_photo(sid, photos[0]["id"])
    assert await db.update_text(sid, "новый")
    # Только первая попытка может забрать заявку на публикацию.
    assert await db.claim_for_publish(sid)
    assert not await db.claim_for_publish(sid), "второй клик не должен публиковать"
    # После неудачной публикации заявку можно забрать повторно.
    await db.unclaim(sid)
    assert await db.claim_for_publish(sid)
    await db.mark_published(sid, 9, 77)
    # Опубликованная заявка закрыта для правки и отклонения.
    assert not await db.update_text(sid, "поздно"), "после публикации правка закрыта"
    assert not await db.reject(sid, 9, None)
    # В базе остаются итоговый статус, изменённый текст и ID поста.
    s = await db.get_submission(sid)
    assert s["status"] == "published" and s["text"] == "новый" and s["channel_msg_id"] == 77
    # Настройку баннера можно сохранить и удалить через None.
    await db.set_setting(db.MENU_PHOTO, "X")
    assert await db.get_setting(db.MENU_PHOTO) == "X"
    await db.set_setting(db.MENU_PHOTO, None)
    assert await db.get_setting(db.MENU_PHOTO) is None
    await db.close()   # соединение привязано к циклу asyncio.run — закрыть в нём же


def test_db_lifecycle():
    asyncio.run(_db_lifecycle())


# --- сценарии -------------------------------------------------------------
async def _full_flow():
    _detach_routers()
    dp, bot = await _setup()

    # /start у пользователя: панель снимается, меню с «Потерял/Нашёл»
    await dp.feed_update(bot, msg(USER, "/start"))
    sends = bot.sent(USER)
    assert isinstance(sends[0].reply_markup, ReplyKeyboardRemove)
    # Проверяем две кнопки подачи заявки и отдельную ссылку на канал.
    datas = [b.callback_data for row in sends[-1].reply_markup.inline_keyboard for b in row]
    assert datas == ["u:lost", "u:found", None], datas
    assert sends[-1].reply_markup.inline_keyboard[1][0].url == "https://t.me/poteryashki_test"
    assert sends[-1].caption == ui.WELCOME_TEXT, "первый вход — подробное приветствие"
    assert isinstance(sends[-1].photo, FSInputFile), "стандартный баннер грузится с диска"

    # повторный вход в меню — коротко, стандартный баннер снова берётся с диска
    bot.reset()
    await dp.feed_update(bot, msg(USER, ui.BTN_MENU))
    assert bot.sent(USER)[-1].caption == ui.MENU_TEXT
    assert isinstance(bot.sent(USER)[-1].photo, FSInputFile)
    assert any(isinstance(c, DeleteMessage) for c in bot.calls), "служебное сообщение удалено"

    # «Потерял» → подсказка с нижней кнопкой «Главное меню»
    bot.reset()
    await dp.feed_update(bot, cb(USER, "u:lost"))
    prompt = bot.sent(USER)[-1]
    assert isinstance(prompt.reply_markup, ReplyKeyboardMarkup)
    assert prompt.reply_markup.keyboard[0][0].text == ui.BTN_MENU

    # альбом из 3 фото с подписью → одна карточка черновика
    bot.reset()
    for i, fid in enumerate(["p1", "p2", "p3"]):
        await dp.feed_update(bot, msg(USER, photo=fid, media_group_id="g1",
                                      caption="Синий зонт, ауд. 305" if i == 0 else None))
    await asyncio.sleep(user.CARD_DELAY + 0.3)
    cards = bot.sent(USER)
    assert len(cards) == 1, f"ожидалась одна карточка, а их {len(cards)}"
    assert "Фото: 3\n" in cards[0].text and "анонимно" in cards[0].text
    # В черновике сохранены все фото по порядку и подпись к альбому.
    d = user.drafts[USER]
    assert d.photos == ["p1", "p2", "p3"] and d.text == "Синий зонт, ауд. 305"

    # текст заменяет описание; слишком длинный — отбивается
    await dp.feed_update(bot, msg(USER, "x" * 900))
    assert "длиннее" in bot.sent(USER)[-1].text
    await dp.feed_update(bot, msg(USER, "Синий зонт с белой ручкой, ауд. 305"))
    await asyncio.sleep(user.CARD_DELAY + 0.3)
    assert d.text.startswith("Синий зонт с белой")

    # «С ником» → предпросмотр в карточке показывает @student
    bot.reset()
    await dp.feed_update(bot, cb(USER, "d:anon:0"))
    edit = [c for c in bot.calls if isinstance(c, EditMessageText)][-1]
    assert "👤 @student" in edit.text and not d.anonymous

    # отправка → заявка в БД, автору подтверждение, админу карточка модерации
    bot.reset()
    await dp.feed_update(bot, cb(USER, "d:send"))
    # Черновик исчезает, а заявка сохраняется с выбранным режимом авторства.
    assert USER not in user.drafts
    sub = await db.get_submission(1)
    assert sub["status"] == "pending" and sub["anonymous"] == 0
    assert "отправлена на модерацию" in bot.sent(USER)[-1].text
    assert isinstance(bot.sent(USER)[-1].reply_markup, ReplyKeyboardMarkup)
    # Модератору приходят заголовок, предпросмотр и кнопки действий.
    adm = bot.sent(ADMIN)
    assert isinstance(adm[0].reply_markup, ReplyKeyboardMarkup), "заголовок несёт кнопку меню"
    assert isinstance(adm[1], SendMediaGroup) and len(adm[1].media) == 3
    assert "👤 @student" in adm[1].media[0].caption, "предпросмотр = вид в канале"
    ctrl = [b.callback_data for row in adm[2].reply_markup.inline_keyboard for b in row]
    assert "m:pub:1" in ctrl and "m:rej:1" in ctrl and "m:edit:1" in ctrl
    # У каждого из трёх фото есть своя кнопка удаления.
    delph = [c for c in ctrl if c.startswith("m:delph:")]
    assert len(delph) == 3

    # не-админ не может нажать админскую кнопку
    bot.reset()
    await dp.feed_update(bot, cb(USER, "m:pub:1"))
    assert (await db.get_submission(1))["status"] == "pending"

    # админ удаляет 2 фото → карточка перерисована, старая удалена
    bot.reset()
    await dp.feed_update(bot, cb(ADMIN, delph[0]))
    await dp.feed_update(bot, cb(ADMIN, delph[1]))
    assert any(isinstance(c, DeleteMessages) for c in bot.calls)
    assert len(await db.get_photos(1)) == 1
    assert isinstance(bot.sent(ADMIN)[-2], SendPhoto), "одно фото — sendPhoto с подписью"

    # админ правит текст
    await dp.feed_update(bot, cb(ADMIN, "m:edit:1"))
    await dp.feed_update(bot, msg(ADMIN, "Найден синий зонт? Нет — потерян! Ауд. 305",
                                  username="boss"))
    assert (await db.get_submission(1))["text"].startswith("Найден синий зонт?")

    # публикация → пост в канал, автору ссылка, повторный клик не дублирует
    bot.reset()
    await dp.feed_update(bot, cb(ADMIN, "m:pub:1"))
    chan = bot.sent(CHANNEL)
    assert len(chan) == 1 and isinstance(chan[0], SendPhoto)
    assert "Найден синий зонт?" in chan[0].caption and "@student" in chan[0].caption
    assert chan[0].caption.endswith('<a href="https://t.me/poteryashki_test">Потеряшки МИСИС</a>'), "подпись канала в конце"
    # Автор получает ссылку на пост, а в базе сохраняется итоговый статус.
    note = bot.sent(USER)[-1]
    assert "опубликовано" in note.text and "t.me/poteryashki_test/" in note.text
    assert isinstance(note.reply_markup, ReplyKeyboardMarkup)
    assert (await db.get_submission(1))["status"] == "published"
    bot.reset()
    await dp.feed_update(bot, cb(ADMIN, "m:pub:1"))
    assert not bot.sent(CHANNEL) and "уже обработана" in _alerts(bot)[0]

    # вторая заявка (анонимная, без фото) → отклонение с причиной
    await dp.feed_update(bot, cb(USER, "u:found"))
    await dp.feed_update(bot, msg(USER, "Нашёл студенческий"))
    await asyncio.sleep(user.CARD_DELAY + 0.3)
    await dp.feed_update(bot, cb(USER, "d:send"))
    assert (await db.get_submission(2))["anonymous"] == 1
    bot.reset()
    await dp.feed_update(bot, cb(ADMIN, "m:rej:2"))
    await dp.feed_update(bot, msg(ADMIN, "Студенческие сдаём в деканат", username="boss"))
    # Причина видна автору и сохранена в БД, отправки в канал нет.
    s2 = await db.get_submission(2)
    assert s2["status"] == "rejected" and s2["reject_reason"].startswith("Студенческие")
    note = bot.sent(USER)[-1]
    assert "отклонена" in note.text and "деканат" in note.text
    assert not bot.sent(CHANNEL)

    # «Главное меню» из любого состояния → админ получает панель, не меню юзера
    bot.reset()
    await dp.feed_update(bot, msg(ADMIN, ui.BTN_MENU, username="boss"))
    assert "Админ-панель" in bot.sent(ADMIN)[-1].text

    # фото главного меню: админ загружает → у пользователя меню с картинкой
    await dp.feed_update(bot, cb(ADMIN, "a:banner"))
    await dp.feed_update(bot, msg(ADMIN, photo="BANNER", username="boss"))
    assert await db.get_setting(db.MENU_PHOTO) == "BANNER"
    bot.reset()
    await dp.feed_update(bot, msg(USER, "/start"))
    last = bot.sent(USER)[-1]
    assert isinstance(last, SendPhoto) and last.photo == "BANNER"
    assert last.caption == ui.MENU_TEXT
    # новичок при картинке в меню — подробное приветствие в подписи (≤ 1024)
    bot.reset()
    await dp.feed_update(bot, msg(777, "/start", username="newbie"))
    assert bot.sent(777)[-1].caption == ui.WELCOME_TEXT

    # «Без картинки» → меню текстом; «Стандартный баннер» → снова баннер
    await dp.feed_update(bot, cb(ADMIN, "a:banner_off"))
    bot.reset()
    await dp.feed_update(bot, msg(USER, ui.BTN_MENU))
    assert bot.sent(USER)[-1].text == ui.MENU_TEXT
    await dp.feed_update(bot, cb(ADMIN, "a:banner_del"))
    bot.reset()
    await dp.feed_update(bot, msg(USER, ui.BTN_MENU))
    assert isinstance(bot.sent(USER)[-1].photo, FSInputFile)
    # Приветствие помещается в подпись Telegram к фотографии.
    assert len(ui.WELCOME_TEXT) < 1024

    # лимит заявок на модерации
    for i in range(3):
        await db.create_submission(USER, "student", "Иван", "lost", f"t{i}", True, [])
    bot.reset()
    await dp.feed_update(bot, cb(USER, "u:lost"))
    assert "уже 3 заявки" in _alerts(bot)[0]
    await bot.session.close()
    await db.close()


def test_full_flow():
    asyncio.run(_full_flow())


async def _prepare_user_draft(dp, bot, text="Описание объявления"):
    await dp.feed_update(bot, cb(USER, "u:lost"))
    await dp.feed_update(bot, msg(USER, text))
    await asyncio.sleep(user.CARD_DELAY + 0.2)
    return user.drafts[USER]


async def _cancel_card_while_sending():
    # Задерживаем отправку карточки, чтобы успеть отменить черновик.
    class BlockingBot(FakeBot):
        def __init__(self):
            super().__init__()
            self.card_started = asyncio.Event()
            self.allow_card_send = asyncio.Event()
            self.card_deleted = asyncio.Event()

        async def __call__(self, method, request_timeout=None):
            if isinstance(method, SendMessage) and "Черновик" in (method.text or ""):
                self.card_started.set()
                await self.allow_card_send.wait()
            result = await super().__call__(method, request_timeout)
            if isinstance(method, DeleteMessage):
                self.card_deleted.set()
            return result

    bot = BlockingBot()
    draft = user.Draft(kind="lost", text="Описание")
    user.drafts[USER] = draft
    user.schedule_draft_card(bot, _user(USER))

    await asyncio.wait_for(bot.card_started.wait(), timeout=user.CARD_DELAY + 2)
    # Отменяем черновик, пока отправка карточки ещё ожидает завершения.
    user.drop_draft(USER)
    bot.allow_card_send.set()
    await asyncio.wait_for(bot.card_deleted.wait(), timeout=2)

    sent_cards = [message for message in bot.sent_messages
                  if message.chat.id == USER and "Черновик" in (message.text or "")]
    deleted_ids = [call.message_id for call in bot.calls if isinstance(call, DeleteMessage)]
    # Когда отправка завершается, бот удаляет уже устаревшую карточку.
    assert len(sent_cards) == 1
    assert sent_cards[0].message_id in deleted_ids
    await bot.session.close()


def test_cancel_card_while_sending():
    asyncio.run(_cancel_card_while_sending())




async def _invalid_photo_caption_is_not_saved():
    _detach_routers()
    dp, bot = await _setup()
    await dp.feed_update(bot, cb(USER, "u:lost"))
    # Имитируем фото, подпись к которому превышает лимит.
    await dp.feed_update(bot, msg(USER, photo="photo-1", caption="x" * 900))

    # Ни фото, ни подпись не попадают в черновик, пользователю приходит ошибка.
    draft = user.drafts[USER]
    assert draft.photos == []
    assert draft.text == ""
    assert "длиннее" in bot.sent(USER)[-1].text
    await bot.session.close()
    await db.close()


def test_invalid_photo_caption_is_not_saved():
    asyncio.run(_invalid_photo_caption_is_not_saved())


async def _concurrent_start_and_send():
    _detach_routers()
    dp, bot = await _setup()
    draft = await _prepare_user_draft(dp, bot)
    old_card_id = draft.card_message_id
    create_started = asyncio.Event()
    allow_create = asyncio.Event()
    original_create = db.create_submission

    # Останавливаем сохранение заявки, чтобы управлять порядком двух событий.
    async def blocked_create(*args, **kwargs):
        create_started.set()
        await allow_create.wait()
        return await original_create(*args, **kwargs)

    db.create_submission = blocked_create
    try:
        send_task = asyncio.create_task(
            dp.feed_update(bot, cb(USER, "d:send", message_id=old_card_id))
        )
        await asyncio.wait_for(create_started.wait(), timeout=2)
        # Начинаем заявку «Нашёл», пока предыдущая ещё отправляется.
        start_task = asyncio.create_task(
            dp.feed_update(bot, cb(USER, "u:found", message_id=5))
        )
        await asyncio.sleep(0)
        allow_create.set()
        await asyncio.gather(send_task, start_task)
    finally:
        db.create_submission = original_create

    # Первая заявка записана один раз, а новый черновик сохранился.
    assert await db.count_pending(USER) == 1
    current = user.drafts.get(USER)
    assert current is not None and current is not draft
    assert current.kind == "found"
    # После обоих действий записи о блокировках очищены.
    assert not user._submission_locks._entries
    assert not user._card_locks._entries
    await bot.session.close()
    await db.close()


def test_concurrent_start_and_send():
    asyncio.run(_concurrent_start_and_send())


async def _concurrent_cancel_and_send():
    _detach_routers()
    dp, bot = await _setup()
    draft = await _prepare_user_draft(dp, bot)
    card_id = draft.card_message_id
    create_started = asyncio.Event()
    allow_create = asyncio.Event()
    original_create = db.create_submission

    # Ставим сохранение на паузу, чтобы отмена пересеклась с отправкой.
    async def blocked_create(*args, **kwargs):
        create_started.set()
        await allow_create.wait()
        return await original_create(*args, **kwargs)

    db.create_submission = blocked_create
    try:
        send_task = asyncio.create_task(
            dp.feed_update(bot, cb(USER, "d:send", message_id=card_id))
        )
        await asyncio.wait_for(create_started.wait(), timeout=2)
        # Нажимаем «Отменить» на той же карточке во время отправки.
        cancel_task = asyncio.create_task(
            dp.feed_update(bot, cb(USER, "d:cancel", message_id=card_id))
        )
        await asyncio.sleep(0)
        allow_create.set()
        await asyncio.gather(send_task, cancel_task)
    finally:
        db.create_submission = original_create

    # Начатая отправка сохраняет одну заявку, черновик удаляется.
    assert await db.count_pending(USER) == 1
    assert USER not in user.drafts
    # Записи о блокировках больше не нужны и удалены.
    assert not user._submission_locks._entries
    assert not user._card_locks._entries
    await bot.session.close()
    await db.close()


def test_concurrent_cancel_and_send():
    asyncio.run(_concurrent_cancel_and_send())


async def _lock_pool_releases_entries():
    pool = user._LockPool()
    waiting = asyncio.Event()
    entered = asyncio.Event()

    async def second():
        waiting.set()
        async with pool.hold(USER):
            entered.set()

    # Пока первая корутина держит блокировку, вторая ждёт с тем же ID.
    async with pool.hold(USER):
        task = asyncio.create_task(second())
        await asyncio.wait_for(waiting.wait(), timeout=2)
        assert pool._entries[USER].users == 2
        assert not entered.is_set()

    # После освобождения вторая входит, затем запись удаляется из пула.
    await asyncio.wait_for(task, timeout=2)
    assert entered.is_set()
    assert not pool._entries


def test_lock_pool_releases_entries():
    asyncio.run(_lock_pool_releases_entries())


def test_required_configuration():
    import config
    from unittest.mock import patch

    # По очереди делаем каждую обязательную настройку пустой.
    for key, empty in (("BOT_TOKEN", ""), ("CHANNEL_ID", ""),
                       ("CHANNEL_URL", ""), ("ADMIN_IDS", set())):
        with patch.object(config, key, empty):
            try:
                config.validate()
            # Приложение должно остановиться и назвать недостающую настройку.
            except SystemExit as exc:
                assert key in str(exc)
            else:
                raise AssertionError(f"{key} must be required")


if __name__ == "__main__":
    tests = [(n, f) for n, f in sorted(globals().items())
             if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in tests:
        try:
            fn()
            print(f"OK   {name}")
        except Exception as e:
            failed += 1
            import traceback
            traceback.print_exc()
            print(f"FAIL {name}: {e!r}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)
