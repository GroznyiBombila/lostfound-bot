"""Конфигурация бота потеряшек — загрузка из окружения (.env / Docker env)."""
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # в Docker переменные уже в окружении
    pass

# --- Telegram ---
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
