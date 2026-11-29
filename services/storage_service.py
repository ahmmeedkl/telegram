"""Storage monitoring, disk space checks, and per-user quota management."""

from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Dict

from config import config
from utils.helpers import get_dir_size_mb


class StorageService:
    """Monitors disk space, user quotas, and temporary directory cleanup."""

    def __init__(self, base_dir: Path | None = None) -> None:
        self.base_dir = base_dir or config.downloads_dir
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def get_disk_stats(self) -> Dict[str, float]:
        usage = shutil.disk_usage(str(self.base_dir))
        return {
            "total_gb": round(usage.total / (1024 ** 3), 2),
            "used_gb": round(usage.used / (1024 ** 3), 2),
            "free_gb": round(usage.free / (1024 ** 3), 2),
            "bot_used_mb": round(get_dir_size_mb(self.base_dir), 2),
        }

    def get_user_usage_mb(self, user_id: int) -> float:
        return round(get_dir_size_mb(self.base_dir / str(user_id)), 2)

    def has_space_for_download(self, user_id: int, user_limit_mb: int = 500) -> tuple[bool, str]:
        disk = self.get_disk_stats()
        if disk["free_gb"] < 0.2:
            return False, "مساحة القرص على الخادم منخفضة جدًا."
        if disk["bot_used_mb"] >= config.max_storage_mb:
            return False, "تم الوصول إلى الحد الأقصى للتخزين المؤقت على الخادم."
        if self.get_user_usage_mb(user_id) >= user_limit_mb:
            return False, f"تجاوزت حد التخزين المخصص لك ({user_limit_mb} MB). نظف الملفات المؤقتة أولًا."
        return True, ""

    def cleanup_user_temp(self, user_id: int) -> int:
        user_root = self.base_dir / str(user_id)
        if not user_root.exists():
            return 0
        count = sum(1 for f in user_root.rglob("*") if f.is_file())
        shutil.rmtree(user_root, ignore_errors=True)
        return count

    def cleanup_expired_files(self, max_age_hours: int = 24) -> int:
        if not self.base_dir.exists():
            return 0
        cutoff = time.time() - (max_age_hours * 3600)
        removed = 0
        for f in self.base_dir.rglob("*"):
            if f.is_file() and f.stat().st_mtime < cutoff:
                try:
                    f.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed
