"""File management (rename, convert, compress, ZIP) and subtitle handlers."""

from __future__ import annotations

from pathlib import Path
from typing import List

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from config import config
from handlers import get_services
from keyboards.menus import build_back_home_keyboard
from services.conversion_service import ConversionError, ConversionService
from services.subtitle_service import SubtitleService
from utils.helpers import esc, format_size, paginate, truncate


async def files_list_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()

    db, _, _, _ = get_services(context)
    user_id = update.effective_user.id  # type: ignore[union-attr]
    page = int(query.data.split(":")[1])
    records = [r for r in await db.list_file_records(user_id, limit=40) if Path(r["file_path"]).exists()]

    if not records:
        await query.edit_message_text(
            "📁 <b>إدارة الملفات</b>\n\n"
            "لا توجد ملفات محفوظة على الخادم حاليًا (يتم حذف الملفات المؤقتة تلقائيًا عند تفعيل خيار الحذف التلقائي في الإعدادات).",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 لوحة التحكم", callback_data="dashboard")]]),
        )
        return

    page_items, safe_page, total_pages = paginate(records, page, config.items_per_page)
    rows: List[List[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                f"📄 {truncate(r['file_name'], 26)} ({format_size(r['file_size_bytes'])})",
                callback_data=f"file_info:{r['id']}",
            )
        ]
        for r in page_items
    ]
    rows.append([InlineKeyboardButton("🔙 لوحة التحكم", callback_data="dashboard")])
    await query.edit_message_text(
        f"📁 <b>ملفاتي المحفوظة ({len(records)})</b>\nاختر ملفًا لإدارته أو تحويله:",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def file_action_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    db, _, _, _ = get_services(context)
    conv: ConversionService = context.application.bot_data["conversion"]
    user_id = update.effective_user.id  # type: ignore[union-attr]
    parts = query.data.split(":")
    action = parts[0]
    file_id = int(parts[1])

    rec = await db.get_file_record(user_id, file_id)
    if not rec or not Path(rec["file_path"]).exists():
        await query.answer("الملف غير موجود.", show_alert=True)
        return

    fpath = Path(rec["file_path"])

    if action == "file_info":
        await query.answer()
        kb = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("🎵 تحويل إلى MP3", callback_data=f"file_conv:{file_id}:mp3"),
                    InlineKeyboardButton("🎬 تحويل إلى MP4", callback_data=f"file_conv:{file_id}:mp4"),
                ],
                [
                    InlineKeyboardButton("🗜️ ضغط الفيديو", callback_data=f"file_comp:{file_id}"),
                    InlineKeyboardButton("📦 أرشيف ZIP", callback_data=f"file_zip:{file_id}"),
                ],
                [
                    InlineKeyboardButton("✏️ إعادة تسمية", callback_data=f"file_ren:{file_id}"),
                    InlineKeyboardButton("📤 إرسال لـ Telegram", callback_data=f"file_send:{file_id}"),
                ],
                [InlineKeyboardButton("🔙 الملفات", callback_data="files:0")],
            ]
        )
        await query.edit_message_text(
            f"📄 <b>{esc(rec['file_name'])}</b>\n"
            f"📦 الحجم: <b>{format_size(rec['file_size_bytes'])}</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if action == "file_ren":
        await query.answer()
        context.user_data["awaiting"] = f"rename_file:{file_id}"
        await query.edit_message_text(
            f"✏️ أرسل الاسم الجديد للملف <b>{esc(rec['file_name'])}</b>:",
            parse_mode=ParseMode.HTML,
            reply_markup=build_back_home_keyboard(),
        )
        return

    if action == "file_conv":
        target_fmt = parts[2]
        await query.answer(f"جاري التحويل إلى {target_fmt}...")
        try:
            out_path = await conv.convert_media(fpath, target_fmt)
            new_id = await db.add_file_record(
                user_id, rec["task_id"], str(out_path), out_path.name, out_path.stat().st_size, target_fmt
            )
            await query.edit_message_text(
                f"✅ تم التحويل إلى <b>{esc(out_path.name)}</b> ({format_size(out_path.stat().st_size)}).",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("📤 إرسال الملف المحوّل", callback_data=f"file_send:{new_id}")]]
                ),
            )
        except ConversionError as exc:
            await query.edit_message_text(f"❌ {esc(str(exc))}", parse_mode=ParseMode.HTML)
        return

    if action == "file_comp":
        await query.answer("جاري ضغط الفيديو...")
        try:
            out_path = await conv.compress_video(fpath)
            new_id = await db.add_file_record(
                user_id, rec["task_id"], str(out_path), out_path.name, out_path.stat().st_size, "video"
            )
            await query.edit_message_text(
                f"✅ تم الضغط بنجاح: <b>{esc(out_path.name)}</b> ({format_size(out_path.stat().st_size)}).",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("📤 إرسال الملف المضغوط", callback_data=f"file_send:{new_id}")]]
                ),
            )
        except ConversionError as exc:
            await query.edit_message_text(f"❌ {esc(str(exc))}", parse_mode=ParseMode.HTML)
        return

    if action == "file_zip":
        await query.answer("جاري إنشاء ZIP...")
        try:
            zip_path = fpath.with_suffix(".zip")
            await conv.create_zip([fpath], zip_path)
            new_id = await db.add_file_record(
                user_id, rec["task_id"], str(zip_path), zip_path.name, zip_path.stat().st_size, "zip"
            )
            await query.edit_message_text(
                f"📦 تم إنشاء الأرشيف: <b>{esc(zip_path.name)}</b> ({format_size(zip_path.stat().st_size)}).",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("📤 إرسال ZIP", callback_data=f"file_send:{new_id}")]]
                ),
            )
        except ConversionError as exc:
            await query.edit_message_text(f"❌ {esc(str(exc))}", parse_mode=ParseMode.HTML)
        return

    if action == "file_send":
        await query.answer("جاري الإرسال...")
        fsize = fpath.stat().st_size
        mtproto = context.application.bot_data.get("mtproto")
        is_audio = fpath.suffix.lower() in (".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg")
        is_video = fpath.suffix.lower() in (".mp4", ".mkv", ".webm")

        if fsize > 48 * 1024 * 1024 and not config.has_local_bot_api:
            if mtproto and mtproto.is_configured():
                try:
                    user_rec = await db.get_user(user_id) or {}
                    await mtproto.send_full_media(
                        bot=context.bot,
                        chat_id=query.message.chat_id,  # type: ignore[union-attr]
                        file_path=fpath,
                        caption=f"📤 <b>{esc(fpath.name)}</b>",
                        title=fpath.stem,
                        mode="audio" if is_audio else "video",
                        username=str(user_rec.get("username") or ""),
                    )
                    return
                except Exception as exc:
                    await query.edit_message_text(f"❌ تعذر الرفع الكامل: {esc(str(exc))}", parse_mode=ParseMode.HTML)
                    return
            if is_video and conv.is_ffmpeg_available():
                await query.edit_message_text("🗜️ حجم الملف يتجاوز 48MB؛ جاري ضغطه لإرساله كفيديو واحد كامل...")
                fpath = await conv.compress_to_target_mb(fpath, target_mb=44.0, max_allowed_mb=48.0)
            else:
                await query.edit_message_text(
                    "⚠️ حجم الملف يتجاوز حد سيرفر تيليجرام العادي (50MB). فعّل وضع 2GB أو اضغط الفيديو أولًا."
                )
                return

        with fpath.open("rb") as fh:
            if is_audio:
                await context.bot.send_audio(chat_id=query.message.chat_id, audio=fh, read_timeout=300, write_timeout=600)  # type: ignore[union-attr]
            elif is_video:
                await context.bot.send_video(chat_id=query.message.chat_id, video=fh, supports_streaming=True, read_timeout=300, write_timeout=600)  # type: ignore[union-attr]
            else:
                await context.bot.send_document(chat_id=query.message.chat_id, document=fh, read_timeout=300, write_timeout=600)  # type: ignore[union-attr]


