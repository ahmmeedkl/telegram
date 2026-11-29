"""User dashboard, queue prioritization, saved playlists, and favorites handlers."""

from __future__ import annotations

from typing import List

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from config import config
from handlers import ensure_user, get_services
from keyboards.menus import build_back_home_keyboard, build_playlist_keyboard
from utils.helpers import esc, paginate, truncate


async def dashboard_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return
    await query.answer()

    db, _, manager, _ = get_services(context)
    await ensure_user(update, db)
    user_id = update.effective_user.id  # type: ignore[union-attr]

    tasks = manager.get_user_tasks(user_id)
    active = [t for t in tasks if t.status in ("queued", "downloading", "paused")]
    completed = await db.list_downloads(user_id, status="completed", limit=100)
    failed = await db.list_downloads(user_id, status="failed", limit=100)
    favs = await db.list_favorites(user_id)
    saved_pls = await db.list_saved_playlists(user_id)
    used_mb = manager.storage.get_user_usage_mb(user_id)

    text = (
        "📊 <b>لوحة التحكم الشخصية (My Dashboard)</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        f"⚡ <b>التحميلات النشطة:</b> {len(active)}\n"
        f"✅ <b>المكتملة:</b> {len(completed)}   •   ❌ <b>الفاشلة:</b> {len(failed)}\n"
        f"⭐ <b>المفضلة:</b> {len(favs)}   •   📋 <b>القوائم المحفوظة:</b> {len(saved_pls)}\n"
        f"💾 <b>مساحة التخزين المستخدمة:</b> {used_mb:.1f} MB\n"
        "━━━━━━━━━━━━━━━━━━━━"
    )
    kb = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📥 التحميلات والطابور", callback_data="queue:0"),
                InlineKeyboardButton("📁 إدارة الملفات", callback_data="files:0"),
            ],
            [
                InlineKeyboardButton("⭐ المفضلة", callback_data="fav_list:0"),
                InlineKeyboardButton("📋 القوائم المحفوظة", callback_data="saved_pl:0"),
            ],
            [
                InlineKeyboardButton("🕘 سجل التحميلات", callback_data="history:0"),
                InlineKeyboardButton("⚙️ الإعدادات", callback_data="settings"),
            ],
            [InlineKeyboardButton("🏠 القائمة الرئيسية", callback_data="home")],
        ]
    )
    await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def queue_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return
    await query.answer()

    _, _, manager, _ = get_services(context)
    user_id = update.effective_user.id  # type: ignore[union-attr]

    if query.data.startswith("q_up:") or query.data.startswith("q_down:"):
        act, tid = query.data.split(":")
        manager.prioritize_task(tid, delta=1 if act == "q_up" else -1)

    tasks = sorted(
        [t for t in manager.get_user_tasks(user_id) if t.status in ("queued", "downloading", "paused", "failed")],
        key=lambda t: t.priority,
        reverse=True,
    )
    if not tasks:
        await query.edit_message_text(
            "📥 <b>طابور التحميل</b>\n\nلا توجد مهام نشطة أو متوقفة حاليًا.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 لوحة التحكم", callback_data="dashboard")]]),
        )
        return

    lines = ["📥 <b>طابور التحميل والأولويات</b>\n━━━━━━━━━━━━━━━━━━━━"]
    rows: List[List[InlineKeyboardButton]] = []
    for t in tasks[:6]:
        lines.append(f"• <b>{esc(truncate(t.title, 30))}</b> [{t.status}] ({t.percent:.0f}%) ⭐{t.priority}")
        ctrl_row = [
            InlineKeyboardButton("⬆️", callback_data=f"q_up:{t.task_id}"),
            InlineKeyboardButton("⬇️", callback_data=f"q_down:{t.task_id}"),
        ]
        if t.status == "paused":
            ctrl_row.append(InlineKeyboardButton("▶️", callback_data=f"dl_resume:{t.task_id}"))
        elif t.status in ("queued", "downloading"):
            ctrl_row.append(InlineKeyboardButton("⏸️", callback_data=f"dl_pause:{t.task_id}"))
        elif t.status == "failed":
            ctrl_row.append(InlineKeyboardButton("🔄", callback_data=f"dl_retry:{t.task_id}"))
        ctrl_row.append(InlineKeyboardButton("🛑", callback_data=f"dl_cancel:{t.task_id}"))
        rows.append(ctrl_row)

    rows.append([InlineKeyboardButton("🔙 لوحة التحكم", callback_data="dashboard")])
    await query.edit_message_text(
        "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(rows)
    )


