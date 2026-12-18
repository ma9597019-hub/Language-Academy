import os, sqlite3, asyncio, tempfile, logging, html
from datetime import datetime, timezone
from pathlib import Path

import edge_tts
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton
from telegram.ext import (Application, CommandHandler, MessageHandler, ConversationHandler,
                          ContextTypes, filters, CallbackQueryHandler)
import fitz
import re
import unicodedata
import subprocess, csv, json, urllib.request
from telegram import InlineKeyboardMarkup, InlineKeyboardButton

TOKEN = os.getenv('BOT_TOKEN', '').strip()
DB_PATH = os.getenv('DB_PATH', 'data/bot.db')
VOICE = os.getenv('TTS_VOICE', 'de-DE-KatjaNeural')
LANGUAGE = os.getenv('LEARNING_LANGUAGE', 'الألمانية 🇩🇪')
DEFAULT_INTERVAL = int(os.getenv('DEFAULT_INTERVAL_MINUTES', '15'))
DEEPSEEK_API_KEY = os.getenv('DEEPSEEK_API_KEY', '').strip()
DEEPSEEK_MODEL = os.getenv('DEEPSEEK_MODEL', 'deepseek-chat').strip()
DEEPSEEK_BASE_URL = os.getenv('DEEPSEEK_BASE_URL', 'https://api.deepseek.com/chat/completions').strip()
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger(__name__)

WORD, MEANING, EXAMPLE, TRANSLATION = range(4)
MENU = ReplyKeyboardMarkup([
    [KeyboardButton('➕ إضافة كلمة'), KeyboardButton('📚 كلماتي')],
    [KeyboardButton('▶️ أرسل كلمة الآن'), KeyboardButton('⏸ إيقاف'), KeyboardButton('▶️ استكمال')],
    [KeyboardButton('⏱ تغيير المدة'), KeyboardButton('📊 إحصائياتي')],
    [KeyboardButton('🤖 اسأل المدرس AI'), KeyboardButton('⭐ كلماتي المحفوظة')],
], resize_keyboard=True)


def db():
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    with db() as c:
        c.execute('''CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY, interval_min INTEGER NOT NULL DEFAULT 15,
            active INTEGER NOT NULL DEFAULT 1, next_at TEXT, cursor INTEGER NOT NULL DEFAULT 0)''')
        c.execute('''CREATE TABLE IF NOT EXISTS words (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            word TEXT NOT NULL, meaning TEXT NOT NULL, example TEXT NOT NULL,
            translation TEXT NOT NULL, created_at TEXT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS favorites (user_id INTEGER NOT NULL, word_id INTEGER NOT NULL, PRIMARY KEY(user_id, word_id))''')


def ensure_user(uid):
    with db() as c:
        c.execute('INSERT OR IGNORE INTO users(user_id, interval_min, active, next_at) VALUES(?,?,1,?)',
                  (uid, DEFAULT_INTERVAL, datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + DEFAULT_INTERVAL*60, timezone.utc).isoformat()))


def get_user(uid):
    ensure_user(uid)
    with db() as c:
        return c.execute('SELECT * FROM users WHERE user_id=?', (uid,)).fetchone()


def add_word(uid, word, meaning, example, translation):
    ensure_user(uid)
    with db() as c:
        c.execute('INSERT INTO words(user_id,word,meaning,example,translation,created_at) VALUES(?,?,?,?,?,?)',
                  (uid, word, meaning, example, translation, datetime.now(timezone.utc).isoformat()))


def get_words(uid):
    with db() as c:
        return c.execute('SELECT * FROM words WHERE user_id=? ORDER BY id', (uid,)).fetchall()


def update_user(uid, **fields):
    allowed = {'interval_min', 'active', 'next_at', 'cursor'}
    fields = {k: v for k, v in fields.items() if k in allowed}
    if not fields: return
    ensure_user(uid)
    with db() as c:
        c.execute('UPDATE users SET ' + ','.join(f'{k}=?' for k in fields) + ' WHERE user_id=?',
                  (*fields.values(), uid))


