"""Internal Download Manager with concurrency limits, pause/resume/cancel, retry, and live progress."""

from __future__ import annotations

import asyncio
import logging
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, NetworkError, TimedOut

from config import config
from database import Database
from services.conversion_service import ConversionService
from services.mtproto_service import MTProtoPeerUnresolvedError, MTProtoService
from services.storage_service import StorageService
from services.ytdlp_service import (
    DownloadCancelled,
    DownloadPaused,
    YtDlpService,
)
from utils.helpers import (
    build_smart_filename,
    esc,
    format_duration,
    format_size,
    render_progress_bar,
    truncate,
)

logger = logging.getLogger("media_bot.manager")


@dataclass
class DownloadTask:
    task_id: str
    user_id: int
    chat_id: int
    url: str
    title: str
    mode: str = "video"
    quality: str = "720"
    audio_quality: str = "192"
    max_file_mb: int = 1024
    auto_cleanup: bool = True
    priority: int = 0
    naming_template: str = "{index}_{title}_{quality}"
    status: str = "queued"  # queued | downloading | paused | completed | failed | cancelled
    percent: float = 0.0
    speed_bytes: float = 0.0
    eta_seconds: int = 0
    total_bytes: int = 0
    error: str = ""
    message_id: Optional[int] = None
    playlist_index: Optional[int] = None
    playlist_total: Optional[int] = None
    cancel_flag: threading.Event = field(default_factory=threading.Event)
    pause_flag: threading.Event = field(default_factory=threading.Event)
    asyncio_task: Optional[asyncio.Task] = None
    pending_file_path: Optional[Path] = None
    pending_meta: Dict[str, Any] = field(default_factory=dict)


