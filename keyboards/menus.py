"""Modern streamlined inline keyboards for Video, Audio, and Name Search."""

from __future__ import annotations

from typing import Any, Dict, List, Set

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from utils.helpers import truncate


def build_main_menu_keyboard(is_admin: bool = False) -> InlineKeyboardMarkup:
    """Ultra Premium interface with direct actions, dashboard, and management."""
    rows = [
        [
            InlineKeyboardButton("🎬 تحميل فيديو (بالرابط)", callback_data="prompt:video"),
            InlineKeyboardButton("🎵 تحميل صوت (بالرابط)", callback_data="prompt:audio"),
        ],
        [
            InlineKeyboardButton("🔎 اكتب اسم الفيديو أو الأغنية", callback_data="prompt:search"),
        ],
        [
            InlineKeyboardButton("📊 لوحتي", callback_data="dashboard"),
            InlineKeyboardButton("📥 الطابور", callback_data="queue:0"),
            InlineKeyboardButton("⭐ المفضلة", callback_data="fav_list:0"),
        ],
        [
            InlineKeyboardButton("🕘 السجل", callback_data="history:0"),
            InlineKeyboardButton("⚙️ الإعدادات", callback_data="settings"),
            InlineKeyboardButton("❓ مساعدة", callback_data="help"),
        ],
    ]
    if is_admin:
        rows.append([InlineKeyboardButton("🛡️ لوحة المشرف", callback_data="admin")])
    return InlineKeyboardMarkup(rows)


def build_back_home_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")]]
    )


