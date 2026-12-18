import os, sqlite3, asyncio, tempfile, logging, html, re, csv, json, urllib.request, random
from datetime import datetime, timezone, timedelta
from pathlib import Path
import edge_tts
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
from telegram.ext import Application, CommandHandler, MessageHandler, ConversationHandler, ContextTypes, filters, CallbackQueryHandler

TOKEN=os.getenv('BOT_TOKEN','').strip(); DB_PATH=os.getenv('DB_PATH','data/bot.db')
VOICE=os.getenv('TTS_VOICE','de-DE-KatjaNeural'); LANGUAGE=os.getenv('LEARNING_LANGUAGE','الألمانية 🇩🇪')
DEFAULT_INTERVAL=int(os.getenv('DEFAULT_INTERVAL_MINUTES','15'))
DEEPSEEK_API_KEY=os.getenv('DEEPSEEK_API_KEY','').strip(); DEEPSEEK_MODEL=os.getenv('DEEPSEEK_MODEL','deepseek-chat').strip()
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

async def make_audio(text,path): await edge_tts.Communicate(text=text,voice=VOICE).save(path)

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
    if not DEEPSEEK_API_KEY: raise RuntimeError('DEEPSEEK_API_KEY غير مضبوط في Railway Variables')
    payload=json.dumps({'model':DEEPSEEK_MODEL,'messages':messages,'temperature':0.2,'max_tokens':900}).encode()
    req=urllib.request.Request(DEEPSEEK_BASE_URL,data=payload,headers={'Authorization':f'Bearer {DEEPSEEK_API_KEY}','Content-Type':'application/json'},method='POST')
    def request():
        with urllib.request.urlopen(req,timeout=45) as response: return json.loads(response.read().decode())
    result=await asyncio.to_thread(request); return result['choices'][0]['message']['content'].strip()

async def explain_with_ai(update,context,item,question=None):
    if not DEEPSEEK_API_KEY:
        await update.effective_message.reply_text('🤖 أضف DEEPSEEK_API_KEY في Railway → Variables لتفعيل المدرس AI.'); return
    source=f"الكلمة: {item['word']}\nالمعنى: {item['meaning']}\nالمثال: {item['example']}\nترجمة المثال: {item['translation']}\nالقاعدة: {grammar_from_word(item['word'])}"
    system='أنت مدرس ألماني يشرح بالعربية. التزم حصريًا ببيانات الدرس التالية. لا تخترع معلومات أو أمثلة. إذا كانت المعلومة غير موجودة فقل: هذه المعلومة غير موجودة في الملف التعليمي المضاف.\n\n'+source
    try:
        answer=await call_deepseek([{'role':'system','content':system},{'role':'user','content':question or 'اشرح الكلمة ومثالها والقاعدة الموجودة في بياناتها.'}])
        await update.effective_message.reply_text('🤖 <b>شرح المدرس</b>\n\n'+html.escape(answer),parse_mode='HTML')
    except Exception:
        log.exception('DeepSeek request failed'); await update.effective_message.reply_text('تعذر الحصول على شرح AI. راجع إعدادات DeepSeek.')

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

# File import helpers: normalize headers, detect flexible columns, then DeepSeek fallback.
def clean_cell(v):
    if v is None: return ''
    return re.sub(r'\s+',' ',str(v)).strip()
def normalize_header(value):
    value=clean_cell(value).casefold(); value=re.sub(r'[ًٌٍَُِّْـ]','',value)
    value=value.replace('أ','ا').replace('إ','ا').replace('آ','ا').replace('ة','ه').replace('ى','ي')
    value=re.sub(r'[+＋]',' ',value)
    return re.sub(r'[^a-z0-9\u0600-\u06ff]+',' ',value).strip()
