"""
Слой SQLite (aiosqlite): заявки на публикацию, их фото и настройки бота.

Жизненный цикл заявки: pending → (publishing) → published | rejected.
Переход pending → publishing атомарный: если два админа жмут «Опубликовать»
одновременно, пост уйдёт в канал один раз.
"""
import os
from datetime import datetime

import aiosqlite

import config

_db: aiosqlite.Connection | None = None

SCHEMA = """
CREATE TABLE IF NOT EXISTS submissions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id        INTEGER NOT NULL,
    username       TEXT,                    -- без @, может отсутствовать
    full_name      TEXT,
    kind           TEXT NOT NULL,           -- 'lost' | 'found'
    text           TEXT NOT NULL,
    anonymous      INTEGER NOT NULL DEFAULT 1,
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending|publishing|published|rejected
    created_at     TEXT NOT NULL,
    decided_at     TEXT,
    decided_by     INTEGER,
    reject_reason  TEXT,
    channel_msg_id INTEGER
);
CREATE INDEX IF NOT EXISTS idx_sub_status ON submissions(status);
CREATE INDEX IF NOT EXISTS idx_sub_user ON submissions(user_id, status);

CREATE TABLE IF NOT EXISTS photos (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
    file_id       TEXT NOT NULL,
    position      INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_photos_sub ON photos(submission_id, position);

-- кто уже видел главное меню: новичку — подробное приветствие, остальным коротко
CREATE TABLE IF NOT EXISTS users (
    id         INTEGER PRIMARY KEY,
    first_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


async def init(path: str | None = None) -> None:
    global _db
    path = path or config.DB_PATH
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    _db = await aiosqlite.connect(path)
    _db.row_factory = aiosqlite.Row
    await _db.execute("PRAGMA foreign_keys = ON")
    await _db.executescript(SCHEMA)
    await _db.commit()


async def close() -> None:
    global _db
    if _db is not None:
        await _db.close()
        _db = None