def build_video_options_keyboard(
    quality_options: List[Dict[str, str]],
    default_quality: str = "720",
    show_all_qualities: bool = False,
) -> InlineKeyboardMarkup:
    """Show clean 2-choice Video / Audio buttons (plus optional quality picker)."""
    if not show_all_qualities:
        q_label = "أعلى جودة" if default_quality == "best" else f"{default_quality}p"
        return InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        f"🎬 تحميل فيديو ({q_label})",
                        callback_data=f"vid_dl:video:{default_quality}",
                    ),
                    InlineKeyboardButton(
                        "🎵 تحميل صوت (MP3)",
                        callback_data="vid_dl:audio:audio",
                    ),
                ],
                [
                    InlineKeyboardButton("🎚️ جودة أخرى", callback_data="vid_qualities"),
                    InlineKeyboardButton("💬 ترجمة", callback_data="sub_menu"),
                    InlineKeyboardButton("⭐ مفضلة", callback_data="fav_toggle_active"),
                ],
                [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")],
            ]
        )

    rows: List[List[InlineKeyboardButton]] = []
    pair: List[InlineKeyboardButton] = []
    for opt in quality_options:
        cb = f"vid_dl:{opt['mode']}:{opt['key']}"
        pair.append(InlineKeyboardButton(opt["label"], callback_data=cb))
        if len(pair) == 2:
            rows.append(pair)
            pair = []
    if pair:
        rows.append(pair)
    rows.append([InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def build_playlist_keyboard(
    entries: List[Dict[str, Any]],
    selected_indices: Set[int],
    page: int,
    total_pages: int,
    mode: str = "video",
    quality: str = "720",
) -> InlineKeyboardMarkup:
    rows: List[List[InlineKeyboardButton]] = []
    for e in entries:
        idx = e["index"]
        mark = "☑️" if idx in selected_indices else "⬜"
        dur = f" [{e['duration_str']}]" if e.get("duration_str") and e["duration_str"] != "غير متوفرة" else ""
        label = f"{mark} {idx}. {truncate(e['title'], 32)}{dur}"
        rows.append([InlineKeyboardButton(label, callback_data=f"pl_tog:{idx}:{page}")])

    rows.append(
        [
            InlineKeyboardButton("✅ تحديد الكل", callback_data=f"pl_all:{page}"),
            InlineKeyboardButton("❌ إلغاء التحديد", callback_data=f"pl_none:{page}"),
        ]
    )

    mode_label = "🎵 الوضع: صوت (MP3)" if mode == "audio" else f"🎬 الوضع: فيديو ({quality})"
    rows.append(
        [
            InlineKeyboardButton(mode_label, callback_data=f"pl_mode:{page}"),
            InlineKeyboardButton("⬇️ تحميل المحدد", callback_data="pl_dl_sel"),
        ]
    )
    rows.append([InlineKeyboardButton("📥 تحميل القائمة بالكامل", callback_data="pl_dl_all")])

    nav: List[InlineKeyboardButton] = []
    if page > 0:
        nav.append(InlineKeyboardButton("⬅️ السابق", callback_data=f"pl_page:{page - 1}"))
    if total_pages > 1:
        nav.append(InlineKeyboardButton(f"{page + 1}/{total_pages}", callback_data="noop"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton("التالي ➡️", callback_data=f"pl_page:{page + 1}"))
    if nav:
        rows.append(nav)

    rows.append(
        [
            InlineKeyboardButton("💾 حفظ القائمة", callback_data="pl_save"),
            InlineKeyboardButton("⭐ مفضلة", callback_data="fav_toggle_active"),
            InlineKeyboardButton("🏠 الرئيسية", callback_data="home"),
        ]
    )
    return InlineKeyboardMarkup(rows)


def build_search_results_keyboard(results: List[Dict[str, Any]]) -> InlineKeyboardMarkup:
    """Every search result offers both Video and Audio download buttons."""
    rows: List[List[InlineKeyboardButton]] = []
    for idx, item in enumerate(results):
        rows.append(
            [
                InlineKeyboardButton(
                    f"🎬 {idx + 1}. {truncate(item['title'], 24)}",
                    callback_data=f"sr_pick:{idx}:video",
                ),
                InlineKeyboardButton(
                    "🎵 صوت",
                    callback_data=f"sr_pick:{idx}:audio",
                ),
            ]
        )
    rows.append([InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")])
    return InlineKeyboardMarkup(rows)


def build_settings_keyboard(user: Dict[str, Any]) -> InlineKeyboardMarkup:
    q = user.get("default_quality", "720")
    m = "صوت" if user.get("default_mode") == "audio" else "فيديو"
    aq = user.get("audio_quality", "192")
    mx = user.get("max_file_mb", 1024)
    cc = user.get("max_concurrent", 2)
    ac = "نعم ✅" if user.get("auto_cleanup", 1) else "لا ❌"
    lfm_map = {"ask": "❓ اسألني", "compress": "🗜️ ضغط واحد", "split": "✂️ تقسيم أجزاء"}
    lfm = lfm_map.get(str(user.get("large_file_mode", "ask")), "❓ اسألني")
    rd = "مفصّل" if user.get("result_display", "detailed") == "detailed" else "مختصر"
    lang = "العربية" if user.get("language", "ar") == "ar" else "English"

    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(f"🎬 الجودة: {q}", callback_data="set_cycle:default_quality"),
                InlineKeyboardButton(f"📦 النوع: {m}", callback_data="set_cycle:default_mode"),
            ],
            [
                InlineKeyboardButton(f"🎵 جودة الصوت: {aq}k", callback_data="set_cycle:audio_quality"),
                InlineKeyboardButton(f"📏 أقصى حجم: {mx}MB", callback_data="set_cycle:max_file_mb"),
            ],
            [
                InlineKeyboardButton(f"⚡ التزامن: {cc}", callback_data="set_cycle:max_concurrent"),
                InlineKeyboardButton(f"🧹 حذف المؤقت: {ac}", callback_data="set_cycle:auto_cleanup"),
            ],
            [
                InlineKeyboardButton(f"📦 >50MB: {lfm}", callback_data="set_cycle:large_file_mode"),
            ],
            [
                InlineKeyboardButton(f"📋 العرض: {rd}", callback_data="set_cycle:result_display"),
                InlineKeyboardButton(f"🌐 اللغة: {lang}", callback_data="set_cycle:language"),
            ],
            [
                InlineKeyboardButton("🗑️ تنظيف الملفات المؤقتة الآن", callback_data="mgr:cleanup"),
            ],
            [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")],
        ]
    )