ALIASES={
 'word':('word','german','deutsch','الكلمه','الكلمه الالمانيه','الالماني','الفعل','الفعل الالماني','الفعل حرف الجر','الفعل مع حرف الجر','الفعل حرف جر','verb','ausdruck','wort'),
 'meaning':('meaning','arabic','المعنى','معنى','معنى الكلمه','الترجمه العربيه','بالعربي','erklarung','bedeutung'),
 'example':('example','sentence','beispiel','مثال','مثال سريع','الجمله','مثال بالالماني','المثال الالماني','satz'),
 'translation':('translation','ترجمه المثال','ترجمه الجمله','ترجمه','المعنى العربي للمثال','ترجمة المثال','satzubersetzung')}
def _find_columns(header):
    normalized=[normalize_header(x) for x in header]; found={}
    for key,names in ALIASES.items():
        aliases=[normalize_header(x) for x in names]
        for i,cell in enumerate(normalized):
            if cell and any(cell==a or (len(a)>=4 and a in cell) for a in aliases): found[key]=i; break
    return found
def _split_row(row):
    vals=[clean_cell(x) for x in row]
    if len(vals)==1:
        parts=re.split(r'\s*[|;\t]\s*',vals[0])
        if len(parts)>1: vals=[clean_cell(x) for x in parts]
    return vals
def _rows_to_items(rows):
    rows=[_split_row(r) for r in rows if r and any(clean_cell(x) for x in r)]
    if not rows: return []
    header_index,columns=None,{}
    for i,row in enumerate(rows[:5]):
        candidate=_find_columns(row)
        if 'word' in candidate and 'meaning' in candidate: header_index,columns=i,candidate; break
    output=[]
    if header_index is not None:
        for row in rows[header_index+1:]:
            def get(key):
                idx=columns.get(key); return clean_cell(row[idx]) if idx is not None and idx<len(row) else ''
            word,meaning=get('word'),get('meaning'); example,translation=get('example'),get('translation')
            if word and meaning: output.append({'word':word,'meaning':meaning,'example':example or '—','translation':translation or 'غير متوفرة في الملف'})
        return output
    for row in rows:
        if len(row)<2: continue
        normalized=[normalize_header(x) for x in row]
        if any(x in ('word','german','deutsch','الكلمه','المعنى','معني') for x in normalized): continue
        if len(row)>=4: word,meaning,example,translation=row[:4]
        elif len(row)==3: word,meaning,example=row; translation=''
        else: word,meaning=row[:2]; example=translation=''
        if word and meaning: output.append({'word':word,'meaning':meaning,'example':example or '—','translation':translation or 'غير متوفرة في الملف'})
    return output
def _read_file_as_rows(path,ext):
    ext=ext.lower()
    if ext=='.xlsx':
        from openpyxl import load_workbook
        wb=load_workbook(path,read_only=True,data_only=True)
        try:
            rows=[]
            for ws in wb.worksheets: rows.extend(list(ws.iter_rows(values_only=True)))
            return rows
        finally: wb.close()
    if ext=='.csv':
        raw=Path(path).read_text(encoding='utf-8-sig',errors='replace')
        try: dialect=csv.Sniffer().sniff(raw[:8000],delimiters=',;\t|')
        except csv.Error: dialect=csv.excel
        return list(csv.reader(raw.splitlines(),dialect))
    if ext=='.txt':
        return [re.split(r'\s*[|;\t]\s*',line.strip()) for line in Path(path).read_text(encoding='utf-8-sig',errors='replace').splitlines() if line.strip() and not line.strip().startswith('#')]
    if ext=='.pdf':
        import fitz
        doc=fitz.open(path)
        try: text='\n'.join(page.get_text('text') for page in doc)
        finally: doc.close()
        rows=[]
        for line in text.splitlines():
            line=line.strip()
            if not line: continue
            parts=re.split(r'\s*[|;\t]\s*',line) if re.search(r'[|;\t]',line) else re.split(r'\s{2,}',line)
            if len(parts)>=2: rows.append(parts)
        return rows
    if ext=='.docx':
        from docx import Document
        doc=Document(path); rows=[]
        for table in doc.tables:
            for row in table.rows: rows.append([cell.text for cell in row.cells])
        if not rows: rows=[[line] for line in '\n'.join(p.text for p in doc.paragraphs).splitlines() if line.strip()]
        return rows
    if ext=='.json':
        data=json.loads(Path(path).read_text(encoding='utf-8-sig',errors='replace'))
        if isinstance(data,dict): data=data.get('words',data.get('data',[data]))
        if isinstance(data,list) and data and isinstance(data[0],dict):
            keys=list(dict.fromkeys(k for obj in data if isinstance(obj,dict) for k in obj.keys()))
            return [keys]+[[obj.get(k,'') for k in keys] for obj in data if isinstance(obj,dict)]
        return data if isinstance(data,list) else []
    if ext in ('.html','.htm'):
        from bs4 import BeautifulSoup
        soup=BeautifulSoup(Path(path).read_text(encoding='utf-8',errors='replace'),'html.parser')
        return [[cell.get_text(' ',strip=True) for cell in tr.find_all(['th','td'])] for tr in soup.find_all('tr')]
    raise ValueError('صيغة غير مدعومة. الصيغ: PDF وXLSX وCSV وTXT وDOCX وJSON وHTML')
