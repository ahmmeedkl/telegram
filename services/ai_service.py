"""Swappable bilingual (Arabic/English) AI command interpreter with conversation context."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional

import httpx

from config import config
from utils.helpers import extract_first_url, normalize_text

logger = logging.getLogger("media_bot.ai")

_ORDINALS: Dict[str, int] = {
    "الاول": 1, "الأول": 1, "اول": 1, "first": 1,
    "الثاني": 2, "التاني": 2, "second": 2,
    "الثالث": 3, "التالت": 3, "third": 3,
    "الرابع": 4, "fourth": 4,
    "الخامس": 5, "fifth": 5,
    "السادس": 6, "sixth": 6,
    "السابع": 7, "seventh": 7,
    "الثامن": 8, "eighth": 8,
    "التاسع": 9, "ninth": 9,
    "العاشر": 10, "tenth": 10,
}


@dataclass
class ParsedCommand:
    """Structured intent parsed from natural-language user input."""

    intent: str  # download_video | download_audio | download_playlist | search | pause | resume | cancel | list_downloads | cleanup_temp | clarify
    url: Optional[str] = None
    mode: str = "video"  # video | audio
    quality: str = "720"  # best | 1080 | 720 | 480 | 360
    playlist_scope: Optional[str] = None  # all | single | range | first_n | by_title
    indices: Optional[List[int]] = None
    search_query: Optional[str] = None
    clarifying_question: Optional[str] = None
    provider_used: str = "local"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class AIService:
    """Interprets Arabic & English commands using configurable AI API or local NLP."""

    def __init__(self) -> None:
        self.provider = config.ai_provider
        self.api_key = config.ai_api_key
        self.model = config.ai_model
        self.base_url = config.ai_base_url

    async def parse_command(
        self,
        text: str,
        has_active_url: bool = False,
        has_active_playlist: bool = False,
        playlist_count: int = 0,
    ) -> ParsedCommand:
        if (
            self.provider != "local"
            and self.api_key
            and self.api_key != "your_ai_api_key_here"
        ):
            try:
                parsed = await self._call_ai(
                    text, has_active_url, has_active_playlist, playlist_count
                )
                if parsed is not None:
                    return parsed
            except Exception as exc:
                logger.warning("AI provider '%s' failed, using local fallback: %s", self.provider, exc)

        return self._local_parse(text, has_active_url, has_active_playlist, playlist_count)

    async def _call_ai(
        self,
        text: str,
        has_active_url: bool,
        has_active_playlist: bool,
        playlist_count: int,
    ) -> Optional[ParsedCommand]:
        system_prompt = (
            "You are a bilingual (Arabic/English) command parser for a Telegram video/audio downloader bot.\n"
            f"Context: has_active_url={has_active_url}, has_active_playlist={has_active_playlist}, playlist_count={playlist_count}.\n"
            "Return ONLY a JSON object with keys:\n"
            '{"intent": "download_video|download_audio|download_playlist|search|pause|resume|cancel|list_downloads|cleanup_temp|clarify", '
            '"url": string_or_null, "mode": "video|audio", "quality": "best|1080|720|480|360", '
            '"playlist_scope": "all|single|range|first_n|by_title|null", "indices": [ints]_or_null, '
            '"search_query": string_or_null, "clarifying_question": string_or_null}'
        )

        if self.provider == "gemini":
            raw = await self._call_gemini(system_prompt, text)
        else:
            raw = await self._call_openai_compatible(system_prompt, text)

        m = re.search(r"\{[\s\S]*\}", raw.strip())
        if not m:
            return None
        data = json.loads(m.group(0))
        return ParsedCommand(
            intent=data.get("intent", "clarify"),
            url=data.get("url"),
            mode=data.get("mode", "video"),
            quality=str(data.get("quality", "720")),
            playlist_scope=data.get("playlist_scope"),
            indices=data.get("indices"),
            search_query=data.get("search_query"),
            clarifying_question=data.get("clarifying_question"),
            provider_used=self.provider,
        )

    async def _call_gemini(self, system_prompt: str, user_text: str) -> str:
        model = self.model or "gemini-2.5-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.api_key}"
        payload = {
            "system_instruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_text}]}],
            "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
        }
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
        return data.get("candidates", [{}])[0].get("content", {}).get("parts", [{}])[0].get("text", "")

    async def _call_openai_compatible(self, system_prompt: str, user_text: str) -> str:
        base_map = {
            "openai": "https://api.openai.com/v1",
            "groq": "https://api.groq.com/openai/v1",
            "openrouter": "https://openrouter.ai/api/v1",
        }
        base = (self.base_url or base_map.get(self.provider, "https://api.openai.com/v1")).rstrip("/")
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(
                f"{base}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model or "gpt-4o-mini",
                    "temperature": 0.1,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_text},
                    ],
                },
            )
            resp.raise_for_status()
            data = resp.json()
        return data.get("choices", [{}])[0].get("message", {}).get("content", "")

    def _local_parse(
        self,
        text: str,
        has_active_url: bool,
        has_active_playlist: bool,
        playlist_count: int,
    ) -> ParsedCommand:
        norm = normalize_text(text)
        url = extract_first_url(text)

        # 1. Control / Manager / Dashboard commands
        if any(k in norm for k in ("اوقف التحميل", "وقف التحميل", "pause")):
            return ParsedCommand(intent="pause")
        if any(k in norm for k in ("استكمل", "استئناف", "كمل التحميل", "resume")):
            return ParsedCommand(intent="resume")
        if any(k in norm for k in ("الغ", "الغي", "cancel")):
            return ParsedCommand(intent="cancel")
        if any(k in norm for k in ("التحميلات اللي شغاله", "التحميلات الحالية", "active downloads", "show my active downloads", "show downloads")):
            return ParsedCommand(intent="list_downloads")
        if any(k in norm for k in ("سجل التحميلات", "download history", "show my download history")):
            return ParsedCommand(intent="history")
        if any(k in norm for k in ("المفضلة", "المفضله", "favorites")):
            return ParsedCommand(intent="favorites")
        if any(k in norm for k in ("احذف الملفات المؤقته", "مسح المؤقت", "الملفات المؤقته", "clean temporary", "cleanup", "clear temp")):
            return ParsedCommand(intent="cleanup_temp")
        if any(k in norm for k in ("حول", "تحويل", "convert")) and any(f in norm for f in ("mp3", "m4a", "wav", "mp4", "mkv", "aac", "flac", "ogg")):
            fmt_m = re.search(r"\b(mp3|m4a|wav|mp4|mkv|webm|aac|flac|ogg)\b", norm)
            return ParsedCommand(intent="convert", search_query=fmt_m.group(1) if fmt_m else "mp3")
        if any(k in norm for k in ("اعد تسميه", "تسمية", "rename")):
            return ParsedCommand(intent="rename")
        if any(k in norm for k in ("اضغط", "ضغط", "compress")):
            return ParsedCommand(intent="compress")
        if any(k in norm for k in ("الفيديو التالي", "next video")):
            return ParsedCommand(intent="next_video")

        # 2. Mode & Quality extraction
        mode = "audio" if any(k in norm for k in ("صوت", "mp3", "اغنيه", "أغنية", "audio")) else "video"
        quality = "720"
        if any(k in norm for k in ("اعلي جوده", "أعلى جودة", "best quality", "highest")):
            quality = "best"
        else:
            q_match = re.search(r"\b(1080|720|480|360)p?\b", norm)
            if q_match:
                quality = q_match.group(1)

        # 3. Playlist ranges / indices
        # Range: من 3 إلى 8 / from 3 to 8
        range_m = re.search(r"(?:من|from)\s+(\d+)\s+(?:الي|إلى|ل|to|-)\s+(\d+)", norm)
        if range_m:
            s, e = int(range_m.group(1)), int(range_m.group(2))
            if s <= e:
                return ParsedCommand(
                    intent="download_playlist",
                    url=url,
                    mode=mode,
                    quality=quality,
                    playlist_scope="range",
                    indices=list(range(s, e + 1)),
                )

        # Except N: everything except video 5 / الكل ما عدا 5
        exc_m = re.search(r"(?:except|ما عدا|عدا)\s+(?:فيديو|video|#)?\s*(\d+)", norm)
        if exc_m and playlist_count > 0:
            skip = int(exc_m.group(1))
            return ParsedCommand(
                intent="download_playlist",
                url=url,
                mode=mode,
                quality=quality,
                playlist_scope="range",
                indices=[i for i in range(1, playlist_count + 1) if i != skip],
            )

        # Last N: last 10 videos / آخر 10 فيديوهات
        last_m = re.search(r"(?:اخر|آخر|last)\s+(\d+)", norm)
        if last_m and playlist_count > 0:
            n = int(last_m.group(1))
            start_i = max(1, playlist_count - n + 1)
            return ParsedCommand(
                intent="download_playlist",
                url=url,
                mode=mode,
                quality=quality,
                playlist_scope="range",
                indices=list(range(start_i, playlist_count + 1)),
            )

        # Comma/and separated numbers: 4, 8, and 12
        multi_nums = re.findall(r"\b(\d+)\b", norm)
        if len(multi_nums) >= 2 and any(k in norm for k in ("فيديو", "videos", "playlist", "القائمه", "و", ",")):
            return ParsedCommand(
                intent="download_playlist",
                url=url,
                mode=mode,
                quality=quality,
                playlist_scope="range",
                indices=[int(x) for x in multi_nums],
            )

        # First N: أول 10 فيديوهات / first 10
        first_m = re.search(r"(?:اول|أول|first)\s+(\d+)", norm)
        if first_m:
            n = int(first_m.group(1))
            return ParsedCommand(
                intent="download_playlist",
                url=url,
                mode=mode,
                quality=quality,
                playlist_scope="first_n",
                indices=list(range(1, n + 1)),
            )

        # Full playlist: القائمة بالكامل / playlist بالكامل
        if any(k in norm for k in ("بالكامل", "كل القائمة", "full playlist", "entire playlist", "all videos")):
            return ParsedCommand(
                intent="download_playlist",
                url=url,
                mode=mode,
                quality=quality,
                playlist_scope="all",
            )

        # Specific video number: رقم 5 / الفيديو الثالث
        num_m = re.search(r"(?:رقم|فيديو|video|#)\s*(\d+)", norm)
        if num_m:
            idx = int(num_m.group(1))
            return ParsedCommand(
                intent="download_playlist",
                url=url,
                mode=mode,
                quality=quality,
                playlist_scope="single",
                indices=[idx],
            )
        for word, idx in _ORDINALS.items():
            if normalize_text(word) in norm and any(k in norm for k in ("فيديو", "القائمه", "playlist", "video")):
                return ParsedCommand(
                    intent="download_playlist",
                    url=url,
                    mode=mode,
                    quality=quality,
                    playlist_scope="single",
                    indices=[idx],
                )

        # 4. Search command: explicit ("ابحث عن ...") OR direct song/video name
        search_m = re.search(r"(?:ابحث عن|بحث عن|دور علي|search for|search)\s+(.+)", text.strip(), re.IGNORECASE)
        if search_m:
            q = search_m.group(1).strip()
            for prefix in ("فيديو بعنوان", "فيديو", "اغنية", "أغنية", "video titled", "video", "song"):
                if normalize_text(q).startswith(normalize_text(prefix)):
                    q = q[len(prefix):].strip()
            return ParsedCommand(intent="search", search_query=q, mode=mode, quality=quality)

        # 5. Download by song/video title from previously sent link
        name_m = re.search(r"(?:باسم|بعنوان|اللي اسمه|titled)\s+([^\n]+?)(?:\s+من\s+|$)", text.strip())
        if name_m and (has_active_playlist or url):
            return ParsedCommand(
                intent="download_playlist" if has_active_playlist else "search",
                url=url,
                mode=mode,
                quality=quality,
                playlist_scope="by_title",
                search_query=name_m.group(1).strip(),
            )

        # 6. Generic download command on active URL / playlist
        if url or (
            (has_active_url or has_active_playlist)
            and any(k in norm for k in ("حمل ده", "الفيديو ده", "الصوت فقط", "download this", "audio only", "بجوده", "اعلي جوده"))
        ):
            return ParsedCommand(
                intent="download_audio" if mode == "audio" else "download_video",
                url=url,
                mode=mode,
                quality=quality,
            )

        # 7. Direct song/video name (without needing "ابحث عن")
        clean_q = text.strip()
        for prefix in ("عايز اسمع", "عايز اشوف", "عايز", "محتاج", "هاتلي", "هات", "حمل", "نزل", "download"):
            if normalize_text(clean_q).startswith(normalize_text(prefix) + " "):
                clean_q = clean_q.split(" ", 1)[1].strip()
        for prefix in ("فيديو", "اغنية", "أغنية", "تراك", "مقطع", "song", "video"):
            if normalize_text(clean_q).startswith(normalize_text(prefix) + " "):
                clean_q = clean_q.split(" ", 1)[1].strip()

        if len(clean_q) >= 2 and not url:
            return ParsedCommand(
                intent="search",
                search_query=clean_q,
                mode=mode,
                quality=quality,
            )

        # 8. Ambiguous
        return ParsedCommand(
            intent="clarify",
            clarifying_question="أرسل رابط الفيديو أو اكتب اسم الفيديو/الأغنية الذي تبحث عنه.",
        )