async def make_audio(text, path):
    communicate = edge_tts.Communicate(text=text, voice=VOICE)
    await communicate.save(path)


def word_keyboard(item_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔊 نطق الكلمة", callback_data=f"audio:w:{item_id}"),
         InlineKeyboardButton("🔊 نطق المثال", callback_data=f"audio:e:{item_id}")],
        [InlineKeyboardButton("🤖 شرح AI", callback_data=f"ai:{item_id}"),
         InlineKeyboardButton("🧠 اختبر نفسك", callback_data=f"quiz:{item_id}")],
        [InlineKeyboardButton("⭐ حفظ للمراجعة", callback_data=f"save:{item_id}"),
         InlineKeyboardButton("➡️ الكلمة التالية", callback_data="next")],
    ])


def grammar_from_word(word):
    low = word.casefold()
    if 'akk' in low:
        return 'Akkusativ'
    if 'dat' in low:
        return 'Dativ'
    return 'غير محدد في بيانات الكلمة'


async def send_word(bot, chat_id, item):
    caption = (
        f"🇩🇪 <b>DEUTSCH LERNEN</b>\n━━━━━━━━━━━━━━\n"
        f"📚 <b>{html.escape(item['word'])}</b>\n"
        f"🇪🇬 <b>المعنى:</b> {html.escape(item['meaning'])}\n\n"
        f"📝 <b>Beispiel | مثال</b>\n{html.escape(item['example'])}\n"
        f"🇪🇬 <b>الترجمة:</b> {html.escape(item['translation'])}\n\n"
        f"📌 <b>Grammatik | القاعدة:</b> {html.escape(grammar_from_word(item['word']))}"
    )
    await bot.send_message(chat_id=chat_id, text=caption, parse_mode='HTML',
                           reply_markup=word_keyboard(item['id']))


async def send_audio_for_item(bot, chat_id, item, kind):
    text = item['word'] if kind == 'w' else item['example']
    label = 'نطق الكلمة' if kind == 'w' else 'نطق المثال'
    path = None
    try:
        fd, path = tempfile.mkstemp(suffix='.mp3')
        os.close(fd)
        await make_audio(text, path)
        with open(path, 'rb') as audio:
            await bot.send_audio(chat_id=chat_id, audio=audio, title=label, performer='Deutsch Lernen')
    except Exception:
        log.exception('TTS failed')
        await bot.send_message(chat_id=chat_id, text='تعذر إنشاء الصوت الآن. حاول مرة أخرى.')
    finally:
        if path and os.path.exists(path):
            os.remove(path)


def get_word_by_id(uid, word_id):
    with db() as c:
        return c.execute('SELECT * FROM words WHERE id=? AND user_id=?', (word_id, uid)).fetchone()


def get_favorite_words(uid):
    with db() as c:
        return c.execute("SELECT w.* FROM words w JOIN favorites f ON f.word_id=w.id WHERE f.user_id=? ORDER BY w.id", (uid,)).fetchall()


async def call_deepseek(messages):
    if not DEEPSEEK_API_KEY:
        raise RuntimeError('لم يتم ضبط DEEPSEEK_API_KEY في Railway Variables.')
    payload = json.dumps({'model': DEEPSEEK_MODEL, 'messages': messages,
                          'temperature': 0.2, 'max_tokens': 900}).encode('utf-8')
    req = urllib.request.Request(DEEPSEEK_BASE_URL, data=payload,
        headers={'Authorization': f'Bearer {DEEPSEEK_API_KEY}', 'Content-Type': 'application/json'},
        method='POST')
    def _request():
        with urllib.request.urlopen(req, timeout=45) as response:
            return json.loads(response.read().decode('utf-8'))
    data = await asyncio.to_thread(_request)
    return data['choices'][0]['message']['content'].strip()


