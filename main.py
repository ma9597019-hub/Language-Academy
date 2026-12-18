import os, sqlite3, asyncio, tempfile, logging, html, re, csv, json, urllib.request, random
from datetime import datetime, timezone, timedelta
from pathlib import Path
import edge_tts
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
from telegram.ext import Application, CommandHandler, MessageHandler, ConversationHandler, ContextTypes, filters, CallbackQueryHandler

TOKEN=os.getenv('BOT_TOKEN','').strip(); DB_PATH=os.getenv('DB_PATH','data/bot.db')
VOICE=os.getenv('TTS_VOICE','de-DE-KatjaNeural'); LANGUAGE=os.getenv('LEARNING_LANGUAGE','الألمانية 🇩🇪')
DEFAULT_INTERVAL=int(os.getenv('DEFAULT_INTERVAL_MINUTES','15'))
DEEPSEEK_API_KEY=os.getenv('DEEPSEEK_API_KEY','').strip(); DEEPSEEK_MODEL=os.getenv('DEEPSEEK_MODEL','deepseek-flash').strip()
DEEPSEEK_BASE_URL=os.getenv('DEEPSEEK_BASE_URL','https://api.deepseek.com/chat/completions').strip()
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s'); log=logging.getLogger(__name__)
WORD,MEANING,EXAMPLE,TRANSLATION=range(4)
SUPPORTED_EXTENSIONS={'.pdf','.csv','.xlsx','.txt','.docx','.json','.html','.htm'}
MENU=ReplyKeyboardMarkup([[KeyboardButton('➕ إضافة كلمة'),KeyboardButton('📚 كلماتي')],[KeyboardButton('▶️ أرسل كلمة الآن'),KeyboardButton('⏸ إيقاف'),KeyboardButton('▶️ استكمال')],[KeyboardButton('⏱ تغيير المدة'),KeyboardButton('📊 إحصائياتي')],[KeyboardButton('🤖 اسأل المدرس AI'),KeyboardButton('⭐ كلماتي المحفوظة')]],resize_keyboard=True)
MENU_REGEX=r'^(?:➕ إضافة كلمة|📚 كلماتي|▶️ أرسل كلمة الآن|⏸ إيقاف|▶️ استكمال|⏱ تغيير المدة|📊 إحصائياتي|🤖 اسأل المدرس AI|⭐ كلماتي المحفوظة)$'
MENU_FILTER=filters.Regex(MENU_REGEX)

def db():
    Path(DB_PATH).parent.mkdir(parents=True,exist_ok=True); con=sqlite3.connect(DB_PATH); con.row_factory=sqlite3.Row; return con

def init_db():
    with db() as c:
        c.execute('CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, interval_min INTEGER NOT NULL DEFAULT 15, active INTEGER NOT NULL DEFAULT 1, next_at TEXT, cursor INTEGER NOT NULL DEFAULT 0)')
        c.execute('CREATE TABLE IF NOT EXISTS words (id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER NOT NULL,word TEXT NOT NULL,meaning TEXT NOT NULL,example TEXT NOT NULL,translation TEXT NOT NULL,created_at TEXT NOT NULL)')
        c.execute('CREATE TABLE IF NOT EXISTS favorites (user_id INTEGER NOT NULL,word_id INTEGER NOT NULL,PRIMARY KEY(user_id,word_id))')

def ensure_user(uid):
    due=(datetime.now(timezone.utc)+timedelta(minutes=DEFAULT_INTERVAL)).isoformat()
    with db() as c: c.execute('INSERT OR IGNORE INTO users(user_id,interval_min,active,next_at) VALUES(?,?,1,?)',(uid,DEFAULT_INTERVAL,due))

def get_user(uid):
    ensure_user(uid)
    with db() as c: return c.execute('SELECT * FROM users WHERE user_id=?',(uid,)).fetchone()

def add_word(uid,word,meaning,example,translation):
    ensure_user(uid)
    with db() as c: c.execute('INSERT INTO words(user_id,word,meaning,example,translation,created_at) VALUES(?,?,?,?,?,?)',(uid,word,meaning,example,translation,datetime.now(timezone.utc).isoformat()))

def get_words(uid):
    with db() as c: return c.execute('SELECT * FROM words WHERE user_id=? ORDER BY id',(uid,)).fetchall()

def update_user(uid,**fields):
    fields={k:v for k,v in fields.items() if k in {'interval_min','active','next_at','cursor'}}
    if fields:
        ensure_user(uid)
        with db() as c: c.execute('UPDATE users SET '+','.join(f'{k}=?' for k in fields)+' WHERE user_id=?',(*fields.values(),uid))

