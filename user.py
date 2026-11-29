"""Пользовательский сценарий: черновик объявления и отправка на модерацию.

Модуль отвечает за сбор текста и фотографий, предпросмотр и передачу готовой
заявки в административную часть. Публикация и хранение заявок остаются в
соответствующих модулях проекта.
"""
import asyncio
import logging
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, User

import access
import admin
import config
import db
import ui
from ui import btn

log = logging.getLogger("lostfound.user")
# сек: ждём остальные фото альбома перед перерисовкой карточки
CARD_DELAY = 0.8


# --- Состояние и черновики -----------------------------------------------
class UserSt(StatesGroup):
    """Состояния, через которые проходит пользователь при создании объявления."""

    collecting = State()


@dataclass
class Draft:
    """Данные объявления, которые пользователь ещё не отправил на модерацию."""

    #потеряно/найдено
    kind: str
    #текст заявки
    text: str = ""
    photos: list[str] = field(default_factory=list)
    #анонимно или с ником
    anonymous: bool = True
    #id карточки черновика в чате с пользователем
    card_message_id: int | None = None
    #флаг, что пользователь уже предупреждён о лимите фото
    photo_limit_warned: bool = False
    card_version: int = 0


router = Router(name="user")
router.message.filter(F.chat.type == "private")

# Черновик живёт в памяти до отправки; после перезапуска его можно создать заново.
#черновики запросов пользователей: user_id -> Draft
drafts: dict[int, Draft] = {}


class _LockEntry:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.users = 0


class _LockPool:
    """Хранит блокировки, пока ими пользуются ожидающие или выполняющиеся задачи."""

    def __init__(self) -> None:
        self._entries: dict[int, _LockEntry] = {}

    @asynccontextmanager
    async def hold(self, user_id: int) -> AsyncIterator[None]:
        entry = self._entries.get(user_id)
        if entry is None:
            entry = _LockEntry()
            self._entries[user_id] = entry

        # Счётчик увеличивается до ожидания lock: ожидающие задачи тоже
        # удерживают запись и не позволят создать вторую блокировку для user_id.
        entry.users += 1
        try:
            async with entry.lock:
                yield
        finally:
            entry.users -= 1
            if entry.users == 0 and self._entries.get(user_id) is entry:
                self._entries.pop(user_id, None)

    def clear(self) -> None:
        # Используется только при сбросе тестового окружения без активных задач.
        self._entries.clear()


# задачи перерисовки карточки черновика: user_id -> asyncio.Task
_card_tasks: dict[int, asyncio.Task] = {}
_card_locks = _LockPool()
_submission_locks = _LockPool()
_card_sending: set[int] = set()


def drop_draft(user_id: int) -> None:
    """Удаляет черновик и делает все запланированные обновления неактуальными."""

    draft = drafts.pop(user_id, None)
    if draft is not None:
        draft.card_version += 1
    # удаляем черновик из памяти и отменяем задачу перерисовки карточки
    cancel_card_update(user_id)




# текст черновика, возвращает None или сообщение об ошибке
def set_draft_text(draft: Draft, text: str) -> str | None:
    """Проверяет описание и сохраняет его, если оно допустимо."""

    #удаляем пробелы в начале и конце текста
    cleaned_text = text.strip()
    if len(cleaned_text) > config.MAX_TEXT:
        return (
            f"✂️ Текст длиннее {config.MAX_TEXT} символов ({len(cleaned_text)}). "
            "Сократите, пожалуйста, и пришлите снова."
        )

    if cleaned_text:
        draft.text = cleaned_text

    # возвращаем None, если текст установлен успешно и ошибок нет
    return None


# --- Карточка черновика ---------------------------------------------------
def build_draft_text(draft: Draft, user: User) -> str:
    """Формирует текст карточки с тем же представлением, что у публикации."""

    # текст карточки черновика для пользователя
    if draft.text:
        body = ui.render_post(
            draft.kind,
            draft.text,
            draft.anonymous,
            user.id,
            user.username,
            user.full_name,
            ui.channel_footer(config.CHANNEL_URL),
        )
    else:
        body = "<i>Текст ещё не добавлен — пришлите описание сообщением.</i>"

    signature = "🕶 анонимно" if draft.anonymous else "👤 с вашим ником"
    return (
        f"📝 <b>Черновик</b>\n\n{body}\n\n"
        f"──────────\n📷 Фото: {len(draft.photos)}\n"
        f"Подпись: {signature}\n\n"
        "Новый текст заменит текущий, новые фото добавятся."
    )


