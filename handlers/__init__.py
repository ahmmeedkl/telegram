"""Shared handler helpers."""

from __future__ import annotations

from typing import Tuple

from telegram import Update
from telegram.ext import ContextTypes

from database import Database
from services.ai_service import AIService
from services.download_manager import DownloadManager
from services.ytdlp_service import YtDlpService


def get_services(
    context: ContextTypes.DEFAULT_TYPE,
) -> Tuple[Database, YtDlpService, DownloadManager, AIService]:
    bd = context.application.bot_data
    return bd["db"], bd["ytdlp"], bd["manager"], bd["ai"]


async def ensure_user(update: Update, db: Database) -> dict:
    user = update.effective_user
    if not user:
        return {}
    return await db.upsert_user(
        user_id=user.id,
        username=user.username or "",
        full_name=user.full_name or "",
    )
