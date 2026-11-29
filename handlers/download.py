"""URL inspection, single-video download, search, and AI natural-language router."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Dict, List

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from config import config
from handlers import ensure_user, get_services
from keyboards.menus import (
    build_back_home_keyboard,
    build_playlist_keyboard,
    build_search_results_keyboard,
    build_video_options_keyboard,
)
from services.conversion_service import ConversionService
from services.ytdlp_service import UnsafeURLError
from utils.helpers import esc, extract_first_url, format_size, normalize_text, paginate

logger = logging.getLogger("media_bot.handlers.download")


async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Route incoming text messages: explicit URLs, pending prompts, or AI natural language."""
    if not update.message or not update.message.text:
        return
    db, ytdlp, manager, ai = get_services(context)
    user = await ensure_user(update, db)
    user_id = update.effective_user.id  # type: ignore[union-attr]

    if user.get("is_banned"):
        await update.message.reply_text("⛔ تم تقييد حسابك من استخدام البوت.")
        return

    maint = (await db.get_bot_state("maintenance_mode", "0")) == "1"
    if maint and not config.is_admin(user_id):
        await update.message.reply_text("🔧 البوت في وضع الصيانة حاليًا، يرجى المحاولة لاحقًا.")
        return

    text = update.message.text.strip()
    awaiting = context.user_data.get("awaiting")
    url = extract_first_url(text)

    if awaiting == "admin_broadcast" and config.is_admin(user_id):
        context.user_data.pop("awaiting", None)
        users = await db.list_users(limit=500)
        sent = 0
        for u in users:
            try:
                await context.bot.send_message(
                    chat_id=u["user_id"],
                    text=f"📢 <b>إعلان من الإدارة:</b>\n\n{esc(text)}",
                    parse_mode=ParseMode.HTML,
                )
                sent += 1
            except Exception:
                pass
        await update.message.reply_text(f"✅ تم إرسال الإعلان إلى {sent} مستخدم.")
        return

    if isinstance(awaiting, str) and awaiting.startswith("rename_file:"):
        context.user_data.pop("awaiting", None)
        fid = int(awaiting.split(":")[1])
        rec = await db.get_file_record(user_id, fid)
        if not rec:
            await update.message.reply_text("❌ الملف غير موجود.")
            return
        try:
            new_path = ConversionService.rename_file(Path(rec["file_path"]), text)
            await db.update_file_record_path(fid, str(new_path), new_path.name)
            await update.message.reply_text(f"✅ تم تغيير الاسم إلى: <b>{esc(new_path.name)}</b>", parse_mode=ParseMode.HTML)
        except Exception as exc:
            await update.message.reply_text(f"❌ تعذر تغيير الاسم: {esc(str(exc))}", parse_mode=ParseMode.HTML)
        return

    if awaiting == "awaiting_search" and not url:
        context.user_data.pop("awaiting", None)
        await _run_search(update, context, text)
        return

    if awaiting == "awaiting_audio_url" and url:
        context.user_data.pop("awaiting", None)
        await _inspect_and_present_url(update, context, url, force_audio=True)
        return

    if url and len(text.split()) <= 2:
        context.user_data.pop("awaiting", None)
        await _inspect_and_present_url(update, context, url)
        return

    # Use AI service to interpret natural language + conversation context
    active_video = context.user_data.get("active_video")
    active_playlist = context.user_data.get("active_playlist")
    parsed = await ai.parse_command(
        text,
        has_active_url=bool(active_video),
        has_active_playlist=bool(active_playlist),
        playlist_count=len((active_playlist or {}).get("entries", [])),
    )

    if parsed.url:
        # If user included a URL AND an instruction (e.g. "حمّل الصوت فقط من الرابط ده")
        info = await _safe_inspect(update, ytdlp, parsed.url)
        if not info:
            return
        if info["kind"] == "playlist":
            context.user_data["active_playlist"] = info
            context.user_data["pl_selected"] = set()
            active_playlist = info
        else:
            context.user_data["active_video"] = info
            active_video = info

    intent = parsed.intent

    if intent == "pause":
        active = manager.get_active_tasks(update.effective_user.id)  # type: ignore[union-attr]
        if not active:
            await update.message.reply_text("لا توجد تحميلات نشطة حاليًا لإيقافها.")
            return
        for t in active:
            manager.pause_task(t.task_id)
        await update.message.reply_text(f"⏸️ تم إيقاف {len(active)} عملية تحميل مؤقتًا.")
        return

    if intent == "resume":
        tasks = [
            t for t in manager.get_user_tasks(update.effective_user.id) if t.status == "paused"  # type: ignore[union-attr]
        ]
        if not tasks:
            await update.message.reply_text("لا توجد تحميلات متوقفة لاستئنافها.")
            return
        for t in tasks:
            await manager.resume_task(context.bot, t.task_id)
        await update.message.reply_text(f"▶️ تم استئناف {len(tasks)} عملية تحميل.")
        return

    if intent == "cancel":
        active = manager.get_active_tasks(update.effective_user.id)  # type: ignore[union-attr]
        if not active:
            await update.message.reply_text("لا توجد تحميلات نشطة لإلغائها.")
            return
        for t in active:
            manager.cancel_task(t.task_id)
        await update.message.reply_text(f"🛑 تم إلغاء {len(active)} عملية تحميل.")
        return

    if intent == "list_downloads":
        active = manager.get_active_tasks(update.effective_user.id)  # type: ignore[union-attr]
        if not active:
            await update.message.reply_text("📥 لا توجد تحميلات قيد التشغيل حاليًا.")
            return
        lines = ["📥 <b>التحميلات النشطة:</b>\n"]
        for t in active:
            lines.append(f"• {esc(t.title)} — <b>{t.status}</b> ({t.percent:.1f}%)")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        return

    if intent == "cleanup_temp":
        removed = manager.cleanup_user_temp(update.effective_user.id)  # type: ignore[union-attr]
        await update.message.reply_text(f"🧹 تم حذف {removed} ملف مؤقت.")
        return

    if intent == "history":
        items = await db.list_downloads(user_id, limit=10)
        if not items:
            await update.message.reply_text("🕘 سجل التحميلات فارغ حاليًا.")
            return
        lines = ["🕘 <b>آخر التحميلات:</b>\n"]
        for it in items:
            lines.append(f"• {esc(it['title'])} ({it['status']})")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        return

    if intent == "favorites":
        favs = await db.list_favorites(user_id)
        if not favs:
            await update.message.reply_text("⭐ لا توجد عناصر في المفضلة حاليًا.")
            return
        lines = ["⭐ <b>المفضلة:</b>\n"] + [f"• {esc(f['title'])}" for f in favs[:10]]
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)
        return

    if intent == "next_video" and active_playlist:
        entries = active_playlist.get("entries", [])
        next_idx = int(context.user_data.get("last_pl_idx", 0)) + 1
        match = next((e for e in entries if e["index"] == next_idx), None)
        if not match:
            await update.message.reply_text("✅ وصلت إلى نهاية قائمة التشغيل.")
            return
        context.user_data["last_pl_idx"] = next_idx
        await _cleanup_previous_menu(context, update.effective_chat.id)  # type: ignore[union-attr]
        await manager.enqueue_single(
            bot=context.bot, user_id=user_id, chat_id=update.effective_chat.id,  # type: ignore[union-attr]
            url=match["url"], title=match["title"], mode=parsed.mode, quality=parsed.quality,
            playlist_index=next_idx, playlist_total=len(entries),
        )
        return

    if intent in ("convert", "rename", "compress"):
        await update.message.reply_text(
            "📁 افتح <b>لوحتي ← إدارة الملفات</b> لتطبيق التحويل أو الضغط أو إعادة التسمية على ملفاتك المحفوظة.",
            parse_mode=ParseMode.HTML,
            reply_markup=build_back_home_keyboard(),
        )
        return

    if intent == "search" and parsed.search_query:
        await _run_search(update, context, parsed.search_query)
        return

    if intent in ("download_video", "download_audio"):
        if active_video:
            mode = "audio" if intent == "download_audio" or parsed.mode == "audio" else "video"
            quality = parsed.quality or user.get("default_quality", "720")
            await _cleanup_previous_menu(context, update.effective_chat.id)  # type: ignore[union-attr]
            await manager.enqueue_single(
                bot=context.bot,
                user_id=update.effective_user.id,  # type: ignore[union-attr]
                chat_id=update.effective_chat.id,  # type: ignore[union-attr]
                url=active_video["url"],
                title=active_video["title"],
                mode=mode,
                quality=quality,
            )
            return
        if active_playlist and parsed.playlist_scope is None:
            await update.message.reply_text(
                "لديك Playlist نشطة؛ هل تريد تحميل القائمة بالكامل أم رقم فيديو معين؟",
                reply_markup=build_back_home_keyboard(),
            )
            return

    if intent == "download_playlist" and active_playlist:
        entries: List[Dict[str, Any]] = active_playlist.get("entries", [])
        chosen: List[Dict[str, Any]] = []
        if parsed.playlist_scope == "all":
            chosen = entries
        elif parsed.playlist_scope == "by_title" and parsed.search_query:
            nq = normalize_text(parsed.search_query)
            chosen = [e for e in entries if nq in normalize_text(e["title"])]
            if not chosen:
                await update.message.reply_text(
                    f"❌ لم أجد فيديو بعنوان مطابق لـ «{esc(parsed.search_query)}» داخل القائمة.",
                    parse_mode=ParseMode.HTML,
                )
                return
        elif parsed.indices:
            idx_set = set(parsed.indices)
            chosen = [e for e in entries if e["index"] in idx_set]

        if not chosen:
            await update.message.reply_text(
                "❌ الأرقام المطلوبة غير موجودة في القائمة (عدد القائمة: "
                f"{len(entries)})."
            )
            return

        mode = parsed.mode or user.get("default_mode", "video")
        quality = parsed.quality or user.get("default_quality", "720")
        await update.message.reply_text(
            f"📋 جاري بدء تحميل <b>{len(chosen)}</b> فيديو بالترتيب...",
            parse_mode=ParseMode.HTML,
        )
        await manager.enqueue_playlist(
            bot=context.bot,
            user_id=update.effective_user.id,  # type: ignore[union-attr]
            chat_id=update.effective_chat.id,  # type: ignore[union-attr]
            entries=chosen,
            mode=mode,
            quality=quality,
        )
        return

    # Fallback: ask clarifying question without guessing
    q = parsed.clarifying_question or "أرسل رابط فيديو أو Playlist، أو اكتب ما تريد البحث عنه."
    await update.message.reply_text(q, reply_markup=build_back_home_keyboard())


