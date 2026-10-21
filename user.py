"""Пользовательский сценарий создания объявлений."""
from dataclasses import dataclass, field

from aiogram import F, Router
from aiogram.fsm.state import State, StatesGroup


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


router = Router(name="user")
router.message.filter(F.chat.type == "private")

# Черновики хранятся отдельно для каждого пользователя до отправки заявки.
#черновики запросов пользователей: user_id -> Draft
drafts: dict[int, Draft] = {}


def drop_draft(user_id: int) -> None:
    """Удаляет незавершённое объявление пользователя."""

    drafts.pop(user_id, None)
