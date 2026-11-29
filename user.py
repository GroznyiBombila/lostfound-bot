"""Пользовательский сценарий: черновик объявления и отправка на модерацию.

Модуль отвечает за сбор текста и фотографий, предпросмотр и передачу готовой
заявки в административную часть. Публикация и хранение заявок остаются в
соответствующих модулях проекта.
"""
import asyncio
import logging
from dataclasses import dataclass, field

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

import access
import admin
import config
import db
import ui
from ui import btn

log = logging.getLogger("lostfound.user")
# сек: ждём остальные фото альбома перед перерисовкой карточки
CARD_DELAY = 0.8


class UserState(StatesGroup):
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


router = Router(name="user")
router.message.filter(F.chat.type == "private")

# Черновик живёт в памяти до отправки; после перезапуска его можно создать заново.
#черновики запросов пользователей: user_id -> Draft
drafts: dict[int, Draft] = {}


def drop_draft(user_id: int) -> None:
    """Удаляет данные черновика и прекращает его отложенные обновления."""

    drafts.pop(user_id, None)
    # удаляем черновик из памяти и отменяем задачу перерисовки карточки
    cancel_card_update(user_id)


# Отложенные обновления объединяют несколько быстрых сообщений в одну карточку.
# задачи перерисовки карточки черновика: user_id -> asyncio.Task
_card_tasks: dict[int, asyncio.Task] = {}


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


# --- карточка черновика ---------------------------------------------------
def build_draft_text(draft: Draft, user) -> str:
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
    """Показывает только те действия, которые доступны для текущего черновика."""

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


async def send_draft_card(bot: Bot, user) -> None:
    """Пересоздаёт карточку, чтобы после новых сообщений она оставалась внизу чата."""

    draft = drafts.get(user.id)
    if draft is None:
        return

    if draft.card_message_id is not None:
        try:
            await bot.delete_message(user.id, draft.card_message_id)
        except Exception as error:
            log.debug("Не удалось удалить старую карточку %s: %s", user.id, error)

    message = await bot.send_message(
        user.id,
        build_draft_text(draft, user),
        reply_markup=build_draft_keyboard(draft),
        disable_web_page_preview=True,
    )
    draft.card_message_id = message.message_id


# перерисовка карточки черновика с задержкой(debounce!!)
def schedule_draft_card(bot: Bot, user) -> None:
    """Откладывает обновление карточки и отменяет устаревшее ожидание."""

    previous_task = _card_tasks.pop(user.id, None)
    if previous_task is not None:
        previous_task.cancel()

    async def update_after_pause() -> None:
        try:
            # задердка
            await asyncio.sleep(CARD_DELAY)
            # в момент отправки карточки черновик мог быть удалён (отменён пользователем)
            if _card_tasks.get(user.id) is not current_task:
                return
            _card_tasks.pop(user.id, None)
            await send_draft_card(bot, user)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            log.warning("Не удалось обновить карточку %s: %s", user.id, str(error)[:150])

    current_task = asyncio.create_task(update_after_pause())
    _card_tasks[user.id] = current_task


async def refresh_draft_card(callback: CallbackQuery, draft: Draft) -> None:
    """Обновляет карточку на месте после нажатия её inline-кнопки."""

    if not isinstance(callback.message, Message):
        return

    draft.card_message_id = callback.message.message_id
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


# --- старт заявки ---------------------------------------------------------
@router.callback_query(F.data.in_({"u:lost", "u:found"}))
async def start_draft(callback: CallbackQuery, state: FSMContext) -> None:
    """Создаёт новый черновик после выбора потерянной или найденной вещи."""

    #определяем вид заявки: потерял/нашёл
    kind = callback.data.split(":", maxsplit=1)[1]
    if kind not in ui.ASK_TEXT:
        await callback.answer("Неизвестный тип объявления.", show_alert=True)
        return

    user_id = callback.from_user.id

    # проверяем, не превышен ли лимит заявок на модерацию
    if await db.count_pending(user_id) >= config.MAX_PENDING_PER_USER:
        await callback.answer(
            f"У вас уже {config.MAX_PENDING_PER_USER} заявки на модерации. "
            "Дождитесь решения по ним.",
            show_alert=True,
        )
        return

    # удаляем старый черновик, если он был
    drop_draft(user_id)
    # новый черновик
    drafts[user_id] = Draft(kind=kind)
    # в состоянии сбора данных
    await state.set_state(UserState.collecting)
    # закрытие уведомления о нажатии кнопки
    await callback.answer()
    if isinstance(callback.message, Message):
        # просим пользователя прислать текст объявления
        await callback.message.answer(ui.ASK_TEXT[kind], reply_markup=ui.kb_menu())


# --- наполнение черновика -------------------------------------------------
async def get_message_draft(message: Message, state: FSMContext) -> Draft | None:
    """Возвращает черновик или восстанавливает меню после перезапуска бота."""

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
@router.message(UserState.collecting, F.text)
async def receive_text(message: Message, state: FSMContext) -> None:
    """Принимает новое описание и обновляет предпросмотр."""

    draft = await get_message_draft(message, state)
    if draft is None:
        return

    error_text = set_draft_text(draft, message.text)
    if error_text:
        await message.answer(error_text)
        return

    schedule_draft_card(message.bot, message.from_user)


