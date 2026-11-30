"""Download manager overview, history, temp cleanup, and user settings handlers."""

from __future__ import annotations

from typing import Any, Dict, List

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from config import config
from handlers import ensure_user, get_services
from keyboards.menus import build_back_home_keyboard, build_settings_keyboard
from utils.helpers import esc, format_size, paginate, truncate

_SETTING_CYCLES: Dict[str, List[Any]] = {
    "default_quality": ["best", "1080", "720", "480", "360"],
    "default_mode": ["video", "audio"],
    "audio_quality": ["320", "192", "128"],
    "max_file_mb": [1024, 500, 200, 49],
    "max_concurrent": [1, 2, 3],
    "auto_cleanup": [1, 0],
    "large_file_mode": ["ask", "compress", "split"],
    "result_display": ["detailed", "compact"],
    "language": ["ar", "en"],
}


async def manager_overview_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()

    _, _, manager, _ = get_services(context)
    action = query.data.split(":")[1]
    user_id = update.effective_user.id  # type: ignore[union-attr]

    if action == "cleanup":
        removed = manager.cleanup_user_temp(user_id)
        await query.edit_message_text(
            f"🧹 تم تنظيف الملفات المؤقتة ({removed} ملف).",
            reply_markup=build_back_home_keyboard(),
        )
        return

    tasks = manager.get_user_tasks(user_id)
    active = [t for t in tasks if t.status in ("queued", "downloading", "paused")]
    completed = [t for t in tasks if t.status == "completed"]
    failed = [t for t in tasks if t.status == "failed"]

    lines = [
        "📥 <b>مركز إدارة التحميلات</b>",
        "━━━━━━━━━━━━━━━━━━━━",
        f"⚡ قيد التشغيل / متوقفة: <b>{len(active)}</b>",
        f"✅ مكتملة: <b>{len(completed)}</b>   •   ❌ فاشلة: <b>{len(failed)}</b>\n",
    ]
    rows: List[List[InlineKeyboardButton]] = []
    for t in active[:5]:
        lines.append(f"▶️ {esc(truncate(t.title, 35))} — {t.status} ({t.percent:.1f}%)")
        if t.status == "paused":
            rows.append([
                InlineKeyboardButton(f"▶️ استئناف {truncate(t.title, 18)}", callback_data=f"dl_resume:{t.task_id}"),
                InlineKeyboardButton("🛑 إلغاء", callback_data=f"dl_cancel:{t.task_id}"),
            ])
        else:
            rows.append([
                InlineKeyboardButton(f"⏸️ إيقاف {truncate(t.title, 18)}", callback_data=f"dl_pause:{t.task_id}"),
                InlineKeyboardButton("🛑 إلغاء", callback_data=f"dl_cancel:{t.task_id}"),
            ])

    for t in failed[:3]:
        rows.append([
            InlineKeyboardButton(f"🔄 إعادة: {truncate(t.title, 25)}", callback_data=f"dl_retry:{t.task_id}")
        ])

    rows.append([InlineKeyboardButton("🧹 حذف الملفات المؤقتة", callback_data="mgr:cleanup")])
    rows.append([InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")])

    await query.edit_message_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def history_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()

    db, _, _, _ = get_services(context)
    user_id = update.effective_user.id  # type: ignore[union-attr]

    if query.data == "history_clear":
        await db.clear_downloads(user_id)
        await query.edit_message_text("🗑️ تم مسح سجل التحميلات.", reply_markup=build_back_home_keyboard())
        return

    page = int(query.data.split(":")[1])
    items = await db.list_downloads(user_id, limit=50)
    if not items:
        await query.edit_message_text(
            "🕘 <b>سجل التحميلات</b>\n\nلا توجد تحميلات مسجلة بعد.",
            parse_mode=ParseMode.HTML,
            reply_markup=build_back_home_keyboard(),
        )
        return

    page_items, safe_page, total_pages = paginate(items, page, config.items_per_page)
    lines = [
        f"🕘 <b>سجل التحميلات ({len(items)})</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for it in page_items:
        icon = "✅" if it["status"] == "completed" else "❌"
        mtype = "🎵" if it["media_type"] == "audio" else "🎬"
        sz = format_size(it["file_size_bytes"])
        lines.append(f"{icon} {mtype} <b>{esc(truncate(it['title'], 38))}</b>   •   📦 {sz}")

    rows: List[List[InlineKeyboardButton]] = []
    nav: List[InlineKeyboardButton] = []
    if safe_page > 0:
        nav.append(InlineKeyboardButton("⬅️", callback_data=f"history:{safe_page - 1}"))
    if total_pages > 1:
        nav.append(InlineKeyboardButton(f"{safe_page + 1}/{total_pages}", callback_data="noop"))
    if safe_page < total_pages - 1:
        nav.append(InlineKeyboardButton("➡️", callback_data=f"history:{safe_page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("🗑️ مسح السجل", callback_data="history_clear")])
    rows.append([InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")])

    await query.edit_message_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()

    db, _, _, _ = get_services(context)
    user = await ensure_user(update, db)
    await query.edit_message_text(
        "⚙️ <b>إعدادات التحميل</b>\n\nاضغط على أي خيار لتغييره:",
        parse_mode=ParseMode.HTML,
        reply_markup=build_settings_keyboard(user),
    )


async def set_cycle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    db, _, _, _ = get_services(context)
    field_name = query.data.split(":")[1]
    user = await ensure_user(update, db)
    cycle = _SETTING_CYCLES.get(field_name)
    if not cycle:
        await query.answer()
        return

    current = user.get(field_name)
    try:
        idx = cycle.index(current)
        next_val = cycle[(idx + 1) % len(cycle)]
    except ValueError:
        next_val = cycle[0]

    await db.update_user_setting(update.effective_user.id, field_name, next_val)  # type: ignore[union-attr]
    await query.answer(f"✅ تم التحديث: {next_val}")
    updated_user = await db.get_user(update.effective_user.id) or user  # type: ignore[union-attr]
    await query.edit_message_text(
        "⚙️ <b>إعدادات التحميل</b>\n\nاضغط على أي خيار لتغييره:",
        parse_mode=ParseMode.HTML,
        reply_markup=build_settings_keyboard(updated_user),
    )