async def make_audio(text,path):
    # Try the configured voice first, then a second German voice if Edge TTS rejects it.
    voices=[]
    for v in (VOICE, 'de-DE-KatjaNeural', 'de-DE-ConradNeural'):
        if v and v not in voices: voices.append(v)
    last_error=None
    for voice in voices:
        try:
            communicate=edge_tts.Communicate(text=text, voice=voice)
            await asyncio.wait_for(communicate.save(path), timeout=75)
            if os.path.exists(path) and os.path.getsize(path)>500:
                return
            raise RuntimeError('Edge TTS returned an empty audio file')
        except Exception as exc:
            last_error=exc
            log.warning('TTS voice %s failed: %s', voice, exc)
    raise RuntimeError(f'All German TTS voices failed: {last_error}')

def word_keyboard(i):
    return InlineKeyboardMarkup([[InlineKeyboardButton('🔊 نطق الكلمة',callback_data=f'audio:w:{i}'),InlineKeyboardButton('🔊 نطق المثال',callback_data=f'audio:e:{i}')],[InlineKeyboardButton('🤖 شرح AI',callback_data=f'ai:{i}'),InlineKeyboardButton('🧠 اختبر نفسك',callback_data=f'quiz:{i}')],[InlineKeyboardButton('⭐ حفظ للمراجعة',callback_data=f'save:{i}'),InlineKeyboardButton('➡️ الكلمة التالية',callback_data='next')]])

def grammar_from_word(word):
    low=word.casefold(); return 'Akkusativ' if 'akk' in low else ('Dativ' if 'dat' in low else 'غير محدد في بيانات الكلمة')

async def send_word(bot,chat_id,item):
    caption=f"🇩🇪 <b>DEUTSCH LERNEN</b>\n━━━━━━━━━━━━━━\n📚 <b>{html.escape(item['word'])}</b>\n🇪🇬 <b>المعنى:</b> {html.escape(item['meaning'])}\n\n📝 <b>Beispiel | مثال</b>\n{html.escape(item['example'])}\n🇪🇬 <b>ترجمة المثال:</b> {html.escape(item['translation'])}\n\n📌 <b>Grammatik | القاعدة:</b> {html.escape(grammar_from_word(item['word']))}"
    await bot.send_message(chat_id=chat_id,text=caption,parse_mode='HTML',reply_markup=word_keyboard(item['id']))

def get_word_by_id(uid,wid):
    with db() as c: return c.execute('SELECT * FROM words WHERE id=? AND user_id=?',(wid,uid)).fetchone()

def get_favorite_words(uid):
    with db() as c: return c.execute('SELECT w.* FROM words w JOIN favorites f ON f.word_id=w.id WHERE f.user_id=? ORDER BY w.id',(uid,)).fetchall()

async def call_deepseek(messages):
    if not DEEPSEEK_API_KEY:
        raise RuntimeError('DEEPSEEK_API_KEY غير موجود في Railway Variables')
    payload=json.dumps({
        'model':DEEPSEEK_MODEL,
        'messages':messages,
        'temperature':0.1,
        'max_tokens':4000,
        'thinking':{'type':'disabled'}
    }, ensure_ascii=False).encode('utf-8')
    req=urllib.request.Request(
        DEEPSEEK_BASE_URL, data=payload,
        headers={'Authorization':f'Bearer {DEEPSEEK_API_KEY}','Content-Type':'application/json'},
        method='POST'
    )
    def request():
        try:
            with urllib.request.urlopen(req,timeout=75) as response:
                body=response.read().decode('utf-8','replace')
        except urllib.error.HTTPError as exc:
            detail=exc.read().decode('utf-8','replace')[:1200]
            raise RuntimeError(f'DeepSeek HTTP {exc.code}: {detail}') from exc
        except Exception as exc:
            raise RuntimeError(f'DeepSeek connection error: {type(exc).__name__}: {exc}') from exc
        try:
            data=json.loads(body)
            content=data['choices'][0]['message'].get('content')
            if not content or not str(content).strip():
                raise RuntimeError(f'DeepSeek returned empty content: {body[:500]}')
            return str(content).strip()
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f'Unexpected DeepSeek response: {body[:1000]}') from exc
    return await asyncio.to_thread(request)