async def _cleanup_previous_menu(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    """Delete the previous bot menu/preview message so the chat stays clean."""
    prev_id = context.user_data.pop("last_menu_msg_id", None)
    if prev_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=prev_id)
        except Exception:
            pass


async def _safe_inspect(update: Update, ytdlp: Any, url: str) -> Dict[str, Any] | None:
    msg = update.message
    if not msg:
        return None
    status = await msg.reply_text("🔍 جاري فحص الرابط واستخراج التفاصيل...")
    try:
        info = await ytdlp.inspect_url(url)
        await status.delete()
        return info
    except UnsafeURLError as exc:
        await status.edit_text(f"⛔ {esc(str(exc))}", parse_mode=ParseMode.HTML)
        return None
    except Exception as exc:
        logger.warning("Inspect URL failed (%s): %s", url, exc)
        await status.edit_text(
            "❌ تعذر قراءة هذا الرابط. تأكد أن الرابط عام وصحيح ومن موقع مدعوم.",
            reply_markup=build_back_home_keyboard(),
        )
        return None


async def _inspect_and_present_url(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    url: str,
    force_audio: bool = False,
) -> None:
    db, ytdlp, manager, _ = get_services(context)
    info = await _safe_inspect(update, ytdlp, url)
    if not info or not update.message:
        return

    if info["kind"] == "playlist":
        await _cleanup_previous_menu(context, update.effective_chat.id)  # type: ignore[union-attr]
        await db.save_ai_context(update.effective_user.id, info["url"], info["title"], "playlist")  # type: ignore[union-attr]
        context.user_data["active_playlist"] = info
        context.user_data["pl_selected"] = set()
        context.user_data["pl_mode"] = "audio" if force_audio else "video"
        entries = info["entries"]
        if not entries:
            await update.message.reply_text("القائمة فارغة أو لا تحتوي على فيديوهات متاحة.")
            return

        user = await db.get_user(update.effective_user.id) or {}  # type: ignore[union-attr]
        quality = user.get("default_quality", "720")
        page_items, safe_page, total_pages = paginate(entries, 0, config.items_per_page)
        text = (
            f"📋 <b>{esc(info['title'])}</b>\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            f"🌐 <b>المنصة:</b> {esc(info['site_name'])}\n"
            f"👤 <b>القناة:</b> {esc(info['uploader'])}\n"
            f"🎬 <b>عدد المقاطع:</b> {info['count']}\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "👇 <i>حدّد المقاطع المطلوبة أو حمّل القائمة بالكامل:</i>"
        )
        sent_msg = await update.message.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=build_playlist_keyboard(
                page_items, set(), safe_page, total_pages,
                mode=context.user_data["pl_mode"],
                quality=quality,
            ),
        )
        context.user_data["last_menu_msg_id"] = sent_msg.message_id
        return

    # Single video
    await _cleanup_previous_menu(context, update.effective_chat.id)  # type: ignore[union-attr]
    await db.save_ai_context(update.effective_user.id, info["url"], info["title"], "video")  # type: ignore[union-attr]
    context.user_data["active_video"] = info
    if force_audio:
        await _cleanup_previous_menu(context, update.effective_chat.id)  # type: ignore[union-attr]
        await manager.enqueue_single(
            bot=context.bot,
            user_id=update.effective_user.id,  # type: ignore[union-attr]
            chat_id=update.effective_chat.id,  # type: ignore[union-attr]
            url=info["url"],
            title=info["title"],
            mode="audio",
            quality="audio",
        )
        return

    user_rec = await db.get_user(update.effective_user.id) or {}  # type: ignore[union-attr]
    def_q = user_rec.get("default_quality", "720")
    size_str = format_size(info.get("filesize_approx"))
    caption = (
        f"🎬 <b>{esc(info['title'])}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"🌐 <b>المنصة:</b> {esc(info['site_name'])}\n"
        f"👤 <b>القناة:</b> {esc(info['uploader'])}\n"
        f"⏱️ <b>المدة:</b> {esc(info['duration_str'])}   •   📦 <b>الحجم:</b> {esc(size_str)}\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "👇 <i>اختر صيغة التحميل المناسبة:</i>"
    )
    kb = build_video_options_keyboard(info["quality_options"], default_quality=def_q)
    thumb = info.get("thumbnail")
    if thumb:
        try:
            sent_msg = await update.message.reply_photo(
                photo=thumb, caption=caption, parse_mode=ParseMode.HTML, reply_markup=kb
            )
            context.user_data["last_menu_msg_id"] = sent_msg.message_id
            return
        except Exception:
            pass
    sent_msg = await update.message.reply_text(caption, parse_mode=ParseMode.HTML, reply_markup=kb)
    context.user_data["last_menu_msg_id"] = sent_msg.message_id