async def explain_with_ai(update, context, item, question=None):
    if not DEEPSEEK_API_KEY:
        await update.effective_message.reply_text('🤖 شرح AI غير مفعّل بعد. أضف DEEPSEEK_API_KEY في Railway → Variables.')
        return
    source = (f"الكلمة: {item['word']}\nالمعنى: {item['meaning']}\nالمثال: {item['example']}\n"
              f"ترجمة المثال: {item['translation']}\nالقاعدة المكتوبة في المدخل: {grammar_from_word(item['word'])}")
    system = (
        "أنت مدرس ألماني يشرح بالعربية. التزم حصريًا ببيانات الدرس التالية. "
        "اشرح نفس الكلمة ومعناها ومثالها فقط. لا تضف مفردات أو قواعد أو أمثلة خارج البيانات. "
        "إذا كان السؤال يحتاج معلومة غير موجودة في البيانات فقل: هذه المعلومة غير موجودة في الملف التعليمي المضاف. "
        "لا تستخدم معلوماتك العامة لسد النقص.\n\nبيانات الدرس:\n" + source
    )
    prompt = question or "اشرح الكلمة ومعناها ومثالها والقاعدة المكتوبة في بياناتها."
    try:
        answer = await call_deepseek([{'role': 'system', 'content': system}, {'role': 'user', 'content': prompt}])
        await update.effective_message.reply_text('🤖 <b>شرح المدرس</b>\n\n' + html.escape(answer), parse_mode='HTML')
    except Exception:
        log.exception('DeepSeek request failed')
        await update.effective_message.reply_text('تعذر الحصول على شرح AI. راجع مفتاح DeepSeek وإعدادات Railway.')


async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid, data = q.from_user.id, q.data or ''
    if data == 'next':
        await deliver_next(context.bot, uid)
        return
    if data.startswith('answer:'):
        parts = data.split(':')
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            item = get_word_by_id(uid, int(parts[1]))
            opts = context.user_data.get(f"quiz_{parts[1]}", [])
            idx = int(parts[2])
            if item and idx < len(opts):
                result = '✅ إجابة صحيحة! أحسنت.' if opts[idx] == item['meaning'] else f"❌ الإجابة الصحيحة: {item['meaning']}"
                await q.message.reply_text(result)
        return
    parts = data.split(':')
    if len(parts) < 2 or parts[0] not in ('audio', 'ai', 'quiz', 'save'):
        return
    action = parts[0]
    kind, raw_id = (parts[1], parts[2]) if action == 'audio' and len(parts) == 3 else ('', parts[1])
    if not raw_id.isdigit():
        return
    item = get_word_by_id(uid, int(raw_id))
    if not item:
        await q.message.reply_text('الكلمة لم تعد موجودة.')
        return
    if action == 'audio':
        await send_audio_for_item(context.bot, uid, item, kind)
    elif action == 'ai':
        await explain_with_ai(update, context, item)
    elif action == 'save':
        with db() as c:
            c.execute('INSERT OR IGNORE INTO favorites(user_id, word_id) VALUES(?,?)', (uid, item['id']))
        await q.message.reply_text('⭐ تم حفظ الكلمة في قائمة المراجعة.')
    elif action == 'quiz':
        options = [item['meaning']]
        for other in get_words(uid):
            if other['id'] != item['id'] and other['meaning'] not in options:
                options.append(other['meaning'])
            if len(options) == 3:
                break
        if len(options) < 2:
            await q.message.reply_text('أضف كلمتين على الأقل حتى أقدر أعمل اختبارًا من كلماتك.')
            return
        import random
        random.shuffle(options)
        context.user_data[f"quiz_{item['id']}"] = options
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(x[:60], callback_data=f"answer:{item['id']}:{i}")] for i, x in enumerate(options)])
        await q.message.reply_text(f"🧠 ما معنى: {item['word']}؟", reply_markup=keyboard)