async def explain_with_ai(update,context,item,question=None):
    if not DEEPSEEK_API_KEY:
        await update.effective_message.reply_text('🤖 أضف DEEPSEEK_API_KEY في Railway → Variables لتفعيل المدرس AI.'); return
    source=f"الكلمة: {item['word']}\nالمعنى: {item['meaning']}\nالمثال: {item['example']}\nترجمة المثال: {item['translation']}\nالقاعدة: {grammar_from_word(item['word'])}"
    system='أنت مدرس ألماني يشرح بالعربية. التزم حصريًا ببيانات الدرس التالية. لا تخترع معلومات أو أمثلة. إذا كانت المعلومة غير موجودة فقل: هذه المعلومة غير موجودة في الملف التعليمي المضاف.\n\n'+source
    try:
        answer=await call_deepseek([{'role':'system','content':system},{'role':'user','content':question or 'اشرح الكلمة ومثالها والقاعدة الموجودة في بياناتها.'}])
        await update.effective_message.reply_text('🤖 <b>شرح المدرس</b>\n\n'+html.escape(answer),parse_mode='HTML')
    except Exception as exc:
        log.exception('DeepSeek request failed')
        detail=str(exc).replace(DEEPSEEK_API_KEY,'[API KEY]')[:500]
        await update.effective_message.reply_text('تعذر الحصول على شرح AI. سبب المشكلة:\n'+html.escape(detail))

async def send_audio_for_item(bot,chat_id,item,kind):
    path=None
    try:
        fd,path=tempfile.mkstemp(suffix='.mp3'); os.close(fd); await make_audio(item['word'] if kind=='w' else item['example'],path)
        with open(path,'rb') as audio: await bot.send_audio(chat_id=chat_id,audio=audio,title='نطق الكلمة' if kind=='w' else 'نطق المثال',performer='Deutsch Lernen')
    except Exception:
        log.exception('TTS failed'); await bot.send_message(chat_id=chat_id,text='تعذر إنشاء الصوت الآن.')
    finally:
        if path and os.path.exists(path): os.remove(path)

async def deliver_next(bot,uid):
    words=get_words(uid)
    if not words:
        await bot.send_message(uid,'لسه مفيش كلمات. استخدم /add لإضافة كلمة أو /upload لرفع ملف.',reply_markup=MENU); return False
    user=get_user(uid); index=int(user['cursor'])%len(words); await send_word(bot,uid,words[index]); update_user(uid,cursor=(index+1)%len(words)); return True

async def callbacks(update:Update,context:ContextTypes.DEFAULT_TYPE):
    q=update.callback_query; await q.answer(); uid,data=q.from_user.id,q.data or ''
    if data=='next': await deliver_next(context.bot,uid); return
    if data.startswith('answer:'):
        p=data.split(':')
        if len(p)==3 and p[1].isdigit() and p[2].isdigit():
            item=get_word_by_id(uid,int(p[1])); opts=context.user_data.get(f"quiz_{p[1]}",[]); idx=int(p[2])
            if item and idx<len(opts): await q.message.reply_text('✅ إجابة صحيحة! أحسنت.' if opts[idx]==item['meaning'] else f"❌ الإجابة الصحيحة: {item['meaning']}")
        return
    p=data.split(':'); action=p[0] if p else ''
    if action not in ('audio','ai','quiz','save'): return
    if action=='audio' and len(p)==3: kind,raw_id=p[1],p[2]
    elif len(p)==2: kind,raw_id='',p[1]
    else: return
    if not raw_id.isdigit(): return
    item=get_word_by_id(uid,int(raw_id))
    if not item: await q.message.reply_text('الكلمة لم تعد موجودة.'); return
    if action=='audio': await send_audio_for_item(context.bot,uid,item,kind)
    elif action=='ai': await explain_with_ai(update,context,item)
    elif action=='save':
        with db() as c: c.execute('INSERT OR IGNORE INTO favorites(user_id,word_id) VALUES(?,?)',(uid,item['id']))
        await q.message.reply_text('⭐ تم حفظ الكلمة في قائمة المراجعة.')
    elif action=='quiz':
        options=[item['meaning']]
        for other in get_words(uid):
            if other['id']!=item['id'] and other['meaning'] not in options: options.append(other['meaning'])
            if len(options)==3: break
        if len(options)<2: await q.message.reply_text('أضف كلمتين على الأقل لبدء الاختبار.'); return
        random.shuffle(options); context.user_data[f"quiz_{item['id']}"]=options
        kb=InlineKeyboardMarkup([[InlineKeyboardButton(x[:60],callback_data=f"answer:{item['id']}:{i}")] for i,x in enumerate(options)])
        await q.message.reply_text(f"🧠 ما معنى: {item['word']}؟",reply_markup=kb)

async def start(update:Update,context:ContextTypes.DEFAULT_TYPE):
    ensure_user(update.effective_user.id)
    await update.message.reply_text(f'أهلًا بك في Language Academy 📚\nاللغة: {LANGUAGE}\nمدة الإرسال الافتراضية: {DEFAULT_INTERVAL} دقيقة.\nاستخدم /upload لرفع ملف كلمات.',reply_markup=MENU)
