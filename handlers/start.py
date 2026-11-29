"""Start, help, and prompt handlers."""

from __future__ import annotations

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from config import config
from handlers import ensure_user, get_services
from keyboards.menus import build_back_home_keyboard, build_main_menu_keyboard
from services.ytdlp_service import has_ffmpeg
from utils.helpers import esc


def _welcome_text(name: str) -> str:
    return (
        f"✨ <b>أهلًا بك يا {esc(name or 'صديقي')}</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "💎 <b>Media Downloader Pro</b>\n"
        "<i>مساعدك الذكي لتحميل الفيديوهات والصوتيات بأعلى جودة</i>\n\n"
        "🎬 <b>معاك رابط؟</b> أرسله وسأخيرك فورًا بين <b>الفيديو</b> أو <b>الصوت</b>.\n"
        "🔎 <b>معاك الاسم بس؟</b> اكتب اسم الفيديو أو الأغنية وسأبحث لك وأعرض لك النتائج.\n"
        "📋 <b>قوائم التشغيل:</b> تحديد فردي، جماعي، أو تحميل القائمة بالكامل.\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "👇 <i>اختر من القائمة أو أرسل طلبك مباشرة:</i>"
    )


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db, _, _, _ = get_services(context)
    await ensure_user(update, db)
    context.user_data.pop("awaiting", None)
    prev_id = context.user_data.pop("last_menu_msg_id", None)
    if prev_id and update.effective_chat:
        try:
            await context.bot.delete_message(chat_id=update.effective_chat.id, message_id=prev_id)
        except Exception:
            pass
    sent = await update.message.reply_text(  # type: ignore[union-attr]
        _welcome_text(update.effective_user.full_name),  # type: ignore[union-attr]
        parse_mode=ParseMode.HTML,
        reply_markup=build_main_menu_keyboard(is_admin=config.is_admin(update.effective_user.id)),  # type: ignore[union-attr]
    )
    context.user_data["last_menu_msg_id"] = sent.message_id


async def home_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()
    db, _, _, _ = get_services(context)
    await ensure_user(update, db)
    context.user_data.pop("awaiting", None)
    await query.edit_message_text(
        _welcome_text(update.effective_user.full_name),  # type: ignore[union-attr]
        parse_mode=ParseMode.HTML,
        reply_markup=build_main_menu_keyboard(is_admin=config.is_admin(update.effective_user.id)),  # type: ignore[union-attr]
    )


async def help_command_or_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ff_status = "✅ متاح" if has_ffmpeg() else "⚠️ غير مثبت (سيتم استخدام صيغ MP4/M4A الجاهزة)"
    text = (
        "❓ <b>دليل استخدام البوت</b>\n\n"
        "1️⃣ <b>تحميل فيديو أو صوت:</b> أرسل الرابط مباشرة وسأعرض لك الجودة والمدة والحجم.\n"
        "2️⃣ <b>تحميل Playlist:</b> أرسل رابط القائمة لتحديد فيديو واحد، مجموعة فيديوهات، أو القائمة كاملة.\n"
        "3️⃣ <b>الأوامر الذكية:</b> يمكنك الكتابة بحرية مثل:\n"
        "   • <i>حمّل الفيديو ده بجودة 720p</i>\n"
        "   • <i>حمّل الصوت فقط</i>\n"
        "   • <i>حمّل أول 5 فيديوهات</i>\n"
        "   • <i>حمّل الفيديوهات من 2 إلى 6</i>\n"
        "   • <i>أوقف التحميل / استكمل التحميل / الغِ التحميل</i>\n\n"
        f"🔧 حالة FFmpeg: {ff_status}"
    )
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.edit_message_text(
            text, parse_mode=ParseMode.HTML, reply_markup=build_back_home_keyboard()
        )
    elif update.message:
        await update.message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=build_back_home_keyboard()
        )


async def prompt_action_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()
    kind = query.data.split(":")[1]
    prompts = {
        "video": ("awaiting_video_url", "🎬 أرسل الآن <b>رابط الفيديو أو الـ Playlist</b> لتحميله:"),
        "playlist": ("awaiting_playlist_url", "📋 أرسل الآن <b>رابط Playlist</b> لاستخراج الفيديوهات:"),
        "audio": ("awaiting_audio_url", "🎵 أرسل الآن <b>رابط الفيديو</b> لتحميله كملف صوتي (MP3):"),
        "search": ("awaiting_search", "🔎 اكتب الآن <b>اسم الفيديو أو الأغنية</b> التي تريدها:"),
    }
    state, msg = prompts.get(kind, ("awaiting_video_url", "أرسل الرابط الآن:"))
    context.user_data["awaiting"] = state
    await query.edit_message_text(
        msg, parse_mode=ParseMode.HTML, reply_markup=build_back_home_keyboard()
    )


async def noop_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.callback_query:
        await update.callback_query.answer()
