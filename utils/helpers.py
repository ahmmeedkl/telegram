"""Helper functions for URLs, formatting, Arabic normalization, and pagination."""

from __future__ import annotations

import html
import ipaddress
import re
from pathlib import Path
from typing import Any, List, Optional, Sequence, Tuple, TypeVar
from urllib.parse import urlparse

T = TypeVar("T")

_URL_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_TASHKEEL_RE = re.compile(r"[\u0617-\u061A\u064B-\u0652\u0670]")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=False)


def normalize_text(text: str) -> str:
    if not text:
        return ""
    s = text.translate(_ARABIC_DIGITS)
    s = _TASHKEEL_RE.sub("", s)
    s = s.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    s = s.replace("ى", "ي").replace("ة", "ه")
    return re.sub(r"\s+", " ", s).strip().lower()


def extract_first_url(text: str) -> Optional[str]:
    match = _URL_RE.search(text or "")
    return match.group(0).rstrip(").,") if match else None


def is_safe_public_url(url: str) -> bool:
    """Validate URL is http/https and does not target local/private network addresses."""
    if not url or len(url) > 2048:
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in ("localhost", "0.0.0.0"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            return False
    except ValueError:
        # Hostname, not raw IP; ensure it has at least one dot
        if "." not in host:
            return False
    return True


def get_dir_size_mb(path: Path) -> float:
    """Return total size of files inside path in megabytes."""
    if not path.exists():
        return 0.0
    total = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    return total / (1024 * 1024)


def sanitize_filename(name: str, max_len: int = 80) -> str:
    """Strip invalid filesystem characters safely."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name or "media"))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned[:max_len].rstrip(" .")) or "media"


def build_smart_filename(
    title: str,
    ext: str,
    quality: str = "",
    playlist_index: Optional[int] = None,
    template: str = "{index}_{title}_{quality}",
    existing_dir: Optional[Path] = None,
) -> str:
    """Generate a collision-free smart filename using user template."""
    safe_title = sanitize_filename(title)
    idx_str = f"{playlist_index:02d}" if playlist_index is not None else ""
    q_str = sanitize_filename(quality, 15) if quality else ""
    raw = template.format(
        index=idx_str,
        playlist_number=idx_str,
        title=safe_title,
        video_title=safe_title,
        quality=q_str,
    )
    stem = sanitize_filename(re.sub(r"_+", "_", raw).strip("_"))
    clean_ext = ext.lstrip(".") or "mp4"
    candidate = f"{stem}.{clean_ext}"
    if existing_dir is None:
        return candidate
    counter = 1
    while (existing_dir / candidate).exists():
        candidate = f"{stem}_{counter}.{clean_ext}"
        counter += 1
    return candidate


def format_duration(seconds: Optional[int | float]) -> str:
    if not seconds or seconds <= 0:
        return "غير متوفرة"
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_size(num_bytes: Optional[int | float]) -> str:
    if not num_bytes or num_bytes <= 0:
        return "غير معروف"
    mb = num_bytes / (1024 * 1024)
    if mb >= 1024:
        return f"{mb / 1024:.2f} GB"
    if mb >= 1:
        return f"{mb:.1f} MB"
    return f"{num_bytes / 1024:.0f} KB"


def render_progress_bar(percent: float, length: int = 10) -> str:
    clamped = max(0.0, min(100.0, percent))
    filled = round((clamped / 100.0) * length)
    return "█" * filled + "░" * (length - filled)


def paginate(items: Sequence[T], page: int, per_page: int) -> Tuple[List[T], int, int]:
    total = len(items)
    if total == 0:
        return [], 0, 1
    total_pages = (total + per_page - 1) // per_page
    safe_page = max(0, min(page, total_pages - 1))
    start = safe_page * per_page
    return list(items[start : start + per_page]), safe_page, total_pages


def truncate(text: str, max_len: int = 40) -> str:
    if not text:
        return ""
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"