async def add_start(update:Update,context:ContextTypes.DEFAULT_TYPE): await update.effective_message.reply_text('اكتب الكلمة باللغة التي تتعلمها:'); return WORD
async def add_word_step(update:Update,context:ContextTypes.DEFAULT_TYPE):
    context.user_data['word']=update.message.text.strip(); await update.message.reply_text('اكتب معنى الكلمة بالعربية:'); return MEANING
async def add_meaning_step(update:Update,context:ContextTypes.DEFAULT_TYPE):
    context.user_data['meaning']=update.message.text.strip(); await update.message.reply_text('اكتب مثالًا باللغة التي تتعلمها:'); return EXAMPLE
async def add_example_step(update:Update,context:ContextTypes.DEFAULT_TYPE):
    context.user_data['example']=update.message.text.strip(); await update.message.reply_text('اكتب ترجمة المثال بالعربية:'); return TRANSLATION
async def add_translation_step(update:Update,context:ContextTypes.DEFAULT_TYPE):
    d=context.user_data; add_word(update.effective_user.id,d['word'],d['meaning'],d['example'],update.message.text.strip())
    for k in ('word','meaning','example'): d.pop(k,None)
    await update.message.reply_text('✅ تم حفظ الكلمة والمثال.',reply_markup=MENU); return ConversationHandler.END
async def cancel(update:Update,context:ContextTypes.DEFAULT_TYPE):
    for k in ('word','meaning','example'): context.user_data.pop(k,None)
    await update.effective_message.reply_text('تم إلغاء إضافة الكلمة.',reply_markup=MENU); return ConversationHandler.END
async def list_words(update:Update,context:ContextTypes.DEFAULT_TYPE):
    words=get_words(update.effective_user.id)
    if not words: await update.effective_message.reply_text('قائمة الكلمات فارغة.'); return
    lines=['📚 <b>كلماتك المحفوظة:</b>']+[f"{i}. <b>{html.escape(w['word'])}</b> — {html.escape(w['meaning'])}" for i,w in enumerate(words,1)]
    await update.effective_message.reply_text('\n'.join(lines),parse_mode='HTML')
async def favorites_list(update:Update,context:ContextTypes.DEFAULT_TYPE):
    words=get_favorite_words(update.effective_user.id)
    if not words: await update.effective_message.reply_text('لسه مفيش كلمات محفوظة للمراجعة.'); return
    lines=['⭐ <b>كلمات المراجعة:</b>']+[f"{i}. <b>{html.escape(w['word'])}</b> — {html.escape(w['meaning'])}" for i,w in enumerate(words,1)]
    await update.effective_message.reply_text('\n'.join(lines),parse_mode='HTML')
async def delete_word(update:Update,context:ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].isdigit(): await update.message.reply_text('استخدم: /delete رقم_الكلمة'); return
    words=get_words(update.effective_user.id); n=int(context.args[0])
    if n<1 or n>len(words): await update.message.reply_text('رقم الكلمة غير موجود.'); return
    with db() as c:
        c.execute('DELETE FROM words WHERE id=? AND user_id=?',(words[n-1]['id'],update.effective_user.id)); c.execute('DELETE FROM favorites WHERE word_id=?',(words[n-1]['id'],))
    update_user(update.effective_user.id,cursor=0); await update.message.reply_text('🗑 تم حذف الكلمة.')
async def next_word(update:Update,context:ContextTypes.DEFAULT_TYPE): await deliver_next(context.bot,update.effective_user.id)
async def pause(update:Update,context:ContextTypes.DEFAULT_TYPE):
    update_user(update.effective_user.id,active=0); await update.effective_message.reply_text('⏸ تم إيقاف الإرسال التلقائي.')
async def resume(update:Update,context:ContextTypes.DEFAULT_TYPE):
    uid=update.effective_user.id; u=get_user(uid); update_user(uid,active=1,next_at=(datetime.now(timezone.utc)+timedelta(minutes=int(u['interval_min']))).isoformat())
    await update.effective_message.reply_text(f"▶️ تم استكمال الإرسال. المدة الحالية {u['interval_min']} دقيقة.")
async def interval(update:Update,context:ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].isdigit(): await update.effective_message.reply_text('استخدم: /interval 1\nالحد من 1 إلى 1440 دقيقة.'); return
    minutes=int(context.args[0])
    if not 1<=minutes<=1440: await update.effective_message.reply_text('اختار مدة من 1 إلى 1440 دقيقة.'); return
    update_user(update.effective_user.id,interval_min=minutes,next_at=datetime.now(timezone.utc).isoformat()); await update.effective_message.reply_text(f'⏱ تم ضبط الإرسال كل {minutes} دقيقة.')
async def stats(update:Update,context:ContextTypes.DEFAULT_TYPE):
    uid=update.effective_user.id; u=get_user(uid); words=get_words(uid)
    await update.effective_message.reply_text(f"📊 إحصائياتك\nعدد الكلمات: {len(words)}\nالفاصل الزمني: {u['interval_min']} دقيقة\nالإرسال التلقائي: {'مفعّل' if u['active'] else 'متوقف'}")
