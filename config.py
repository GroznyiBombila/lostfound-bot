"""Конфигурация бота потеряшек — загрузка из окружения (.env / Docker env)."""
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # в Docker переменные уже в окружении
    pass

# --- Telegram ---
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")


def _chat_ref(raw: str) -> int | str:
    """CHANNEL_ID бывает числом (-100…) или @username — Bot API принимает оба."""
    raw = raw.strip()
    return int(raw) if raw.lstrip("-").isdigit() else raw


CHANNEL_ID = _chat_ref(os.environ.get("CHANNEL_ID", ""))
# Ссылка на канал для кнопки «Канал» в меню и подписи под постами.
CHANNEL_URL = os.environ.get("CHANNEL_URL", "").strip().rstrip("/")
# Подпись в конце каждого поста (ссылка на канал).
CHANNEL_TITLE = os.environ.get("CHANNEL_TITLE", "Потеряшки МИСИС")
# Telegram ID модераторов бота через запятую.
ADMIN_IDS = {int(x) for x in os.environ.get("ADMIN_IDS", "").replace(" ", "").split(",")
             if x.lstrip("-").isdigit()}
