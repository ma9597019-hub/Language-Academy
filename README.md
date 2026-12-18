# Language Academy Telegram Bot

## Features
- Private Telegram vocabulary tutor.
- German learning content with Arabic meanings/translations.
- Automatic German pronunciation for each word and example using Edge TTS (`de-DE-KatjaNeural`).
- User-controlled delivery interval from 1 to 1440 minutes (example: `/interval 1`).
- Add words manually or import a PDF with a review step.
- SQLite persistence.

## Commands
- `/start` — show the menu
- `/add` — add a word, Arabic meaning, German example and Arabic example translation
- `/list` — list saved words
- `/next` — send the next word immediately
- `/pause` and `/resume` — control scheduled delivery
- `/interval 1` — set the interval to one minute (minimum 1 minute)
- `/stats` — show statistics
- `/delete 2` — delete a word by its displayed number
- Send a PDF document, then use `/import_confirm` to import the extracted entries or `/import_cancel` to cancel

## PDF import notes
The importer reads text-based PDFs and extracts German verb + preposition entries, Arabic meanings and German examples. The bot previews extracted entries before saving. It does not invent Arabic translations for example sentences: if a PDF contains no Arabic example translation, the imported record marks it as missing and it must be added manually. Scanned/image-only PDFs need OCR and are not supported in this version.

## Railway deployment
1. Push the contents of this folder to a GitHub repository.
2. Create a Railway service from the repository.
3. Set `BOT_TOKEN` to your Telegram bot token.
4. Set `DB_PATH=/data/bot.db`.
5. Add a Railway Volume mounted at `/data`.
6. Deploy. The Dockerfile installs Poppler for PDF text extraction.

Optional variables: `TTS_VOICE` (default `de-DE-KatjaNeural`), `DEFAULT_INTERVAL_MINUTES` (default `15`).


### استيراد ملف حروف الجر مع الأفعال
عند إرسال ملف `حروف الجر مع الافعال.pdf` المرفق في المحادثة، يستورد البوت جميع المداخل الـ52 مع المعنى العربي والمثال الألماني وترجمة المثال العربية، ثم يتيح تأكيد الاستيراد. يتم تخطي التكرارات الموجودة مسبقًا.
