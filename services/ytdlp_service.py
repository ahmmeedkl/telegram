"""Async yt-dlp service for inspecting URLs, searching, and downloading media."""

from __future__ import annotations

import asyncio
import logging
import shutil
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import yt_dlp

from services.subtitle_service import SubtitleService
from utils.helpers import format_duration, format_size, is_safe_public_url

logger = logging.getLogger("media_bot.ytdlp")


class UnsafeURLError(Exception):
    """Raised when a URL fails security validation."""


class DownloadCancelled(Exception):
    """Raised inside yt-dlp progress hook when user cancels."""


class DownloadPaused(Exception):
    """Raised inside yt-dlp progress hook when user pauses."""


def has_ffmpeg() -> bool:
    """Check whether ffmpeg is available on PATH."""
    return shutil.which("ffmpeg") is not None


def detect_js_runtimes() -> Dict[str, Dict[str, str]]:
    """Detect available JS runtime (node/deno/bun/qjs) so yt-dlp-ejs solves YouTube challenges."""
    runtimes: Dict[str, Dict[str, str]] = {}
    for name in ("deno", "node", "bun", "qjs"):
        path = shutil.which(name)
        if path:
            runtimes[name] = {"path": path}
    return runtimes


def _build_base_ydl_opts() -> Dict[str, Any]:
    opts: Dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
    }
    runtimes = detect_js_runtimes()
    if runtimes:
        opts["js_runtimes"] = runtimes
    return opts