class DownloadManager:
    """Manages active, completed, and failed download tasks per user with persistence & priority."""

    def __init__(
        self,
        db: Database,
        ytdlp: YtDlpService,
        storage: Optional[StorageService] = None,
        conversion: Optional[ConversionService] = None,
        mtproto: Optional[MTProtoService] = None,
    ) -> None:
        self.db = db
        self.ytdlp = ytdlp
        self.storage = storage or StorageService()
        self.conversion = conversion or ConversionService()
        self.mtproto = mtproto or MTProtoService()
        self.tasks: Dict[str, DownloadTask] = {}
        self._semaphores: Dict[int, asyncio.Semaphore] = {}

    async def _persist_task(self, task: DownloadTask) -> None:
        try:
            await self.db.upsert_task(
                {
                    "task_id": task.task_id,
                    "user_id": task.user_id,
                    "chat_id": task.chat_id,
                    "url": task.url,
                    "title": task.title,
                    "mode": task.mode,
                    "quality": task.quality,
                    "priority": task.priority,
                    "status": task.status,
                    "percent": task.percent,
                    "error": task.error,
                }
            )
        except Exception as exc:
            logger.debug("Task persistence skipped: %s", exc)

    def prioritize_task(self, task_id: str, delta: int = 1) -> Optional[DownloadTask]:
        task = self.tasks.get(task_id)
        if task:
            task.priority += delta
        return task

    async def recover_pending_tasks(self, bot: Bot) -> int:
        """Recover interrupted tasks after application restart."""
        rows = await self.db.get_recoverable_tasks()
        recovered = 0
        for row in rows:
            if row["task_id"] in self.tasks:
                continue
            task = DownloadTask(
                task_id=row["task_id"],
                user_id=row["user_id"],
                chat_id=row["chat_id"],
                url=row["url"],
                title=row["title"],
                mode=row["mode"],
                quality=row["quality"],
                priority=row.get("priority", 0),
                status="queued",
            )
            self.tasks[task.task_id] = task
            user = await self.db.get_user(task.user_id) or {}
            sem = self._get_semaphore(
                task.user_id, int(user.get("max_concurrent") or config.default_concurrent)
            )
            task.asyncio_task = asyncio.create_task(self._run_task(bot, task, sem))
            recovered += 1
        return recovered

    def _get_semaphore(self, user_id: int, max_concurrent: int) -> asyncio.Semaphore:
        if user_id not in self._semaphores:
            self._semaphores[user_id] = asyncio.Semaphore(max(1, min(5, max_concurrent)))
        return self._semaphores[user_id]

    def get_user_tasks(self, user_id: int) -> List[DownloadTask]:
        return [t for t in self.tasks.values() if t.user_id == user_id]

    def get_active_tasks(self, user_id: int) -> List[DownloadTask]:
        return [
            t
            for t in self.tasks.values()
            if t.user_id == user_id and t.status in ("queued", "downloading", "paused")
        ]

    @staticmethod
    def _build_task_keyboard(task: DownloadTask) -> Optional[InlineKeyboardMarkup]:
        if task.status in ("queued", "downloading"):
            return InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("⏸️ إيقاف مؤقت", callback_data=f"dl_pause:{task.task_id}"),
                        InlineKeyboardButton("🛑 إلغاء", callback_data=f"dl_cancel:{task.task_id}"),
                    ]
                ]
            )
        if task.status == "paused":
            return InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("▶️ استئناف", callback_data=f"dl_resume:{task.task_id}"),
                        InlineKeyboardButton("🛑 إلغاء", callback_data=f"dl_cancel:{task.task_id}"),
                    ]
                ]
            )
        if task.status == "failed":
            return InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("🔄 إعادة المحاولة", callback_data=f"dl_retry:{task.task_id}"),
                        InlineKeyboardButton("🏠 الرئيسية", callback_data="home"),
                    ]
                ]
            )
        return None

    @staticmethod
    def _format_task_text(task: DownloadTask) -> str:
        mode_icon = "🎵 صوت (MP3)" if task.mode == "audio" else f"🎬 فيديو ({task.quality})"
        header = (
            f"💎 <b>{esc(truncate(task.title, 52))}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🏷️ <b>الصيغة:</b> {esc(mode_icon)}\n"
        )
        if task.playlist_index and task.playlist_total:
            pl_pct = (task.playlist_index / task.playlist_total) * 100.0
            header += (
                f"📋 <b>تقدم القائمة:</b> {task.playlist_index} / {task.playlist_total} "
                f"({pl_pct:.0f}%)\n"
            )

        if task.status == "queued":
            return header + "\n⏳ <i>في قائمة الانتظار...</i>"
        if task.status == "downloading":
            bar = render_progress_bar(task.percent)
            spd = f"{format_size(task.speed_bytes)}/s" if task.speed_bytes else "..."
            eta = format_duration(task.eta_seconds) if task.eta_seconds else "..."
            sz = format_size(task.total_bytes)
            return (
                header
                + f"\n⚡ <b>جاري التحميل...</b>\n"
                + f"<code>{bar}</code> <b>{task.percent:.1f}%</b>\n"
                + f"🚀 {spd}  •  ⏳ {eta}  •  📦 {sz}"
            )
        if task.status == "paused":
            return header + f"\n⏸️ <b>متوقف مؤقتًا</b> ({task.percent:.1f}%)"
        if task.status == "cancelled":
            return header + "\n🛑 <b>تم إلغاء التحميل.</b>"
        if task.status == "failed":
            return header + f"\n❌ <b>تعذر التحميل:</b> {esc(task.error)}"
        return header + "\n✅ <b>اكتمل التحميل والإرسال بنجاح!</b>"

    async def _safe_edit_progress(self, bot: Bot, task: DownloadTask) -> None:
        if not task.message_id or task.status == "awaiting_choice":
            return
        try:
            await bot.edit_message_text(
                chat_id=task.chat_id,
                message_id=task.message_id,
                text=self._format_task_text(task),
                parse_mode=ParseMode.HTML,
                reply_markup=self._build_task_keyboard(task),
            )
        except Exception:
            pass

    async def enqueue_single(
        self,
        bot: Bot,
        user_id: int,
        chat_id: int,
        url: str,
        title: str,
        mode: str = "video",
        quality: str = "720",
        playlist_index: Optional[int] = None,
        playlist_total: Optional[int] = None,
    ) -> DownloadTask:
        user = await self.db.get_user(user_id) or {}
        max_concurrent = int(user.get("max_concurrent") or config.default_concurrent)
        max_file_mb = int(user.get("max_file_mb") or config.max_telegram_mb)
        audio_quality = str(user.get("audio_quality") or "192")
        auto_cleanup = bool(user.get("auto_cleanup", 1))

        task_id = uuid.uuid4().hex[:8]
        task = DownloadTask(
            task_id=task_id,
            user_id=user_id,
            chat_id=chat_id,
            url=url,
            title=title,
            mode=mode,
            quality=quality,
            audio_quality=audio_quality,
            max_file_mb=max_file_mb,
            auto_cleanup=auto_cleanup,
            playlist_index=playlist_index,
            playlist_total=playlist_total,
        )
        self.tasks[task_id] = task

        msg = await bot.send_message(
            chat_id=chat_id,
            text=self._format_task_text(task),
            parse_mode=ParseMode.HTML,
            reply_markup=self._build_task_keyboard(task),
        )
        task.message_id = msg.message_id

        sem = self._get_semaphore(user_id, max_concurrent)
        task.asyncio_task = asyncio.create_task(self._run_task(bot, task, sem))
        return task

    async def enqueue_playlist(
        self,
        bot: Bot,
        user_id: int,
        chat_id: int,
        entries: List[Dict[str, Any]],
        mode: str = "video",
        quality: str = "720",
    ) -> None:
        """Download selected playlist entries sequentially with per-video & total progress."""
        total = len(entries)
        for idx, entry in enumerate(entries, start=1):
            # Check if user cancelled all active tasks
            task = await self.enqueue_single(
                bot=bot,
                user_id=user_id,
                chat_id=chat_id,
                url=entry["url"],
                title=entry["title"],
                mode=mode,
                quality=quality,
                playlist_index=idx,
                playlist_total=total,
            )
            if task.asyncio_task:
                await task.asyncio_task
            if task.status == "cancelled":
                break

    async def _run_task(
        self, bot: Bot, task: DownloadTask, sem: asyncio.Semaphore
    ) -> None:
        loop = asyncio.get_running_loop()
        last_update = 0.0

        def _on_progress(info: Dict[str, Any]) -> None:
            nonlocal last_update
            if task.status != "downloading":
                return
            task.percent = info.get("percent", 0.0)
            task.speed_bytes = info.get("speed", 0.0)
            task.eta_seconds = int(info.get("eta") or 0)
            task.total_bytes = int(info.get("total") or 0)
            now = time.monotonic()
            if now - last_update >= 1.8:
                last_update = now
                asyncio.run_coroutine_threadsafe(self._safe_edit_progress(bot, task), loop)

        async with sem:
            if task.cancel_flag.is_set():
                task.status = "cancelled"
                await self._safe_edit_progress(bot, task)
                return

            # Storage quota guard
            user_rec = await self.db.get_user(task.user_id) or {}
            has_space, space_err = self.storage.has_space_for_download(
                task.user_id, int(user_rec.get("storage_limit_mb") or 500)
            )
            if not has_space:
                task.status = "failed"
                task.error = space_err
                await self._persist_task(task)
                await self._safe_edit_progress(bot, task)
                return

            task.status = "downloading"
            await self._persist_task(task)
            await self._safe_edit_progress(bot, task)

            user_dir = config.downloads_dir / str(task.user_id) / task.task_id
            try:
                try:
                    result = await self.ytdlp.download_media(
                        url=task.url,
                        output_dir=user_dir,
                        mode=task.mode,
                        quality=task.quality,
                        audio_quality=task.audio_quality,
                        max_file_mb=task.max_file_mb,
                        progress_cb=_on_progress,
                        cancel_flag=task.cancel_flag,
                        pause_flag=task.pause_flag,
                    )
                except (DownloadPaused, DownloadCancelled):
                    raise
                except Exception as first_exc:
                    # Automatic single retry on transient failure
                    if "Requested format" in str(first_exc) or task.cancel_flag.is_set():
                        raise
                    logger.info("Transient error on %s, auto-retrying once: %s", task.task_id, first_exc)
                    await asyncio.sleep(1.5)
                    result = await self.ytdlp.download_media(
                        url=task.url,
                        output_dir=user_dir,
                        mode=task.mode,
                        quality=task.quality,
                        audio_quality=task.audio_quality,
                        max_file_mb=task.max_file_mb,
                        progress_cb=_on_progress,
                        cancel_flag=task.cancel_flag,
                        pause_flag=task.pause_flag,
                    )

                file_path: Path = result["file_path"]
                # Smart file naming
                if file_path.exists():
                    smart_name = build_smart_filename(
                        title=result["title"],
                        ext=file_path.suffix,
                        quality="audio" if task.mode == "audio" else task.quality,
                        playlist_index=task.playlist_index,
                        template=task.naming_template,
                        existing_dir=user_dir,
                    )
                    smart_path = user_dir / smart_name
                    if smart_path != file_path and not smart_path.exists():
                        file_path.rename(smart_path)
                        file_path = smart_path

                size_bytes: int = file_path.stat().st_size if file_path.exists() else result["size_bytes"]
                max_bytes = task.max_file_mb * 1024 * 1024

                if not file_path.exists():
                    raise FileNotFoundError("لم يتم العثور على الملف بعد التحميل.")
                if size_bytes > max_bytes:
                    raise ValueError(
                        f"حجم الملف ({format_size(size_bytes)}) يتجاوز حد Telegram ({task.max_file_mb} MB). "
                        "جرب جودة أقل أو تحميل الصوت فقط."
                    )

                # Immediately notify user that upload started + show native Telegram upload indicator
                if task.message_id:
                    try:
                        await bot.edit_message_text(
                            chat_id=task.chat_id,
                            message_id=task.message_id,
                            text=f"🚀 <b>اكتمل التحميل! جاري إرسال الملف الآن...</b>\n📦 الحجم: {format_size(size_bytes)}",
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass
                try:
                    await bot.send_chat_action(
                        chat_id=task.chat_id,
                        action=ChatAction.UPLOAD_VOICE if task.mode == "audio" else ChatAction.UPLOAD_VIDEO,
                    )
                except Exception:
                    pass

                caption = (
                    f"✨ <b>{esc(result['title'])}</b>\n"
                    "━━━━━━━━━━━━━━━━━━━━\n"
                    f"🌐 <b>المنصة:</b> {esc(result['site_name'])}   •   📦 <b>الحجم:</b> {format_size(size_bytes)}"
                )
                delivered = await self._deliver_media_to_telegram(
                    bot=bot,
                    task=task,
                    file_path=file_path,
                    result=result,
                    caption=caption,
                    size_bytes=size_bytes,
                    user_rec=user_rec,
                )
                if not delivered:
                    return

                await self._finalize_task_success(bot, task, file_path, result, size_bytes)

            except DownloadPaused:
                task.status = "paused"
                await self._persist_task(task)
                await self._safe_edit_progress(bot, task)
            except DownloadCancelled:
                task.status = "cancelled"
                await self._persist_task(task)
                await self._safe_edit_progress(bot, task)
            except Exception as exc:
                logger.warning("Download task %s failed: %r", task.task_id, exc)
                task.status = "failed"
                err_msg = str(exc).strip()
                if not err_msg or "ReadError" in repr(exc) or "WriteError" in repr(exc):
                    err_msg = "انقطع الاتصال بالشبكة أثناء الرفع. اضغط إعادة المحاولة."
                task.error = err_msg[:200]
                await self._persist_task(task)
                await self.db.add_download(
                    user_id=task.user_id,
                    title=task.title,
                    url=task.url,
                    media_type=task.mode,
                    quality=task.quality,
                    status="failed",
                )
                await self._safe_edit_progress(bot, task)
            finally:
                if task.auto_cleanup and task.status in ("completed", "cancelled", "failed"):
                    shutil.rmtree(user_dir, ignore_errors=True)

    async def _finalize_task_success(
        self,
        bot: Bot,
        task: DownloadTask,
        file_path: Path,
        result: Dict[str, Any],
        size_bytes: int,
    ) -> None:
        task.status = "completed"
        task.percent = 100.0
        task.pending_file_path = None
        task.pending_meta = {}
        await self._persist_task(task)
        await self.db.add_download(
            user_id=task.user_id,
            title=result.get("title") or task.title,
            url=task.url,
            site_name=result.get("site_name", ""),
            media_type=task.mode,
            quality="audio" if task.mode == "audio" else task.quality,
            file_size_bytes=size_bytes,
            status="completed",
        )
        if not task.auto_cleanup and file_path.exists():
            await self.db.add_file_record(
                user_id=task.user_id,
                task_id=task.task_id,
                file_path=str(file_path),
                file_name=file_path.name,
                size_bytes=size_bytes,
                media_type=task.mode,
            )
        if task.message_id:
            try:
                await bot.delete_message(chat_id=task.chat_id, message_id=task.message_id)
            except Exception:
                pass

        if task.playlist_index is None or task.playlist_index == task.playlist_total:
            try:
                await bot.send_message(
                    chat_id=task.chat_id,
                    text="✨ <b>تم التسليم بنجاح!</b> اختر الخطوة التالية:",
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup(
                        [
                            [
                                InlineKeyboardButton("🎬 تحميل فيديو", callback_data="prompt:video"),
                                InlineKeyboardButton("🎵 تحميل صوت", callback_data="prompt:audio"),
                            ],
                            [
                                InlineKeyboardButton("🔎 بحث بالاسم", callback_data="prompt:search"),
                                InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home"),
                            ],
                        ]
                    ),
                )
            except Exception:
                pass

    async def _deliver_media_to_telegram(
        self,
        bot: Bot,
        task: DownloadTask,
        file_path: Path,
        result: Dict[str, Any],
        caption: str,
        size_bytes: int,
        user_rec: Dict[str, Any],
    ) -> bool:
        """Deliver full single file via Local API / MTProto up to 2GB, or handle >48MB according to user preference. Returns True if delivered."""
        telegram_limit_bytes = 48 * 1024 * 1024
        title = result.get("title") or task.title

        # 1) Local Bot API supports full single files up to 2,000 MB natively via bot.send_video
        if size_bytes <= telegram_limit_bytes or config.has_local_bot_api:
            try:
                await self._send_single_file(bot, task, file_path, title, caption)
                return True
            except (BadRequest, NetworkError, TimedOut, httpx.HTTPError) as exc:
                err_lower = str(exc).lower()
                is_too_big = any(k in err_lower for k in ("too big", "entity too large", "413", "file must be non-empty"))
                is_large_net_drop = size_bytes > 20 * 1024 * 1024 and isinstance(
                    exc, (NetworkError, TimedOut, httpx.HTTPError)
                )
                if not is_too_big and not is_large_net_drop:
                    raise
                if config.has_local_bot_api:
                    raise

        # 2) MTProto (Telethon + cryptg) supports full single files up to 2,000 MB without Docker
        if size_bytes > telegram_limit_bytes and self.mtproto.is_configured():
            try:
                async def _on_mtproto_progress(sent: int, total: int) -> None:
                    if not task.message_id:
                        return
                    pct = (sent / total * 100.0) if total > 0 else 0.0
                    bar = render_progress_bar(pct)
                    try:
                        await bot.edit_message_text(
                            chat_id=task.chat_id,
                            message_id=task.message_id,
                            text=(
                                f"🚀 <b>جاري رفع الملف كاملًا (MTProto 2GB)...</b>\n"
                                f"<code>{bar}</code> <b>{pct:.1f}%</b>\n"
                                f"📦 {format_size(sent)} / {format_size(total)}"
                            ),
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass

                await self.mtproto.send_full_media(
                    bot=bot,
                    chat_id=task.chat_id,
                    file_path=file_path,
                    caption=caption,
                    title=title,
                    mode=task.mode,
                    username=str(user_rec.get("username") or ""),
                    progress_cb=_on_mtproto_progress,
                )
                return True
            except MTProtoPeerUnresolvedError as exc:
                logger.warning("MTProto unresolved peer for %s: %s", task.user_id, exc)
                if task.playlist_total is None:
                    await self._present_large_file_choices(
                        bot, task, file_path, result, size_bytes, extra_note=str(exc)
                    )
                    return False
            except Exception as exc:
                logger.warning("MTProto upload failed for %s (%s), falling back to standard options", task.task_id, exc)

        # 3) Standard 50MB Bot API handling for files > 48MB
        large_mode = str(user_rec.get("large_file_mode") or "ask")
        # For automated multi-item playlists, avoid stalling on per-item prompts
        if task.playlist_total is not None and large_mode == "ask":
            large_mode = "split"

        if large_mode == "compress" and task.mode == "video":
            await self._compress_and_send(bot, task, file_path, result, caption)
            return True

        if large_mode == "split" or task.mode == "audio":
            await self._split_and_send(bot, task, file_path, title, caption, size_bytes)
            return True

        # Interactive decision card (keeps downloaded file ready without re-downloading!)
        await self._present_large_file_choices(bot, task, file_path, result, size_bytes)
        return False

    async def _present_large_file_choices(
        self,
        bot: Bot,
        task: DownloadTask,
        file_path: Path,
        result: Dict[str, Any],
        size_bytes: int,
        extra_note: str = "",
    ) -> None:
        """Pause cleanly with interactive choices so user gets 1 compressed video, crisp split parts, or 2GB guide."""
        task.status = "awaiting_choice"
        task.percent = 100.0
        task.pending_file_path = file_path
        task.pending_meta = result
        await self._persist_task(task)

        meta = await self.conversion.probe_media(file_path)
        dur = meta["duration"] or float(result.get("duration") or 0.0)
        plan = self.conversion.plan_target_bitrate(dur, target_mb=44.0)
        dur_str = format_duration(dur) if dur else "غير محددة"

        note_block = f"\n\n⚠️ <b>تنبيه MTProto:</b>\n{esc(extra_note)}" if extra_note else ""
        msg_text = (
            f"📦 <b>اكتمل التحميل!</b> — <b>{esc(truncate(result.get('title') or task.title, 48))}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"💾 <b>الحجم الحالي:</b> {format_size(size_bytes)}   •   ⏱️ <b>المدة:</b> {dur_str}\n"
            "🚫 سيرفر تيليجرام العادي يرفض إرسال أي ملف منفرد أكبر من <b>50 MB</b>.\n\n"
            f"🗜️ <b>خيار الضغط كفيديو واحد كامل:</b> {esc(plan['quality_note'])}"
            f"{note_block}\n\n"
            "👇 <b>اختر طريقة الاستلام المناسبة لك:</b>"
        )
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "🗜️ فيديو واحد كامل مضغوط (<48MB)",
                        callback_data=f"dl_deliver:{task.task_id}:compress",
                    )
                ],
                [
                    InlineKeyboardButton(
                        "✂️ تقسيم لأجزاء بنفس الجودة الأصلية",
                        callback_data=f"dl_deliver:{task.task_id}:split",
                    )
                ],
                [
                    InlineKeyboardButton(
                        "🎵 استخراج الصوت كاملًا (MP3)",
                        callback_data=f"dl_deliver:{task.task_id}:audio",
                    )
                ],
                [
                    InlineKeyboardButton(
                        "🚀 كيف يوصلك كامل بدون ضغط (حتى 2GB)؟",
                        callback_data=f"dl_deliver:{task.task_id}:setup2gb",
                    )
                ],
            ]
        )
        if task.message_id:
            try:
                await bot.edit_message_text(
                    chat_id=task.chat_id,
                    message_id=task.message_id,
                    text=msg_text,
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                )
                return
            except Exception:
                pass
        sent = await bot.send_message(
            chat_id=task.chat_id, text=msg_text, parse_mode=ParseMode.HTML, reply_markup=kb
        )
        task.message_id = sent.message_id

    def start_pending_choice(self, bot: Bot, task_id: str, choice: str) -> str:
        """Validate and launch a user's delivery choice safely in the background."""
        task = self.tasks.get(task_id)
        if not task or not task.pending_file_path or not task.pending_file_path.exists():
            return "missing"
        if choice == "setup2gb":
            if task.status != "awaiting_choice":
                return "busy"
            asyncio.create_task(self.deliver_pending_choice(bot, task_id, choice))
            return "ok"
        if task.status != "awaiting_choice":
            return "busy"
        task.status = "uploading"
        asyncio.create_task(self.deliver_pending_choice(bot, task_id, choice))
        return "ok"

    async def deliver_pending_choice(self, bot: Bot, task_id: str, choice: str) -> bool:
        """Process user choice from the large-file decision card without re-downloading."""
        task = self.tasks.get(task_id)
        if not task or not task.pending_file_path or not task.pending_file_path.exists():
            return False

        file_path = task.pending_file_path
        result = task.pending_meta or {"title": task.title, "site_name": "Web"}
        size_bytes = file_path.stat().st_size

        if choice == "setup2gb":
            guide = (
                "🚀 <b>تفعيل إرسال الملفات الكاملة حتى 2GB بدون ضغط أو تقسيم:</b>\n"
                "━━━━━━━━━━━━━━━━━━━━\n"
                "حد 50MB مفروض فقط على سيرفر تيليجرام المجاني العام.\n"
                "لتجاوز الحد رسميًا حتى <b>2000MB (2GB)</b>:\n\n"
                "<b>1)</b> افتح https://my.telegram.org ثم <i>API development tools</i> واحصل على <code>API_ID</code> و <code>API_HASH</code>.\n"
                "<b>2)</b> أضفهما في ملف <code>.env</code>:\n"
                "<code>TELEGRAM_API_ID=12345678\nTELEGRAM_API_HASH=your_hash</code>\n"
                "<b>3)</b> ولأن حسابك بدون اسم مستخدم (@username): إما أن تضيف <code>@username</code> لحسابك في إعدادات تيليجرام، أو تشغل السيرفر المحلي المرفق <code>start_local_bot_api.bat</code> (عبر Docker).\n\n"
                "✨ <i>ملفك المحمل ما زال جاهزًا! يمكنك استلامه الآن بأحد الخيارات أدناه:</i>"
            )
            kb = InlineKeyboardMarkup(
                [
                    [InlineKeyboardButton("🗜️ إرسال مضغوط كفيديو واحد الآن", callback_data=f"dl_deliver:{task_id}:compress")],
                    [InlineKeyboardButton("✂️ تقسيم لأجزاء بنفس الجودة الآن", callback_data=f"dl_deliver:{task_id}:split")],
                    [InlineKeyboardButton("🎵 استخراج الصوت MP3", callback_data=f"dl_deliver:{task_id}:audio")],
                ]
            )
            if task.message_id:
                try:
                    await bot.edit_message_text(
                        chat_id=task.chat_id,
                        message_id=task.message_id,
                        text=guide,
                        parse_mode=ParseMode.HTML,
                        reply_markup=kb,
                        disable_web_page_preview=True,
                    )
                except Exception:
                    pass
            return True

        caption = (
            f"✨ <b>{esc(result.get('title') or task.title)}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🌐 <b>المنصة:</b> {esc(result.get('site_name') or 'Web')}   •   📦 <b>الأصلي:</b> {format_size(size_bytes)}"
        )
        user_dir = file_path.parent
        try:
            task.status = "uploading"
            if choice == "compress":
                await self._compress_and_send(bot, task, file_path, result, caption)
            elif choice == "split":
                await self._split_and_send(bot, task, file_path, result.get("title") or task.title, caption, size_bytes)
            elif choice == "audio":
                await self._extract_audio_and_send(bot, task, file_path, result, caption)
            else:
                return False

            await self._finalize_task_success(bot, task, file_path, result, size_bytes)
            return True
        except Exception as exc:
            logger.warning("Pending delivery choice %s failed for %s: %r", choice, task_id, exc)
            task.status = "failed"
            task.error = str(exc)[:200]
            await self._persist_task(task)
            await self._safe_edit_progress(bot, task)
            return True
        finally:
            if task.auto_cleanup and task.status in ("completed", "failed"):
                shutil.rmtree(user_dir, ignore_errors=True)

    async def _compress_and_send(
        self,
        bot: Bot,
        task: DownloadTask,
        file_path: Path,
        result: Dict[str, Any],
        caption: str,
    ) -> None:
        if not ConversionService.is_ffmpeg_available():
            raise ValueError("أداة FFmpeg غير متوفرة لضغط الفيديو.")
        if task.message_id:
            try:
                await bot.edit_message_text(
                    chat_id=task.chat_id,
                    message_id=task.message_id,
                    text=(
                        "🗜️ <b>جاري ضغط الفيديو إلى ملف واحد كامل (&lt;48MB)...</b>\n"
                        "⏳ قد يستغرق الأمر بضع دقائق للفيديوهات الطويلة، يُرجى الانتظار..."
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
        compressed_path = await self.conversion.compress_to_target_mb(file_path, target_mb=44.0, max_allowed_mb=48.0)
        comp_size = compressed_path.stat().st_size
        comp_caption = (
            f"✨ <b>{esc(result.get('title') or task.title)}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🗜️ <b>فيديو كامل مضغوط</b>   •   📦 <b>الحجم:</b> {format_size(comp_size)}"
        )
        if task.message_id:
            try:
                await bot.edit_message_text(
                    chat_id=task.chat_id,
                    message_id=task.message_id,
                    text=f"🚀 <b>اكتمل الضغط ({format_size(comp_size)})! جاري رفع الفيديو كاملًا...</b>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
        try:
            await bot.send_chat_action(chat_id=task.chat_id, action=ChatAction.UPLOAD_VIDEO)
        except Exception:
            pass
        try:
            await self._send_single_file(bot, task, compressed_path, result.get("title") or task.title, comp_caption)
        finally:
            try:
                compressed_path.unlink(missing_ok=True)
            except Exception:
                pass

    async def _extract_audio_and_send(
        self,
        bot: Bot,
        task: DownloadTask,
        file_path: Path,
        result: Dict[str, Any],
        caption: str,
    ) -> None:
        if not ConversionService.is_ffmpeg_available():
            raise ValueError("أداة FFmpeg غير متوفرة لاستخراج الصوت.")
        meta = await self.conversion.probe_media(file_path)
        dur = meta["duration"] or 600.0
        # Auto-pick bitrate so even 2.5h lecture fits cleanly in <45MB single MP3
        max_kbps = int((44.0 * 1024 * 1024 * 8) / max(10.0, dur) / 1000)
        bitrate = "128k" if max_kbps >= 135 else ("64k" if max_kbps >= 68 else "36k")

        if task.message_id:
            try:
                await bot.edit_message_text(
                    chat_id=task.chat_id,
                    message_id=task.message_id,
                    text=f"🎵 <b>جاري استخراج الصوت كاملًا ({bitrate})...</b>",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        mp3_path = await self.conversion.convert_media(file_path, "mp3", audio_bitrate=bitrate)
        mp3_size = mp3_path.stat().st_size
        old_mode = task.mode
        task.mode = "audio"
        try:
            audio_caption = (
                f"🎵 <b>{esc(result.get('title') or task.title)}</b>\n"
                f"📦 <b>الحجم:</b> {format_size(mp3_size)}   •   🎚️ <b>الجودة:</b> {bitrate}"
            )
            if mp3_size <= 48 * 1024 * 1024:
                await self._send_single_file(bot, task, mp3_path, result.get("title") or task.title, audio_caption)
            else:
                await self._split_and_send(bot, task, mp3_path, result.get("title") or task.title, audio_caption, mp3_size)
        finally:
            task.mode = old_mode
            try:
                mp3_path.unlink(missing_ok=True)
            except Exception:
                pass

    async def _split_and_send(
        self,
        bot: Bot,
        task: DownloadTask,
        file_path: Path,
        title: str,
        caption: str,
        size_bytes: int,
    ) -> None:
        if not ConversionService.is_ffmpeg_available():
            raise ValueError(
                f"حجم الملف ({format_size(size_bytes)}) أكبر من حد تيليجرام للبوتات (50MB).\n"
                "يرجى تثبيت FFmpeg لتقسيم الملف أو اختيار جودة أقل."
            )

        if task.message_id:
            try:
                await bot.edit_message_text(
                    chat_id=task.chat_id,
                    message_id=task.message_id,
                    text=(
                        f"✂️ <b>جاري تقسيم الملف ({format_size(size_bytes)}) بأعلى جودة...</b>\n"
                        "سيتم إرسال الأجزاء مرتبة خلال لحظات."
                    ),
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass

        parts = await self._split_media_file(file_path, size_bytes, target_part_mb=25)
        total_parts = len(parts)
        try:
            for idx, part in enumerate(parts, start=1):
                part_size = part.stat().st_size
                if task.message_id:
                    try:
                        await bot.edit_message_text(
                            chat_id=task.chat_id,
                            message_id=task.message_id,
                            text=(
                                f"📤 <b>جاري إرسال الجزء {idx} من {total_parts}...</b>\n"
                                f"📦 حجم الجزء: {format_size(part_size)}"
                            ),
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception:
                        pass
                try:
                    await bot.send_chat_action(
                        chat_id=task.chat_id,
                        action=ChatAction.UPLOAD_VOICE if task.mode == "audio" else ChatAction.UPLOAD_VIDEO,
                    )
                except Exception:
                    pass

                part_caption = f"{caption}\n🧩 <b>الجزء {idx}/{total_parts}</b> ({format_size(part_size)})"
                await self._send_single_file(bot, task, part, f"{title} ({idx}/{total_parts})", part_caption)
        finally:
            for part in parts:
                try:
                    part.unlink(missing_ok=True)
                except Exception:
                    pass

    @staticmethod
    async def _send_single_file(
        bot: Bot, task: DownloadTask, fpath: Path, title: str, caption: str
    ) -> None:
        meta = await ConversionService.probe_media(fpath)
        dur = int(round(meta["duration"])) or None
        w = meta["width"] or None
        h = meta["height"] or None
        thumb_path = await ConversionService.extract_thumbnail(fpath) if task.mode != "audio" else None
        read_to = 600 if config.has_local_bot_api else 300
        write_to = 1800 if config.has_local_bot_api else 600

        last_exc: Optional[Exception] = None
        try:
            for attempt in range(1, 4):
                try:
                    with fpath.open("rb") as fh:
                        if task.mode == "audio":
                            await bot.send_audio(
                                chat_id=task.chat_id,
                                audio=fh,
                                title=truncate(title, 60),
                                duration=dur,
                                caption=caption,
                                parse_mode=ParseMode.HTML,
                                read_timeout=read_to,
                                write_timeout=write_to,
                                connect_timeout=60,
                                pool_timeout=60,
                            )
                        else:
                            thumb_fh = thumb_path.open("rb") if thumb_path and thumb_path.exists() else None
                            try:
                                await bot.send_video(
                                    chat_id=task.chat_id,
                                    video=fh,
                                    duration=dur,
                                    width=w,
                                    height=h,
                                    thumbnail=thumb_fh,
                                    caption=caption,
                                    parse_mode=ParseMode.HTML,
                                    supports_streaming=True,
                                    read_timeout=read_to,
                                    write_timeout=write_to,
                                    connect_timeout=60,
                                    pool_timeout=60,
                                )
                            finally:
                                if thumb_fh is not None:
                                    thumb_fh.close()
                    return
                except (NetworkError, TimedOut, httpx.HTTPError) as exc:
                    err_lower = str(exc).lower()
                    if any(k in err_lower for k in ("too big", "entity too large", "413")):
                        raise
                    last_exc = exc
                    logger.warning("Upload attempt %d/3 failed for %s: %r", attempt, task.task_id, exc)
                    if attempt < 3:
                        await asyncio.sleep(2 * attempt)
            if last_exc:
                raise last_exc
        finally:
            if thumb_path is not None:
                try:
                    thumb_path.unlink(missing_ok=True)
                except Exception:
                    pass

    @staticmethod
    async def _split_media_file(file_path: Path, size_bytes: int, target_part_mb: int = 25) -> List[Path]:
        """Split a large media file into safe <= 45MB parts using FFmpeg stream copy."""
        num_parts = max(2, int((size_bytes / (target_part_mb * 1024 * 1024)) + 1))
        meta = await ConversionService.probe_media(file_path)
        dur = meta["duration"] or 600.0
        seg_time = max(20, int(dur / num_parts))

        for old in file_path.parent.glob(f"{file_path.stem}_part*{file_path.suffix}"):
            try:
                old.unlink(missing_ok=True)
            except Exception:
                pass

        pattern = str(file_path.parent / f"{file_path.stem}_part%03d{file_path.suffix}")
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-i", str(file_path), "-c", "copy", "-map", "0",
            "-segment_time", str(seg_time), "-f", "segment", "-reset_timestamps", "1",
            pattern,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()
        parts = sorted(file_path.parent.glob(f"{file_path.stem}_part*{file_path.suffix}"))
        if not parts:
            raise ValueError("تعذر تقسيم الملف الكبير تلقائيًا.")
        return parts

    def pause_task(self, task_id: str) -> Optional[DownloadTask]:
        task = self.tasks.get(task_id)
        if task and task.status in ("queued", "downloading"):
            task.pause_flag.set()
            task.status = "paused"
        return task

    async def resume_task(self, bot: Bot, task_id: str) -> Optional[DownloadTask]:
        task = self.tasks.get(task_id)
        if not task or task.status != "paused":
            return None
        task.pause_flag.clear()
        task.status = "queued"
        user = await self.db.get_user(task.user_id) or {}
        sem = self._get_semaphore(task.user_id, int(user.get("max_concurrent") or config.default_concurrent))
        await self._safe_edit_progress(bot, task)
        task.asyncio_task = asyncio.create_task(self._run_task(bot, task, sem))
        return task

    def cancel_task(self, task_id: str) -> Optional[DownloadTask]:
        task = self.tasks.get(task_id)
        if task and task.status in ("queued", "downloading", "paused"):
            task.cancel_flag.set()
            task.status = "cancelled"
        return task

    async def retry_task(self, bot: Bot, task_id: str) -> Optional[DownloadTask]:
        task = self.tasks.get(task_id)
        if not task or task.status != "failed":
            return None
        task.cancel_flag.clear()
        task.pause_flag.clear()
        task.error = ""
        task.percent = 0.0
        task.status = "queued"
        user = await self.db.get_user(task.user_id) or {}
        sem = self._get_semaphore(task.user_id, int(user.get("max_concurrent") or config.default_concurrent))
        await self._safe_edit_progress(bot, task)
        task.asyncio_task = asyncio.create_task(self._run_task(bot, task, sem))
        return task

    def cleanup_user_temp(self, user_id: int) -> int:
        """Delete temporary download folders for a user; returns count of removed files."""
        user_root = config.downloads_dir / str(user_id)
        if not user_root.exists():
            return 0
        count = sum(1 for f in user_root.rglob("*") if f.is_file())
        shutil.rmtree(user_root, ignore_errors=True)
        return count
