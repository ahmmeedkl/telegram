"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _parse_int_list(raw: str) -> List[int]:
    result: List[int] = []
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned.isdigit():
            result.append(int(cleaned))
    return result


def _parse_int_or_zero(raw: str) -> int:
    cleaned = raw.strip()
    return int(cleaned) if cleaned.isdigit() else 0


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    )
    telegram_api_id: int = field(
        default_factory=lambda: _parse_int_or_zero(os.getenv("TELEGRAM_API_ID", ""))
    )
    telegram_api_hash: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_API_HASH", "").strip()
    )
    telegram_local_api_url: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_LOCAL_API_URL", "").strip()
    )
    telegram_cache_chat: str = field(
        default_factory=lambda: os.getenv("TELEGRAM_CACHE_CHAT", "").strip()
    )
    admin_ids: List[int] = field(
        default_factory=lambda: _parse_int_list(os.getenv("ADMIN_IDS", ""))
    )
    ai_provider: str = field(
        default_factory=lambda: os.getenv("AI_PROVIDER", "local").strip().lower()
    )
    ai_api_key: str = field(
        default_factory=lambda: os.getenv("AI_API_KEY", "").strip()
    )
    ai_model: str = field(
        default_factory=lambda: os.getenv("AI_MODEL", "gemini-2.5-flash").strip()
    )
    ai_base_url: str = field(
        default_factory=lambda: os.getenv("AI_BASE_URL", "").strip()
    )
    database_path: Path = field(
        default_factory=lambda: (
            BASE_DIR / os.getenv("DATABASE_PATH", "data/media_bot.db")
        ).resolve()
    )
    downloads_dir: Path = field(
        default_factory=lambda: (
            BASE_DIR / os.getenv("DOWNLOADS_DIR", "downloads")
        ).resolve()
    )
    max_telegram_mb: int = field(
        default_factory=lambda: int(os.getenv("MAX_TELEGRAM_MB", "1024"))
    )
    max_storage_mb: int = field(
        default_factory=lambda: int(os.getenv("MAX_STORAGE_MB", "4096"))
    )
    default_concurrent: int = field(
        default_factory=lambda: max(1, min(5, int(os.getenv("DEFAULT_CONCURRENT", "2"))))
    )
    items_per_page: int = field(
        default_factory=lambda: max(4, int(os.getenv("ITEMS_PER_PAGE", "8")))
    )
    log_level: str = field(
        default_factory=lambda: os.getenv("LOG_LEVEL", "INFO").strip().upper()
    )
    log_file: Path = field(
        default_factory=lambda: (BASE_DIR / os.getenv("LOG_FILE", "logs/bot.log")).resolve()
    )

    def validate(self) -> None:
        if not self.telegram_bot_token or self.telegram_bot_token == "your_telegram_bot_token_here":
            raise ValueError("TELEGRAM_BOT_TOKEN is missing in .env")

    def is_admin(self, user_id: int) -> bool:
        return user_id in self.admin_ids

    @property
    def has_mtproto_credentials(self) -> bool:
        return bool(self.telegram_api_id > 0 and self.telegram_api_hash and self.telegram_bot_token)

    @property
    def has_local_bot_api(self) -> bool:
        return bool(self.telegram_local_api_url)


config = Config()
