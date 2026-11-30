"""MTProto uploader using Telethon + cryptg for full single-file Telegram delivery up to 2GB."""

from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Awaitable, Callable, Optional

from telegram import Bot
from telethon import TelegramClient
from telethon.tl.types import DocumentAttributeAudio, DocumentAttributeVideo

from config import config
from services.conversion_service import ConversionService
from utils.helpers import truncate

logger = logging.getLogger("media_bot.mtproto")


class MTProtoPeerUnresolvedError(Exception):
    """Raised when MTProto cannot resolve chat_id (e.g., user has no @username and cache chat is unset)."""


class MTProtoService:
    """Send full media files up to 2,000 MB directly via Telegram MTProto as the bot."""

    def __init__(self) -> None:
        self._client: Optional[TelegramClient] = None
        self._lock = asyncio.Lock()

    @staticmethod
    def is_configured() -> bool:
        return config.has_mtproto_credentials

    async def _ensure_client(self) -> TelegramClient:
        if not self.is_configured():
            raise RuntimeError("TELEGRAM_API_ID / TELEGRAM_API_HASH not configured.")
        async with self._lock:
            if self._client is not None and self._client.is_connected():
                return self._client
            session_path = config.database_path.parent / "bot_mtproto"
            session_path.parent.mkdir(parents=True, exist_ok=True)
            client = TelegramClient(
                str(session_path),
                config.telegram_api_id,
                config.telegram_api_hash,
                receive_updates=False,
            )
            await client.start(bot_token=config.telegram_bot_token)
            self._client = client
            logger.info("MTProto upload client connected (2GB single-file mode enabled).")
            return client

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None

    async def _resolve_target(self, client: TelegramClient, chat_id: int, username: str = ""):
        try:
            return await client.get_input_entity(chat_id)
        except Exception:
            pass
        clean_un = username.lstrip("@").strip()
        if clean_un:
            try:
                return await client.get_input_entity(clean_un)
            except Exception:
                pass
        return None

    async def send_full_media(
        self,
        bot: Bot,
        chat_id: int,
        file_path: Path,
        caption: str,
        title: str,
        mode: str = "video",
        username: str = "",
        progress_cb: Optional[Callable[[int, int], Awaitable[None]]] = None,
    ) -> None:
        """Upload a complete file up to 2GB directly as one playable Telegram message."""
        client = await self._ensure_client()
        target = await self._resolve_target(client, chat_id, username=username)

        relay_mode = False
        relay_target: str | int = config.telegram_cache_chat
        if target is None and config.telegram_cache_chat:
            if isinstance(relay_target, str) and relay_target.lstrip("-").isdigit():
                relay_target = int(relay_target)
            try:
                target = await client.get_input_entity(relay_target)
                relay_mode = True
            except Exception as exc:
                logger.warning("Failed to resolve TELEGRAM_CACHE_CHAT (%s): %s", config.telegram_cache_chat, exc)

        if target is None:
            raise MTProtoPeerUnresolvedError(
                "تعذر الوصول إلى حسابك عبر MTProto لأن حسابك بدون اسم مستخدم (@username).\n"
                "أضف @username لحسابك في تيليجرام (من الإعدادات) أو أضف قناة وسيطة في TELEGRAM_CACHE_CHAT، أو شغّل Local Bot API."
            )

        meta = await ConversionService.probe_media(file_path)
        duration = int(round(meta["duration"]))
        width = meta["width"]
        height = meta["height"]
        thumb_path = await ConversionService.extract_thumbnail(file_path) if mode == "video" else None

        attributes = []
        if mode == "audio":
            attributes.append(
                DocumentAttributeAudio(
                    duration=max(1, duration),
                    title=truncate(title, 64),
                    performer="Media Bot",
                )
            )
        else:
            attributes.append(
                DocumentAttributeVideo(
                    duration=max(1, duration),
                    w=width or 854,
                    h=height or 480,
                    supports_streaming=True,
                )
            )

        loop = asyncio.get_running_loop()
        last_report = 0.0

        def _telethon_progress(sent: int, total: int) -> None:
            nonlocal last_report
            if progress_cb is None or total <= 0:
                return
            now = time.monotonic()
            if now - last_report >= 2.2 or sent >= total:
                last_report = now
                asyncio.run_coroutine_threadsafe(progress_cb(sent, total), loop)

        # Telethon supports HTML parse_mode natively
        try:
            sent_msg = await client.send_file(
                entity=target,
                file=str(file_path),
                caption=caption,
                parse_mode="html",
                thumb=str(thumb_path) if thumb_path and thumb_path.exists() else None,
                attributes=attributes,
                supports_streaming=(mode == "video"),
                force_document=False,
                part_size_kb=512,
                progress_callback=_telethon_progress,
            )
            if relay_mode and sent_msg:
                # Copy the full >50MB file from cache chat to destination user via HTTP Bot API cleanly
                await bot.copy_message(
                    chat_id=chat_id,
                    from_chat_id=relay_target,
                    message_id=sent_msg.id,
                )
                try:
                    await client.delete_messages(target, [sent_msg.id])
                except Exception:
                    pass
        finally:
            if thumb_path is not None:
                try:
                    thumb_path.unlink(missing_ok=True)
                except Exception:
                    pass
