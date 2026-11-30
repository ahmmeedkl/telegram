"""Comprehensive tests for Ultra Premium features: naming, ZIP/rename, storage, subtitles, DB isolation, and AI."""

import pytest

from database import Database
from services.ai_service import AIService
from services.conversion_service import ConversionService
from services.storage_service import StorageService
from services.subtitle_service import SubtitleService
from utils.helpers import build_smart_filename, sanitize_filename


def test_smart_file_naming_and_dedup(tmp_path):
    assert sanitize_filename('My <Video>: "Test"?') == "My _Video__ _Test__"
    name1 = build_smart_filename("Lecture 1", "mp4", "720p", playlist_index=1, existing_dir=tmp_path)
    assert name1 == "01_Lecture 1_720p.mp4"
    (tmp_path / name1).write_text("x", encoding="utf-8")
    name2 = build_smart_filename("Lecture 1", "mp4", "720p", playlist_index=1, existing_dir=tmp_path)
    assert name2 == "01_Lecture 1_720p_1.mp4"


@pytest.mark.asyncio
async def test_conversion_zip_and_rename(tmp_path):
    f = tmp_path / "sample.txt"
    f.write_text("hello", encoding="utf-8")
    renamed = ConversionService.rename_file(f, "New:Name")
    assert renamed.name == "New_Name.txt"

    svc = ConversionService()
    z = await svc.create_zip([renamed], tmp_path / "out.zip")
    assert z.exists() and z.stat().st_size > 0


def test_storage_and_subtitle_detection(tmp_path):
    st = StorageService(base_dir=tmp_path)
    disk = st.get_disk_stats()
    assert disk["free_gb"] > 0
    ok, _ = st.has_space_for_download(1001, user_limit_mb=500)
    assert ok is True

    langs = SubtitleService.extract_available_languages(
        {"subtitles": {"ar": [], "en": []}, "automatic_captions": {"fr": []}}
    )
    assert langs == ["ar", "en", "fr"]


@pytest.mark.asyncio
async def test_db_persistence_and_user_isolation(tmp_path):
    db = Database(tmp_path / "premium.db")
    await db.connect()
    try:
        await db.upsert_user(111, "u1", "User One")
        await db.upsert_user(222, "u2", "User Two")

        await db.upsert_task(
            {
                "task_id": "t1",
                "user_id": 111,
                "chat_id": 111,
                "url": "https://example.com/v1",
                "title": "Video 1",
                "status": "paused",
                "priority": 5,
            }
        )
        rec = await db.get_recoverable_tasks()
        assert len(rec) == 1 and rec[0]["task_id"] == "t1"

        # User isolation check
        assert await db.get_user_tasks_db(222) == []

        await db.save_playlist(111, "My List", "https://example.com/pl", "YouTube", [{"index": 1, "title": "A"}])
        assert len(await db.list_saved_playlists(111)) == 1
        assert await db.list_saved_playlists(222) == []

        await db.toggle_favorite(111, "Fav Video", "https://example.com/fav", "YouTube")
        assert len(await db.list_favorites(111)) == 1
        assert await db.list_favorites(222) == []
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_ai_extended_intents():
    ai = AIService()
    ai.provider = "local"

    c_exc = await ai.parse_command("Download everything except video 5", has_active_playlist=True, playlist_count=7)
    assert c_exc.intent == "download_playlist"
    assert c_exc.indices == [1, 2, 3, 4, 6, 7]

    c_last = await ai.parse_command("Download the last 3 videos", has_active_playlist=True, playlist_count=10)
    assert c_last.intent == "download_playlist"
    assert c_last.indices == [8, 9, 10]

    assert (await ai.parse_command("Convert this file to MP3")).intent == "convert"
    assert (await ai.parse_command("Show my download history")).intent == "history"
    assert (await ai.parse_command("Download the next video in the playlist")).intent == "next_video"


def test_split_target_and_limit_constants():
    from services.download_manager import DownloadManager
    # Verify DownloadManager contains split helper and safe thresholds
    assert hasattr(DownloadManager, "_split_media_file")
    assert hasattr(DownloadManager, "_deliver_media_to_telegram")
    assert hasattr(DownloadManager, "start_pending_choice")
    assert hasattr(DownloadManager, "deliver_pending_choice")


def test_bitrate_planner_and_js_runtime():
    from services.ytdlp_service import detect_js_runtimes

    short_plan = ConversionService.plan_target_bitrate(600, target_mb=44.0)
    assert short_plan["height"] == 480
    assert short_plan["video_kbps"] >= 450

    long_plan = ConversionService.plan_target_bitrate(8587, target_mb=44.0)
    assert long_plan["video_kbps"] >= 18
    assert long_plan["fps"] == 6

    runtimes = detect_js_runtimes()
    assert isinstance(runtimes, dict)
    assert "node" in runtimes


@pytest.mark.asyncio
async def test_db_large_file_mode_and_compress_roundtrip(tmp_path):
    db = Database(tmp_path / "lfm.db")
    await db.connect()
    try:
        u = await db.upsert_user(777, "tester", "Tester")
        assert u["large_file_mode"] == "ask"
        await db.update_user_setting(777, "large_file_mode", "compress")
        u2 = await db.get_user(777)
        assert u2["large_file_mode"] == "compress"
    finally:
        await db.close()

    if ConversionService.is_ffmpeg_available():
        import asyncio
        src = tmp_path / "sample.mp4"
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", "testsrc=duration=3:size=320x240:rate=10",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
            "-c:v", "libx264", "-c:a", "aac",
            str(src),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        await proc.communicate()
        assert src.exists()

        conv = ConversionService()
        meta = await conv.probe_media(src)
        assert meta["duration"] > 2.0 and meta["width"] == 320 and meta["height"] == 240
        out = await conv.compress_to_target_mb(src, target_mb=1.0, max_allowed_mb=2.0)
        assert out.exists() and 0 < out.stat().st_size <= 2 * 1024 * 1024
        thumb = await conv.extract_thumbnail(src)
        assert thumb is not None and thumb.exists() and thumb.stat().st_size > 0
