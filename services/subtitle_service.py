"""Subtitle detection and downloading for legitimately available subtitles."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Dict, List

import yt_dlp

from utils.helpers import is_safe_public_url


class SubtitleService:
    """Detects and downloads real available subtitles (SRT/VTT) without fabricating any."""

    @staticmethod
    def extract_available_languages(info: Dict[str, Any]) -> List[str]:
        subs = info.get("subtitles") or {}
        auto_subs = info.get("automatic_captions") or {}
        langs = list(subs.keys())
        for k in auto_subs.keys():
            if k not in langs and k in ("ar", "en", "fr", "es", "de"):
                langs.append(k)
        return langs[:10]

    async def download_subtitle(
        self, url: str, output_dir: Path, lang: str = "ar", sub_format: str = "srt"
    ) -> List[Path]:
        if not is_safe_public_url(url):
            return []
        output_dir.mkdir(parents=True, exist_ok=True)

        def _dl() -> List[Path]:
            opts = {
                "quiet": True,
                "no_warnings": True,
                "skip_download": True,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": [lang],
                "subtitlesformat": f"{sub_format}/vtt/best",
                "outtmpl": str(output_dir / "%(id)s.%(ext)s"),
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.extract_info(url, download=True)
            return sorted(
                [p for p in output_dir.glob("*") if p.suffix.lower() in (".srt", ".vtt")]
            )

        return await asyncio.to_thread(_dl)