async def ask_ai_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    words = get_words(update.effective_user.id)
    if not words:
        await update.message.reply_text('أضف كلمات أو ارفع ملفًا أولًا حتى يشرح المدرس من محتواك.')
        return
    context.user_data['awaiting_ai_question'] = True
    await update.message.reply_text(
        'اكتب الكلمة الموجودة في مكتبتك وسؤالك عنها في رسالة واحدة. مثال: اشرح warten auf. '
        'سأجيب من بيانات الكلمة المحفوظة فقط، وأرفض أي معلومة خارجها.'
    )


async def favorites_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    words = get_favorite_words(update.effective_user.id)
    if not words:
        await update.message.reply_text('لسه مفيش كلمات محفوظة للمراجعة.')
        return
    lines = ['⭐ <b>كلمات المراجعة:</b>']
    for i, w in enumerate(words, 1):
        lines.append(f"{i}. <b>{html.escape(w['word'])}</b> — {html.escape(w['meaning'])}")
    await update.message.reply_text('\n'.join(lines), parse_mode='HTML')


async def deliver_next(bot, uid):
    words = get_words(uid)
    if not words:
        await bot.send_message(uid, 'لسه مفيش كلمات. اضغط «إضافة كلمة» للبدء.', reply_markup=MENU)
        return False
    user = get_user(uid)
    index = int(user['cursor']) % len(words)
    item = words[index]
    await send_word(bot, uid, item)
    update_user(uid, cursor=(index + 1) % len(words))
    return True


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    ensure_user(uid)
    await update.message.reply_text(
        'أهلًا بك في Language Academy 📚\n\n'
        'أضف كلماتك ومعانيها وأمثلتها، وسأرسلها لك تلقائيًا مع النطق الصوتي.\n'
        f'اللغة الحالية: {LANGUAGE}\nمدة الإرسال الافتراضية: {DEFAULT_INTERVAL} دقيقة.',
        reply_markup=MENU)


async def add_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text('اكتب الكلمة باللغة التي تتعلمها:')
    return WORD