async def favorites_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    db, _, _, _ = get_services(context)
    user_id = update.effective_user.id  # type: ignore[union-attr]

    if query.data == "fav_toggle_active":
        active = context.user_data.get("active_video") or context.user_data.get("active_playlist")
        if not active:
            await query.answer("لا يوجد عنصر نشط لحفظه.", show_alert=True)
            return
        added = await db.toggle_favorite(
            user_id=user_id,
            title=active["title"],
            url=active["url"],
            site_name=active.get("site_name", ""),
            media_type=active.get("kind", "video"),
        )
        await query.answer("⭐ تم الحفظ في المفضلة" if added else "💔 تمت الإزالة من المفضلة")
        return

    await query.answer()
    page = int(query.data.split(":")[1])
    favs = await db.list_favorites(user_id)
    if not favs:
        await query.edit_message_text(
            "⭐ <b>المفضلة</b>\n\nلا توجد عناصر محفوظة في المفضلة بعد.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 لوحة التحكم", callback_data="dashboard")]]),
        )
        return

    page_items, safe_page, total_pages = paginate(favs, page, config.items_per_page)
    lines = [f"⭐ <b>المفضلة ({len(favs)})</b>\n━━━━━━━━━━━━━━━━━━━━"]
    rows: List[List[InlineKeyboardButton]] = []
    for f in page_items:
        lines.append(f"• <a href=\"{esc(f['url'])}\"><b>{esc(truncate(f['title'], 38))}</b></a> ({esc(f['site_name'])})")
        rows.append([InlineKeyboardButton(f"🔗 فتح: {truncate(f['title'], 28)}", url=f["url"])])

    nav = []
    if safe_page > 0:
        nav.append(InlineKeyboardButton("⬅️", callback_data=f"fav_list:{safe_page - 1}"))
    if safe_page < total_pages - 1:
        nav.append(InlineKeyboardButton("➡️", callback_data=f"fav_list:{safe_page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("🔙 لوحة التحكم", callback_data="dashboard")])
    await query.edit_message_text(
        "\n".join(lines),
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup(rows),
    )


async def saved_playlists_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    db, _, _, _ = get_services(context)
    user_id = update.effective_user.id  # type: ignore[union-attr]

    if query.data == "pl_save":
        info = context.user_data.get("active_playlist")
        if not info:
            await query.answer("لا توجد قائمة نشطة لحفظها.", show_alert=True)
            return
        await db.save_playlist(
            user_id=user_id,
            title=info["title"],
            url=info["url"],
            site_name=info.get("site_name", ""),
            entries=info.get("entries", []),
        )
        await query.answer("✅ تم حفظ قائمة التشغيل!")
        return

    await query.answer()
    if query.data.startswith("saved_pl_open:"):
        pid = int(query.data.split(":")[1])
        pl = await db.get_saved_playlist(user_id, pid)
        if not pl:
            await query.edit_message_text("القائمة غير موجودة.", reply_markup=build_back_home_keyboard())
            return
        context.user_data["active_playlist"] = {
            "kind": "playlist",
            "title": pl["title"],
            "url": pl["url"],
            "site_name": pl["site_name"],
            "count": pl["count"],
            "entries": pl["entries"],
        }
        context.user_data["pl_selected"] = set()
        page_items, safe_page, total_pages = paginate(pl["entries"], 0, config.items_per_page)
        await query.edit_message_text(
            f"📋 <b>{esc(pl['title'])}</b> ({pl['count']} فيديو)",
            parse_mode=ParseMode.HTML,
            reply_markup=build_playlist_keyboard(page_items, set(), safe_page, total_pages),
        )
        return

    page = int(query.data.split(":")[1])
    pls = await db.list_saved_playlists(user_id)
    if not pls:
        await query.edit_message_text(
            "📋 <b>القوائم المحفوظة</b>\n\nلم تقم بحفظ أي قائمة تشغيل بعد.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 لوحة التحكم", callback_data="dashboard")]]),
        )
        return

    page_items, safe_page, total_pages = paginate(pls, page, config.items_per_page)
    rows = [
        [InlineKeyboardButton(f"📋 {truncate(p['title'], 28)} ({p['count']})", callback_data=f"saved_pl_open:{p['id']}")]
        for p in page_items
    ]
    rows.append([InlineKeyboardButton("🔙 لوحة التحكم", callback_data="dashboard")])
    await query.edit_message_text(
        f"📋 <b>القوائم المحفوظة ({len(pls)})</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(rows),
    )
