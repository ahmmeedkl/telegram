"""FFmpeg media conversion, audio extraction, compression, ZIP archiving, and safe renaming."""

from __future__ import annotations

import asyncio
import shutil
import zipfile
from pathlib import Path
from typing import List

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
