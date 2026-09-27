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

# --- Хранилище ---
DB_PATH = os.environ.get("DB_PATH", "data/lostfound.db")

# --- Ограничения заявок ---
MAX_TEXT = int(os.environ.get("MAX_TEXT", "800"))      # влезает в подпись к фото (1024)
MAX_PHOTOS = 10                                        # лимит альбома Telegram
MAX_PENDING_PER_USER = int(os.environ.get("MAX_PENDING_PER_USER", "3"))


def validate() -> None:
    """Проверка обязательных переменных перед запуском."""
    missing = [n for n in ("BOT_TOKEN", "CHANNEL_ID", "CHANNEL_URL", "ADMIN_IDS") if not globals().get(n)]
    if missing:
        raise SystemExit(
            "Не заданы обязательные переменные окружения: " + ", ".join(missing)
            + " (скопируй .env.example → .env и заполни)"
        )