def extract_upload_words(path,ext): return _rows_to_items(_read_file_as_rows(path,ext))
async def extract_upload_words_smart(path,ext):
    items=extract_upload_words(path,ext)
    if items: return items
    rows=_read_file_as_rows(path,ext); raw='\n'.join(' | '.join(clean_cell(x) for x in row) for row in rows)[:24000]
    if not raw.strip(): return []
    if not DEEPSEEK_API_KEY: raise RuntimeError('لم أستطع تحديد الأعمدة تلقائيًا. أضف DEEPSEEK_API_KEY لتفعيل تنظيم الملفات غير القياسية.')
    prompt=('حوّل محتوى الملف التالي إلى JSON فقط، على هيئة مصفوفة من كائنات. كل كائن يحتوي word وmeaning وexample وtranslation. '
      'word هو الكلمة/الفعل الألماني، meaning معناها العربي، example المثال الألماني، translation ترجمة المثال بالعربية. '
      'استنتج الأعمدة من أسماء مثل: الفعل + حرف الجر، المعنى، مثال سريع. إذا لم توجد ترجمة اتركها فارغة. '
      'لا تخترع بيانات، وتجاهل العناوين وأرقام الصفحات. أعد JSON صالحًا فقط.\n\n'+raw)
    answer=await call_deepseek([{'role':'system','content':'أنت أداة لاستخراج وتنظيم بيانات الجداول. لا تضف أي بيانات غير موجودة.'},{'role':'user','content':prompt}])
    answer=re.sub(r'^```(?:json)?\s*|\s*```$','',answer.strip(),flags=re.I); data=json.loads(answer)
    if isinstance(data,dict): data=data.get('words',data.get('data',[]))
    result=[]
    for obj in data if isinstance(data,list) else []:
        if not isinstance(obj,dict): continue
        word,meaning=clean_cell(obj.get('word')),clean_cell(obj.get('meaning'))
        if word and meaning: result.append({'word':word,'meaning':meaning,'example':clean_cell(obj.get('example')) or '—','translation':clean_cell(obj.get('translation')) or 'غير متوفرة في الملف'})
    return result

async def upload_prompt(update:Update,context:ContextTypes.DEFAULT_TYPE):
    context.user_data['awaiting_vocab_file']=True
    await update.effective_message.reply_text('📂 ابعت ملف الكلمات الآن كمستند. الصيغ المدعومة: PDF وXLSX وCSV وTXT وDOCX وJSON وHTML. سيحاول البوت اكتشاف الأعمدة تلقائيًا.')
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
    if not unique: await update.message.reply_text('لم أجد كلمات قابلة للاستيراد. تأكد أن الملف يحتوي على كلمات ومعاني، وأن PDF نصي وليس صورًا ممسوحة.'); return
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