async def ask_ai_menu(update:Update,context:ContextTypes.DEFAULT_TYPE):
    if not get_words(update.effective_user.id): await update.effective_message.reply_text('أضف كلمات أو ارفع ملفًا أولًا.'); return
    context.user_data['awaiting_ai_question']=True; await update.effective_message.reply_text('اكتب الكلمة الموجودة في مكتبتك وسؤالك عنها في رسالة واحدة.')
async def ai_command(update:Update,context:ContextTypes.DEFAULT_TYPE): await ask_ai_menu(update,context)

# Universal file importer: extract raw text first, then use AI to understand any layout.
def clean_cell(v):
    if v is None: return ''
    return re.sub(r'\s+',' ',str(v)).strip()

def _read_file_as_text(path, ext):
    ext=ext.lower(); p=Path(path)
    if ext == '.txt':
        return p.read_text(encoding='utf-8-sig', errors='replace')
    if ext == '.csv':
        raw=p.read_text(encoding='utf-8-sig', errors='replace')
        try: rows=list(csv.reader(raw.splitlines(), csv.Sniffer().sniff(raw[:8000], delimiters=',;\t|')))
        except csv.Error: rows=list(csv.reader(raw.splitlines()))
        return '\n'.join(' | '.join(clean_cell(x) for x in row) for row in rows)
    if ext == '.xlsx':
        from openpyxl import load_workbook
        wb=load_workbook(path, read_only=True, data_only=True)
        try:
            chunks=[]
            for ws in wb.worksheets:
                chunks.append(f'\n[ورقة: {ws.title}]')
                for row in ws.iter_rows(values_only=True):
                    vals=[clean_cell(x) for x in row]
                    if any(vals): chunks.append(' | '.join(vals))
            return '\n'.join(chunks)
        finally: wb.close()
    if ext == '.docx':
        from docx import Document
        doc=Document(path); chunks=[]
        chunks.extend(x.text for x in doc.paragraphs if x.text.strip())
        for ti, table in enumerate(doc.tables, 1):
            chunks.append(f'\n[جدول {ti}]')
            for row in table.rows:
                vals=[clean_cell(c.text) for c in row.cells]
                if any(vals): chunks.append(' | '.join(vals))
        return '\n'.join(chunks)
    if ext == '.pdf':
        import fitz
        doc=fitz.open(path); pages=[]
        try:
            for page in doc:
                txt=page.get_text('text').strip()
                # OCR only when the page has little/no selectable text.
                if len(re.sub(r'\s+','',txt)) < 35 or (page.get_images(full=True) and len(txt) < 600):
                    try:
                        import pytesseract
                        from PIL import Image
                        import io
                        pix=page.get_pixmap(matrix=fitz.Matrix(2,2), alpha=False)
                        img=Image.open(io.BytesIO(pix.tobytes('png')))
                        ocr=pytesseract.image_to_string(img, lang='deu+ara+eng')
                        if len(ocr.strip()) > len(txt): txt=ocr
                    except Exception as exc:
                        log.warning('PDF OCR unavailable/failed: %s', exc)
                pages.append(txt)
        finally: doc.close()
        return '\n'.join(pages)
    if ext in ('.html','.htm'):
        from bs4 import BeautifulSoup
        soup=BeautifulSoup(p.read_text(encoding='utf-8', errors='replace'),'html.parser')
        for tag in soup(['script','style','noscript']): tag.decompose()
        return soup.get_text('\n', strip=True)
    if ext == '.json':
        data=json.loads(p.read_text(encoding='utf-8-sig', errors='replace'))
        return json.dumps(data, ensure_ascii=False, indent=2)
    raise ValueError('صيغة غير مدعومة. الصيغ: PDF وXLSX وCSV وTXT وDOCX وJSON وHTML')

def _json_from_ai(answer):
    answer=re.sub(r'^```(?:json)?\s*|\s*```$', '', answer.strip(), flags=re.I)
    try: return json.loads(answer)
    except json.JSONDecodeError:
        match=re.search(r'\[\s*\{.*\}\s*\]', answer, flags=re.S)
        if match: return json.loads(match.group(0))
        match=re.search(r'\{.*\}', answer, flags=re.S)
        if match: return json.loads(match.group(0))
        raise

