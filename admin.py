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
            
#Карточка модерации
def card_kb(sub: dict, photos: list[dict]) -> InlineKeyboardMarkup: #кнопки карточки заявки
    sid = sub["id"]
    # Действия модератора доступны только у заявок в очереди.
    if sub["status"] != "pending":
        return InlineKeyboardMarkup(inline_keyboard=[[
            btn("📥 К заявкам", AdminCB.LIST_NEW)
        ]])
    rows = [
        [btn("✅ Опубликовать", f"{AdminCB.PUBLISH}{sid}"),
         btn("❌ Отклонить", f"{AdminCB.REJECT}{sid}")],
        [btn("✏️ Изменить текст", f"{AdminCB.EDIT}{sid}")],
    ]
    del_btns = [btn(f"🗑 Фото {i}", f"{AdminCB.DELETE_PHOTO}{sid}:{p['id']}")
                for i, p in enumerate(photos, 1)]
    rows += [del_btns[i:i + 5] for i in range(0, len(del_btns), 5)]
    rows.append([btn("📥 К заявкам", AdminCB.LIST_NEW)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def card_info(sub: dict, photos: list[dict]) -> str: #текст информации о заявке
    author = ui.author_ref(sub["user_id"], sub["username"], sub["full_name"])
    lines = [
        f"От: {author} (id <code>{sub['user_id']}</code>)",
        f"Подпись в посте: {'🕶 анонимно' if sub['anonymous'] else '👤 с ником'}",
        f"Фото: {len(photos)}",
        f"Создана: {sub['created_at'][:16]}",
        f"Статус: {ui.STATUS_TITLE.get(sub['status'], sub['status'])}",
    ]
    # У опубликованной заявки показываем ссылку на пост.
    if sub["status"] == "published" and sub["channel_msg_id"]:
        link = ui.post_link(sub["channel_msg_id"])
        lines.append(f'Пост: <a href="{link}">открыть</a>')
    if sub["status"] == "rejected" and sub["reject_reason"]:
        lines.append(f"Причина: {html.escape(sub['reject_reason'])}")
    return "\n".join(lines)


async def send_card(bot: Bot, chat_id: int, sub_id: int, title: str = "Заявка") -> None: #отправляет карточку заявки админу
    await _delete(bot, chat_id, _cards.pop((chat_id, sub_id), []))
    sub = await db.get_submission(sub_id)
    if sub is None:
        await bot.send_message(chat_id, f"Заявка #{sub_id} не найдена.",
                               reply_markup=ui.kb_menu())
        return
    photos = await db.get_photos(sub_id)
    kind = ui.KINDS[sub["kind"]]
    ids = []
    head = await bot.send_message(
        chat_id, f"{kind['emoji']} <b>{title} #{sub_id}</b> · {kind['title']}\n"
                 "Предпросмотр публикации 👇", reply_markup=ui.kb_menu())
    ids.append(head.message_id)
    try:
        # Предпросмотр использует тот же способ отправки, что и публикация.
        ids += [m.message_id for m in await ui.send_post(bot, chat_id, sub, photos)]
    except Exception as e:
        log.warning("предпросмотр #%s не отправился: %s", sub_id, str(e)[:150])
        m = await bot.send_message(chat_id, "⚠️ Не удалось показать предпросмотр.")
        ids.append(m.message_id)
    ctrl = await bot.send_message(chat_id, card_info(sub, photos),
                                  reply_markup=card_kb(sub, photos),
                                  disable_web_page_preview=True)
    ids.append(ctrl.message_id)
    # Запоминаем новые сообщения, чтобы удалить старую карточку при обновлении.
    _cards[(chat_id, sub_id)] = ids
    
async def notify_new(bot: Bot, sub_id: int) -> None:
    """Новая заявка — карточка каждому админу, кто писал боту."""
    # Отправляем настроенным модераторам карточку новой заявки.
    for admin_id in config.ADMIN_IDS:
        try:
            await send_card(bot, admin_id, sub_id, title="Новая заявка")
        except Exception as e:
            log.info("админ %s не уведомлён о #%s: %s", admin_id, sub_id, str(e)[:100])


# Уведомление автору отправляется в личный чат после решения.
async def _notify_author(bot: Bot, sub: dict, text: str) -> None:
    """отправляет сообщение автору заявки"""
    try:
        await bot.send_message(sub["user_id"], text, reply_markup=ui.kb_menu(),
                               disable_web_page_preview=True)
    except Exception as e:
        log.info("автор #%s не уведомлён: %s", sub["id"], str(e)[:100])


async def _pending_or_alert(cb: CallbackQuery, sub_id: int) -> dict | None:
    """проверяет, что заявка ещё ждёт модерации"""
    sub = await db.get_submission(sub_id)
    # Проверяем статус повторно, потому что другой модератор мог уже обработать заявку.
    if sub is None or sub["status"] != "pending":
        await cb.answer("Заявка уже обработана.", show_alert=True)
        await send_card(cb.bot, cb.from_user.id, sub_id)
        return None
    return sub

#панель и список
async def pending_list() -> tuple[str, InlineKeyboardMarkup]:
    """cтроит список заявок: текст и кнопки"""
    # Из очереди собираем список кнопок с типом и коротким текстом заявки.
    subs = await db.list_pending()
    if not subs:
        text = "📥 <b>Заявки</b>\n\nНа модерации пусто 🎉"
    else:
        text = f"📥 <b>Заявки на модерации: {len(subs)}</b>\n\nВыберите заявку:"
    rows = []
    for s in subs:
        preview = s["text"].replace("\n", " ")
        preview = preview[:28] + "…" if len(preview) > 28 else preview
        photo = f" · 📷{s['n_photos']}" if s["n_photos"] else ""
        rows.append([btn(f"#{s['id']} {ui.KINDS[s['kind']]['emoji']} {preview}{photo}",
                         f"{AdminCB.OPEN}{s['id']}")])
    rows.append([btn("⬅️ Назад", AdminCB.BACK)])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == AdminCB.BACK)
async def on_back(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    await _edit(cb, *await ui.admin_panel())


@router.callback_query(F.data == AdminCB.PANEL_NEW)
async def on_panel_new(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    await ui.send_admin_panel(cb.bot, cb.from_user.id)


@router.callback_query(F.data == AdminCB.USER_MENU)
async def on_user_menu(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    await ui.send_user_menu(cb.bot, cb.from_user.id, is_admin=True)


@router.callback_query(F.data == AdminCB.LIST)
async def on_list(cb: CallbackQuery) -> None:
    await cb.answer()
    await _edit(cb, *await pending_list())


# Открываем список новым сообщением и сохраняем открытую карточку.
@router.callback_query(F.data == AdminCB.LIST_NEW)
async def on_list_new(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    text, kb = await pending_list()
    await cb.message.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith(AdminCB.OPEN))
async def on_open(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    (sub_id,) = _params(cb, AdminCB.OPEN)
    await send_card(cb.bot, cb.from_user.id, sub_id)
    
#модерация
@router.callback_query(F.data.startswith(AdminCB.PUBLISH))
async def on_publish(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    (sub_id,) = _params(cb, AdminCB.PUBLISH)
    # Захватываем заявку изменением статуса, чтобы избежать повторной публикации.
    if not await db.claim_for_publish(sub_id):
        await cb.answer("Заявка уже обработана.", show_alert=True)
        await send_card(cb.bot, cb.from_user.id, sub_id)
        return
    sub = await db.get_submission(sub_id)
    photos = await db.get_photos(sub_id)
    try:
        sent = await ui.send_post(cb.bot, config.CHANNEL_ID, sub, photos)
    except Exception as e:
        # При ошибке отправки возвращаем заявку в очередь.
        await db.unclaim(sub_id)
        log.warning("публикация #%s не удалась: %s", sub_id, e)
        await cb.answer("Не удалось опубликовать: бот должен быть админом канала "
                        f"с правом публикации.\n\n{str(e)[:120]}", show_alert=True)
        return
    # Сохраняем ID первого сообщения опубликованного поста.
    await db.mark_published(sub_id, cb.from_user.id, sent[0].message_id)
    await cb.answer("Опубликовано ✅")
    log.info("заявка #%s опубликована админом %s", sub_id, cb.from_user.id)
    link = ui.post_link(sent[0].message_id)
    await _notify_author(
        cb.bot, sub,
        f"🎉 Ваше объявление <b>#{sub_id}</b> опубликовано в канале!"
        f'\n\n<a href="{link}">Открыть пост</a>')
    await send_card(cb.bot, cb.from_user.id, sub_id)


@router.callback_query(F.data.startswith(AdminCB.DELETE_PHOTO))
async def on_delete_photo(cb: CallbackQuery) -> None:
    sub_id, photo_id = _params(cb, AdminCB.DELETE_PHOTO)
    if await _pending_or_alert(cb, sub_id) is None:
        return
    # Для удаления нужны ID заявки и конкретной фотографии.
    await db.delete_photo(sub_id, photo_id)
    await cb.answer("Фото удалено")
    await send_card(cb.bot, cb.from_user.id, sub_id)

@router.callback_query(F.data.startswith(AdminCB.EDIT))
async def on_edit(cb: CallbackQuery, state: FSMContext) -> None:
    (sub_id,) = _params(cb, AdminCB.EDIT)
    sub = await _pending_or_alert(cb, sub_id)
    if sub is None:
        return
    await cb.answer()
    prompt = await cb.message.answer(
        f"✏️ Пришлите новый текст объявления <b>#{sub_id}</b> "
        f"(до {config.MAX_TEXT} символов). Текущий — нажмите, чтобы скопировать:\n\n"
        f"<code>{html.escape(sub['text'])}</code>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[[
            btn("↩️ Отмена", f"{AdminCB.CANCEL}{sub_id}")]]))
    await state.set_state(AdminSt.edit_text)
    # Сохраняем ID заявки и подсказки для следующего сообщения модератора.
    await state.update_data(sub_id=sub_id, prompt_id=prompt.message_id)


@router.message(AdminSt.edit_text, F.text)
async def on_edit_text(msg: Message, state: FSMContext) -> None:
    data = await state.get_data()
    text = msg.text.strip()
    if len(text) > config.MAX_TEXT:
        await msg.answer(f"✂️ Длиннее {config.MAX_TEXT} символов ({len(text)}). "
                         "Сократите и пришлите снова.")
        return
    await state.clear()
    await _delete(msg.bot, msg.chat.id, [data["prompt_id"], msg.message_id])
    # Запись изменится только пока заявка ещё ждёт модерации.
    if not await db.update_text(data["sub_id"], text):
        await msg.answer("Заявка уже обработана — текст не изменён.")
    await send_card(msg.bot, msg.chat.id, data["sub_id"])


@router.message(AdminSt.edit_text)
async def on_edit_not_text(msg: Message) -> None:
    await msg.answer("Нужен текст сообщением.")


@router.callback_query(F.data.startswith(AdminCB.CANCEL))
async def on_prompt_cancel(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    await cb.answer()
    try:
        await cb.message.delete()
    except Exception:
        pass

#отклонение
@router.callback_query(F.data.startswith(AdminCB.REJECT))
async def on_reject(cb: CallbackQuery, state: FSMContext) -> None:
    (sub_id,) = _params(cb, AdminCB.REJECT)
    if await _pending_or_alert(cb, sub_id) is None:
        return
    await cb.answer()
    prompt = await cb.message.answer(
        f"❌ Отклонение заявки <b>#{sub_id}</b>.\n\n"
        "Напишите причину — её увидит автор. Или отклоните без причины.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [btn("Отклонить без причины", f"{AdminCB.REJECT_NOW}{sub_id}")],
            [btn("↩️ Отмена", f"{AdminCB.CANCEL}{sub_id}")]]))
    # Переводим диалог в режим ожидания причины отклонения.
    await state.set_state(AdminSt.reject_reason)
    await state.update_data(sub_id=sub_id, prompt_id=prompt.message_id)


async def _do_reject(bot: Bot, admin_id: int, sub_id: int, reason: str | None) -> bool:
    if not await db.reject(sub_id, admin_id, reason):
        return False
    sub = await db.get_submission(sub_id)
    log.info("заявка #%s отклонена админом %s", sub_id, admin_id)
    text = f"😔 Ваша заявка <b>#{sub_id}</b> отклонена модератором."
    if reason:
        # Экранируем текст причины перед вставкой в HTML-уведомление.
        text += f"\n\nПричина: {html.escape(reason)}"
    text += "\n\nМожно исправить объявление и отправить его заново из главного меню."
    await _notify_author(bot, sub, text)
    return True


@router.callback_query(F.data.startswith(AdminCB.REJECT_NOW))
async def on_reject_now(cb: CallbackQuery, state: FSMContext) -> None:
    (sub_id,) = _params(cb, AdminCB.REJECT_NOW)
    await state.clear()
    ok = await _do_reject(cb.bot, cb.from_user.id, sub_id, None)
    await cb.answer("Отклонено" if ok else "Заявка уже обработана.", show_alert=not ok)
    try:
        await cb.message.delete()
    except Exception:
        pass
    await send_card(cb.bot, cb.from_user.id, sub_id)


@router.message(AdminSt.reject_reason, F.text)
async def on_reject_reason(msg: Message, state: FSMContext) -> None:
    data = await state.get_data()
    await state.clear()
    await _delete(msg.bot, msg.chat.id, [data["prompt_id"], msg.message_id])
    if not await _do_reject(msg.bot, msg.from_user.id, data["sub_id"],
                            # Ограничиваем длину причины перед сохранением.
                            msg.text.strip()[:500]):
        await msg.answer("Заявка уже обработана.")
    await send_card(msg.bot, msg.chat.id, data["sub_id"])


@router.message(AdminSt.reject_reason)
async def on_reject_not_text(msg: Message) -> None:
    await msg.answer("Причину нужно написать текстом.")
    

#баннер главного меню
async def banner_screen() -> tuple[str, InlineKeyboardMarkup]:
    # Из настройки определяем текущий режим баннера и доступные кнопки.
    custom = await db.get_setting(db.MENU_PHOTO)
    text = ("🖼 <b>Фото главного меню</b>\n\n"
            f"Сейчас: {await ui.menu_photo_state()}.\n\n"
            "Пришлите фото сюда — оно станет картинкой главного меню.")
    rows = []
    if custom != ui.PHOTO_OFF:
        rows.append([btn("👁 Показать", AdminCB.BANNER_SHOW),
                     btn("🚫 Без картинки", AdminCB.BANNER_OFF)])
    if custom:
        rows.append([btn("↩️ Стандартный баннер", AdminCB.BANNER_DEL)])
    rows.append([btn("⬅️ Назад", AdminCB.BACK)])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == AdminCB.BANNER)
async def on_banner(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(AdminSt.banner)
    await cb.answer()
    await _edit(cb, *await banner_screen())


@router.callback_query(F.data == AdminCB.BANNER_SHOW)
async def on_banner_show(cb: CallbackQuery) -> None:
    photo = await ui.menu_photo()
    await cb.answer()
    if photo:
        await cb.message.answer_photo(photo, caption="Текущее фото главного меню.",
                                      reply_markup=ui.kb_menu())


@router.callback_query(F.data == AdminCB.BANNER_DEL)
async def on_banner_del(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    # Пустая настройка возвращает стандартный баннер.
    await db.set_setting(db.MENU_PHOTO, None)
    await cb.answer("Вернули стандартный баннер")
    await _edit(cb, *await ui.admin_panel("↩️ В главном меню снова стандартный баннер."))


@router.callback_query(F.data == AdminCB.BANNER_OFF)
async def on_banner_off(cb: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    # Отдельное значение выключает картинку главного меню.
    await db.set_setting(db.MENU_PHOTO, ui.PHOTO_OFF)
    await cb.answer("Картинка убрана")
    await _edit(cb, *await ui.admin_panel("🚫 Главное меню теперь без картинки."))


@router.message(AdminSt.banner, F.photo)
async def on_banner_photo(msg: Message, state: FSMContext) -> None:
    await state.clear()
    # Сохраняем Telegram file_id самого большого размера фотографии.
    await db.set_setting(db.MENU_PHOTO, msg.photo[-1].file_id)
    log.info("фото меню обновил админ %s", msg.from_user.id)
    await ui.send_admin_panel(msg.bot, msg.chat.id, "✅ Фото главного меню обновлено.")


@router.message(AdminSt.banner)
async def on_banner_other(msg: Message) -> None:
    await msg.answer("Пришлите именно фото (со сжатием, не файлом).")