#кнопки карточки черновика для пользователя
def build_draft_keyboard(draft: Draft) -> InlineKeyboardMarkup:
    # --- кнопки карточки ------------------------------------------------------
    rows = [[
        btn(("✅ " if draft.anonymous else "") + "🕶 Анонимно", "d:anon:1"),
        btn(("✅ " if not draft.anonymous else "") + "👤 С ником", "d:anon:0"),
    ]]

    if draft.photos:
        rows.append([btn("🗑 Убрать все фото", "d:clear")])
    if draft.text:
        rows.append([btn("📨 Отправить на модерацию", "d:send")])
    rows.append([btn("❌ Отменить", "d:cancel")])

    return InlineKeyboardMarkup(inline_keyboard=rows)


async def send_draft_card(
    bot: Bot,
    user: User,
    expected_draft: Draft,
    expected_version: int,
) -> None:
    """Отправляет карточку только для актуальной версии черновика."""

    user_id = user.id
    async with _card_locks.hold(user_id):
        if drafts.get(user_id) is not expected_draft:
            return
        if expected_draft.card_version != expected_version:
            return

        if expected_draft.card_message_id is not None:
            try:
                await bot.delete_message(user_id, expected_draft.card_message_id)
            except TelegramAPIError as error:
                log.debug("Не удалось удалить старую карточку %s: %s", user_id, error)

        if (
            drafts.get(user_id) is not expected_draft
            or expected_draft.card_version != expected_version
        ):
            return

        _card_sending.add(user_id)
        try:
            message = await bot.send_message(
                user_id,
                build_draft_text(expected_draft, user),
                reply_markup=build_draft_keyboard(expected_draft),
                disable_web_page_preview=True,
            )
        finally:
            _card_sending.discard(user_id)

        # Черновик мог быть отменён или заменён, пока Telegram выполнял запрос.
        if (
            drafts.get(user_id) is not expected_draft
            or expected_draft.card_version != expected_version
        ):
            try:
                await bot.delete_message(user_id, message.message_id)
            except TelegramAPIError as error:
                log.debug("Не удалось удалить устаревшую карточку %s: %s", user_id, error)
            return

        expected_draft.card_message_id = message.message_id


# перерисовка карточки черновика с задержкой(debounce!!)
def schedule_draft_card(bot: Bot, user: User) -> None:
    """Планирует обновление карточки и делает предыдущие задания неактуальными."""

    user_id = user.id
    draft = drafts.get(user_id)
    if draft is None:
        return

    draft.card_version += 1
    version = draft.card_version

    previous_task = _card_tasks.pop(user_id, None)
    if previous_task is not None and not previous_task.done():
        previous_task.cancel()

    async def update_after_pause() -> None:
        try:
            # задердка
            await asyncio.sleep(CARD_DELAY)
            # в момент отправки карточки черновик мог быть удалён (отменён пользователем)
            if draft.card_version != version:
                return
            if _card_tasks.get(user_id) is not current_task:
                return

            _card_tasks.pop(user_id, None)
            await send_draft_card(bot, user, draft, version)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("Не удалось обновить карточку %s: %s", user_id, str(error)[:150])

    current_task = asyncio.create_task(update_after_pause())
    _card_tasks[user_id] = current_task


async def refresh_draft_card(callback: CallbackQuery, draft: Draft) -> None:
    """Обновляет карточку, предварительно сверяя её актуальность под блокировкой."""

    if not isinstance(callback.message, Message):
        return

    user_id = callback.from_user.id
    async with _card_locks.hold(user_id):
        if drafts.get(user_id) is not draft:
            await callback.answer("Черновик уже изменился.", show_alert=True)
            return
        if draft.card_message_id != callback.message.message_id:
            await callback.answer("Эта карточка уже неактуальна.", show_alert=True)
            return

        try:
            await callback.message.edit_text(
                build_draft_text(draft, callback.from_user),
                reply_markup=build_draft_keyboard(draft),
                disable_web_page_preview=True,
            )
        except TelegramBadRequest as error:
            # «не изменилось» — это успех
            if "not modified" not in str(error).lower():
                raise


