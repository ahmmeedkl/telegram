"""Unit tests for bilingual AI command parser."""

import pytest

from services.ai_service import AIService


@pytest.mark.asyncio
async def test_parse_arabic_playlist_and_quality_commands():
    ai = AIService()
    ai.provider = "local"

    c1 = await ai.parse_command("حمّل الفيديوهات من 3 إلى 8 بجودة 720p", has_active_playlist=True)
    assert c1.intent == "download_playlist"
    assert c1.playlist_scope == "range"
    assert c1.indices == [3, 4, 5, 6, 7, 8]
    assert c1.quality == "720"

    c2 = await ai.parse_command("حمّل أول 10 فيديوهات صوت فقط", has_active_playlist=True)
    assert c2.intent == "download_playlist"
    assert c2.playlist_scope == "first_n"
    assert c2.indices == list(range(1, 11))
    assert c2.mode == "audio"

    c3 = await ai.parse_command("حمّل الفيديو رقم 5 من القائمة", has_active_playlist=True)
    assert c3.intent == "download_playlist"
    assert c3.indices == [5]


@pytest.mark.asyncio
async def test_parse_control_and_search_commands():
    ai = AIService()
    ai.provider = "local"

    assert (await ai.parse_command("أوقف التحميل")).intent == "pause"
    assert (await ai.parse_command("استكمل التحميل")).intent == "resume"
    assert (await ai.parse_command("الغِ التحميل الحالي")).intent == "cancel"
    assert (await ai.parse_command("اعرض التحميلات اللي شغالة")).intent == "list_downloads"
    assert (await ai.parse_command("احذف الملفات المؤقتة")).intent == "cleanup_temp"

    s = await ai.parse_command("ابحث عن فيديو بعنوان تعلم بايثون")
    assert s.intent == "search"
    assert s.search_query == "تعلم بايثون"

    direct_song = await ai.parse_command("عايز أغنية تامر حسني عيش بشوقك")
    assert direct_song.intent == "search"
    assert direct_song.mode == "audio"
    assert "تامر حسني" in (direct_song.search_query or "")
