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


# --- заявки ---------------------------------------------------------------
async def create_submission(user_id: int, username: str | None, full_name: str,
                            kind: str, text: str, anonymous: bool,
                            photos: list[str]) -> int:
    cur = await _db.execute(
        "INSERT INTO submissions (user_id, username, full_name, kind, text, "
        "anonymous, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_id, username, full_name, kind, text, int(anonymous), _now()))
    sub_id = cur.lastrowid
    await _db.executemany(
        "INSERT INTO photos (submission_id, file_id, position) VALUES (?, ?, ?)",
        [(sub_id, fid, i) for i, fid in enumerate(photos)])
    await _db.commit()
    return sub_id


async def get_submission(sub_id: int) -> dict | None:
    async with _db.execute("SELECT * FROM submissions WHERE id = ?",
                           (sub_id,)) as cur:
        row = await cur.fetchone()
    return dict(row) if row else None


async def get_photos(sub_id: int) -> list[dict]:
    async with _db.execute(
            "SELECT id, file_id FROM photos WHERE submission_id = ? "
            "ORDER BY position, id", (sub_id,)) as cur:
        return [dict(r) for r in await cur.fetchall()]


async def list_pending(limit: int = 30) -> list[dict]:
    async with _db.execute(
            "SELECT s.*, (SELECT COUNT(*) FROM photos p WHERE p.submission_id = s.id) "
            "AS n_photos FROM submissions s WHERE status = 'pending' "
            "ORDER BY id LIMIT ?", (limit,)) as cur:
        return [dict(r) for r in await cur.fetchall()]


async def count_pending(user_id: int | None = None) -> int:
    if user_id is None:
        sql, args = "SELECT COUNT(*) FROM submissions WHERE status = 'pending'", ()
    else:
        sql = ("SELECT COUNT(*) FROM submissions WHERE status = 'pending' "
               "AND user_id = ?")
        args = (user_id,)
    async with _db.execute(sql, args) as cur:
        return (await cur.fetchone())[0]


async def update_text(sub_id: int, text: str) -> bool:
    """Правка текста админом — только пока заявка ждёт модерации."""
    cur = await _db.execute(
        "UPDATE submissions SET text = ? WHERE id = ? AND status = 'pending'",
        (text, sub_id))
    await _db.commit()
    return cur.rowcount > 0


async def delete_photo(sub_id: int, photo_id: int) -> bool:
    """Удаление одной фотографии админом — только пока заявка ждёт модерации."""
    cur = await _db.execute(
        "DELETE FROM photos WHERE id = ? AND submission_id = ? AND submission_id IN "
        "(SELECT id FROM submissions WHERE status = 'pending')", (photo_id, sub_id))
    await _db.commit()
    return cur.rowcount > 0


async def claim_for_publish(sub_id: int) -> bool:
    """pending → publishing. False — заявку уже обработал другой админ."""
    cur = await _db.execute(
        "UPDATE submissions SET status = 'publishing' "
        "WHERE id = ? AND status = 'pending'", (sub_id,))
    await _db.commit()
    return cur.rowcount > 0


async def unclaim(sub_id: int) -> None:
    """Публикация не удалась (нет прав в канале и т.п.) — вернуть в очередь."""
    await _db.execute(
        "UPDATE submissions SET status = 'pending' "
        "WHERE id = ? AND status = 'publishing'", (sub_id,))
    await _db.commit()


async def mark_published(sub_id: int, admin_id: int, channel_msg_id: int) -> None:
    await _db.execute(
        "UPDATE submissions SET status = 'published', decided_at = ?, "
        "decided_by = ?, channel_msg_id = ? WHERE id = ?",
        (_now(), admin_id, channel_msg_id, sub_id))
    await _db.commit()


async def reject(sub_id: int, admin_id: int, reason: str | None) -> bool:
    cur = await _db.execute(
        "UPDATE submissions SET status = 'rejected', decided_at = ?, "
        "decided_by = ?, reject_reason = ? WHERE id = ? AND status = 'pending'",
        (_now(), admin_id, reason, sub_id))
    await _db.commit()
    return cur.rowcount > 0


# --- пользователи ---------------------------------------------------------
async def mark_seen(user_id: int) -> bool:
    """Отмечает, что пользователь открыл бота. True — открыл впервые."""
    cur = await _db.execute(
        "INSERT OR IGNORE INTO users (id, first_seen) VALUES (?, ?)",
        (user_id, _now()))
    await _db.commit()
    return cur.rowcount > 0


# --- настройки ------------------------------------------------------------
MENU_PHOTO = "menu_photo"   # file_id фото главного меню


async def get_setting(key: str) -> str | None:
    async with _db.execute("SELECT value FROM settings WHERE key = ?",
                           (key,)) as cur:
        row = await cur.fetchone()
    return row[0] if row else None


async def set_setting(key: str, value: str | None) -> None:
    if value is None:
        await _db.execute("DELETE FROM settings WHERE key = ?", (key,))
    else:
        await _db.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    await _db.commit()