def _normalize_ai_items(data):
    if isinstance(data, dict): data=data.get('words', data.get('items', data.get('data', [])))
    out=[]
    if not isinstance(data, list): return out
    for obj in data:
        if isinstance(obj, (list,tuple)) and len(obj)>=2:
            obj={'word':obj[0], 'meaning':obj[1], 'example':obj[2] if len(obj)>2 else '', 'translation':obj[3] if len(obj)>3 else ''}
        if not isinstance(obj,dict): continue
        low={normalize_key(k):v for k,v in obj.items()}
        word=clean_cell(low.get('word', low.get('german', low.get('deutsch', low.get('الكلمه','')))))
        meaning=clean_cell(low.get('meaning', low.get('arabic', low.get('bedeutung', low.get('المعنى','')))))
        example=clean_cell(low.get('example', low.get('beispiel', low.get('المثال',''))))
        translation=clean_cell(low.get('translation', low.get('ترجمه المثال','')))
        # A vocabulary item must contain a German expression and a meaning.
        if word and meaning and re.search(r'[A-Za-zÄÖÜäöüß]', word):
            out.append({'word':word.strip(' \t-–:;'), 'meaning':meaning, 'example':example or '—', 'translation':translation or 'غير متوفرة في الملف'})
    return out

def normalize_key(value):
    value=str(value).casefold().strip()
    value=value.replace('ä','ae').replace('ö','oe').replace('ü','ue').replace('ß','ss')
    value=re.sub(r'[ًٌٍَُِّْـ]','',value)
    value=value.replace('أ','ا').replace('إ','ا').replace('آ','ا').replace('ة','ه').replace('ى','ي')
    return re.sub(r'[^a-z0-9\u0600-\u06ff]+','',value)

def _simple_line_extract(raw):
    """Offline fallback for common German/Arabic pairs in loosely formatted text."""
    out=[]
    for line in raw.splitlines():
        line=clean_cell(line)
        if not line or len(line)>700: continue
        # Split table cells and common separators without requiring header names.
        parts=[clean_cell(x) for x in re.split(r'\s*(?:\||\t|;|\s+[—–-]\s+|\s*:\s*)\s*',line, maxsplit=5) if clean_cell(x)]
        de=next((x for x in parts if re.search(r'[A-Za-zÄÖÜäöüß]',x) and not re.search(r'[\u0600-\u06ff]',x)), '')
        ar=next((x for x in parts if re.search(r'[\u0600-\u06ff]',x)), '')
        if de and ar and len(de)<=120 and len(ar)<=220:
            # Keep the German phrase only, not a whole mixed explanatory sentence.
            de=re.sub(r'\s*\([^)]*\)\s*',' ',de).strip(' .,:;–—-')
            if de:
                out.append({'word':de,'meaning':ar,'example':'—','translation':'غير متوفرة في الملف'})
    return out

async def extract_upload_words_smart(path, ext):
    raw=_read_file_as_text(path,ext)
    if not raw or not raw.strip(): return []
    # Ask AI even if a table parser could guess columns: source layouts vary widely.
    ai_items=[]
    if DEEPSEEK_API_KEY:
        chunks=[raw[i:i+10000] for i in range(0,len(raw),10000)]
        for chunk_no, chunk in enumerate(chunks,1):
            prompt=(
              'استخرج كل مفردات اللغة الألمانية الموجودة فعلًا في المحتوى، مهما كان التنسيق: '
              'جدول، أعمدة بلا عناوين، قوائم، سطور، فقرات، نص مختلط أو بيانات JSON. '
              'اربط كل كلمة/عبارة ألمانية بالمعنى العربي المقابل لها اعتمادًا على السياق. '
              'إذا لم يوجد معنى عربي صريح لكن معنى الكلمة واضح، ترجمها للعربية ترجمة صحيحة. '
              'استخرج الأمثلة الألمانية وترجمتها إن وُجدت، ولا تشترط وجود عناوين أعمدة. '
              'تجاهل أرقام الصفحات والعناوين العامة والترويسات. لا تعتبر الكلمات الإنجليزية أو العربية كلمات ألمانية. '
              'لا تنشئ مفردات لا وجود لها في المصدر. أعد JSON صالحًا فقط بهذا الشكل: '
              '[{"word":"...","meaning":"...","example":"...","translation":"..."}]. '
              'إذا لم توجد أمثلة، اترك example وtranslation فارغين.\n\n'
              f'الجزء {chunk_no}/{len(chunks)} من الملف:\n{chunk}'
            )
            try:
                answer=await call_deepseek([
                  {'role':'system','content':'أنت محرك استخراج مفردات ألمانية من مستندات غير منظمة. الدقة أهم من التخمين. أخرج JSON فقط.'},
                  {'role':'user','content':prompt}
                ])
                ai_items.extend(_normalize_ai_items(_json_from_ai(answer)))
            except Exception as exc:
                log.exception('AI extraction failed for chunk %s: %s',chunk_no,exc)
                # Continue other chunks; use local extraction if AI is unavailable.
    # Local fallback ensures basic two-column/free-text files still work without API.
    if not ai_items: ai_items=_simple_line_extract(raw)
    unique=[]; seen=set()
    for item in ai_items:
        key=re.sub(r'\W+','',item['word'].casefold())
        if key and key not in seen:
            seen.add(key); unique.append(item)
    return unique

