"""Unit tests for SQLite database and settings."""

import pytest

from database import Database


@pytest.mark.asyncio
async def test_user_settings_and_download_history(tmp_path):
    db = Database(tmp_path / "media_test.db")
    await db.connect()
    try:
        user = await db.upsert_user(5001, "ahmed", "Ahmed")
        assert user["default_quality"] == "720"

        await db.update_user_setting(5001, "default_quality", "1080")
        await db.update_user_setting(5001, "auto_cleanup", 0)
        updated = await db.get_user(5001)
        assert updated is not None
        assert updated["default_quality"] == "1080"
        assert updated["auto_cleanup"] == 0

        await db.add_download(
            user_id=5001,
            title="Test Video",
            url="https://www.youtube.com/watch?v=abc",
            site_name="Youtube",
            media_type="video",
            quality="1080",
            file_size_bytes=1024 * 1024 * 12,
        )
        hist = await db.list_downloads(5001)
        assert len(hist) == 1
        assert hist[0]["title"] == "Test Video"

        await db.clear_downloads(5001)
        assert await db.list_downloads(5001) == []
    finally:
        await db.close()
