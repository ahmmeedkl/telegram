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


class DownloadManager:
    """Manages active, completed, and failed download tasks per user with persistence & priority."""

    def __init__(self, db: Database, ytdlp: YtDlpService, storage: Optional[StorageService] = None) -> None:
        self.db = db
        self.ytdlp = ytdlp
        self.storage = storage or StorageService()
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
        if not task.message_id:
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
                await self._deliver_media_to_telegram(
                    bot=bot,
                    task=task,
                    file_path=file_path,
                    title=result["title"],
                    caption=caption,
                    size_bytes=size_bytes,
                )

                task.status = "completed"
                task.percent = 100.0
                await self._persist_task(task)
                await self.db.add_download(
                    user_id=task.user_id,
                    title=result["title"],
                    url=task.url,
                    site_name=result["site_name"],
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
                # Remove temporary progress message so the delivered media stands out cleanly
                if task.message_id:
                    try:
                        await bot.delete_message(chat_id=task.chat_id, message_id=task.message_id)
                    except Exception:
                        pass

                # Show clean quick-action bar right below the delivered video/audio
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

    async def _deliver_media_to_telegram(
        self,
        bot: Bot,
        task: DownloadTask,
        file_path: Path,
        title: str,
        caption: str,
        size_bytes: int,
    ) -> None:
        """Send file directly if <= 48MB. If > 48MB (or if network drops), auto-split with FFmpeg into safe <= 45MB parts."""
        # Telegram Bot API hard limit is 50MB. We use 48MB as an absolute safety threshold.
        telegram_limit_bytes = 48 * 1024 * 1024

        if size_bytes > telegram_limit_bytes:
            if not ConversionService.is_ffmpeg_available():
                raise ValueError(
                    f"حجم الملف ({format_size(size_bytes)}) أكبر من حد تيليجرام للبوتات (50MB).\n"
                    "يرجى تثبيت FFmpeg لتقسيم الملف تلقائيًا أو اختيار جودة أقل (مثل 480p أو تحميل الصوت فقط)."
                )

            if task.message_id:
                try:
                    await bot.edit_message_text(
                        chat_id=task.chat_id,
                        message_id=task.message_id,
                        text=(
                            f"✂️ <b>حجم الملف ({format_size(size_bytes)}) أكبر من حد تيليجرام (50MB).</b>\n"
                            "جاري تقسيم الفيديو تلقائيًا بأعلى جودة وإرساله كأجزاء مرتبة..."
                        ),
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

            parts = await self._split_media_file(file_path, size_bytes, target_part_mb=25)
            total_parts = len(parts)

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

            # Cleanup split part files to conserve space
            for part in parts:
                try:
                    part.unlink(missing_ok=True)
                except Exception:
                    pass
            return

        # Direct single-file upload when file is <= 48MB
        try:
            await self._send_single_file(bot, task, file_path, title, caption)
            return
        except (BadRequest, NetworkError, TimedOut, httpx.HTTPError) as exc:
            err_lower = str(exc).lower()
            is_too_big = any(k in err_lower for k in ("too big", "entity too large", "413", "file must be non-empty"))
            is_large_net_drop = size_bytes > 20 * 1024 * 1024 and (
                isinstance(exc, (NetworkError, TimedOut, httpx.HTTPError))
            )
            if not is_too_big and not is_large_net_drop:
                raise

        if not ConversionService.is_ffmpeg_available():
            raise ValueError(
                f"حجم الملف ({format_size(size_bytes)}) كبير أو الاتصال غير مستقر. "
                "ثبّت FFmpeg لتقسيم الملف تلقائيًا أو اختر جودة أقل."
            )

        parts = await self._split_media_file(file_path, size_bytes, target_part_mb=25)
        for idx, part in enumerate(parts, start=1):
            part_size = part.stat().st_size
            part_caption = f"{caption}\n🧩 <b>الجزء {idx}/{len(parts)}</b> ({format_size(part_size)})"
            await self._send_single_file(bot, task, part, f"{title} ({idx}/{len(parts)})", part_caption)

        for part in parts:
            try:
                part.unlink(missing_ok=True)
            except Exception:
                pass

    @staticmethod
    async def _send_single_file(
        bot: Bot, task: DownloadTask, fpath: Path, title: str, caption: str
    ) -> None:
        last_exc: Optional[Exception] = None
        for attempt in range(1, 4):
            try:
                with fpath.open("rb") as fh:
                    if task.mode == "audio":
                        await bot.send_audio(
                            chat_id=task.chat_id,
                            audio=fh,
                            title=truncate(title, 60),
                            caption=caption,
                            parse_mode=ParseMode.HTML,
                            read_timeout=300,
                            write_timeout=600,
                            connect_timeout=60,
                            pool_timeout=60,
                        )
                    else:
                        await bot.send_video(
                            chat_id=task.chat_id,
                            video=fh,
                            caption=caption,
                            parse_mode=ParseMode.HTML,
                            supports_streaming=True,
                            read_timeout=300,
                            write_timeout=600,
                            connect_timeout=60,
                            pool_timeout=60,
                        )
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

    @staticmethod
    async def _split_media_file(file_path: Path, size_bytes: int, target_part_mb: int = 25) -> List[Path]:
        """Split a large media file into safe <= 45MB parts using FFmpeg stream copy."""
        num_parts = max(2, int((size_bytes / (target_part_mb * 1024 * 1024)) + 1))
        dur = 600.0
        try:
            probe = await asyncio.create_subprocess_exec(
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(file_path),
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            out, _ = await probe.communicate()
            val = float(out.decode().strip())
            if val > 0:
                dur = val
        except Exception:
            pass

        seg_time = max(20, int(dur / num_parts))

        # Clean existing parts if any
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
