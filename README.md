# 🎬 Telegram AI Smart Media Downloader Bot

بوت Telegram متطور لتحميل وإدارة الفيديوهات والملفات الصوتية والـ Playlists باستخدام **Python** و**yt-dlp** و**FFmpeg** و**الذكاء الاصطناعي**، مع دعم كامل للأوامر النصية بالعربية والإنجليزية.

---

## ✨ المميزات الرئيسية

- **واجهة حديثة بـ Inline Buttons**: تحميل فيديو، تحميل Playlist، تحميل صوت، بحث، إدارة التحميلات، سجل التحميلات، الإعدادات، والمساعدة.
- **تحميل الفيديوهات والصوت**: استخراج العنوان، الصورة المصغرة، اسم الموقع، المدة، الحجم التقديري، واختيار الجودة (`1080p` / `720p` / `480p` / `360p` / أعلى جودة / صوت فقط).
- **نظام Playlist ذكي**: تقسيم لصفحات، تحديد فردي أو جماعي، تحديد الكل / إلغاء التحديد، تحميل بالترتيب، وتقدم لكل فيديو + تقدم إجمالي.
- **مدير تحميلات داخلي**: شريط تقدم حي، سرعة التحميل، الوقت المتبقي، إيقاف مؤقت، استئناف، إلغاء، وإعادة المحاولة مع حدود تزامن ومساحة تخزين.
- **ذكاء اصطناعي ثنائي اللغة (عربي / إنجليزي)**: يفهم السياق والطلبات مثل *"حمّل الفيديو رقم 5 من القائمة"* أو *"حمّل الفيديوهات من 3 إلى 8"* أو *"أوقف التحميل"*.
- **أمان متكامل**: فحص الروابط لمنع الروابط المحلية/الخطرة، حماية التوكن عبر `.env`، ومنع تنفيذ أي أوامر نظام.

---

## 🛠️ التثبيت والتشغيل على Windows

### 1. إنشاء البيئة الافتراضية وتثبيت المكتبات
```powershell
cd C:\Users\ahmed\.gemini\antigravity\scratch\telegram_media_bot
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. إعداد FFmpeg (موصى به لدمج الجودة العالية وتحويل MP3)
- ثبّت FFmpeg عبر PowerShell باستخدام `winget`:
  ```powershell
  winget install Gyan.FFmpeg
  ```
- ثم أعد فتح PowerShell وتأكد من عمله عبر `ffmpeg -version`.
*(في حال عدم تثبيته، سيعمل البوت تلقائيًا بصيغ MP4/M4A الجاهزة).*

### 3. إنشاء بوت Telegram وإعداد `.env`
1. أنشئ بوتًا من [@BotFather](https://t.me/BotFather) عبر `/newbot` واحصل على `TELEGRAM_BOT_TOKEN`.
2. انسخ `.env.example` إلى `.env`:
   ```powershell
   Copy-Item .env.example .env
   notepad .env
   ```
3. ضع `TELEGRAM_BOT_TOKEN` واضبط `AI_PROVIDER` (`local` بدون مفتاح، أو `gemini` / `openai` / `groq` مع `AI_API_KEY`).

### 4. تشغيل البوت واختباره
```powershell
.\start_bot.bat
```
ولتشغيل الاختبارات:
```powershell
.\venv\Scripts\python.exe -m pytest -v
```