def _build_quality_options(formats: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Extract clean video/audio quality choices with estimated sizes when available."""
    by_height: Dict[int, int] = {}
    best_audio_size = 0

    for f in formats:
        vcodec = f.get("vcodec") or "none"
        acodec = f.get("acodec") or "none"
        size = f.get("filesize") or f.get("filesize_approx") or 0
        height = f.get("height") or 0
        if vcodec != "none" and height:
            if size > by_height.get(height, 0):
                by_height[height] = size
        elif vcodec == "none" and acodec != "none":
            if size > best_audio_size:
                best_audio_size = size

    options: List[Dict[str, str]] = [
        {"key": "best", "label": "🌟 أعلى جودة متاحة", "mode": "video"},
    ]
    for target_h in (2160, 1440, 1080, 720, 480, 360, 240, 144):
        if target_h in by_height:
            sz = by_height[target_h]
            sz_str = f" (~{format_size(sz)})" if sz else ""
            options.append(
                {
                    "key": str(target_h),
                    "label": f"🎬 {target_h}p{sz_str}",
                    "mode": "video",
                }
            )

    audio_sz_str = f" (~{format_size(best_audio_size)})" if best_audio_size else ""
    options.append(
        {"key": "audio", "label": f"🎵 صوت فقط{audio_sz_str}", "mode": "audio"}
    )
    return options


class YtDlpService:
    """Async wrapper around yt-dlp for supported public media platforms."""

    async def inspect_url(self, url: str) -> Dict[str, Any]:
        """Inspect a video or playlist URL and return structured metadata."""
        if not is_safe_public_url(url):
            raise UnsafeURLError("الرابط غير صالح أو غير مسموح به أمنيًا.")

        def _extract() -> Dict[str, Any]:
            opts = {
                **_build_base_ydl_opts(),
                "extract_flat": "in_playlist",
                "skip_download": True,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(url, download=False)

        info = await asyncio.to_thread(_extract)
        if not info:
            raise ValueError("تعذر استخراج معلومات من هذا الرابط.")

        site_name = info.get("extractor_key") or info.get("extractor") or "Web"

        # Playlist detection
        if info.get("_type") == "playlist" or "entries" in info:
            raw_entries = [e for e in (info.get("entries") or []) if e]
            entries: List[Dict[str, Any]] = []
            for idx, entry in enumerate(raw_entries, start=1):
                entry_url = entry.get("url") or entry.get("webpage_url") or ""
                if entry_url and not entry_url.startswith("http") and entry.get("id"):
                    entry_url = f"https://www.youtube.com/watch?v={entry['id']}"
                entries.append(
                    {
                        "index": idx,
                        "id": entry.get("id") or str(idx),
                        "title": entry.get("title") or f"فيديو {idx}",
                        "url": entry_url,
                        "duration": entry.get("duration") or 0,
                        "duration_str": format_duration(entry.get("duration")),
                        "uploader": entry.get("uploader") or entry.get("channel") or info.get("uploader") or "",
                    }
                )
            return {
                "kind": "playlist",
                "title": info.get("title") or "قائمة تشغيل",
                "url": url,
                "site_name": site_name,
                "uploader": info.get("uploader") or info.get("channel") or "غير محدد",
                "count": len(entries),
                "entries": entries,
            }

        # Single video
        formats = info.get("formats") or []
        return {
            "kind": "video",
            "id": info.get("id") or "",
            "title": info.get("title") or "فيديو",
            "url": info.get("webpage_url") or url,
            "site_name": site_name,
            "uploader": info.get("uploader") or info.get("channel") or "غير محدد",
            "thumbnail": info.get("thumbnail") or "",
            "duration": info.get("duration") or 0,
            "duration_str": format_duration(info.get("duration")),
            "filesize_approx": info.get("filesize") or info.get("filesize_approx") or 0,
            "quality_options": _build_quality_options(formats),
            "subtitle_langs": SubtitleService.extract_available_languages(info),
        }

    async def search_videos(self, query: str, limit: int = 6) -> List[Dict[str, Any]]:
        """Search YouTube for real videos without fabricating any results."""
        clean_q = query.strip()
        if not clean_q:
            return []

        def _search() -> Dict[str, Any]:
            opts = {
                **_build_base_ydl_opts(),
                "extract_flat": True,
                "skip_download": True,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                return ydl.extract_info(f"ytsearch{limit}:{clean_q}", download=False)

        data = await asyncio.to_thread(_search)
        results: List[Dict[str, Any]] = []
        for entry in (data or {}).get("entries") or []:
            if not entry:
                continue
            vid = entry.get("id") or ""
            vurl = entry.get("url") or entry.get("webpage_url") or ""
            if vurl and not vurl.startswith("http") and vid:
                vurl = f"https://www.youtube.com/watch?v={vid}"
            if not vurl:
                continue
            results.append(
                {
                    "id": vid,
                    "title": entry.get("title") or "فيديو",
                    "uploader": entry.get("uploader") or entry.get("channel") or "غير محدد",
                    "duration": entry.get("duration") or 0,
                    "duration_str": format_duration(entry.get("duration")),
                    "url": vurl,
                }
            )
        return results

    async def download_media(
        self,
        url: str,
        output_dir: Path,
        mode: str = "video",
        quality: str = "720",
        audio_quality: str = "192",
        max_file_mb: int = 49,
        progress_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
        cancel_flag: Optional[threading.Event] = None,
        pause_flag: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Download a single video or audio file with progress & pause/cancel hooks."""
        if not is_safe_public_url(url):
            raise UnsafeURLError("الرابط غير صالح أو غير مسموح به أمنيًا.")

        output_dir.mkdir(parents=True, exist_ok=True)
        ffmpeg_ok = has_ffmpeg()

        def _hook(d: Dict[str, Any]) -> None:
            if cancel_flag and cancel_flag.is_set():
                raise DownloadCancelled("تم إلغاء التحميل.")
            if pause_flag and pause_flag.is_set():
                raise DownloadPaused("تم إيقاف التحميل مؤقتًا.")
            if progress_cb and d.get("status") == "downloading":
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                pct = (downloaded / total * 100.0) if total > 0 else 0.0
                progress_cb(
                    {
                        "percent": pct,
                        "downloaded": downloaded,
                        "total": total,
                        "speed": d.get("speed") or 0,
                        "eta": d.get("eta") or 0,
                    }
                )

        def _run_download() -> Dict[str, Any]:
            outtmpl = str(output_dir / "%(id)s_%(autonumber)s.%(ext)s")
            opts: Dict[str, Any] = {
                **_build_base_ydl_opts(),
                "outtmpl": outtmpl,
                "noplaylist": True,
                "progress_hooks": [_hook],
                "retries": 6,
                "fragment_retries": 6,
                "continuedl": True,
                "concurrent_fragment_downloads": 2,
            }

            if mode == "audio":
                if ffmpeg_ok:
                    opts["format"] = "ba/b"
                    opts["postprocessors"] = [
                        {
                            "key": "FFmpegExtractAudio",
                            "preferredcodec": "mp3",
                            "preferredquality": audio_quality,
                        }
                    ]
                else:
                    opts["format"] = "ba[ext=m4a]/ba/b"
            else:
                if quality == "best":
                    if ffmpeg_ok:
                        opts["format"] = "bv*+ba/b"
                        opts["merge_output_format"] = "mp4"
                    else:
                        opts["format"] = "b[ext=mp4]/b/best"
                else:
                    h = int(quality) if quality.isdigit() else 720
                    if ffmpeg_ok:
                        opts["format"] = f"bv*[height<={h}]+ba/b[height<={h}]/bv*+ba/b"
                        opts["merge_output_format"] = "mp4"
                    else:
                        opts["format"] = f"b[height<={h}][ext=mp4]/b[height<={h}]/b[ext=mp4]/b/best"

            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=True)
            except yt_dlp.utils.DownloadError as exc:
                err_txt = str(exc)
                if "Requested format is not available" in err_txt:
                    logger.info("Falling back to safe yt-dlp format for %s (ffmpeg=%s)", url, ffmpeg_ok)
                    fallback_opts = dict(opts)
                    fallback_opts["format"] = "bv*+ba/b" if ffmpeg_ok else "b/best"
                    with yt_dlp.YoutubeDL(fallback_opts) as ydl:
                        info = ydl.extract_info(url, download=True)
                elif "403" in err_txt or "Forbidden" in err_txt:
                    logger.info("HTTP 403 hit for %s, retrying single-stream with fresh session", url)
                    fallback_opts = dict(opts)
                    fallback_opts["concurrent_fragment_downloads"] = 1
                    fallback_opts["extractor_args"] = {"youtube": {"player_client": ["android_vr", "web"]}}
                    with yt_dlp.YoutubeDL(fallback_opts) as ydl:
                        info = ydl.extract_info(url, download=True)
                else:
                    raise

            with yt_dlp.YoutubeDL(opts) as ydl_prep:
                filename = ydl_prep.prepare_filename(info)
            if mode == "audio" and ffmpeg_ok:
                mp3_path = Path(filename).with_suffix(".mp3")
                if mp3_path.exists():
                    filename = str(mp3_path)
            elif mode == "video" and ffmpeg_ok:
                mp4_path = Path(filename).with_suffix(".mp4")
                if mp4_path.exists():
                    filename = str(mp4_path)

            file_path = Path(filename)
            if not file_path.exists():
                # Fallback: locate most recently modified file in output_dir
                candidates = sorted(
                    output_dir.glob(f"{info.get('id', '*')}*"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                if candidates:
                    file_path = candidates[0]

            return {
                "file_path": file_path,
                "title": info.get("title") or "ملف وسائط",
                "site_name": info.get("extractor_key") or info.get("extractor") or "Web",
                "duration": info.get("duration") or 0,
                "size_bytes": file_path.stat().st_size if file_path.exists() else 0,
            }

        return await asyncio.to_thread(_run_download)
