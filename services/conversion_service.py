"""FFmpeg media conversion, audio extraction, compression, ZIP archiving, and safe renaming."""

from __future__ import annotations

import asyncio
import json
import shutil
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from utils.helpers import sanitize_filename

SUPPORTED_VIDEO_FORMATS = ("mp4", "mkv", "webm")
SUPPORTED_AUDIO_FORMATS = ("mp3", "m4a", "wav", "aac", "flac", "ogg")


class ConversionError(Exception):
    """Raised when conversion or FFmpeg execution fails."""


class ConversionService:
    """Safe async wrapper for FFmpeg conversions and file packaging."""

    @staticmethod
    def is_ffmpeg_available() -> bool:
        return shutil.which("ffmpeg") is not None

    async def convert_media(
        self,
        input_path: Path,
        target_format: str,
        audio_bitrate: str = "192k",
    ) -> Path:
        fmt = target_format.lower().lstrip(".")
        if fmt not in SUPPORTED_VIDEO_FORMATS + SUPPORTED_AUDIO_FORMATS:
            raise ConversionError(f"الصيغة '{fmt}' غير مدعومة.")
        if not input_path.exists():
            raise ConversionError("الملف الأصلي غير موجود.")
        if not self.is_ffmpeg_available():
            raise ConversionError("أداة FFmpeg غير مثبتة على الخادم.")

        output_path = input_path.with_suffix(f".{fmt}")
        if output_path == input_path:
            output_path = input_path.with_name(f"{input_path.stem}_converted.{fmt}")

        cmd: List[str] = ["ffmpeg", "-y", "-i", str(input_path)]
        if fmt in SUPPORTED_AUDIO_FORMATS:
            cmd.extend(["-vn", "-b:a", audio_bitrate])
        else:
            cmd.extend(["-c:v", "copy", "-c:a", "aac"] if fmt == "mp4" else [])
        cmd.append(str(output_path))

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0 or not output_path.exists():
            raise ConversionError(f"فشل التحويل إلى {fmt}: {stderr.decode(errors='ignore')[:180]}")
        return output_path

    async def compress_video(self, input_path: Path, crf: int = 28) -> Path:
        if not input_path.exists():
            raise ConversionError("الملف غير موجود.")
        if not self.is_ffmpeg_available():
            raise ConversionError("أداة FFmpeg غير مثبتة على الخادم.")

        output_path = input_path.with_name(f"{input_path.stem}_compressed.mp4")
        cmd = [
            "ffmpeg", "-y", "-i", str(input_path),
            "-vcodec", "libx264", "-crf", str(crf), "-preset", "veryfast",
            "-acodec", "aac", "-b:a", "128k",
            str(output_path),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0 or not output_path.exists():
            raise ConversionError(f"فشل ضغط الفيديو: {stderr.decode(errors='ignore')[:180]}")
        return output_path

    @staticmethod
    async def probe_media(input_path: Path) -> Dict[str, Any]:
        """Probe duration, width, and height via ffprobe."""
        defaults: Dict[str, Any] = {"duration": 0.0, "width": 0, "height": 0}
        if not input_path.exists() or shutil.which("ffprobe") is None:
            return defaults
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration:stream=width,height,codec_type",
                "-of",
                "json",
                str(input_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            out, _ = await proc.communicate()
            data = json.loads(out.decode(errors="ignore") or "{}")
            dur = float((data.get("format") or {}).get("duration") or 0.0)
            w, h = 0, 0
            for st in data.get("streams") or []:
                if st.get("codec_type") == "video":
                    w = int(st.get("width") or 0)
                    h = int(st.get("height") or 0)
                    break
            return {"duration": max(0.0, dur), "width": w, "height": h}
        except Exception:
            return defaults

    @staticmethod
    async def extract_thumbnail(input_path: Path) -> Optional[Path]:
        """Extract a single JPEG preview frame cleanly even for short clips."""
        if not input_path.exists() or not ConversionService.is_ffmpeg_available():
            return None
        meta = await ConversionService.probe_media(input_path)
        seek_sec = "00:00:03" if meta["duration"] >= 5.0 else "00:00:00"
        thumb_path = input_path.with_name(f"{input_path.stem}_thumb.jpg")
        try:
            proc = await asyncio.create_subprocess_exec(
                "ffmpeg",
                "-y",
                "-ss",
                seek_sec,
                "-i",
                str(input_path),
                "-frames:v",
                "1",
                "-vf",
                "scale=320:-2",
                str(thumb_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()
            return thumb_path if thumb_path.exists() and thumb_path.stat().st_size > 0 else None
        except Exception:
            return None

    @staticmethod
    def plan_target_bitrate(duration_sec: float, target_mb: float = 44.0) -> Dict[str, Any]:
        """Compute safe H.264/AAC encoding parameters to fit inside target_mb."""
        dur = max(10.0, duration_sec or 600.0)
        total_kbps = int((target_mb * 1024 * 1024 * 8) / dur / 1000)

        if total_kbps >= 360:
            audio_kbps = 64
            channels = 2
            height = 480
            fps = 0  # keep source fps
            note = "جودة جيدة جدًا (480p)"
        elif total_kbps >= 150:
            audio_kbps = 48
            channels = 2
            height = 360
            fps = 24
            note = "جودة متوسطة واضحة (360p)"
        elif total_kbps >= 75:
            audio_kbps = 32
            channels = 1
            height = 360
            fps = 12
            note = "جودة اقتصادية (360p)"
        else:
            audio_kbps = 24
            channels = 1
            height = 360
            fps = 6
            note = "ضغط فائق للمدة الطويلة (جودة منخفضة)"

        video_kbps = max(18, total_kbps - audio_kbps - 4)
        return {
            "total_kbps": total_kbps,
            "video_kbps": video_kbps,
            "audio_kbps": audio_kbps,
            "channels": channels,
            "height": height,
            "fps": fps,
            "quality_note": note,
        }

    async def compress_to_target_mb(
        self, input_path: Path, target_mb: float = 44.0, max_allowed_mb: float = 48.0
    ) -> Path:
        """Compress a large video into a single complete MP4 fitting strictly under Telegram's 50MB cap."""
        if not input_path.exists():
            raise ConversionError("الملف غير موجود.")
        if not self.is_ffmpeg_available():
            raise ConversionError("أداة FFmpeg غير مثبتة على الخادم.")

        meta = await self.probe_media(input_path)
        duration = meta["duration"] or 600.0
        plan = self.plan_target_bitrate(duration, target_mb=target_mb)
        output_path = input_path.with_name(f"{input_path.stem}_full_compressed.mp4")

        vf_parts = [f"scale=-2:{plan['height']}"]
        if plan["fps"] > 0:
            vf_parts.append(f"fps={plan['fps']}")
        vf = ",".join(vf_parts)

        vkbps = plan["video_kbps"]
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            str(input_path),
            "-vf",
            vf,
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-b:v",
            f"{vkbps}k",
            "-maxrate",
            f"{int(vkbps * 1.15)}k",
            "-bufsize",
            f"{vkbps * 2}k",
            "-movflags",
            "+faststart",
            "-c:a",
            "aac",
            "-ac",
            str(plan["channels"]),
            "-b:a",
            f"{plan['audio_kbps']}k",
            str(output_path),
        ]
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0 or not output_path.exists():
            raise ConversionError(f"فشل ضغط الفيديو: {stderr.decode(errors='ignore')[:180]}")

        max_bytes = int(max_allowed_mb * 1024 * 1024)
        if output_path.stat().st_size > max_bytes:
            # Second safety pass targeting tighter 36MB margin
            tight_plan = self.plan_target_bitrate(duration, target_mb=36.0)
            tight_vf = f"scale=-2:240,fps={max(4, tight_plan['fps'] or 10)}"
            cmd_tight = [
                "ffmpeg",
                "-y",
                "-i",
                str(input_path),
                "-vf",
                tight_vf,
                "-c:v",
                "libx264",
                "-preset",
                "veryfast",
                "-b:v",
                f"{tight_plan['video_kbps']}k",
                "-maxrate",
                f"{tight_plan['video_kbps']}k",
                "-bufsize",
                f"{tight_plan['video_kbps'] * 2}k",
                "-movflags",
                "+faststart",
                "-c:a",
                "aac",
                "-ac",
                "1",
                "-b:a",
                "20k",
                str(output_path),
            ]
            proc2 = await asyncio.create_subprocess_exec(
                *cmd_tight,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc2.communicate()
            if not output_path.exists() or output_path.stat().st_size > max_bytes:
                raise ConversionError("تعذر ضغط هذا الفيديو الطويل لأقل من 48MB بدون تلف الجودة.")
        return output_path

    async def create_zip(self, files: List[Path], zip_path: Path) -> Path:
        existing = [f for f in files if f.exists() and f.is_file()]
        if not existing:
            raise ConversionError("لا توجد ملفات متاحة للضغط في أرشيف ZIP.")

        def _zip() -> Path:
            zip_path.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for f in existing:
                    zf.write(f, arcname=f.name)
            return zip_path

        return await asyncio.to_thread(_zip)

    @staticmethod
    def rename_file(input_path: Path, new_title: str) -> Path:
        if not input_path.exists():
            raise ConversionError("الملف غير موجود.")
        safe = sanitize_filename(new_title)
        target = input_path.with_name(f"{safe}{input_path.suffix}")
        if target == input_path:
            return input_path
        input_path.rename(target)
        return target