# --- Пользовательские обработчики ---------------------------------------
# --- старт заявки ---------------------------------------------------------
@router.callback_query(F.data.in_({"u:lost", "u:found"}))
async def start_draft(callback: CallbackQuery, state: FSMContext) -> None:
    """Создаёт новый черновик, не пересекаясь с отправкой предыдущего."""

    #определяем вид заявки: потерял/нашёл
    kind = callback.data.split(":", maxsplit=1)[1]
    if kind not in ui.ASK_TEXT:
        await callback.answer("Неизвестный тип объявления.", show_alert=True)
        return

    user_id = callback.from_user.id
    async with _submission_locks.hold(user_id):
        # проверяем, не превышен ли лимит заявок на модерацию
        if await db.count_pending(user_id) >= config.MAX_PENDING_PER_USER:
            await callback.answer(
                f"У вас уже {config.MAX_PENDING_PER_USER} заявки на модерации. "
                "Дождитесь решения по ним.",
                show_alert=True,
            )
            return

        # Карточка не должна обновляться одновременно с заменой черновика.
        async with _card_locks.hold(user_id):
            # удаляем старый черновик, если он был
            drop_draft(user_id)
            # новый черновик
            drafts[user_id] = Draft(kind=kind)
            # в состоянии сбора данных
            await state.set_state(UserSt.collecting)

    # закрытие уведомления о нажатии кнопки
    await callback.answer()
    if isinstance(callback.message, Message):
        # просим пользователя прислать текст объявления
        await callback.message.answer(ui.ASK_TEXT[kind], reply_markup=ui.kb_menu())


# --- наполнение черновика -------------------------------------------------
async def get_message_draft(message: Message, state: FSMContext) -> Draft | None:
    # получаем черновик по id пользователя, если его нет — возвращаем меню
    # получаем черновик по id пользователя
    draft = drafts.get(message.from_user.id)
    # бот перезапускался — черновик в памяти потерян
    if draft is None:
        await state.clear()
        await ui.send_user_menu(
            message.bot,
            message.chat.id,
            access.is_admin(message.from_user.id),
        )
    # возвращаем черновик или None(если его нет)
    return draft


# если вводят текст
@router.message(UserSt.collecting, F.text)
async def receive_text(message: Message, state: FSMContext) -> None:
    draft = await get_message_draft(message, state)
    if draft is None:
        return

    error_text = set_draft_text(draft, message.text)
    if error_text:
        await message.answer(error_text)
        return

    schedule_draft_card(message.bot, message.from_user)


# фильтруем сообщения с фото, если пользователь в состоянии сбора данных
@router.message(UserSt.collecting, F.photo)
async def receive_photo(message: Message, state: FSMContext) -> None:
    # обработка фото в черновике
    draft = await get_message_draft(message, state)
    if draft is None:
        return

    # если есть подпись к фото, то добавляем её в текст черновика
    if message.caption:
        error_text = set_draft_text(draft, message.caption)
        if error_text:
            await message.answer(error_text)
            return

    if len(draft.photos) < config.MAX_PHOTOS:
        # телеграмм делает несколько размеров фото, берём последний (самый большой и качественный)
        draft.photos.append(message.photo[-1].file_id)
    elif not draft.photo_limit_warned:
        draft.photo_limit_warned = True
        await message.answer(
            f"📷 Можно прикрепить не больше {config.MAX_PHOTOS} фото — лишние не добавлены."
        )

    schedule_draft_card(message.bot, message.from_user)


#если вводят файл, а не фото
@router.message(UserSt.collecting, F.document.mime_type.startswith("image/"))
async def reject_image_file(message: Message) -> None:

    await message.answer(
        "🖼 Пришлите картинку как <b>фото</b> (со сжатием), "
        "а не файлом — так её можно опубликовать в канале."
    )


# если вводят что-то, кроме текста или фото
@router.message(UserSt.collecting)
async def reject_unsupported_content(message: Message) -> None:

    await message.answer("К объявлению можно добавить только текст и фото.")


async def get_callback_draft(
    callback: CallbackQuery,
    state: FSMContext,
) -> Draft | None:
    """Проверяет актуальность карточки перед выполнением её действия."""

    user_id = callback.from_user.id
    draft = drafts.get(user_id)
    if draft is None:
        await callback.answer("Черновик устарел — начните заново.", show_alert=True)
        await state.clear()
        if isinstance(callback.message, Message):
            try:
                await callback.message.delete()
            except TelegramAPIError as error:
                log.debug("Старая карточка уже удалена: %s", error)
        await ui.send_user_menu(
            callback.bot,
            user_id,
            access.is_admin(user_id),
        )
        return None

    # Callback от предыдущей карточки не должен менять уже обновлённый черновик.
    if (
        not isinstance(callback.message, Message)
        or callback.message.chat.id != user_id
        or draft.card_message_id != callback.message.message_id
    ):
        await callback.answer("Эта карточка уже неактуальна.", show_alert=True)
        return None

    return draft


# обработка кнопок «Анонимно» / «С ником» в карточке черновика
@router.callback_query(F.data.startswith("d:anon:"))
async def change_anonymity(callback: CallbackQuery, state: FSMContext) -> None:
    draft = await get_callback_draft(callback, state)
    if draft is None:
        return

    draft.anonymous = callback.data.endswith(":1")
    if not draft.anonymous and not callback.from_user.username:
        await callback.answer(
            "У вас нет @username — в посте будет ссылка на профиль с вашим именем.",
            show_alert=True,
        )
    else:
        await callback.answer()

    await refresh_draft_card(callback, draft)