async def upload_prompt(update:Update,context:ContextTypes.DEFAULT_TYPE):
    context.user_data['awaiting_vocab_file']=True
    await update.effective_message.reply_text('📂 ابعت ملف الكلمات الآن كمستند. الصيغ: PDF وXLSX وCSV وTXT وDOCX وJSON وHTML. هحاول أستخرج الكلمات والمعاني مهما كان ترتيبها أو شكلها باستخدام AI، مع OCR لملفات PDF المصورة.')
async def file_upload(update:Update,context:ContextTypes.DEFAULT_TYPE):
    doc=update.message.document
    if not doc: return
    filename=(doc.file_name or '').strip(); ext=Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS: await update.message.reply_text('صيغة الملف غير مدعومة. أرسل PDF أو XLSX أو CSV أو TXT أو DOCX أو JSON أو HTML.'); return
    if doc.file_size and doc.file_size>15*1024*1024: await update.message.reply_text('حجم الملف أكبر من 15 ميجابايت.'); return
    fd,path=tempfile.mkstemp(suffix=ext); os.close(fd)
    try:
        tg_file=await context.bot.get_file(doc.file_id); await tg_file.download_to_drive(path)
        items=await extract_upload_words_smart(path,ext)
    except Exception as exc:
        log.exception('File import failed'); await update.message.reply_text(f'لم أستطع استخراج الكلمات من الملف: {str(exc)[:300]}'); return
    finally:
        if os.path.exists(path): os.remove(path)
    unique=[]; seen=set()
    for item in items:
        key=item['word'].casefold()
        if key not in seen: seen.add(key); unique.append(item)
    if not unique:
        await update.message.reply_text(
            'لم يتم العثور على كلمات قابلة للاستيراد.\n'
            f'حالة AI: {"مفعّل" if DEEPSEEK_API_KEY else "غير مفعّل — أضف DEEPSEEK_API_KEY في Railway Variables"}.\n'
            'تأكد أن الملف غير تالف وأنه يحتوي على نص أو صور واضحة. '
            'لو PDF مصوّرًا، النسخة الجديدة تستخدم OCR عند تثبيت مكونات Docker المطلوبة.'
        )
        return
    context.user_data['pending_vocab_words']=unique; context.user_data['pending_import_filename']=filename
    lines=[f'📄 الملف: {html.escape(filename)}',f'استخرجت {len(unique)} مدخلًا. معاينة أول 10:']
    for i,item in enumerate(unique[:10],1): lines.append(f"\n{i}) {html.escape(item['word'])}\nالمعنى: {html.escape(item['meaning'])}\nالمثال: {html.escape(item['example'])}\nالترجمة: {html.escape(item['translation'])}")
    lines.append('\nللحفظ اكتب /import_confirm، وللإلغاء /import_cancel.'); await update.message.reply_text('\n'.join(lines),parse_mode='HTML')
async def import_confirm(update:Update,context:ContextTypes.DEFAULT_TYPE):
    items=context.user_data.get('pending_vocab_words')
    if not items: await update.effective_message.reply_text('لا يوجد ملف جاهز للحفظ. استخدم /upload أولًا.'); return
    uid=update.effective_user.id; existing={w['word'].casefold() for w in get_words(uid)}; saved=skipped=0
    for item in items:
        if item['word'].casefold() in existing: skipped+=1; continue
        add_word(uid,item['word'],item['meaning'],item['example'],item['translation']); existing.add(item['word'].casefold()); saved+=1
    filename=context.user_data.pop('pending_import_filename','الملف'); context.user_data.pop('pending_vocab_words',None); context.user_data.pop('awaiting_vocab_file',None)
    await update.effective_message.reply_text(f'✅ تم حفظ {saved} كلمة من {html.escape(filename)}.\nتم تخطي {skipped} كلمة مكررة.',parse_mode='HTML')
async def import_cancel(update:Update,context:ContextTypes.DEFAULT_TYPE):
    context.user_data.pop('pending_vocab_words',None); context.user_data.pop('pending_import_filename',None); context.user_data.pop('awaiting_vocab_file',None)
    await update.effective_message.reply_text('تم إلغاء استيراد الملف.')

