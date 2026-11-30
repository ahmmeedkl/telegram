"""Entry point for Telegram AI Smart Media Downloader Bot."""

from __future__ import annotations

import time

import httpx
from telegram import Update
from telegram.error import BadRequest, NetworkError, RetryAfter, TimedOut
from telegram.request import HTTPXRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import config
from database import Database
from handlers.admin import admin_callback, admin_command
from handlers.dashboard import (
    dashboard_callback,
    favorites_callback,
    queue_callback,
    saved_playlists_callback,
)
from handlers.download import (
    handle_text_message,
    search_pick_callback,
    video_qualities_callback,
    video_quality_callback,
)
from handlers.file_manager import (
    file_action_callback,
    files_list_callback,
    subtitle_callback,
)
from handlers.history_settings import (
    history_callback,
    manager_overview_callback,
    set_cycle_callback,
    settings_callback,
)
from handlers.playlist import deliver_choice_callback, playlist_action_callback, task_control_callback
from handlers.start import (
    help_command_or_callback,
    home_callback,
    noop_callback,
    prompt_action_callback,
    start_command,
)
from services.ai_service import AIService
from services.conversion_service import ConversionService
from services.download_manager import DownloadManager
from services.mtproto_service import MTProtoService
from services.storage_service import StorageService
from services.subtitle_service import SubtitleService
from services.ytdlp_service import YtDlpService
from utils.logger import setup_logger

logger = setup_logger("media_bot", log_file=config.log_file, level=config.log_level)


async def post_init(application: Application) -> None:
    db = Database(config.database_path)
    await db.connect()
    ytdlp = YtDlpService()
    storage = StorageService()
    conversion = ConversionService()
    subtitle = SubtitleService()
    mtproto = MTProtoService()
    manager = DownloadManager(db, ytdlp, storage=storage, conversion=conversion, mtproto=mtproto)
    ai = AIService()

    application.bot_data["db"] = db
    application.bot_data["ytdlp"] = ytdlp
    application.bot_data["storage"] = storage
    application.bot_data["conversion"] = conversion
    application.bot_data["subtitle"] = subtitle
    application.bot_data["mtproto"] = mtproto
    application.bot_data["manager"] = manager
    application.bot_data["ai"] = ai

    recovered = await manager.recover_pending_tasks(application.bot)
    mode_label = (
        "Local Bot API (2GB)"
        if config.has_local_bot_api
        else ("MTProto (2GB)" if config.has_mtproto_credentials else "Standard 50MB + Smart Compress/Split")
    )
    logger.info("Media Bot initialized (recovered %s pending tasks, upload mode=%s).", recovered, mode_label)


