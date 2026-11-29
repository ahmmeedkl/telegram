"""Admin-only management panel for stats, storage, queue monitoring, maintenance, and broadcasts."""

from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from config import config
from handlers import get_services
from utils.helpers import esc


def _is_admin(update: Update) -> bool:
    u = update.effective_user
    return bool(u and config.is_admin(u.id))


def _admin_keyboard(maint: bool) -> InlineKeyboardMarkup:
    m_label = "🔧 وضع الصيانة: مفعل ✅" if maint else "🔧 وضع الصيانة: متوقف ❌"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📊 إحصائيات النظام", callback_data="adm:stats"),
                InlineKeyboardButton("💾 مساحة التخزين", callback_data="adm:storage"),
            ],
            [
                InlineKeyboardButton(m_label, callback_data="adm:maint"),
                InlineKeyboardButton("📢 إرسال إعلان للجميع", callback_data="adm:broadcast"),
            ],
            [
                InlineKeyboardButton("📜 آخر السجلات (Logs)", callback_data="adm:logs"),
                InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home"),
            ],
        ]
    )


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_admin(update):
        if update.message:
            await update.message.reply_text("⛔ هذا القسم مخصص للمشرفين فقط.")
        return
    db, _, _, _ = get_services(context)
    maint = (await db.get_bot_state("maintenance_mode", "0")) == "1"
    await update.message.reply_text(  # type: ignore[union-attr]
        "🛡️ <b>لوحة تحكم المشرف</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=_admin_keyboard(maint),
    )


async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    if not _is_admin(update):
        await query.answer("⛔ غير مصرح.", show_alert=True)
        return
    await query.answer()

    db, _, manager, _ = get_services(context)
    maint = (await db.get_bot_state("maintenance_mode", "0")) == "1"

    if query.data == "admin":
        await query.edit_message_text(
            "🛡️ <b>لوحة تحكم المشرف</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_keyboard(maint),
        )
        return

    action = query.data.split(":")[1]
    if action == "stats":
        st = await db.get_admin_stats()
        text = (
            "📊 <b>إحصائيات النظام</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            f"👥 المستخدمون: <b>{st['users']}</b> (محظور: {st['banned']})\n"
            f"⚡ المهام النشطة: <b>{st['tasks_active']}</b>\n"
            f"✅ المكتملة: <b>{st['completed']}</b> | ❌ الفاشلة: <b>{st['failed']}</b>\n"
            f"📋 القوائم المحفوظة: <b>{st['saved_playlists']}</b> | ⭐ المفضلة: <b>{st['favorites']}</b>"
        )
        await query.edit_message_text(
            text, parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin")]]),
        )
        return

    if action == "storage":
        d = manager.storage.get_disk_stats()
        text = (
            "💾 <b>مراقبة مساحة التخزين</b>\n━━━━━━━━━━━━━━━━━━━━\n"
            f"• مساحة القرص الكلية: <b>{d['total_gb']} GB</b>\n"
            f"• المساحة المتاحة: <b>{d['free_gb']} GB</b>\n"
            f"• استهلاك البوت الحالي: <b>{d['bot_used_mb']} MB</b> / {config.max_storage_mb} MB"
        )
        await query.edit_message_text(
            text, parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin")]]),
        )
        return

    if action == "maint":
        new_val = "0" if maint else "1"
        await db.set_bot_state("maintenance_mode", new_val)
        await query.edit_message_text(
            "🛡️ <b>لوحة تحكم المشرف</b>",
            parse_mode=ParseMode.HTML,
            reply_markup=_admin_keyboard(new_val == "1"),
        )
        return

    if action == "broadcast":
        context.user_data["awaiting"] = "admin_broadcast"
        await query.edit_message_text(
            "📢 أرسل نص الإعلان لإرساله لجميع المستخدمين:",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 إلغاء", callback_data="admin")]]),
        )
        return

    if action == "logs":
        if config.log_file.exists():
            lines = config.log_file.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
            body = "\n".join(lines) or "لا توجد سجلات."
        else:
            body = "ملف السجل غير موجود بعد."
        await query.edit_message_text(
            f"📜 <b>آخر 15 سطرًا من السجل:</b>\n<pre>{esc(body[:3500])}</pre>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 رجوع", callback_data="admin")]]),
        )