async def text_router(update:Update,context:ContextTypes.DEFAULT_TYPE):
    t=update.message.text or ''; uid=update.effective_user.id
    if context.user_data.get('awaiting_ai_question'):
        context.user_data['awaiting_ai_question']=False; matched=next((w for w in get_words(uid) if w['word'].casefold() in t.casefold()),None)
        if not matched: await update.message.reply_text('لم أجد الكلمة في مكتبتك. اسأل عن كلمة محفوظة.'); return
        await explain_with_ai(update,context,matched,t); return
    if t=='🤖 اسأل المدرس AI': await ask_ai_menu(update,context)
    elif t=='⭐ كلماتي المحفوظة': await favorites_list(update,context)
    elif t=='➕ إضافة كلمة': await add_start(update,context)
    elif t=='📚 كلماتي': await list_words(update,context)
    elif t=='▶️ أرسل كلمة الآن': await next_word(update,context)
    elif t=='⏸ إيقاف': await pause(update,context)
    elif t=='▶️ استكمال': await resume(update,context)
    elif t=='📊 إحصائياتي': await stats(update,context)
    elif t=='⏱ تغيير المدة': await update.message.reply_text('أرسل الأمر بهذا الشكل: /interval 1')
    else: await update.message.reply_text('استخدم أزرار القائمة أو أوامر القائمة الجانبية.')
async def menu_during_conversation(update,context):
    for k in ('word','meaning','example'): context.user_data.pop(k,None)
    await text_router(update,context); return ConversationHandler.END
async def scheduler(app:Application):
    while True:
        try:
            with db() as c: users=c.execute('SELECT * FROM users WHERE active=1').fetchall()
            now=datetime.now(timezone.utc)
            for u in users:
                try:
                    due=datetime.fromisoformat(u['next_at']) if u['next_at'] else now
                    if due<=now:
                        if get_words(u['user_id']): await deliver_next(app.bot,u['user_id'])
                        update_user(u['user_id'],next_at=(now+timedelta(minutes=int(u['interval_min']))).isoformat())
                except Exception: log.exception('Scheduled delivery failed for %s',u['user_id'])
        except Exception: log.exception('Scheduler loop failed')
        await asyncio.sleep(15)
async def post_init(app:Application):
    commands=[BotCommand('start','تشغيل البوت'),BotCommand('add','إضافة كلمة'),BotCommand('upload','إضافة ملف كلمات'),BotCommand('next','إرسال كلمة الآن'),BotCommand('interval','تغيير المدة: /interval 1'),BotCommand('pause','إيقاف الإرسال'),BotCommand('resume','استكمال الإرسال'),BotCommand('list','كلماتي'),BotCommand('favorites','كلماتي المحفوظة'),BotCommand('ai','اسأل المدرس AI'),BotCommand('stats','إحصائياتي'),BotCommand('import_confirm','تأكيد حفظ الملف'),BotCommand('import_cancel','إلغاء استيراد الملف')]
    await app.bot.set_my_commands(commands); app.create_task(scheduler(app))
def main():
    if not TOKEN: raise RuntimeError('BOT_TOKEN is missing. Set it in Railway Variables.')
    init_db(); app=Application.builder().token(TOKEN).post_init(post_init).build()
    conv=ConversationHandler(entry_points=[CommandHandler('add',add_start),MessageHandler(filters.Regex('^➕ إضافة كلمة$'),add_start)],states={WORD:[MessageHandler(filters.TEXT & ~filters.COMMAND & ~MENU_FILTER,add_word_step)],MEANING:[MessageHandler(filters.TEXT & ~filters.COMMAND & ~MENU_FILTER,add_meaning_step)],EXAMPLE:[MessageHandler(filters.TEXT & ~filters.COMMAND & ~MENU_FILTER,add_example_step)],TRANSLATION:[MessageHandler(filters.TEXT & ~filters.COMMAND & ~MENU_FILTER,add_translation_step)]},fallbacks=[CommandHandler('cancel',cancel),MessageHandler(MENU_FILTER,menu_during_conversation)],allow_reentry=True)
    app.add_handler(CommandHandler('start',start)); app.add_handler(CallbackQueryHandler(callbacks)); app.add_handler(conv)
    app.add_handler(CommandHandler('list',list_words)); app.add_handler(CommandHandler('delete',delete_word)); app.add_handler(CommandHandler('next',next_word)); app.add_handler(CommandHandler('pause',pause)); app.add_handler(CommandHandler('resume',resume)); app.add_handler(CommandHandler('interval',interval)); app.add_handler(CommandHandler('stats',stats)); app.add_handler(CommandHandler('favorites',favorites_list)); app.add_handler(CommandHandler('ai',ai_command)); app.add_handler(CommandHandler('upload',upload_prompt)); app.add_handler(CommandHandler('import_confirm',import_confirm)); app.add_handler(CommandHandler('import_cancel',import_cancel))
    app.add_handler(MessageHandler(filters.Document.ALL,file_upload)); app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,text_router)); app.run_polling(drop_pending_updates=True)
if __name__=='__main__': main()
