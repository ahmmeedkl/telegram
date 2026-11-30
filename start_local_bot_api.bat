@echo off
cd /d "%~dp0"
echo Starting Official Local Telegram Bot API Server (supports up to 2GB uploads)...
echo Make sure Docker Desktop is running and TELEGRAM_API_ID + TELEGRAM_API_HASH are set in .env!
docker compose up -d
echo.
echo If started successfully, set TELEGRAM_LOCAL_API_URL=http://127.0.0.1:8081 in .env and run start_bot.bat
pause