# очистка фото черновика
@router.callback_query(F.data == "d:clear")
async def clear_draft_photos(callback: CallbackQuery, state: FSMContext) -> None:
    draft = await get_callback_draft(callback, state)
    if draft is None:
        return

    draft.photos.clear()
    draft.photo_limit_warned = False
    await callback.answer("Фото убраны")
    await refresh_draft_card(callback, draft)


# отмена черновика
@router.callback_query(F.data == "d:cancel")
async def cancel_draft(callback: CallbackQuery, state: FSMContext) -> None:
    """Отменяет только тот черновик, чья карточка вызвала callback."""

    user_id = callback.from_user.id
    async with _submission_locks.hold(user_id):
        draft = await get_callback_draft(callback, state)
        if draft is None:
            return
        if drafts.get(user_id) is not draft:
            await callback.answer("Черновик уже изменился.", show_alert=True)
            return

        async with _card_locks.hold(user_id):
            if drafts.get(user_id) is not draft:
                await callback.answer("Черновик уже изменился.", show_alert=True)
                return
            drop_draft(user_id)
            await state.clear()

    await callback.answer("Черновик удалён")
    if isinstance(callback.message, Message):
        try:
            await callback.message.delete()
        except TelegramAPIError as error:
            log.debug("Не удалось удалить карточку отменённого черновика: %s", error)

    await ui.send_user_menu(
        callback.bot,
        user_id,
        access.is_admin(user_id),
    )



# --- Отправка на модерацию ------------------------------------------------
def validate_submission(draft: Draft) -> str | None:
    """Проверяет минимальные условия отправки объявления на модерацию."""

    if not draft.text.strip():
        return "Добавьте описание текстом."
    if len(draft.photos) > config.MAX_PHOTOS:
        return f"Можно прикрепить не больше {config.MAX_PHOTOS} фото."
    return None


# отправка черновика на модерацию
@router.callback_query(F.data == "d:send")
async def send_draft(callback: CallbackQuery, state: FSMContext) -> None:
    """Передаёт актуальный черновик в очередь модерации."""

    user = callback.from_user
    user_id = user.id

    async with _submission_locks.hold(user_id):
        # Проверяем карточку уже под той же блокировкой, что и создание/отмена.
        draft = await get_callback_draft(callback, state)
        if draft is None:
            return

        validation_error = validate_submission(draft)
        if validation_error:
            await callback.answer(validation_error, show_alert=True)
            return

        # Повторная сверка непосредственно перед записью защищает от замены
        # черновика и устаревшей карточки между обработкой callback и отправкой.
        if (
            drafts.get(user_id) is not draft
            or not isinstance(callback.message, Message)
            or draft.card_message_id != callback.message.message_id
        ):
            await callback.answer("Карточка устарела. Обновите объявление.", show_alert=True)
            return

        if await db.count_pending(user_id) >= config.MAX_PENDING_PER_USER:
            await callback.answer(
                f"У вас уже {config.MAX_PENDING_PER_USER} заявки на модерации. "
                "Дождитесь решения по ним.",
                show_alert=True,
            )
            return

        submission_id = await db.create_submission(
            user.id,
            user.username,
            user.full_name,
            draft.kind,
            draft.text,
            draft.anonymous,
            draft.photos,
        )

        async with _card_locks.hold(user_id):
            drop_draft(user_id)
            await state.clear()

    await callback.answer()

    if isinstance(callback.message, Message):
        try:
            # удаляем кнопки карточки черновика, чтобы нельзя было нажать повторно
            await callback.message.edit_reply_markup(reply_markup=None)
        except TelegramAPIError as error:
            log.debug("Не удалось убрать кнопки отправленной карточки: %s", error)

        await callback.message.answer(
            f"✅ Заявка <b>#{submission_id}</b> отправлена на модерацию.\n"
            "Как только её опубликуют или отклонят — я напишу сюда.",
            reply_markup=ui.kb_menu(),
        )

    log.info(
        "Заявка #%s от пользователя %s: %s, фотографий %s",
        submission_id,
        user_id,
        draft.kind,
        len(draft.photos),
    )
    await admin.notify_new(callback.bot, submission_id)


def cancel_card_update(user_id: int) -> None:
    task = _card_tasks.pop(user_id, None)
    if task is not None and not task.done() and user_id not in _card_sending:
        task.cancel()