async def post_shutdown(application: Application) -> None:
    mtproto: MTProtoService | None = application.bot_data.get("mtproto")
    if mtproto is not None:
        await mtproto.close()
    db: Database | None = application.bot_data.get("db")
    if db is not None:
        await db.close()


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Global crash-shield: log technical errors safely and never crash the bot."""
    err = context.error
    if isinstance(err, BadRequest) and "Message is not modified" in str(err):
        return
    if isinstance(err, (NetworkError, TimedOut, RetryAfter)):
        if update is None:
            logger.debug("Temporary Telegram polling reconnect (%s); auto-retrying cleanly.", err)
        else:
            logger.warning("Transient Telegram network/rate-limit issue: %s", err)
        return

    logger.exception("Unhandled exception: %s", err)
    if isinstance(update, Update):
        try:
            if update.callback_query:
                await update.callback_query.answer("⚠️ حدث خطأ مؤقت، حاول مرة أخرى.", show_alert=False)
            elif update.effective_message:
                await update.effective_message.reply_text(
                    "⚠️ حدث خطأ غير متوقع أثناء تنفيذ الطلب. تم تسجيل المشكلة، يمكنك المحاولة مجددًا."
                )
        except Exception:
            pass


def build_application() -> Application:
    config.validate()
    request_config = HTTPXRequest(
        connection_pool_size=20,
        connect_timeout=60.0,
        read_timeout=300.0,
        write_timeout=600.0,
        pool_timeout=60.0,
        media_write_timeout=600.0,
        http_version="1.1",
        httpx_kwargs={
            "transport": httpx.AsyncHTTPTransport(retries=3),
            "limits": httpx.Limits(max_connections=20, max_keepalive_connections=5, keepalive_expiry=15.0),
        },
    )
    get_updates_request = HTTPXRequest(
        connection_pool_size=10,
        connect_timeout=45.0,
        read_timeout=45.0,
        write_timeout=45.0,
        pool_timeout=30.0,
        http_version="1.1",
        httpx_kwargs={
            "transport": httpx.AsyncHTTPTransport(retries=3),
            "limits": httpx.Limits(max_connections=10, max_keepalive_connections=2, keepalive_expiry=15.0),
        },
    )
    builder = (
        Application.builder()
        .token(config.telegram_bot_token)
        .request(request_config)
        .get_updates_request(get_updates_request)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
    )
    if config.has_local_bot_api:
        local_base = config.telegram_local_api_url.rstrip("/")
        builder = (
            builder
            .base_url(f"{local_base}/bot")
            .base_file_url(f"{local_base}/file/bot")
            .local_mode(True)
        )
    app = builder.build()

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("help", help_command_or_callback))
    app.add_handler(CommandHandler("admin", admin_command))

    app.add_handler(CallbackQueryHandler(home_callback, pattern=r"^home$"))
    app.add_handler(CallbackQueryHandler(help_command_or_callback, pattern=r"^help$"))
    app.add_handler(CallbackQueryHandler(noop_callback, pattern=r"^noop$"))
    app.add_handler(CallbackQueryHandler(prompt_action_callback, pattern=r"^prompt:[a-z]+$"))

    app.add_handler(CallbackQueryHandler(dashboard_callback, pattern=r"^dashboard$"))
    app.add_handler(CallbackQueryHandler(queue_callback, pattern=r"^(queue:\d+|q_up:[a-z0-9]+|q_down:[a-z0-9]+)$"))
    app.add_handler(CallbackQueryHandler(favorites_callback, pattern=r"^(fav_toggle_active|fav_list:\d+)$"))
    app.add_handler(CallbackQueryHandler(saved_playlists_callback, pattern=r"^(pl_save|saved_pl:\d+|saved_pl_open:\d+)$"))

    app.add_handler(CallbackQueryHandler(files_list_callback, pattern=r"^files:\d+$"))
    app.add_handler(CallbackQueryHandler(file_action_callback, pattern=r"^(file_info|file_ren|file_comp|file_zip|file_send):\d+$|^file_conv:\d+:[a-z0-9]+$"))
    app.add_handler(CallbackQueryHandler(subtitle_callback, pattern=r"^(sub_menu|sub_dl:[a-zA-Z-]+)$"))

    app.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^(admin|adm:[a-z]+)$"))

    app.add_handler(CallbackQueryHandler(video_quality_callback, pattern=r"^vid_dl:[a-z]+:[a-z0-9]+$"))
    app.add_handler(CallbackQueryHandler(video_qualities_callback, pattern=r"^vid_qualities$"))
    app.add_handler(CallbackQueryHandler(search_pick_callback, pattern=r"^sr_pick:\d+:[a-z]+$"))

    app.add_handler(
        CallbackQueryHandler(
            playlist_action_callback,
            pattern=r"^(pl_tog:\d+:\d+|pl_all:\d+|pl_none:\d+|pl_mode:\d+|pl_page:\d+|pl_dl_sel|pl_dl_all)$",
        )
    )
    app.add_handler(
        CallbackQueryHandler(
            task_control_callback, pattern=r"^(dl_pause|dl_resume|dl_cancel|dl_retry):[a-z0-9]+$"
        )
    )
    app.add_handler(
        CallbackQueryHandler(deliver_choice_callback, pattern=r"^dl_deliver:[a-z0-9]+:[a-z0-9]+$")
    )

    app.add_handler(CallbackQueryHandler(manager_overview_callback, pattern=r"^mgr:[a-z]+$"))
    app.add_handler(CallbackQueryHandler(history_callback, pattern=r"^(history:\d+|history_clear)$"))
    app.add_handler(CallbackQueryHandler(settings_callback, pattern=r"^settings$"))
    app.add_handler(CallbackQueryHandler(set_cycle_callback, pattern=r"^set_cycle:[a-z_]+$"))

    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text_message))
    app.add_error_handler(error_handler)
    return app


def main() -> None:
    while True:
        try:
            app = build_application()
            logger.info("Starting Telegram AI Smart Media Bot...")
            app.run_polling(
                allowed_updates=Update.ALL_TYPES,
                drop_pending_updates=True,
                bootstrap_retries=-1,
                timeout=20,
                poll_interval=0.5,
            )
            break
        except (KeyboardInterrupt, SystemExit):
            logger.info("Bot stopped by user.")
            break
        except Exception as exc:
            logger.exception("Bot polling crashed (%s); restarting in 5 seconds...", exc)
            time.sleep(5)


if __name__ == "__main__":
    main()
