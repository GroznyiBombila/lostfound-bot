"""Access to the moderation panel based on configured Telegram user IDs."""
from aiogram.filters import BaseFilter
from aiogram.types import TelegramObject

import config


def is_admin(user_id: int) -> bool:
    return user_id in config.ADMIN_IDS


class IsAdmin(BaseFilter):
    async def __call__(self, event: TelegramObject) -> bool:
        user = getattr(event, "from_user", None)
        return user is not None and is_admin(user.id)
