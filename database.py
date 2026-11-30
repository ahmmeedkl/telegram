"""Async SQLite repository for users, tasks, history, playlists, favorites, files, and AI context."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiosqlite

from config import config


class Database:
    """Async SQLite repository for the Ultra Premium Media Downloader Bot."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self.db_path = Path(db_path) if db_path else config.database_path
        self._conn: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self.db_path))
        self._conn.row_factory = aiosqlite.Row
        await self._conn.execute("PRAGMA foreign_keys = ON;")
        await self._conn.execute("PRAGMA journal_mode = WAL;")
        await self._init_schema()

    async def close(self) -> None:
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if self._conn is None:
            raise RuntimeError("Database not connected.")
        return self._conn

    async def _init_schema(self) -> None:
        await self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT DEFAULT '',
                full_name TEXT DEFAULT '',
                is_banned INTEGER DEFAULT 0,
                default_quality TEXT DEFAULT '720',
                default_mode TEXT DEFAULT 'video',
                default_video_format TEXT DEFAULT 'mp4',
                default_audio_format TEXT DEFAULT 'mp3',
                audio_quality TEXT DEFAULT '192',
                subtitle_lang TEXT DEFAULT 'ar',
                naming_template TEXT DEFAULT '{index}_{title}_{quality}',
                max_file_mb INTEGER DEFAULT 1024,
                max_concurrent INTEGER DEFAULT 2,
                storage_limit_mb INTEGER DEFAULT 2048,
                auto_cleanup INTEGER DEFAULT 1,
                large_file_mode TEXT DEFAULT 'ask',
                notifications_enabled INTEGER DEFAULT 1,
                result_display TEXT DEFAULT 'detailed',
                language TEXT DEFAULT 'ar',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                last_active TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS download_tasks (
                task_id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                url TEXT NOT NULL,
                title TEXT NOT NULL,
                mode TEXT DEFAULT 'video',
                quality TEXT DEFAULT '720',
                priority INTEGER DEFAULT 0,
                status TEXT DEFAULT 'queued',
                percent REAL DEFAULT 0.0,
                error TEXT DEFAULT '',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS downloads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                site_name TEXT DEFAULT '',
                media_type TEXT DEFAULT 'video',
                quality TEXT DEFAULT '',
                file_size_bytes INTEGER DEFAULT 0,
                status TEXT DEFAULT 'completed',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS saved_playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                site_name TEXT DEFAULT '',
                count INTEGER DEFAULT 0,
                entries_json TEXT DEFAULT '[]',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, url),
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS favorites (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                site_name TEXT DEFAULT '',
                media_type TEXT DEFAULT 'video',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, url),
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS file_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                task_id TEXT DEFAULT '',
                file_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                file_size_bytes INTEGER DEFAULT 0,
                media_type TEXT DEFAULT 'video',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS ai_context (
                user_id INTEGER PRIMARY KEY,
                last_url TEXT DEFAULT '',
                last_title TEXT DEFAULT '',
                last_kind TEXT DEFAULT '',
                updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS bot_state (
                key TEXT PRIMARY KEY,
                value TEXT DEFAULT ''
            );

            CREATE INDEX IF NOT EXISTS idx_downloads_user ON downloads(user_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_tasks_user ON download_tasks(user_id, status, priority DESC);
            CREATE INDEX IF NOT EXISTS idx_files_user ON file_records(user_id, created_at DESC);
            """
        )

        # Safe column migrations for existing users table
        cur = await self.conn.execute("PRAGMA table_info(users)")
        cols = {r["name"] for r in await cur.fetchall()}
        migrations = {
            "is_banned": "INTEGER DEFAULT 0",
            "default_video_format": "TEXT DEFAULT 'mp4'",
            "default_audio_format": "TEXT DEFAULT 'mp3'",
            "subtitle_lang": "TEXT DEFAULT 'ar'",
            "naming_template": "TEXT DEFAULT '{index}_{title}_{quality}'",
            "storage_limit_mb": "INTEGER DEFAULT 500",
            "large_file_mode": "TEXT DEFAULT 'ask'",
            "notifications_enabled": "INTEGER DEFAULT 1",
        }
        for col, ddl in migrations.items():
            if col not in cols:
                await self.conn.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
        await self.conn.execute("UPDATE users SET max_file_mb = 1024 WHERE max_file_mb IN (49, 200)")
        await self.conn.execute("UPDATE users SET storage_limit_mb = 2048 WHERE storage_limit_mb < 2048")
        await self.conn.commit()

    # ------------------------------------------------------------------
    # Users & Settings
    # ------------------------------------------------------------------
    async def upsert_user(
        self, user_id: int, username: str = "", full_name: str = ""
    ) -> Dict[str, Any]:
        await self.conn.execute(
            """
            INSERT INTO users (user_id, username, full_name, last_active)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET
                username = excluded.username,
                full_name = excluded.full_name,
                last_active = CURRENT_TIMESTAMP
            """,
            (user_id, username or "", full_name or ""),
        )
        await self.conn.commit()
        return await self.get_user(user_id)  # type: ignore[return-value]

    async def get_user(self, user_id: int) -> Optional[Dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def list_users(self, limit: int = 100) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM users ORDER BY last_active DESC LIMIT ?", (limit,)
        )
        return [dict(r) for r in await cur.fetchall()]

    async def set_user_banned(self, user_id: int, banned: bool) -> None:
        await self.conn.execute(
            "UPDATE users SET is_banned = ? WHERE user_id = ?",
            (1 if banned else 0, user_id),
        )
        await self.conn.commit()

    async def update_user_setting(self, user_id: int, field_name: str, value: Any) -> None:
        allowed = {
            "default_quality",
            "default_mode",
            "default_video_format",
            "default_audio_format",
            "audio_quality",
            "subtitle_lang",
            "naming_template",
            "max_file_mb",
            "max_concurrent",
            "storage_limit_mb",
            "auto_cleanup",
            "large_file_mode",
            "notifications_enabled",
            "result_display",
            "language",
        }
        if field_name not in allowed:
            raise ValueError("Invalid setting field")
        await self.conn.execute(
            f"UPDATE users SET {field_name} = ? WHERE user_id = ?",
            (value, user_id),
        )
        await self.conn.commit()

    # ------------------------------------------------------------------
    # Persistent Download Tasks (Queue + Recovery)
    # ------------------------------------------------------------------
    async def upsert_task(self, task_dict: Dict[str, Any]) -> None:
        await self.conn.execute(
            """
            INSERT INTO download_tasks (
                task_id, user_id, chat_id, url, title, mode, quality, priority, status, percent, error, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(task_id) DO UPDATE SET
                priority = excluded.priority,
                status = excluded.status,
                percent = excluded.percent,
                error = excluded.error,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                task_dict["task_id"],
                task_dict["user_id"],
                task_dict["chat_id"],
                task_dict["url"],
                task_dict["title"],
                task_dict.get("mode", "video"),
                task_dict.get("quality", "720"),
                task_dict.get("priority", 0),
                task_dict.get("status", "queued"),
                task_dict.get("percent", 0.0),
                task_dict.get("error", ""),
            ),
        )
        await self.conn.commit()

    async def get_recoverable_tasks(self) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM download_tasks WHERE status IN ('queued', 'downloading', 'paused') ORDER BY priority DESC, created_at ASC"
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_user_tasks_db(self, user_id: int, limit: int = 30) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM download_tasks WHERE user_id = ? ORDER BY priority DESC, created_at DESC LIMIT ?",
            (user_id, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    # ------------------------------------------------------------------
    # Download History
    # ------------------------------------------------------------------
    async def add_download(
        self,
        user_id: int,
        title: str,
        url: str,
        site_name: str = "",
        media_type: str = "video",
        quality: str = "",
        file_size_bytes: int = 0,
        status: str = "completed",
    ) -> int:
        cur = await self.conn.execute(
            """
            INSERT INTO downloads (
                user_id, title, url, site_name, media_type, quality, file_size_bytes, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, title, url, site_name, media_type, quality, file_size_bytes, status),
        )
        await self.conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    async def list_downloads(
        self, user_id: int, status: Optional[str] = None, limit: int = 30
    ) -> List[Dict[str, Any]]:
        if status:
            cur = await self.conn.execute(
                "SELECT * FROM downloads WHERE user_id = ? AND status = ? ORDER BY id DESC LIMIT ?",
                (user_id, status, limit),
            )
        else:
            cur = await self.conn.execute(
                "SELECT * FROM downloads WHERE user_id = ? ORDER BY id DESC LIMIT ?",
                (user_id, limit),
            )
        return [dict(r) for r in await cur.fetchall()]

    async def clear_downloads(self, user_id: int) -> None:
        await self.conn.execute("DELETE FROM downloads WHERE user_id = ?", (user_id,))
        await self.conn.commit()

    # ------------------------------------------------------------------
    # Saved Playlists & Favorites
    # ------------------------------------------------------------------
    async def save_playlist(
        self,
        user_id: int,
        title: str,
        url: str,
        site_name: str,
        entries: List[Dict[str, Any]],
    ) -> int:
        cur = await self.conn.execute(
            """
            INSERT INTO saved_playlists (user_id, title, url, site_name, count, entries_json)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, url) DO UPDATE SET
                title = excluded.title,
                count = excluded.count,
                entries_json = excluded.entries_json
            """,
            (user_id, title, url, site_name, len(entries), json.dumps(entries, ensure_ascii=False)),
        )
        await self.conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    async def list_saved_playlists(self, user_id: int) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM saved_playlists WHERE user_id = ? ORDER BY id DESC LIMIT 30",
            (user_id,),
        )
        rows = []
        for r in await cur.fetchall():
            d = dict(r)
            d["entries"] = json.loads(d.get("entries_json") or "[]")
            rows.append(d)
        return rows

    async def get_saved_playlist(self, user_id: int, playlist_id: int) -> Optional[Dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM saved_playlists WHERE id = ? AND user_id = ?",
            (playlist_id, user_id),
        )
        row = await cur.fetchone()
        if not row:
            return None
        d = dict(row)
        d["entries"] = json.loads(d.get("entries_json") or "[]")
        return d

    async def toggle_favorite(
        self, user_id: int, title: str, url: str, site_name: str = "", media_type: str = "video"
    ) -> bool:
        cur = await self.conn.execute(
            "SELECT id FROM favorites WHERE user_id = ? AND url = ?",
            (user_id, url),
        )
        if await cur.fetchone():
            await self.conn.execute(
                "DELETE FROM favorites WHERE user_id = ? AND url = ?",
                (user_id, url),
            )
            await self.conn.commit()
            return False
        await self.conn.execute(
            "INSERT INTO favorites (user_id, title, url, site_name, media_type) VALUES (?, ?, ?, ?, ?)",
            (user_id, title, url, site_name, media_type),
        )
        await self.conn.commit()
        return True

    async def is_favorite(self, user_id: int, url: str) -> bool:
        cur = await self.conn.execute(
            "SELECT 1 FROM favorites WHERE user_id = ? AND url = ?",
            (user_id, url),
        )
        return (await cur.fetchone()) is not None

    async def list_favorites(self, user_id: int) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM favorites WHERE user_id = ? ORDER BY id DESC LIMIT 50",
            (user_id,),
        )
        return [dict(r) for r in await cur.fetchall()]

    # ------------------------------------------------------------------
    # File Records & AI Context & Bot State
    # ------------------------------------------------------------------
    async def add_file_record(
        self, user_id: int, task_id: str, file_path: str, file_name: str, size_bytes: int, media_type: str
    ) -> int:
        cur = await self.conn.execute(
            """
            INSERT INTO file_records (user_id, task_id, file_path, file_name, file_size_bytes, media_type)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user_id, task_id, file_path, file_name, size_bytes, media_type),
        )
        await self.conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    async def list_file_records(self, user_id: int, limit: int = 20) -> List[Dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM file_records WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_file_record(self, user_id: int, file_id: int) -> Optional[Dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM file_records WHERE id = ? AND user_id = ?",
            (file_id, user_id),
        )
        row = await cur.fetchone()
        return dict(row) if row else None

    async def update_file_record_path(self, file_id: int, new_path: str, new_name: str) -> None:
        await self.conn.execute(
            "UPDATE file_records SET file_path = ?, file_name = ? WHERE id = ?",
            (new_path, new_name, file_id),
        )
        await self.conn.commit()

    async def save_ai_context(self, user_id: int, url: str, title: str, kind: str) -> None:
        await self.conn.execute(
            """
            INSERT INTO ai_context (user_id, last_url, last_title, last_kind, updated_at)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id) DO UPDATE SET
                last_url = excluded.last_url,
                last_title = excluded.last_title,
                last_kind = excluded.last_kind,
                updated_at = CURRENT_TIMESTAMP
            """,
            (user_id, url, title, kind),
        )
        await self.conn.commit()

    async def get_ai_context(self, user_id: int) -> Optional[Dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM ai_context WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def set_bot_state(self, key: str, value: str) -> None:
        await self.conn.execute(
            """
            INSERT INTO bot_state (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        await self.conn.commit()

    async def get_bot_state(self, key: str, default: str = "") -> str:
        cur = await self.conn.execute("SELECT value FROM bot_state WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row["value"] if row else default

    async def get_admin_stats(self) -> Dict[str, int]:
        stats: Dict[str, int] = {}
        queries = {
            "users": "SELECT COUNT(*) AS c FROM users",
            "banned": "SELECT COUNT(*) AS c FROM users WHERE is_banned = 1",
            "completed": "SELECT COUNT(*) AS c FROM downloads WHERE status = 'completed'",
            "failed": "SELECT COUNT(*) AS c FROM downloads WHERE status = 'failed'",
            "saved_playlists": "SELECT COUNT(*) AS c FROM saved_playlists",
            "favorites": "SELECT COUNT(*) AS c FROM favorites",
            "tasks_active": "SELECT COUNT(*) AS c FROM download_tasks WHERE status IN ('queued', 'downloading', 'paused')",
        }
        for k, sql in queries.items():
            cur = await self.conn.execute(sql)
            row = await cur.fetchone()
            stats[k] = row["c"] if row else 0
        return stats
