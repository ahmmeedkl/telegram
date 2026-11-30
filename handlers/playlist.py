"""Playlist selection, pagination, and active task control handlers."""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Set

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from config import config
from handlers import get_services
from keyboards.menus import build_back_home_keyboard, build_playlist_keyboard
from utils.helpers import esc, paginate


async def _refresh_playlist_ui(
    update: Update, context: ContextTypes.DEFAULT_TYPE, page: int
) -> None:
    query = update.callback_query
    if not query:
        return
    db, _, _, _ = get_services(context)
    info = context.user_data.get("active_playlist")
    if not info:
        await query.edit_message_text("لا توجد قائمة تشغيل نشطة.", reply_markup=build_back_home_keyboard())
        return

    selected: Set[int] = context.user_data.setdefault("pl_selected", set())
    mode: str = context.user_data.get("pl_mode", "video")
    user = await db.get_user(update.effective_user.id) or {}  # type: ignore[union-attr]
    quality = user.get("default_quality", "720")

    entries = info["entries"]
    page_items, safe_page, total_pages = paginate(entries, page, config.items_per_page)
    text = (
        f"📋 <b>{esc(info['title'])}</b>\n"
        f"🎬 إجمالي الفيديوهات: <b>{info['count']}</b> | المحدد: <b>{len(selected)}</b>\n\n"
        "اضغط لتحديد الفيديوهات أو اختر تحميل الكل:"
    )
    await query.edit_message_text(
        text,
        parse_mode=ParseMode.HTML,
        reply_markup=build_playlist_keyboard(
            page_items, selected, safe_page, total_pages, mode=mode, quality=quality
        ),
    )


async def playlist_action_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    db, _, manager, _ = get_services(context)
    parts = query.data.split(":")
    action = parts[0]
    info = context.user_data.get("active_playlist")
    if not info:
        await query.answer("انتهت صلاحية القائمة. أرسل الرابط مجددًا.", show_alert=True)
        return

    entries: List[Dict[str, Any]] = info.get("entries", [])
    selected: Set[int] = context.user_data.setdefault("pl_selected", set())

    if action == "pl_tog":
        await query.answer()
        idx, page = int(parts[1]), int(parts[2])
        if idx in selected:
            selected.remove(idx)
        else:
            selected.add(idx)
        await _refresh_playlist_ui(update, context, page)
        return

    if action == "pl_all":
        await query.answer("✅ تم تحديد جميع الفيديوهات")
        page = int(parts[1])
        context.user_data["pl_selected"] = {e["index"] for e in entries}
        await _refresh_playlist_ui(update, context, page)
        return

    if action == "pl_none":
        await query.answer("❌ تم إلغاء التحديد")
        page = int(parts[1])
        context.user_data["pl_selected"] = set()
        await _refresh_playlist_ui(update, context, page)
        return

    if action == "pl_mode":
        await query.answer()
        page = int(parts[1])
        cur = context.user_data.get("pl_mode", "video")
        context.user_data["pl_mode"] = "audio" if cur == "video" else "video"
        await _refresh_playlist_ui(update, context, page)
        return

    if action == "pl_page":
        await query.answer()
        await _refresh_playlist_ui(update, context, int(parts[1]))
        return

    if action in ("pl_dl_sel", "pl_dl_all"):
        chosen = entries if action == "pl_dl_all" else [e for e in entries if e["index"] in selected]
        if not chosen:
            await query.answer("حدد فيديو واحدًا على الأقل أولًا!", show_alert=True)
            return
        await query.answer(f"جاري بدء تحميل {len(chosen)} فيديو...")

        mode = context.user_data.get("pl_mode", "video")
        user = await db.get_user(update.effective_user.id) or {}  # type: ignore[union-attr]
        quality = "audio" if mode == "audio" else user.get("default_quality", "720")

        await query.edit_message_text(
            f"📋 <b>{esc(info['title'])}</b>\n⏳ تم جدولة تحميل <b>{len(chosen)}</b> فيديو بالترتيب...",
            parse_mode=ParseMode.HTML,
            reply_markup=build_back_home_keyboard(),
        )
        asyncio.create_task(
            manager.enqueue_playlist(
                bot=context.bot,
                user_id=update.effective_user.id,  # type: ignore[union-attr]
                chat_id=update.effective_chat.id,  # type: ignore[union-attr]
                entries=chosen,
                mode=mode,
                quality=quality,
            )
        )


async def task_control_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    _, _, manager, _ = get_services(context)
    action, task_id = query.data.split(":")

    if action == "dl_pause":
        task = manager.pause_task(task_id)
        await query.answer("⏸️ تم طلب الإيقاف المؤقت" if task else "المهمة غير موجودة")
    elif action == "dl_resume":
        task = await manager.resume_task(context.bot, task_id)
        await query.answer("▶️ تم استئناف التحميل" if task else "تعذر الاستئناف")
    elif action == "dl_cancel":
        task = manager.cancel_task(task_id)
        await query.answer("🛑 تم إلغاء التحميل" if task else "المهمة غير موجودة")
    elif action == "dl_retry":
        task = await manager.retry_task(context.bot, task_id)
        await query.answer("🔄 جاري إعادة المحاولة..." if task else "تعذرت إعادة المحاولة")


async def deliver_choice_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle user delivery choice buttons for files > 50MB (compress/split/audio/setup2gb)."""
    query = update.callback_query
    if not query or not query.data:
        return
    parts = query.data.split(":")
    if len(parts) < 3:
        await query.answer()
        return
    _, task_id, choice = parts[0], parts[1], parts[2]
    _, _, manager, _ = get_services(context)
    state = manager.start_pending_choice(context.bot, task_id, choice)
    if state == "missing":
        await query.answer("انتهت صلاحية المهمة أو تم حذف الملف المؤقت.", show_alert=True)
    elif state == "busy":
        await query.answer("⏳ جاري معالجة هذا الملف بالفعل، يُرجى الانتظار...", show_alert=False)
    else:
        labels = {
            "compress": "🗜️ جاري ضغط الفيديو إلى ملف واحد كامل...",
            "split": "✂️ جاري تقسيم الفيديو لأجزاء بنفس الجودة...",
            "audio": "🎵 جاري استخراج الصوت كاملًا...",
            "setup2gb": "🚀 تم عرض خطوات التفعيل حتى 2GB",
        }
        await query.answer(labels.get(choice, "جاري التنفيذ..."))