# фильтруем сообщения с фото, если пользователь в состоянии сбора данных
@router.message(UserState.collecting, F.photo)
async def receive_photo(message: Message, state: FSMContext) -> None:
    """Добавляет фото к объявлению и учитывает ограничение Telegram."""

    # обработка фото в черновике
    draft = await get_message_draft(message, state)
    if draft is None:
        return

    if len(draft.photos) < config.MAX_PHOTOS:
        # телеграмм делает несколько размеров фото, берём последний (самый большой и качественный)
        draft.photos.append(message.photo[-1].file_id)
    elif not draft.photo_limit_warned:
        draft.photo_limit_warned = True
        await message.answer(
            f"📷 Можно прикрепить не больше {config.MAX_PHOTOS} фото — лишние не добавлены."
        )

    # если есть подпись к фото, то добавляем её в текст черновика
    if message.caption:
        error_text = set_draft_text(draft, message.caption)
        if error_text:
            await message.answer(error_text)

    schedule_draft_card(message.bot, message.from_user)


#если вводят файл, а не фото
@router.message(UserState.collecting, F.document.mime_type.startswith("image/"))
async def reject_image_file(message: Message) -> None:
    """Объясняет, почему изображение нужно отправлять как фото, а не файл."""

    await message.answer(
        "🖼 Пришлите картинку как <b>фото</b> (со сжатием), "
        "а не файлом — так её можно опубликовать в канале."
    )


# если вводят что-то, кроме текста или фото
@router.message(UserState.collecting)
async def reject_unsupported_content(message: Message) -> None:
    """Подсказывает допустимые форматы содержимого объявления."""

    await message.answer("К объявлению можно добавить только текст и фото.")


async def get_callback_draft(
    callback: CallbackQuery,
    state: FSMContext,
) -> Draft | None:
    """Проверяет актуальность карточки перед выполнением её действия."""

    draft = drafts.get(callback.from_user.id)
    if draft is None:
        await callback.answer("Черновик устарел — начните заново.", show_alert=True)
        await state.clear()
        try:
            await callback.message.delete()
        except Exception as error:
            log.debug("Старая карточка уже удалена: %s", error)
        await ui.send_user_menu(
            callback.bot,
            callback.from_user.id,
            access.is_admin(callback.from_user.id),
        )
    return draft


# обработка кнопок «Анонимно» / «С ником» в карточке черновика
@router.callback_query(F.data.startswith("d:anon:"))
async def change_anonymity(callback: CallbackQuery, state: FSMContext) -> None:
    """Меняет подпись автора и перерисовывает карточку."""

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
    """Удаляет все прикреплённые фото и сбрасывает предупреждение о лимите."""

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
    """Завершает сценарий и возвращает пользователя в главное меню."""

    drop_draft(callback.from_user.id)
    await state.clear()
    await callback.answer("Черновик удалён")

    try:
        await callback.message.delete()
    except Exception as error:
        log.debug("Не удалось удалить карточку отменённого черновика: %s", error)

    await ui.send_user_menu(
        callback.bot,
        callback.from_user.id,
        access.is_admin(callback.from_user.id),
    )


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
    """Передаёт подготовленное объявление в очередь модерации."""

    draft = await get_callback_draft(callback, state)
    if draft is None:
        return

    validation_error = validate_submission(draft)
    if validation_error:
        await callback.answer(validation_error, show_alert=True)
        return

    user_id = callback.from_user.id
    if await db.count_pending(user_id) >= config.MAX_PENDING_PER_USER:
        await callback.answer(
            f"У вас уже {config.MAX_PENDING_PER_USER} заявки на модерации. "
            "Дождитесь решения по ним.",
            show_alert=True,
        )
        return

    user = callback.from_user
    submission_id = await db.create_submission(
        user.id,
        user.username,
        user.full_name,
        draft.kind,
        draft.text,
        draft.anonymous,
        draft.photos,
    )

    drop_draft(user.id)
    await state.clear()
    await callback.answer()

    try:
        if isinstance(callback.message, Message):
            # удаляем кнопки карточки черновика, чтобы нельзя было нажать повторно
            await callback.message.edit_reply_markup(reply_markup=None)
    except Exception as error:
        log.debug("Не удалось убрать кнопки отправленной карточки: %s", error)

    if isinstance(callback.message, Message):
        await callback.message.answer(
            f"✅ Заявка <b>#{submission_id}</b> отправлена на модерацию.\n"
            "Как только её опубликуют или отклонят — я напишу сюда.",
            reply_markup=ui.kb_menu(),
        )

    log.info(
        "Заявка #%s от пользователя %s: %s, фотографий %s",
        submission_id,
        user.id,
        draft.kind,
        len(draft.photos),
    )
    await admin.notify_new(callback.bot, submission_id)


def cancel_card_update(user_id: int) -> None:
    """Отменяет ожидающее обновление карточки при завершении сценария."""

    task = _card_tasks.pop(user_id, None)
    if task is not None and not task.done():
        task.cancel()