async def video_qualities_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Expand all quality choices for the active video."""
    query = update.callback_query
    if not query:
        return
    await query.answer()
    active_video = context.user_data.get("active_video")
    if not active_video:
        await query.edit_message_text("انتهت صلاحية البيانات. أرسل الرابط مرة أخرى.")
        return

    kb = build_video_options_keyboard(active_video["quality_options"], show_all_qualities=True)
    if query.message and query.message.photo:
        await query.edit_message_reply_markup(reply_markup=kb)
    else:
        await query.edit_message_reply_markup(reply_markup=kb)


async def video_quality_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer("تمت إضافة التحميل إلى الطابور...")

    _, _, manager, _ = get_services(context)
    _, mode, quality = query.data.split(":")
    active_video = context.user_data.get("active_video")
    if not active_video:
        await query.edit_message_text("انتهت صلاحية البيانات. أرسل الرابط مرة أخرى.")
        return

    await _cleanup_previous_menu(context, update.effective_chat.id)  # type: ignore[union-attr]
    await manager.enqueue_single(
        bot=context.bot,
        user_id=update.effective_user.id,  # type: ignore[union-attr]
        chat_id=update.effective_chat.id,  # type: ignore[union-attr]
        url=active_video["url"],
        title=active_video["title"],
        mode=mode,
        quality=quality,
    )


async def _run_search(
    update: Update, context: ContextTypes.DEFAULT_TYPE, search_query: str
) -> None:
    if not update.message:
        return
    _, ytdlp, _, _ = get_services(context)
    status = await update.message.reply_text(
        f"🔎 جاري البحث عن: <b>{esc(search_query)}</b>...", parse_mode=ParseMode.HTML
    )
    try:
        results = await ytdlp.search_videos(search_query, limit=6)
    except Exception as exc:
        logger.warning("Search error: %s", exc)
        await status.edit_text("❌ تعذر إتمام البحث حاليًا.")
        return

    if not results:
        await status.edit_text(
            "لم يتم العثور على نتائج مطابقة.", reply_markup=build_back_home_keyboard()
        )
        return

    context.user_data["last_search"] = results
    lines = [
        f"🔎 <b>نتائج البحث: {esc(search_query)}</b>",
        "━━━━━━━━━━━━━━━━━━━━",
    ]
    for idx, r in enumerate(results, start=1):
        lines.append(
            f"<b>{idx}.</b> <a href=\"{esc(r['url'])}\"><b>{esc(r['title'])}</b></a>\n"
            f"   👤 {esc(r['uploader'])}   •   ⏱️ {esc(r['duration_str'])}"
        )
    lines.append("━━━━━━━━━━━━━━━━━━━━\n👇 <i>اختر 🎬 فيديو أو 🎵 صوت لأي نتيجة:</i>")
    await _cleanup_previous_menu(context, update.effective_chat.id)  # type: ignore[union-attr]
    await status.edit_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
        reply_markup=build_search_results_keyboard(results),
    )
    context.user_data["last_menu_msg_id"] = status.message_id


async def search_pick_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer("جاري بدء التحميل...")

    db, _, manager, _ = get_services(context)
    _, idx_str, mode = query.data.split(":")
    results = context.user_data.get("last_search") or []
    idx = int(idx_str)
    if idx < 0 or idx >= len(results):
        await query.edit_message_text("النتيجة غير متاحة.")
        return

    item = results[idx]
    user = await db.get_user(update.effective_user.id) or {}  # type: ignore[union-attr]
    quality = "audio" if mode == "audio" else user.get("default_quality", "720")
    await _cleanup_previous_menu(context, update.effective_chat.id)  # type: ignore[union-attr]
    await manager.enqueue_single(
        bot=context.bot,
        user_id=update.effective_user.id,  # type: ignore[union-attr]
        chat_id=update.effective_chat.id,  # type: ignore[union-attr]
        url=item["url"],
        title=item["title"],
        mode=mode,
        quality=quality,
    )