async def subtitle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    sub_svc: SubtitleService = context.application.bot_data["subtitle"]
    active = context.user_data.get("active_video")
    if not active:
        await query.answer("لا يوجد فيديو نشط.", show_alert=True)
        return

    if query.data == "sub_menu":
        await query.answer()
        langs = active.get("subtitle_langs") or []
        if not langs:
            await context.bot.send_message(
                chat_id=query.message.chat_id,  # type: ignore[union-attr]
                text="💬 لا توجد ترجمات (Subtitles) متاحة لهذا الفيديو.",
            )
            return
        rows = [[InlineKeyboardButton(f"💬 تحميل ترجمة ({lg})", callback_data=f"sub_dl:{lg}")] for lg in langs[:6]]
        await context.bot.send_message(
            chat_id=query.message.chat_id,  # type: ignore[union-attr]
            text="💬 اختر لغة الترجمة المتاحة:",
            reply_markup=InlineKeyboardMarkup(rows),
        )
        return

    if query.data.startswith("sub_dl:"):
        lang = query.data.split(":")[1]
        await query.answer(f"جاري تحميل الترجمة ({lang})...")
        user_id = update.effective_user.id  # type: ignore[union-attr]
        sub_dir = config.downloads_dir / str(user_id) / "subs"
        files = await sub_svc.download_subtitle(active["url"], sub_dir, lang=lang)
        if not files:
            await query.edit_message_text("❌ تعذر العثور على ملف الترجمة لهذه اللغة.")
            return
        for sf in files:
            with sf.open("rb") as fh:
                await context.bot.send_document(
                    chat_id=query.message.chat_id,  # type: ignore[union-attr]
                    document=fh,
                    caption=f"💬 ترجمة ({lang}) — {esc(active['title'])}",
                    parse_mode=ParseMode.HTML,
                )