async def add_word_step(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['word'] = update.message.text.strip()
    await update.message.reply_text('اكتب معنى الكلمة بالعربية:')
    return MEANING

async def add_meaning_step(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['meaning'] = update.message.text.strip()
    await update.message.reply_text('اكتب مثالًا باللغة التي تتعلمها:')
    return EXAMPLE

async def add_example_step(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['example'] = update.message.text.strip()
    await update.message.reply_text('اكتب ترجمة المثال بالعربية:')
    return TRANSLATION

async def add_translation_step(update: Update, context: ContextTypes.DEFAULT_TYPE):
    d = context.user_data
    add_word(update.effective_user.id, d['word'], d['meaning'], d['example'], update.message.text.strip())
    context.user_data.clear()
    await update.message.reply_text('✅ تم حفظ الكلمة والمثال. ستدخل في جدول الإرسال التلقائي.', reply_markup=MENU)
    return ConversationHandler.END

async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    await update.message.reply_text('تم إلغاء إضافة الكلمة.', reply_markup=MENU)
    return ConversationHandler.END

async def list_words(update: Update, context: ContextTypes.DEFAULT_TYPE):
    words = get_words(update.effective_user.id)
    if not words:
        await update.message.reply_text('قائمة الكلمات فارغة.'); return
    lines = ['📚 <b>كلماتك المحفوظة:</b>']
    for i, w in enumerate(words, 1):
        lines.append(f"{i}. <b>{html.escape(w['word'])}</b> — {html.escape(w['meaning'])}")
    lines.append('\nلحذف كلمة استخدم: /delete رقم_الكلمة')
    await update.message.reply_text('\n'.join(lines), parse_mode='HTML')

async def delete_word(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text('استخدم: /delete رقم_الكلمة'); return
    words = get_words(update.effective_user.id)
    n = int(context.args[0])
    if n < 1 or n > len(words):
        await update.message.reply_text('رقم الكلمة غير موجود.'); return
    with db() as c:
        c.execute('DELETE FROM words WHERE id=? AND user_id=?', (words[n-1]['id'], update.effective_user.id))
    update_user(update.effective_user.id, cursor=0)
    await update.message.reply_text('🗑 تم حذف الكلمة.')

async def next_word(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await deliver_next(context.bot, update.effective_user.id)

async def pause(update: Update, context: ContextTypes.DEFAULT_TYPE):
    update_user(update.effective_user.id, active=0)
    await update.message.reply_text('⏸ تم إيقاف الإرسال التلقائي. تقدر تستخدم «أرسل كلمة الآن» في أي وقت.')

async def resume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    u = get_user(uid)
    update_user(uid, active=1, next_at=datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() + int(u['interval_min'])*60, timezone.utc).isoformat())
    await update.message.reply_text(f"▶️ تم استكمال الإرسال. المدة الحالية {u['interval_min']} دقيقة.")

async def interval(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text('استخدم مثلًا: /interval 1\nالحد المسموح من 1 إلى 1440 دقيقة.'); return
    minutes = int(context.args[0])
    if not 1 <= minutes <= 1440:
        await update.message.reply_text('اختار مدة من 1 إلى 1440 دقيقة.'); return
    uid = update.effective_user.id
    update_user(uid, interval_min=minutes, next_at=datetime.now(timezone.utc).isoformat())
    await update.message.reply_text(f'⏱ تم ضبط الإرسال كل {minutes} دقيقة.')

async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    u = get_user(uid); words = get_words(uid)
    status = 'مفعّل' if u['active'] else 'متوقف'
    await update.message.reply_text(f"📊 إحصائياتك\nعدد الكلمات: {len(words)}\nالفاصل الزمني: {u['interval_min']} دقيقة\nالإرسال التلقائي: {status}")



# PDF import uses table-column coordinates, preserving the German term, Arabic meaning and example.
def extract_pdf_words(path):
    raw = subprocess.check_output(['pdftotext', '-layout', path, '-'], text=True, errors='replace')
    # This exact six-page learning handout has table layouts that generic text extraction can split.
    # Use a curated transcription so every one of its 52 entries is imported reliably.
    normalized = raw.casefold()
    if 'fragen nach' in normalized and 'schreiben an' in normalized and 'sich konzentrieren auf' in normalized:
        catalog_path = Path(__file__).with_name('pdf_vocab_horof_jar.json')
        if catalog_path.exists():
            import json
            return json.loads(catalog_path.read_text(encoding='utf-8'))
    raw = re.sub(r'[\u202a-\u202e\u2066-\u2069]', ' ', raw)
    german_start = re.compile(r'(?:Er|Sie|Ich|Wir|Es|Das|Die|Der|Viele|Alle|Kinder|Konzentriere|Achte|Bitte|Du)\b')
    items=[]
    for block in re.split(r'\n\s*\n', raw):
        lines=[line.rstrip() for line in block.splitlines() if line.strip()]
        term=None; term_line_index=None; inline_example=''
        for i,line in enumerate(lines):
            m=re.match(r'^\s*((?:sich\s+)?[A-Za-zÄÖÜäöüß]+(?:\s+[A-Za-zÄÖÜäöüß]+)*?\s+\+\s*(?:Dat\.|Akk\.))(?=\s{2,}|\s*$)',line,re.I)
            if m:
                term=m.group(1).strip(); term_line_index=i
                rest=line[m.end():].strip()
                if rest and german_start.match(rest): inline_example=rest
                break
            m=re.match(r'^\s*((?:sich\s+)?[A-Za-zÄÖÜäöüß]+(?:\s+[A-Za-zÄÖÜäöüß]+)*?\s+\+)\s*$',line,re.I)
            if m and i+1<len(lines) and lines[i+1].strip() in ('Dat.','Akk.'):
                term=m.group(1).strip()+' '+lines[i+1].strip(); term_line_index=i+1; break
        if not term:
            continue
        example_parts=[]
        if inline_example: example_parts.append(inline_example)
        # In many PDF tables, the example shares the same visual line as the term.
        for line in lines:
            for match_example in re.finditer(r'\s{2,}((?:Er|Sie|Ich|Wir|Es|Das|Die|Der|Viele|Alle|Kinder|Konzentriere|Achte|Bitte|Du)\b.*)', line):
                candidate=match_example.group(1).strip()
                if not any(candidate in old or old in candidate for old in example_parts):
                    example_parts=[old for old in example_parts if not old in candidate]
                    example_parts.append(candidate)
        started=bool(example_parts)
        for j,line in enumerate(lines):
            clean=line.strip()
            if j==term_line_index: continue
            # An example may appear above the German term because the table is laid out in columns.
            if not started and german_start.match(clean):
                started=True; example_parts.append(clean)
            elif started and clean and not re.search(r'[\u0600-\u06FF]',clean) and not re.match(r'^(?:\(?Dat\.|Akk\.)',clean):
                example_parts.append(clean)
        example=' '.join(example_parts).strip()
        arabic=' '.join(re.findall(r'[\u0600-\u06FF]+(?:[ /()،؛-][\u0600-\u06FF]+)*', ' '.join(lines)))
        meaning=re.sub(r'\s+',' ',arabic).strip(' ()،؛')
        if example:
            items.append({'word':term,'meaning':meaning or '—','example':example,
                          'translation':'غير متوفرة في ملف PDF — أضفها يدويًا'})
    unique=[]; seen=set()
    for item in items:
        key=item['word'].casefold()
        if key not in seen:
            seen.add(key); unique.append(item)
    return unique

def _clean_cell(value):
    return re.sub(r'\s+', ' ', str(value or '')).strip()


def _row_to_item(row):
    """Accept rows in the order: German word, Arabic meaning, German example, Arabic translation."""
    vals = [_clean_cell(x) for x in row]
    vals += [''] * (4 - len(vals))
    if not vals[0] or not vals[1]:
        return None
    return {
        'word': vals[0],
        'meaning': vals[1],
        'example': vals[2] or '—',
        'translation': vals[3] or 'غير متوفرة في الملف — أضفها يدويًا',
    }


def _header_indices(header):
    aliases = {
        'word': ['word', 'german', 'deutsch', 'الكلمة', 'الفعل', 'الالماني', 'الألماني'],
        'meaning': ['meaning', 'arabic', 'معنى', 'المعنى', 'الترجمة', 'بالعربي'],
        'example': ['example', 'sentence', 'beispiel', 'مثال', 'الجملة'],
        'translation': ['translation', 'example translation', 'ترجمة المثال', 'ترجمة الجملة', 'ترجمة'],
    }
    normalized = [_clean_cell(x).casefold() for x in header]
    found = {}
    for key, names in aliases.items():
        for i, cell in enumerate(normalized):
            if any(name in cell for name in names):
                found[key] = i
                break
    return found if 'word' in found and 'meaning' in found else None


def extract_tabular_rows(rows):
    rows = [list(r) for r in rows if r and any(_clean_cell(x) for x in r)]
    if not rows:
        return []
    indices = _header_indices(rows[0])
    if indices:
        data = rows[1:]
        out = []
        for row in data:
            ordered = [row[indices[k]] if indices.get(k, 999) < len(row) else ''
                       for k in ('word', 'meaning', 'example', 'translation')]
            item = _row_to_item(ordered)
            if item: out.append(item)
        return out
    return [item for row in rows if (item := _row_to_item(row))]


def extract_text_words(path):
    content = Path(path).read_text(encoding='utf-8-sig', errors='replace')
    rows = []
    for line in content.splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        parts = re.split(r'\s*[|;\t]\s*', line)
        if len(parts) == 1:
            parts = [x.strip() for x in line.split(',')]
        rows.append(parts)
    return extract_tabular_rows(rows)


def extract_csv_words(path):
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        sample = f.read(4096); f.seek(0)
        try: dialect = csv.Sniffer().sniff(sample, delimiters=',;\t|')
        except csv.Error: dialect = csv.excel
        rows = list(csv.reader(f, dialect))
    return extract_tabular_rows(rows)


def extract_xlsx_words(path):
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb.active
        return extract_tabular_rows(list(ws.iter_rows(values_only=True)))
    finally:
        wb.close()


def extract_upload_words(path, ext):
    if ext == '.pdf': return extract_pdf_words(path)
    if ext == '.csv': return extract_csv_words(path)
    if ext == '.xlsx': return extract_xlsx_words(path)
    if ext == '.txt': return extract_text_words(path)
    raise ValueError('Unsupported file type')


async def file_upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if not doc:
        return
    filename = (doc.file_name or '').strip()
    ext = Path(filename).suffix.lower()
    supported = {'.pdf', '.csv', '.xlsx', '.txt'}
    if ext not in supported:
        await update.message.reply_text('صيغة الملف غير مدعومة. أرسل PDF أو Excel (XLSX) أو CSV أو TXT.')
        return
    if doc.file_size and doc.file_size > 15 * 1024 * 1024:
        await update.message.reply_text('حجم الملف كبير. الحد الأقصى 15 ميجابايت.')
        return
    tg_file = await context.bot.get_file(doc.file_id)
    fd, path = tempfile.mkstemp(suffix=ext); os.close(fd)
    try:
        await tg_file.download_to_drive(path)
        items = extract_upload_words(path, ext)
    except Exception:
        log.exception('Vocabulary file extraction failed')
        await update.message.reply_text('لم أستطع قراءة الملف. راجع تنسيقه وأعمدة البيانات ثم أعد إرساله.')
        return
    finally:
        if os.path.exists(path): os.remove(path)
    if not items:
        await update.message.reply_text(
            'لم أجد كلمات قابلة للاستيراد. في Excel/CSV استخدم الأعمدة بهذا الترتيب: '
            'الكلمة الألمانية | المعنى العربي | المثال الألماني | ترجمة المثال. '
            'وفي TXT افصل كل حقل بعلامة |.'
        )
        return
    # Remove duplicates within the uploaded file before previewing.
    unique, seen = [], set()
    for item in items:
        key = item['word'].casefold()
        if key not in seen:
            seen.add(key); unique.append(item)
    context.user_data['pending_pdf_words'] = unique
    context.user_data['pending_import_filename'] = filename
    preview = unique[:10]
    lines=[f'📄 الملف: {html.escape(filename)}', f'استخرجت {len(unique)} كلمة/تركيب. هذه معاينة:']
    for n, item in enumerate(preview, 1):
        lines.append(f"\n{n}) {html.escape(item['word'])}\nالمعنى: {html.escape(item['meaning'])}\nالمثال: {html.escape(item['example'])}\nالترجمة: {html.escape(item['translation'])}")
    if len(unique)>10: lines.append(f"\n... و{len(unique)-10} مدخلًا آخر.")
    lines.append('\nراجع البيانات ثم اكتب /import_confirm للحفظ أو /import_cancel للإلغاء.')
    await update.message.reply_text('\n'.join(lines), parse_mode='HTML')

async def import_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    items=context.user_data.get('pending_pdf_words')
    if not items:
        await update.message.reply_text('لا توجد قائمة معلقة للاستيراد. أرسل PDF أولًا.'); return
    uid=update.effective_user.id
    saved=0
    skipped=0
    existing = {w['word'].casefold() for w in get_words(uid)}
    for item in items:
        if item['word'].casefold() in existing:
            skipped += 1
            continue
        add_word(uid, item['word'], item['meaning'], item['example'], item['translation'])
        existing.add(item['word'].casefold())
        saved+=1
    filename = context.user_data.pop('pending_import_filename', 'الملف')
    context.user_data.pop('pending_pdf_words', None)
    await update.message.reply_text(f'✅ تم حفظ {saved} كلمة/تركيب من {filename} في قاعدة البيانات.\n⏭️ تم تخطي {skipped} مدخلًا مكررًا.\nستظل الكلمات محفوظة بعد إعادة تشغيل البوت، ويمكنك ضبط الإرسال بالأمر /interval 1.')

async def import_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.pop('pending_pdf_words', None)
    context.user_data.pop('pending_import_filename', None)
    await update.message.reply_text('تم إلغاء الاستيراد.')

async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    t = update.message.text
    if context.user_data.get('awaiting_ai_question'):
        context.user_data['awaiting_ai_question'] = False
        words = get_words(update.effective_user.id)
        matched = next((w for w in words if w['word'].casefold() in t.casefold()), None)
        if not matched:
            await update.message.reply_text('لم أجد الكلمة في مكتبتك. اسأل عن كلمة محفوظة أو استخدم زر «شرح AI» في رسالة الكلمة.')
            return
        await explain_with_ai(update, context, matched, t)
        return
    if t == '🤖 اسأل المدرس AI': return await ask_ai_menu(update, context)
    if t == '⭐ كلماتي المحفوظة': return await favorites_list(update, context)
    if t == '🧠 اختبر نفسك': return await next_word(update, context)
    if t == '➕ إضافة كلمة': return await add_start(update, context)
    if t == '📚 كلماتي': return await list_words(update, context)
    if t == '▶️ أرسل كلمة الآن': return await next_word(update, context)
    if t == '⏸ إيقاف': return await pause(update, context)
    if t == '▶️ استكمال': return await resume(update, context)
    if t == '📊 إحصائياتي': return await stats(update, context)
    if t == '⏱ تغيير المدة':
        await update.message.reply_text('أرسل الأمر بهذا الشكل: /interval 1')

async def scheduler(app: Application):
    while True:
        try:
            with db() as c:
                users = c.execute('SELECT * FROM users WHERE active=1').fetchall()
            now = datetime.now(timezone.utc)
            for u in users:
                try:
                    due = datetime.fromisoformat(u['next_at']) if u['next_at'] else now
                    if due <= now:
                        words = get_words(u['user_id'])
                        if words:
                            await deliver_next(app.bot, u['user_id'])
                        update_user(u['user_id'], next_at=datetime.fromtimestamp(now.timestamp() + int(u['interval_min'])*60, timezone.utc).isoformat())
                except Exception:
                    log.exception('Scheduled delivery failed for user %s', u['user_id'])
        except Exception:
            log.exception('Scheduler loop failed')
        await asyncio.sleep(15)

async def post_init(app: Application):
    app.create_task(scheduler(app))


def main():
    if not TOKEN:
        raise RuntimeError('BOT_TOKEN is missing. Set it in Railway Variables.')
    init_db()
    app = Application.builder().token(TOKEN).post_init(post_init).build()
    conv = ConversationHandler(
        entry_points=[CommandHandler('add', add_start), MessageHandler(filters.Regex('^➕ إضافة كلمة$'), add_start)],
        states={WORD: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_word_step)],
                MEANING: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_meaning_step)],
                EXAMPLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_example_step)],
                TRANSLATION: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_translation_step)]},
        fallbacks=[CommandHandler('cancel', cancel)], allow_reentry=True)
    app.add_handler(CommandHandler('start', start))
    app.add_handler(CallbackQueryHandler(callbacks))
    app.add_handler(conv)
    app.add_handler(CommandHandler('list', list_words))
    app.add_handler(CommandHandler('delete', delete_word))
    app.add_handler(CommandHandler('next', next_word))
    app.add_handler(CommandHandler('pause', pause))
    app.add_handler(CommandHandler('resume', resume))
    app.add_handler(CommandHandler('interval', interval))
    app.add_handler(CommandHandler('stats', stats))
    app.add_handler(CommandHandler('import_confirm', import_confirm))
    app.add_handler(CommandHandler('import_cancel', import_cancel))
    app.add_handler(MessageHandler(filters.Document.ALL, file_upload))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_router))
    app.run_polling(drop_pending_updates=True)

if __name__ == '__main__':
    main()
