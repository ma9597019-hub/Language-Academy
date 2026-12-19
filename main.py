import os, sqlite3, asyncio, tempfile, logging, html, re, csv, json, urllib.request, urllib.error, random
import io, uuid, codecs, unicodedata
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path
import edge_tts
from telegram import Update, ReplyKeyboardMarkup, KeyboardButton, InlineKeyboardMarkup, InlineKeyboardButton, BotCommand
from telegram.ext import Application, CommandHandler, MessageHandler, ConversationHandler, ContextTypes, filters, CallbackQueryHandler, TypeHandler, ApplicationHandlerStop

TOKEN=os.getenv('BOT_TOKEN','').strip(); DB_PATH=os.getenv('DB_PATH','data/bot.db')
# ---- Access control: who may use the bot ----
# ADMIN_IDS      : Telegram numeric IDs (comma separated) that can run /allow /disallow /users. Always allowed.
# ALLOWED_USER_IDS: fixed allow-list. Extra users can be added at runtime by an admin with /allow <id>.
# If both variables are empty the bot stays open to everyone (old behaviour).
def _ids(name): return {int(x) for x in re.findall(r'-?\d+',os.getenv(name,''))}
ADMIN_IDS=_ids('ADMIN_IDS')|_ids('ADMIN_ID'); ALLOWED_IDS=_ids('ALLOWED_USER_IDS')
# MAX_USERS: hard cap on people who can use the bot (default 2). Strangers get NO reply at all (the bot looks dead to them).
MAX_USERS=int(os.getenv('MAX_USERS','2') or 2)
VOICE=os.getenv('TTS_VOICE','de-DE-KatjaNeural'); LANGUAGE=os.getenv('LEARNING_LANGUAGE','الألمانية 🇩🇪')
DEFAULT_INTERVAL=int(os.getenv('DEFAULT_INTERVAL_MINUTES','15'))
# ---- AI provider (all OpenAI-compatible) ----
# Free options: groq | gemini | openrouter | custom (AI_BASE_URL + AI_API_KEY + AI_MODEL). Paid: qwen | deepseek.
# AI_PROVIDER picks one explicitly; otherwise the first provider whose key variable exists is used.
QWEN_API_KEY=(os.getenv('QWEN_API_KEY') or os.getenv('DASHSCOPE_API_KEY') or '').strip()
AI_PRESETS={
    'groq':('Groq','GROQ_API_KEY','https://api.groq.com/openai/v1/chat/completions','openai/gpt-oss-120b'),
    'gemini':('Gemini','GEMINI_API_KEY','https://generativelanguage.googleapis.com/v1beta/openai/chat/completions','gemini-2.5-flash'),
    'openrouter':('OpenRouter','OPENROUTER_API_KEY','https://openrouter.ai/api/v1/chat/completions','openai/gpt-oss-120b:free'),
    'custom':('AI','AI_API_KEY','',''),
}
def _pick_provider():
    forced=os.getenv('AI_PROVIDER','').strip().lower()
    if forced: return forced
    if QWEN_API_KEY: return 'qwen'
    for name,(_,var,_,_) in AI_PRESETS.items():
        if os.getenv(var,'').strip(): return name
    return 'deepseek'
AI_PROVIDER=_pick_provider()
AI_FREE=AI_PROVIDER in AI_PRESETS          # free tiers: small chunks, one request at a time, wait on 429
if AI_PROVIDER=='qwen':
    AI_NAME='Qwen'
    DEEPSEEK_API_KEY=QWEN_API_KEY; DEEPSEEK_MODEL=os.getenv('QWEN_MODEL','qwen-flash').strip()
    # API keys are region-specific: Singapore (default), US: dashscope-us..., Beijing: dashscope.aliyuncs.com, HK: cn-hongkong.dashscope...
    DEEPSEEK_BASE_URL=os.getenv('QWEN_BASE_URL','https://dashscope-intl.aliyuncs.com/compatible-mode/v1/chat/completions').strip()
elif AI_PROVIDER in AI_PRESETS:
    AI_NAME,_var,_url,_model=AI_PRESETS[AI_PROVIDER]
    DEEPSEEK_API_KEY=(os.getenv(_var) or os.getenv('AI_API_KEY') or '').strip()
    DEEPSEEK_MODEL=(os.getenv('AI_MODEL') or _model).strip(); DEEPSEEK_BASE_URL=(os.getenv('AI_BASE_URL') or _url).strip()
else:
    AI_NAME='DeepSeek'
    DEEPSEEK_API_KEY=os.getenv('DEEPSEEK_API_KEY','').strip(); DEEPSEEK_MODEL=os.getenv('DEEPSEEK_MODEL','deepseek-flash').strip()
    DEEPSEEK_BASE_URL=os.getenv('DEEPSEEK_BASE_URL','https://api.deepseek.com/chat/completions').strip()
logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s'); log=logging.getLogger(__name__)
WORD,MEANING,EXAMPLE,TRANSLATION=range(4)
SUPPORTED_EXTENSIONS={'.pdf','.csv','.tsv','.xlsx','.xlsm','.txt','.docx','.json','.html','.htm'}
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
        c.execute('CREATE TABLE IF NOT EXISTS allowed_users (user_id INTEGER PRIMARY KEY, added_at TEXT NOT NULL)')
        cols={r[1] for r in c.execute('PRAGMA table_info(words)')}
        if 'import_batch' not in cols: c.execute('ALTER TABLE words ADD COLUMN import_batch TEXT')
        if 'translation_ai' not in cols: c.execute('ALTER TABLE words ADD COLUMN translation_ai INTEGER NOT NULL DEFAULT 0')

def access_restricted():
    return bool(ADMIN_IDS or ALLOWED_IDS)

def effective_allowed():
    """Ordered allow-list capped at MAX_USERS: admins first, then ALLOWED_USER_IDS, then users added with /allow."""
    with db() as c: dyn=[r['user_id'] for r in c.execute('SELECT user_id FROM allowed_users ORDER BY added_at, rowid')]
    ordered=[]
    for uid in sorted(ADMIN_IDS)+sorted(ALLOWED_IDS)+dyn:
        if uid not in ordered: ordered.append(uid)
    return ordered[:MAX_USERS]

def is_allowed(uid):
    if not access_restricted(): return True
    return uid in effective_allowed()

def allow_user(uid):
    """Returns False when the cap is already reached."""
    if uid in effective_allowed(): return True
    if len(effective_allowed())>=MAX_USERS: return False
    with db() as c: c.execute('INSERT OR IGNORE INTO allowed_users(user_id,added_at) VALUES(?,?)',(uid,datetime.now(timezone.utc).isoformat()))
    return uid in effective_allowed()

def disallow_user(uid):
    with db() as c: return c.execute('DELETE FROM allowed_users WHERE user_id=?',(uid,)).rowcount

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
    item=dict(item)
    if item.get('example') not in (None,'','—') and item.get('translation') in (None,'','—') and DEEPSEEK_API_KEY:
        try:                                  # missing example translation -> translate once with AI and remember it
            res=await asyncio.wait_for(translate_examples_for([item]),timeout=40)
            if item['id'] in res: item['translation']=res[item['id']]; item['translation_ai']=1
        except Exception as exc: log.warning('On-demand example translation failed: %s',exc)
    tr=html.escape(item['translation'])+(' <i>(ترجمة تلقائية)</i>' if item.get('translation_ai') and item['translation'] not in ('','—') else '')
    caption=f"🇩🇪 <b>DEUTSCH LERNEN</b>\n━━━━━━━━━━━━━━\n📚 <b>{html.escape(item['word'])}</b>\n🇪🇬 <b>المعنى:</b> {html.escape(item['meaning'])}\n\n📝 <b>Beispiel | مثال</b>\n{html.escape(item['example'])}\n🇪🇬 <b>ترجمة المثال:</b> {tr}\n\n📌 <b>Grammatik | القاعدة:</b> {html.escape(grammar_from_word(item['word']))}"
    await bot.send_message(chat_id=chat_id,text=caption,parse_mode='HTML',reply_markup=word_keyboard(item['id']))

async def ai_json(messages,max_tokens):
    """AI call that survives free-tier quirks: waits on 429, drops optional fields on 400, stops on 401/402."""
    jm,minimal,last=True,False,None
    for attempt in range(3):
        try:
            return await call_deepseek(messages,max_tokens=max_tokens,json_mode=jm,**({'minimal':True} if minimal else {}))
        except Exception as exc:
            last=exc; err=str(exc)
            if any(c in err for c in ('HTTP 401','HTTP 402')): break
            if 'HTTP 429' in err: await asyncio.sleep(20*(attempt+1)); continue
            if 'HTTP 400' in err and not minimal: jm,minimal=False,True; continue
            await asyncio.sleep(1.5*(attempt+1))
    raise last

async def translate_examples_for(items):
    """items: dicts with id/example. Returns {id: arabic} and stores it in SQLite (translation_ai=1)."""
    payload=[{'id':i['id'],'de':i['example']} for i in items]
    prompt=('Translate each German example sentence into clear Modern Standard Arabic. Keep the meaning exact, do not add or explain anything. '
            'Reply with JSON only: {"items":[{"id":<same id>,"ar":"<Arabic translation>"}]}\n\n'+json.dumps(payload,ensure_ascii=False))
    ans=await ai_json([{'role':'system','content':'You are a precise German-to-Arabic translator. Reply with JSON only.'},{'role':'user','content':prompt}],max_tokens=min(3000,200+len(items)*120))
    data=_json_from_ai(ans)
    rows=data.get('items',data.get('translations',[])) if isinstance(data,dict) else data
    wanted={i['id'] for i in items}; out={}
    for r in rows if isinstance(rows,list) else []:
        if not isinstance(r,dict): continue
        try: wid=int(r.get('id'))
        except (TypeError,ValueError): continue
        ar=clean_sentence(r.get('ar') or r.get('translation') or '')
        if wid in wanted and has_ar(ar) and len(ar)<=400: out[wid]=ar
    if out:
        with db() as c: c.executemany("UPDATE words SET translation=?,translation_ai=1 WHERE id=? AND (translation='—' OR translation='')",[(v,k) for k,v in out.items()])
    return out

def words_missing_translation(uid):
    with db() as c: return [dict(r) for r in c.execute("SELECT id,example FROM words WHERE user_id=? AND example NOT IN ('','—') AND (translation='—' OR translation='') ORDER BY id",(uid,))]

async def translate_examples_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    uid=update.effective_user.id; msg=update.effective_message
    if not DEEPSEEK_API_KEY: await msg.reply_text('🤖 أضف مفتاح AI (مثل GROQ_API_KEY) في Variables أولًا.'); return
    todo=words_missing_translation(uid)
    if not todo: await msg.reply_text('كل الأمثلة عندها ترجمة ✅'); return
    status=await msg.reply_text(f'⏳ جاري ترجمة {len(todo)} مثال بالـAI...')
    done=failed=0; error=''
    for k in range(0,len(todo),15):
        chunk=todo[k:k+15]
        try:
            res=await translate_examples_for(chunk); done+=len(res); failed+=len(chunk)-len(res)
        except Exception as exc:
            failed+=len(chunk); error=friendly_ai_error(exc); log.warning('translate_examples chunk failed: %s',exc)
            if any(c in str(exc) for c in ('HTTP 401','HTTP 402')): failed+=len(todo)-k-len(chunk); break
    try: await status.delete()
    except Exception: pass
    await msg.reply_text(f'✅ تمت ترجمة {done} مثال.'+(f'\n⚠️ تعذّر {failed}. '+error if failed else '')+'\nالترجمة تلقائية بالـAI وتظهر عليها علامة (ترجمة تلقائية).')

def get_word_by_id(uid,wid):
    with db() as c: return c.execute('SELECT * FROM words WHERE id=? AND user_id=?',(wid,uid)).fetchone()

def get_favorite_words(uid):
    with db() as c: return c.execute('SELECT w.* FROM words w JOIN favorites f ON f.word_id=w.id WHERE f.user_id=? ORDER BY w.id',(uid,)).fetchall()

def friendly_ai_error(msg):
    m=str(msg)
    if 'HTTP 402' in m or 'Insufficient Balance' in m or 'Arrearage' in m or 'good standing' in m:
        return f'رصيد حساب {AI_NAME} غير كافٍ أو الحساب متأخر السداد. اشحن الرصيد ثم أعد المحاولة.'
    if 'HTTP 401' in m or 'invalid_api_key' in m or 'Incorrect API key' in m:
        return f'مفتاح {AI_NAME} API غير صحيح أو منتهي (401). راجع المفتاح في Variables' + (' ورابط QWEN_BASE_URL.' if AI_PROVIDER=='qwen' else '.')
    if 'HTTP 429' in m or 'rate limit' in m.lower() or 'quota' in m.lower(): return f'وصلت لحد الاستخدام المجاني في {AI_NAME} (429). انتظر دقيقة أو يوم حسب الحد، ثم أعد المحاولة.'
    if 'error code: 1010' in m or 'HTTP 403' in m: return f'{AI_NAME} رفض الطلب (403). غالبًا حجب Cloudflare أو مفتاح/منطقة غير مسموحة. تأكد من المفتاح وأن سيرفرك غير محجوب.'
    if 'HTTP 404' in m or 'model_not_found' in m: return f'اسم الموديل غير متاح لحسابك أو منطقتك. غيّر {"QWEN_MODEL" if AI_PROVIDER=="qwen" else ("AI_MODEL" if AI_FREE else "DEEPSEEK_MODEL")}.'
    return m


def build_ai_payload(messages,max_tokens=4000,json_mode=False,minimal=False):
    body={'model':DEEPSEEK_MODEL,'messages':messages,'temperature':0.1,'max_tokens':max_tokens}
    if minimal:                                   # retry shape after HTTP 400: only universally supported fields
        return body
    if AI_PROVIDER=='qwen':
        # Qwen3.x hybrid models may think by default; we want a direct answer (set QWEN_ENABLE_THINKING=1 to allow it).
        if os.getenv('QWEN_ENABLE_THINKING','0')!='1': body['enable_thinking']=False
    elif AI_PROVIDER=='groq':
        if DEEPSEEK_MODEL.startswith('openai/gpt-oss'): body['reasoning_effort']='low'     # shorter hidden reasoning = fewer tokens
    elif AI_PROVIDER=='deepseek':
        body['thinking']={'type':'disabled'}
    if json_mode: body['response_format']={'type':'json_object'}
    return body


async def call_deepseek(messages,max_tokens=4000,json_mode=False,minimal=False):
    if not DEEPSEEK_API_KEY:
        raise RuntimeError('مفتاح الـAI غير موجود: أضف GROQ_API_KEY أو GEMINI_API_KEY أو QWEN_API_KEY أو DEEPSEEK_API_KEY في Variables')
    payload=json.dumps(build_ai_payload(messages,max_tokens,json_mode,minimal), ensure_ascii=False).encode('utf-8')
    req=urllib.request.Request(
        DEEPSEEK_BASE_URL, data=payload,
        # Cloudflare-fronted APIs (Groq, ...) reject urllib's default User-Agent with 403 / error code 1010
        headers={'Authorization':f'Bearer {DEEPSEEK_API_KEY}','Content-Type':'application/json','Accept':'application/json','User-Agent':'GermanVocabBot/1.0 (+python)'},
        method='POST'
    )
    def request():
        try:
            with urllib.request.urlopen(req,timeout=120) as response:
                body=response.read().decode('utf-8','replace')
        except urllib.error.HTTPError as exc:
            detail=exc.read().decode('utf-8','replace')[:1200]
            raise RuntimeError(f'{AI_NAME} HTTP {exc.code}: {detail}') from exc
        except Exception as exc:
            raise RuntimeError(f'{AI_NAME} connection error: {type(exc).__name__}: {exc}') from exc
        try:
            data=json.loads(body)
            content=data['choices'][0]['message'].get('content')
            if not content or not str(content).strip():
                raise RuntimeError(f'{AI_NAME} returned empty content: {body[:500]}')
            return str(content).strip()
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f'Unexpected {AI_NAME} response: {body[:1000]}') from exc
    return await asyncio.to_thread(request)

async def explain_with_ai(update,context,item,question=None):
    if not DEEPSEEK_API_KEY:
        await update.effective_message.reply_text('🤖 أضف GROQ_API_KEY (مجاني) أو أي مفتاح AI آخر في Variables لتفعيل المدرس AI.'); return
    source=f"الكلمة: {item['word']}\nالمعنى: {item['meaning']}\nالمثال: {item['example']}\nترجمة المثال: {item['translation']}\nالقاعدة: {grammar_from_word(item['word'])}"
    system='أنت مدرس ألماني يشرح بالعربية. التزم حصريًا ببيانات الدرس التالية. لا تخترع معلومات أو أمثلة. إذا كانت المعلومة غير موجودة فقل: هذه المعلومة غير موجودة في الملف التعليمي المضاف.\n\n'+source
    try:
        answer=await call_deepseek([{'role':'system','content':system},{'role':'user','content':question or 'اشرح الكلمة ومثالها والقاعدة الموجودة في بياناتها.'}])
        await update.effective_message.reply_text('🤖 <b>شرح المدرس</b>\n\n'+html.escape(answer),parse_mode='HTML')
    except Exception as exc:
        log.exception('AI request failed')
        detail=str(exc).replace(DEEPSEEK_API_KEY,'[API KEY]')[:500]
        await update.effective_message.reply_text('تعذر الحصول على شرح AI. سبب المشكلة:\n'+friendly_ai_error(detail))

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

# =====================================================================
# Smart vocabulary importer (German word + Arabic meaning [+ example])
# Pipeline: read file -> structured rows -> header/column/script analysis
#           -> validation -> optional AI fallback (grounded) -> SQLite
# =====================================================================
IMPORT_MAX_BYTES = int(os.getenv('IMPORT_MAX_MB', '15')) * 1024 * 1024
OCR_LANGS = os.getenv('OCR_LANGS', 'deu+ara+eng')
OCR_MAX_PAGES = int(os.getenv('OCR_MAX_PAGES', '60'))
OCR_DPI = int(os.getenv('OCR_DPI', '300'))
AI_CHUNK_CHARS = int(os.getenv('AI_CHUNK_CHARS', '2000' if AI_FREE else '3200'))
AI_MAX_OUT = int(os.getenv('AI_MAX_OUT', '3000' if AI_FREE else '6000'))
AI_MAX_CHUNKS = int(os.getenv('AI_MAX_CHUNKS', '40'))
AI_CONCURRENCY = int(os.getenv('AI_CONCURRENCY', '1' if AI_FREE else '3'))
WORD_MAX_TOKENS = 8
MAX_ROWS_PER_UNIT = 50000

AR_LETTER_RE = re.compile(r'[\u0621-\u064a\u066e-\u06d3\u06fa-\u06ff\u0750-\u077f\u08a0-\u08ff]')
LAT_LETTER_RE = re.compile(r'[A-Za-z\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u00ff\u1e9e]')
INVISIBLE_RE = re.compile(r'[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\u00ad\u0640]')
TOKEN_RE = re.compile(r"[^\W\d_]+(?:['\u2019\-][^\W\d_]+)*")
EDGE_CHARS = " \t|;:=-\u2013\u2014\u060c,./\\\u2022*\u2192>\u2190<\u00b7~_#\"'\u201c\u201d\u201e\u00ab\u00bb`"

GERMAN_ARTICLES = {'der', 'die', 'das', 'ein', 'eine', 'einen', 'einem', 'einer', 'dem', 'den', 'des'}
GERMAN_COMMON = {'ich', 'du', 'er', 'sie', 'es', 'wir', 'ihr', 'nicht', 'und', 'ist', 'sind', 'mit', 'von', 'zu', 'zum', 'zur', 'auf', 'aus', 'bei', 'nach', 'für', 'fuer', 'über', 'ueber', 'im', 'am', 'um', 'wie', 'wo', 'wer', 'kein', 'keine', 'haben', 'sein', 'werden', 'auch', 'noch', 'sehr', 'schon', 'mein', 'dein', 'unser', 'wenn', 'dass', 'oder', 'aber', 'man', 'mich', 'dich', 'sich', 'hier', 'dort', 'heute', 'morgen', 'gern', 'gut', 'was'}
GRAMMAR_TERMS = {'dativ', 'akkusativ', 'genitiv', 'nominativ', 'dat', 'akk', 'gen', 'nom', 'plural', 'singular', 'präposition', 'praeposition', 'verb', 'verben', 'nomen', 'adjektiv', 'lektion', 'kapitel', 'thema', 'teil', 'seite'}
ENGLISH_COMMON = {'the', 'and', 'of', 'to', 'is', 'are', 'were', 'on', 'with', 'for', 'this', 'that', 'it', 'be', 'have', 'has', 'you', 'your', 'my', 'we', 'they', 'he', 'she', 'from', 'what', 'where', 'who', 'how', 'not', 'at', 'by', 'or', 'a', 'i', 'do', 'does', 'would', 'could', 'can'}


def tidy(value):
    """Normalize any cell/text: NFKC (also folds Arabic presentation forms), drop invisible marks."""
    if value is None:
        return ''
    s = unicodedata.normalize('NFKC', str(value))
    s = INVISIBLE_RE.sub('', s)
    return re.sub(r'\s+', ' ', s).strip()


clean_cell = tidy


def ar_count(s): return len(AR_LETTER_RE.findall(s))
def lat_count(s): return len(LAT_LETTER_RE.findall(s))
def has_ar(s): return bool(AR_LETTER_RE.search(s))
def has_lat(s): return bool(LAT_LETTER_RE.search(s))
def tokens(s): return TOKEN_RE.findall(s)
def ntok(s): return len(tokens(s))


def script_kind(s):
    a, l = ar_count(s), lat_count(s)
    if not a and not l: return None
    if a and not l: return 'A'
    if l and not a: return 'L'
    return 'M'


def normalize_key(value):
    value = str(value).casefold().strip()
    value = value.replace('ä', 'ae').replace('ö', 'oe').replace('ü', 'ue').replace('ß', 'ss')
    value = re.sub(r'[\u064b-\u065f\u0670\u0640]', '', value)
    value = value.replace('أ', 'ا').replace('إ', 'ا').replace('آ', 'ا').replace('ة', 'ه').replace('ى', 'ي')
    return re.sub(r'[^a-z0-9\u0600-\u06ff]+', '', value)


def german_score(s):
    toks = [t.casefold() for t in tokens(s)]
    if not toks: return -5.0
    sc = 0.0
    if re.search(r'[äöüÄÖÜß]', s): sc += 3
    if toks[0] in GERMAN_ARTICLES: sc += 2
    sc += sum(1 for t in toks if t in GERMAN_COMMON)
    sc -= 2 * sum(1 for t in toks if t in ENGLISH_COMMON)
    if len(toks) == 1:
        if s[:1].isupper(): sc += 1
        if re.search(r'(ung|heit|keit|schaft|chen|lein|ismus|ität|en|ern)$', toks[0]): sc += 0.5
    return sc


def is_english_like(s):
    toks = [t.casefold() for t in tokens(s)]
    if not toks: return False
    eng = sum(1 for t in toks if t in ENGLISH_COMMON)
    if eng == len(toks): return True
    return len(toks) >= 3 and eng >= 2 and german_score(s) <= 0


def is_sentence(s):
    n = ntok(s)
    return n >= 4 or (n >= 3 and s.rstrip().endswith(('.', '!', '?', '؟')))


SENT_EDGE_CHARS = EDGE_CHARS.replace('.', '')


def strip_edges(t, chars=None):
    chars = chars or EDGE_CHARS
    prev = None
    while prev != t:
        prev = t
        t = t.strip(chars)
        if t.endswith(('(', '[', '{')): t = t[:-1]
        if t.startswith((')', ']', '}')): t = t[1:]
    return t


_NUM_PREFIX = re.compile(r'^\s*(?:\d+\s*[\.\)\-\u2013:]\s*|[\u2022\-\*\u00b7\u25aa\u25ba\u25cf\u25cb]\s+)')


def clean_word(w):
    w = _NUM_PREFIX.sub('', tidy(w))
    w = strip_edges(w, SENT_EDGE_CHARS)
    if re.search(r'\b(?:Dat|Akk|Gen|Nom|usw|etw|jdn|jdm|z\.B)\.$', w): return w.rstrip(' ,;:\u2013\u2014-')
    return re.sub(r'[\s,.;:\u2013\u2014-]+$', '', w)


def fix_parens(t):
    t = re.sub(r'\(\s*\)', '', t).strip()
    depth = 0
    for ch in t:
        if ch == '(': depth += 1
        elif ch == ')':
            depth -= 1
            if depth < 0: return re.sub(r'\s+', ' ', re.sub(r'[()]', ' ', t)).strip()
    return re.sub(r'\s+', ' ', re.sub(r'[()]', ' ', t)).strip() if depth else t


def clean_sentence(x):
    return strip_edges(fix_parens(_NUM_PREFIX.sub('', tidy(x))), SENT_EDGE_CHARS)


def clean_meaning(m):
    return strip_edges(fix_parens(_NUM_PREFIX.sub('', re.sub(r'(^|\s)[\u064b-\u065f\u0670]+', r'\1', tidy(m)))))


# ---------- header recognition ----------
def header_role(cell):
    k = normalize_key(cell)
    if not k or len(k) > 40 or ntok(cell) > 5: return None
    has_ex = any(x in k for x in ('example', 'beispiel', 'satz', 'مثال', 'جمله'))
    has_arab = 'arab' in k or 'عرب' in k
    has_tr = any(x in k for x in ('translation', 'uebersetzung', 'ترجم', 'معني', 'meaning', 'bedeutung'))
    has_de = any(x in k for x in ('german', 'deutsch', 'الماني', 'المانيه'))
    has_word = any(x in k for x in ('word', 'wort', 'vokabel', 'كلم', 'مفرد', 'lemma', 'term', 'verb', 'فعل', 'ausdruck', 'تعبير', 'عبار', 'اسم', 'substantiv', 'nomen'))
    if has_ex: return 'translation' if (has_arab or has_tr) else 'example'
    if has_arab or has_tr: return 'meaning'
    if has_de or has_word: return 'word'
    return None


def detect_header(cells):
    nonempty = [(i, c) for i, c in enumerate(cells) if c]
    if len(nonempty) < 2: return None
    mapping = {}
    for i, c in nonempty:
        role = header_role(c)
        if role is None: return None            # every cell of a header row must be a header word
        k = normalize_key(c)
        if role == 'meaning' and k in ('translation', 'uebersetzung', 'ترجمه') and 'meaning' in mapping and 'translation' not in mapping:
            role = 'translation'                 # second bare "Translation" = example translation
        mapping.setdefault(role, i)
    return mapping if len(mapping) >= 2 else None


# ---------- script runs / entries ----------
def split_script_runs(text):
    runs, kind, buf = [], None, []
    for ch in text:
        k = 'A' if AR_LETTER_RE.match(ch) else ('L' if LAT_LETTER_RE.match(ch) else None)
        if k is None:
            if kind is not None: buf.append(ch)
            continue
        if kind is None or k == kind:
            kind = k; buf.append(ch)
        else:
            runs.append((kind, ''.join(buf))); kind, buf = k, [ch]
    if kind: runs.append((kind, ''.join(buf)))
    out = []
    for k, t in runs:
        t = strip_edges(t, SENT_EDGE_CHARS)
        if t: out.append((k, t))
    return out


def runs_from_cells(cells):
    runs = []
    for c in cells:
        c = tidy(c)
        if not c: continue
        kind = script_kind(c)
        if kind is None: continue
        if kind == 'M': runs.extend(split_script_runs(c))
        else: runs.append((kind, strip_edges(c, SENT_EDGE_CHARS)))
    return [r for r in runs if r[1]]


def _stem(word):
    toks = [t for t in tokens(word) if t.casefold() not in GERMAN_ARTICLES]
    main = (toks[-1] if toks else '').casefold()
    return main[:4]


def shares_stem(word, sentence):
    st = _stem(word)
    if len(st) < 3: return False
    return any(t.casefold().startswith(st) for t in tokens(sentence))


def entry_from_runs(runs):
    L = [(i, t) for i, (k, t) in enumerate(runs) if k == 'L']
    A = [(i, t) for i, (k, t) in enumerate(runs) if k == 'A']
    if not L or not A: return None
    short = [r for r in L if ntok(r[1]) <= WORD_MAX_TOKENS and (len(L) == 1 or not is_sentence(r[1]))]
    if not short:
        short = [min(L, key=lambda r: ntok(r[1]))]
        if ntok(short[0][1]) > WORD_MAX_TOKENS + 2: return None
    word = max(short, key=lambda r: (german_score(r[1]), -r[0]))
    others = [r for r in L if r is not word]
    example = None
    cands = [r for r in others if ntok(r[1]) >= 3 and ntok(r[1]) > ntok(word[1])]
    if cands: example = max(cands, key=lambda r: ntok(r[1]))
    meaning = min(A, key=lambda a: (ntok(a[1]) >= 5 and len(A) > 1, abs(a[0] - word[0]), a[0]))
    translation = None
    rest = [a for a in A if a is not meaning]
    if example and rest:
        translation = min(rest, key=lambda a: abs(a[0] - example[0]))
    return validate_entry(word[1], meaning[1], example[1] if example else '', translation[1] if translation else '')


def entry_from_cells(cells):
    return entry_from_runs(runs_from_cells(cells))


def entry_from_mapping(cells, mapping):
    def get(role):
        i = mapping.get(role)
        return cells[i] if i is not None and i < len(cells) else ''
    w, m, e, t = get('word'), get('meaning'), get('example'), get('translation')
    if has_ar(w) and not has_lat(w) and has_lat(m) and not has_ar(m): w, m = m, w
    if ntok(m) >= 8: return None
    return validate_entry(w, m, e, t)


def infer_columns(rows):
    rows = [r for r in rows if sum(1 for c in r if c) >= 2][:80]
    if len(rows) < 1: return None
    ncols = max(len(r) for r in rows)
    stats = {}
    for j in range(ncols):
        cells = [r[j] for r in rows if j < len(r) and r[j]]
        if len(cells) < max(1, 0.3 * len(rows)): continue
        kinds = [script_kind(c) for c in cells]
        n = len(cells)
        stats[j] = {'a': kinds.count('A') / n, 'l': kinds.count('L') / n,
                    'tok': sum(ntok(c) for c in cells) / n,
                    'gs': sum(german_score(c) for c in cells) / n}
    Lc = [j for j, s in stats.items() if s['l'] >= 0.6]
    Ac = [j for j, s in stats.items() if s['a'] >= 0.6]
    if not Lc or not Ac: return None
    shortL = [j for j in Lc if stats[j]['tok'] < 2.6] or [min(Lc, key=lambda j: stats[j]['tok'])]
    word = max(shortL, key=lambda j: (stats[j]['gs'], -j))
    mapping = {'word': word}
    longL = [j for j in Lc if j != word and stats[j]['tok'] >= 2.6]
    if longL: mapping['example'] = longL[0]
    shortA = [j for j in Ac if stats[j]['tok'] < 2.6] or [min(Ac, key=lambda j: stats[j]['tok'])]
    meaning = min(shortA, key=lambda j: (abs(j - word), j))
    mapping['meaning'] = meaning
    restA = [j for j in Ac if j != meaning]
    if 'example' in mapping and restA:
        mapping['translation'] = min(restA, key=lambda j: abs(j - mapping['example']))
    return mapping


def validate_entry(word, meaning, example='', translation=''):
    word = clean_word(word); meaning = clean_meaning(meaning)
    example = clean_sentence(example); translation = clean_sentence(translation)
    if not word or not meaning: return None
    if has_ar(word) or lat_count(word) < 2: return None
    if len(word) > 90 or ntok(word) > WORD_MAX_TOKENS + 2: return None
    if re.search(r'https?://|www\.|@', word): return None
    if ar_count(meaning) < 2 or ar_count(meaning) < lat_count(meaning) or len(meaning) > 250: return None
    if header_role(word) == 'word' and header_role(meaning) == 'meaning': return None
    if is_english_like(word): return None
    if all(t.casefold() in GRAMMAR_TERMS for t in tokens(word)): return None      # titles like 'Dativ', 'Akkusativ'
    if example and (has_ar(example) or not has_lat(example) or len(example) > 300): example = ''
    if translation and (not has_ar(translation) or len(translation) > 300): translation = ''
    if not example: translation = ''
    return {'word': word, 'meaning': meaning, 'example': example or '—', 'translation': translation or '—'}


# ---------- row / line processing ----------
_DELIMS = ['\t', '|', ';', '=', '->', '→', ' - ', ' – ', ' — ', ':', ',']


def parse_line(line):
    """Parse one free-text line holding a German word and its Arabic meaning. Returns entry, 'HEADER' or None."""
    line = tidy(line)
    if not line or len(line) > 800: return None
    for d in _DELIMS:
        if d in line:
            cells = [c.strip() for c in line.split(d)]
            if detect_header(cells): return 'HEADER'
            e = entry_from_cells(cells)
            if e: return e
    cells = [c for c in re.split(r'\s*(?:\.{2,}|\u2026|\s[-\u2013\u2014]\s|[|;=\u2192/\t])\s*', line) if c]
    if len(cells) > 1:
        e = entry_from_cells(cells)
        if e: return e
    return entry_from_runs(split_script_runs(line))


class ImportReport:
    def __init__(self, filename='', ext=''):
        self.filename, self.ext = filename, ext
        self.units_read = 0; self.units_summary = ''
        self.ocr_pages = 0
        self.rows_analyzed = 0; self.rows_empty = 0; self.rows_header = 0; self.rows_invalid = 0
        self.extracted = 0; self.dup_in_file = 0; self.dup_in_db = 0; self.saved = 0
        self.ai_used = False; self.ai_chunks = 0; self.ai_added = 0; self.ai_errors = []
        self.notes = []; self.failure_reason = ''; self.batch = ''
        self.leftover = []; self.arabic_rows = 0; self.has_arabic = False; self.has_latin = False; self.text_chars = 0


def _ends_sentence(t):
    return bool(re.search(r'[.!?]\W*$', t))


def is_continuation(cells, last, prev_ok):
    """True when a row is just the wrapped tail of the previous entry (cell text that overflowed onto a new line)."""
    if not last or not prev_ok: return False
    incomplete = last['word'].endswith('+') or (last['example'] != '—' and not last['example'].rstrip().endswith(('.', '!', '?', '؟')))
    if not incomplete: return False
    for c in cells:
        k = script_kind(c)
        if k in ('L', 'A'):
            if ntok(c) > 6: return False
        elif k == 'M':
            if not any(kk == 'L' and _ends_sentence(t) for kk, t in split_script_runs(c)): return False
        else: return False
    return True


def apply_continuation(last, cells):
    for c in cells:
        k = script_kind(c)
        if k == 'L':
            if last['word'].endswith('+') and re.fullmatch(r'(?:Dat|Akk|Gen|Nom)\.?', c): last['word'] = clean_word(last['word'] + ' ' + c)
            elif last['example'] != '—': last['example'] = clean_sentence(last['example'] + ' ' + c)
        elif k == 'A':
            fld = 'translation' if last['translation'] != '—' else 'meaning'
            last[fld] = clean_sentence(last[fld] + ' ' + c)
        elif k == 'M' and last['example'] != '—':
            ends = [re.sub(r'(?<=[.!?])\W+$', '', t) for kk, t in split_script_runs(c) if kk == 'L' and _ends_sentence(t)]
            if ends: last['example'] = clean_sentence(last['example'] + ' ' + ends[-1])


def process_rows(rows, rep, out, state=None):
    """rows: list of cell lists. Appends valid entries to `out`."""
    n = len(rows); i = 0
    state = state if state is not None else {}
    mapping = state.get('mapping'); block_map = None; block_end = 0; last = None; prev_multi = False

    def nonempty_cells(r): return [c for c in r if c]

    while i < n:
        cells = rows[i]; ne = nonempty_cells(cells)
        if not ne:
            rep.rows_empty += 1; i += 1; continue
        rep.rows_analyzed += 1
        joined = ' '.join(ne)
        if has_ar(joined): rep.arabic_rows += 1
        hdr = detect_header(cells) if len(ne) >= 2 else None
        if hdr:
            mapping, block_map = hdr, None; state['mapping'] = hdr; rep.rows_header += 1; i += 1; continue
        if is_continuation(ne, last, prev_multi):
            apply_continuation(last, ne); i += 1; continue
        if len(ne) >= 2:
            if mapping is None and block_end <= i:
                j = i
                while j < n and len(nonempty_cells(rows[j])) >= 2: j += 1
                block_map = infer_columns(rows[i:min(j, i + 80)]); block_end = j
            eff = mapping or block_map
            e = entry_from_mapping(cells, eff) if eff else None
            if not e: e = entry_from_cells(cells)
            if e: out.append(e); last = e
            else:
                rep.rows_invalid += 1; rep.leftover.append(' | '.join(ne))
            prev_multi = bool(e); i += 1; continue
        # ---- single-cell line ----
        line = ne[0]
        was_multi, prev_multi = prev_multi, False
        if script_kind(line) is None:
            rep.rows_invalid += 1; i += 1; continue
        e = parse_line(line)
        if e == 'HEADER':
            rep.rows_header += 1; i += 1; continue
        if e:
            out.append(e); last = e; i += 1; continue
        kind = script_kind(line)
        k = i + 1
        while k < n and not nonempty_cells(rows[k]): k += 1
        nxt = nonempty_cells(rows[k])[0] if (k < n and len(nonempty_cells(rows[k])) == 1) else None
        nkind = script_kind(nxt) if nxt else None
        if kind == 'L' and nkind == 'A':
            word_l, ar_l = line, nxt
        elif kind == 'A' and nkind == 'L':
            word_l, ar_l = nxt, line
        else:
            # a lone line right under a table row = text that wrapped inside the cell above
            if was_multi and last and kind == 'A' and ntok(line) <= 6:
                fld = 'translation' if last['translation'] != '—' else 'meaning'
                last[fld] = clean_sentence(last[fld] + ' ' + line); prev_multi = True; i += 1; continue
            if was_multi and last and kind == 'L' and last['example'] != '—':
                last['example'] = clean_sentence(last['example'] + ' ' + line); prev_multi = True; i += 1; continue
            rep.rows_invalid += 1; rep.leftover.append(line); i += 1; continue
        rep.rows_analyzed += 1; rep.rows_empty += (k - i - 1)
        if has_ar(ar_l): rep.arabic_rows += 1
        if last and last['example'] == '—' and is_sentence(word_l) and shares_stem(last['word'], word_l):
            ex = validate_entry(last['word'], last['meaning'], word_l, ar_l)
            if ex and ex['example'] != '—': last.update(example=ex['example'], translation=ex['translation'])
        else:
            e = validate_entry(word_l, ar_l)
            if e: out.append(e); last = e
            else: rep.rows_invalid += 2; rep.leftover.extend([word_l, ar_l])
        i = k + 1


# ---------- file readers ----------
class DocData:
    def __init__(self):
        self.units = []      # {'label','rows'}
        self.units_read = 0
        self.summary = ''
        self.notes = []
        self.ocr_pages = 0


def decode_bytes(raw):
    if raw.startswith(codecs.BOM_UTF8): return raw.decode('utf-8-sig')
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)): return raw.decode('utf-16')
    try: return raw.decode('utf-8')
    except UnicodeDecodeError: pass
    if b'\x00' in raw[:4000]:
        for enc in ('utf-16-le', 'utf-16-be'):
            try:
                t = raw.decode(enc)
                if has_lat(t) or has_ar(t): return t
            except UnicodeDecodeError: pass
    try:
        t = raw.decode('cp1256')
        letters = sum(1 for ch in t if ch.isalpha())
        if letters and ar_count(t) / letters >= 0.15: return t
    except UnicodeDecodeError: pass
    for enc in ('cp1252', 'latin-1'):
        try: return raw.decode(enc)
        except UnicodeDecodeError: pass
    return raw.decode('utf-8', 'replace')


def detect_delimiter(lines, candidates):
    sample = [l for l in lines if l.strip()][:40]
    if not sample: return None
    best, best_score = None, 0
    for idx, d in enumerate(candidates):
        counts = [l.count(d) for l in sample]
        nz = [c for c in counts if c > 0]
        if len(nz) < max(1, 0.6 * len(sample)): continue
        mode = Counter(nz).most_common(1)[0][0]
        consistency = sum(1 for c in counts if c == mode) / len(counts)
        if consistency < 0.6: continue
        score = consistency * 100 + (len(candidates) - idx)
        if score > best_score: best, best_score = d, score
    return best


def _delimited_rows(text, candidates):
    d = detect_delimiter(text.splitlines(), candidates)
    if not d: return [[tidy(l)] for l in text.splitlines()]
    try:
        csv.field_size_limit(10_000_000)
        return [[tidy(c) for c in row] for row in csv.reader(io.StringIO(text), delimiter=d, skipinitialspace=True)]
    except csv.Error:
        return [[tidy(c) for c in l.split(d)] for l in text.splitlines()]


def read_txt(path, ext):
    text = decode_bytes(Path(path).read_bytes())
    d = DocData(); d.units.append({'label': 'نص', 'rows': _delimited_rows(text, ['\t', '|', ';'])})
    d.units_read = 1; d.summary = 'ملف نصي واحد'; return d


def read_csv(path, ext):
    text = decode_bytes(Path(path).read_bytes())
    d = DocData(); d.units.append({'label': 'CSV', 'rows': _delimited_rows(text, ['\t', ';', '|', ','])})
    d.units_read = 1; d.summary = 'ملف جدول واحد'; return d


def read_xlsx(path, ext):
    from openpyxl import load_workbook
    d = DocData()
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            try: ws.reset_dimensions()    # some generators write a wrong <dimension>; read_only would see 1 cell
            except Exception: pass
            rows = []
            for row in ws.iter_rows(values_only=True):
                rows.append([tidy(c) for c in row])
                if len(rows) >= MAX_ROWS_PER_UNIT: break
            d.units.append({'label': ws.title, 'rows': rows})
    finally:
        wb.close()
    d.units_read = len(d.units); d.summary = f'{d.units_read} ورقة (Sheet)'
    return d


def read_docx(path, ext):
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    doc = Document(path); d = DocData(); lines = []; tables = 0; paras = 0

    def flush():
        nonlocal lines
        if lines: d.units.append({'label': 'نص', 'rows': lines}); lines = []
    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit('}', 1)[-1]
        if tag == 'p':
            text = Paragraph(child, doc).text
            for ln in text.split('\n'):
                ln = tidy(ln)
                if ln: lines.append([ln]); paras += 1
        elif tag == 'tbl':
            flush(); tables += 1
            rows = []
            for row in Table(child, doc).rows:
                seen, cells = set(), []
                for c in row.cells:
                    if id(c._tc) in seen: continue
                    seen.add(id(c._tc)); cells.append(tidy(c.text))
                rows.append(cells)
            d.units.append({'label': f'جدول {tables}', 'rows': rows})
    flush()
    d.units_read = len(d.units); d.summary = f'{tables} جدول و{paras} فقرة'
    return d


def read_html(path, ext):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(decode_bytes(Path(path).read_bytes()), 'html.parser')
    for tag in soup(['script', 'style', 'noscript']): tag.decompose()
    d = DocData(); tcount = 0
    for table in [t for t in soup.find_all('table') if not t.find_parent('table')]:
        rows = []
        for tr in table.find_all('tr'):
            rows.append([tidy(td.get_text(' ', strip=True)) for td in tr.find_all(['td', 'th'])])
        tcount += 1; d.units.append({'label': f'جدول {tcount}', 'rows': rows}); table.decompose()
    lines = [[tidy(l)] for l in soup.get_text('\n').split('\n') if tidy(l)]
    if lines: d.units.append({'label': 'نص', 'rows': lines})
    d.units_read = len(d.units); d.summary = f'{tcount} جدول + نص الصفحة'
    return d


def _json_to_rows(data):
    if isinstance(data, dict):
        for key in ('words', 'items', 'data', 'vocabulary', 'vocab', 'entries', 'list'):
            if key in data and isinstance(data[key], (list, dict)): return _json_to_rows(data[key])
        vals = list(data.values())
        if vals and all(isinstance(v, (str, int, float)) for v in vals):
            return [[tidy(k), tidy(v)] for k, v in data.items()]
        if vals and all(isinstance(v, dict) for v in vals):
            keys = []
            for v in vals:
                for k in v:
                    if k not in keys: keys.append(k)
            return [['word'] + keys] + [[tidy(k)] + [tidy(v.get(x, '')) for x in keys] for k, v in data.items()]
        if vals and all(isinstance(v, list) for v in vals):
            return [[tidy(k), ' ، '.join(tidy(x) for x in v)] for k, v in data.items()]
    if isinstance(data, list):
        if data and all(isinstance(x, dict) for x in data):
            keys = []
            for x in data:
                for k in x:
                    if k not in keys: keys.append(k)
            return [[tidy(k) for k in keys]] + [[tidy(x.get(k, '')) if not isinstance(x.get(k), (list, dict)) else '' for k in keys] for x in data]
        if data and all(isinstance(x, (list, tuple)) for x in data):
            return [[tidy(c) for c in x] for x in data]
        if data and all(isinstance(x, str) for x in data):
            return [[tidy(x)] for x in data]
    return None


def read_json(path, ext):
    text = decode_bytes(Path(path).read_bytes()); d = DocData()
    try: rows = _json_to_rows(json.loads(text))
    except json.JSONDecodeError:
        rows = None; d.notes.append('JSON غير صالح؛ تمت قراءته كنص عادي.')
    if rows is None:
        rows = [[tidy(l)] for l in re.findall(r'"([^"\\]*(?:\\.[^"\\]*)*)"', text)] if text.lstrip()[:1] in '[{' else [[tidy(l)] for l in text.splitlines()]
    d.units.append({'label': 'JSON', 'rows': rows}); d.units_read = 1; d.summary = 'ملف JSON واحد'; return d


def _import_pymupdf():
    try:
        import pymupdf as fitz_mod
    except ImportError:
        import fitz as fitz_mod
    return fitz_mod


def detect_reversed_arabic(words):
    """True when Arabic words come out of the PDF in visual (reversed) character order."""
    logical = rev = 0
    for w in words:
        if len(w) < 2: continue
        if w[-1] in 'ةى': logical += 1
        if w[0] in 'ةى': rev += 1
        if len(w) > 3 and w.startswith('ال'): logical += 1
        if len(w) > 3 and w.endswith('لا') and not w.startswith('ال'): rev += 1
        if len(w) > 3 and w.startswith('لل'): logical += 1
        if len(w) > 3 and w.endswith('لل'): rev += 1
    return rev > logical


def _box_kind(b): return script_kind(b['text'])


def _cell_text(g, med_h, reverse_ar):
    """Text of one cell. Multi-line cells are read top-to-bottom; inside a line Arabic runs right-to-left."""
    joined = ' '.join(b['text'] for b in g)
    arabic = ar_count(joined) > lat_count(joined)
    lines, parts = [], []
    for b in sorted(g, key=lambda b: (b['y0'] + b['y1']) / 2):
        yc = (b['y0'] + b['y1']) / 2
        if lines and abs(yc - lines[-1][0]) <= 0.45 * med_h: lines[-1][1].append(b)
        else: lines.append([yc, [b]])
    for _, lb in lines:
        if arabic:
            body = [b for b in sorted(lb, key=lambda b: -b['x1']) if has_ar(b['text']) or lat_count(b['text']) or any(ch.isdigit() for ch in b['text'])]
            punct = ''.join(b['text'] for b in lb if b not in body)        # lone ".", "!", "؟": detached visually, logically last
            texts = [(b['text'][::-1] if (reverse_ar and has_ar(b['text'])) else b['text']) for b in body]
            parts.append(' '.join(texts) + punct)
        else:
            parts.append(' '.join(b['text'] for b in sorted(lb, key=lambda b: b['x0'])))
    return tidy(' '.join(parts))


def rows_from_boxes(boxes, reverse_ar=False):
    """Rebuild table rows/cells from word boxes (works for text PDFs and OCR output)."""
    boxes = [b for b in boxes if b['text']]
    if not boxes: return []
    hs = sorted(b['y1'] - b['y0'] for b in boxes); med_h = hs[len(hs) // 2] or 10.0
    boxes.sort(key=lambda b: (b['y0'] + b['y1']) / 2)
    lines = []
    for b in boxes:
        yc = (b['y0'] + b['y1']) / 2
        if lines and abs(yc - lines[-1]['yc']) <= 0.65 * med_h:
            lines[-1]['b'].append(b); lines[-1]['yc'] = sum((x['y0'] + x['y1']) / 2 for x in lines[-1]['b']) / len(lines[-1]['b'])
        else: lines.append({'yc': yc, 'b': [b]})
    rows = []
    for line in lines:
        ws = sorted(line['b'], key=lambda b: b['x0'])
        groups = [[ws[0]]]
        for prev, b in zip(ws, ws[1:]):
            gap = b['x0'] - prev['x1']; kp, kb = _box_kind(prev), _box_kind(b)
            if gap > 0.8 * med_h or (kp and kb and kp != kb and gap > 0.3 * med_h): groups.append([b])
            else: groups[-1].append(b)
        cells = [_cell_text(g, med_h, reverse_ar) for g in groups]
        rows.append(cells)
    return rows


def _ocr_lang():
    import pytesseract
    have = set(pytesseract.get_languages(config=''))
    want = [l for l in OCR_LANGS.split('+') if l in have]
    missing = [l for l in OCR_LANGS.split('+') if l not in have]
    return '+'.join(want), missing


def _ocr_pass(img, lang):
    import pytesseract
    boxes = []
    for psm in (6, 11):
        data = pytesseract.image_to_data(img, lang=lang, config=f'--psm {psm}', output_type=pytesseract.Output.DICT)
        boxes = []
        for i, t in enumerate(data['text']):
            t = tidy(t)
            if not t: continue
            try: conf = float(data['conf'][i])
            except (TypeError, ValueError): conf = -1
            if conf < 0: continue
            x, y, w, h = data['left'][i], data['top'][i], data['width'][i], data['height'][i]
            boxes.append({'x0': x, 'y0': y, 'x1': x + w, 'y1': y + h, 'text': t, 'conf': conf})
        if len(boxes) >= 3: break
    return boxes


def _merge_ocr_boxes(cands):
    """When the Arabic and Latin passes both claim the same pixels, keep the more confident reading."""
    kept = []
    for b in sorted(cands, key=lambda b: -b.get('conf', 0)):
        clash = False
        for k in kept:
            ox = min(b['x1'], k['x1']) - max(b['x0'], k['x0']); oy = min(b['y1'], k['y1']) - max(b['y0'], k['y0'])
            if ox > 0 and oy > 0 and ox * oy > 0.3 * min((b['x1'] - b['x0']) * (b['y1'] - b['y0']), (k['x1'] - k['x0']) * (k['y1'] - k['y0'])):
                clash = True; break
        if not clash: kept.append(b)
    return kept


def _ocr_boxes(page, lang):
    """OCR one page. Arabic and Latin are recognised in separate passes (mixed-language models confuse both)."""
    from PIL import Image, ImageOps
    dpi = OCR_DPI; rect = page.rect
    while (rect.width / 72 * dpi) * (rect.height / 72 * dpi) > 28_000_000 and dpi > 120: dpi -= 40
    pix = page.get_pixmap(dpi=dpi, alpha=False)
    img = ImageOps.autocontrast(ImageOps.grayscale(Image.frombytes('RGB', (pix.width, pix.height), pix.samples)))
    langs = lang.split('+'); latin = [l for l in langs if l != 'ara']
    if 'ara' in langs and latin:
        ar_boxes = [b for b in _ocr_pass(img, 'ara') if has_ar(b['text'])]
        lat_boxes = [b for b in _ocr_pass(img, '+'.join(latin)) if not has_ar(b['text']) and (lat_count(b['text']) or any(c.isdigit() for c in b['text']))]
        return _merge_ocr_boxes(ar_boxes + lat_boxes)
    return _ocr_pass(img, lang)


def _text_layer_usable(words):
    text = ' '.join(w['text'] for w in words)
    letters = ar_count(text) + lat_count(text)
    garbage = len(re.findall(r'[\ue000-\uf8ff\ufffd]', text)) + text.count('(cid:')
    return letters >= 12 and garbage <= 0.25 * (letters + garbage)


def read_pdf(path, ext):
    fitz = _import_pymupdf(); d = DocData()
    doc = fitz.open(path)
    try:
        if getattr(doc, 'needs_pass', False): raise ValueError('ملف PDF محمي بكلمة مرور.')
        pages = []; ocr_lang = None; ocr_ready = None; ocr_budget = OCR_MAX_PAGES; skipped_ocr = 0
        for pno, page in enumerate(doc):
            words = []
            for w in page.get_text('words'):
                t = tidy(w[4])
                if t: words.append({'x0': w[0], 'y0': w[1], 'x1': w[2], 'y1': w[3], 'text': t})
            usable = _text_layer_usable(words)
            has_img = bool(page.get_images(full=True))
            need_ocr = (not usable) or (has_img and not any(has_ar(w['text']) for w in words))
            use_ocr = False; boxes = words
            if need_ocr:
                if ocr_ready is None:
                    try:
                        ocr_lang, missing = _ocr_lang(); ocr_ready = bool(ocr_lang)
                        if missing: d.notes.append('حزم OCR الناقصة: ' + ', '.join(missing))
                        if not ocr_ready: d.notes.append('لا توجد حزم لغات Tesseract (deu/ara/eng).')
                    except Exception as exc:
                        ocr_ready = False; d.notes.append(f'OCR غير متاح (Tesseract غير مثبت؟): {type(exc).__name__}')
                if ocr_ready and ocr_budget > 0:
                    ocr_budget -= 1
                    try:
                        ob = _ocr_boxes(page, ocr_lang)
                        otext = ' '.join(b['text'] for b in ob)
                        if (not usable and ob) or ar_count(otext) > ar_count(' '.join(w['text'] for w in words)):
                            boxes, use_ocr = ob, True
                    except Exception as exc:
                        log.warning('OCR failed on page %s: %s', pno + 1, exc); d.notes.append(f'فشل OCR في الصفحة {pno + 1}: {type(exc).__name__}')
                elif ocr_ready: skipped_ocr += 1
            pages.append((pno + 1, boxes, use_ocr))
        if skipped_ocr: d.notes.append(f'تم تخطي OCR لـ {skipped_ocr} صفحة بسبب حد {OCR_MAX_PAGES} صفحة.')
        text_ar = [w['text'] for _, bx, o in pages if not o for w in bx if has_ar(w['text'])]
        ocr_ar = [w['text'] for _, bx, o in pages if o for w in bx if has_ar(w['text'])]
        rev_text = detect_reversed_arabic(text_ar) if text_ar else False
        rev_ocr = detect_reversed_arabic(ocr_ar) if ocr_ar else False
        if rev_text or rev_ocr: d.notes.append('تم تصحيح اتجاه الحروف العربية تلقائيًا.')
        for pno, boxes, use_ocr in pages:
            d.units.append({'label': f'صفحة {pno}', 'rows': rows_from_boxes(boxes, rev_ocr if use_ocr else rev_text)})
            if use_ocr: d.ocr_pages += 1
        d.units_read = len(pages)
        d.summary = f'{len(pages)} صفحة' + (f' (منها {d.ocr_pages} بـ OCR)' if d.ocr_pages else '')
    finally:
        doc.close()
    return d


READERS = {'.txt': read_txt, '.csv': read_csv, '.tsv': read_csv, '.xlsx': read_xlsx, '.xlsm': read_xlsx,
           '.docx': read_docx, '.pdf': read_pdf, '.json': read_json, '.html': read_html, '.htm': read_html}


# ---------- AI fallback (grounded) ----------
def _json_from_ai(answer):
    answer = re.sub(r'^```(?:json)?\s*|\s*```$', '', answer.strip(), flags=re.I)
    try: return json.loads(answer)
    except json.JSONDecodeError: pass
    # recover complete objects from truncated output
    dec = json.JSONDecoder(); items = []; pos = 0
    start = answer.find('[')
    if start < 0: raise ValueError('no JSON array in AI answer')
    pos = start + 1
    while True:
        m = re.search(r'\{', answer[pos:])
        if not m: break
        pos += m.start()
        try: obj, end = dec.raw_decode(answer[pos:])
        except json.JSONDecodeError: break
        items.append(obj); pos += end
    if not items: raise ValueError('AI answer is not valid JSON')
    return items


def _ai_items_from(data):
    if isinstance(data, dict):
        data = data.get('words', data.get('items', data.get('data', [])))
    out = []
    if not isinstance(data, list): return out
    for obj in data:
        if isinstance(obj, (list, tuple)) and len(obj) >= 2:
            obj = dict(zip(('word', 'meaning', 'example', 'translation'), obj))
        if not isinstance(obj, dict): continue
        low = {normalize_key(k): v for k, v in obj.items()}
        def g(*names):
            for nme in names:
                v = low.get(normalize_key(nme))
                if v: return tidy(v)
            return ''
        out.append({'word': g('word', 'german', 'deutsch'), 'meaning': g('meaning', 'arabic', 'bedeutung'),
                    'example': g('example', 'beispiel'), 'translation': g('translation', 'example_translation')})
    return out


def _tok_coverage(text, source_key):
    toks = [normalize_key(t) for t in tokens(text)]; toks = [t for t in toks if t]
    if not toks: return 0.0
    return sum(1 for t in toks if t in source_key) / len(toks)


def ground_item(item, chunk_text):
    """Keep an AI item only if it is really present in the source chunk (no invented words)."""
    src = normalize_key(tidy(chunk_text))
    word = clean_word(item['word']); wk = normalize_key(word)
    if len(wk) < 2: return None
    if wk not in src:
        stripped = ' '.join(t for i, t in enumerate(word.split()) if not (i == 0 and t.casefold() in GERMAN_ARTICLES))
        sk = normalize_key(stripped)
        if len(sk) >= 2 and sk in src: word = stripped
        else: return None
    if _tok_coverage(item['meaning'], src) < 0.6: return None
    ex, tr = item['example'], item['translation']
    if not ex or _tok_coverage(ex, src) < 0.7 or (tr and _tok_coverage(tr, src) < 0.6): ex = tr = ''
    return validate_entry(word, item['meaning'], ex, tr)


def make_chunks(lines, size=None):
    size = size or AI_CHUNK_CHARS
    chunks, cur, n = [], [], 0
    for ln in lines:
        while len(ln) > size: 
            if cur: chunks.append('\n'.join(cur)); cur, n = [], 0
            chunks.append(ln[:size]); ln = ln[size:]
        if n + len(ln) + 1 > size and cur: chunks.append('\n'.join(cur)); cur, n = [], 0
        cur.append(ln); n += len(ln) + 1
    if cur: chunks.append('\n'.join(cur))
    return chunks


AI_SYSTEM = ('You extract German vocabulary from messy document text. Accuracy beats recall: copy strings EXACTLY as they appear in the text. '
             'Never translate, invent, correct or add words, meanings or examples. Reply with JSON only.')


async def ai_extract(lines, rep):
    chunks = make_chunks(lines)
    if len(chunks) > AI_MAX_CHUNKS:
        rep.notes.append(f'تم تحليل أول {AI_MAX_CHUNKS} جزءًا فقط من {len(chunks)} بواسطة AI.'); chunks = chunks[:AI_MAX_CHUNKS]
    sem = asyncio.Semaphore(AI_CONCURRENCY); results = []

    async def one(idx, chunk):
        prompt = ('Extract every German vocabulary entry that is explicitly present in the text below, together with its Arabic meaning, and '
                  'the German example sentence and its Arabic translation when they are present. The layout may be a table, columns without headers, '
                  'one pair per line, or German and Arabic on separate lines. Ignore headings, page numbers and column titles. '
                  'If an example or translation is not in the text use an empty string. If the text has no German-Arabic vocabulary return {"words":[]}.\n'
                  'Output format: {"words":[{"word":"...","meaning":"...","example":"...","translation":"..."}]}\n\nTEXT:\n' + chunk)
        last = None; jm = True; minimal = False
        for attempt in range(3):
            try:
                async with sem:
                    kw = {'minimal': True} if minimal else {}
                    ans = await call_deepseek([{'role': 'system', 'content': AI_SYSTEM}, {'role': 'user', 'content': prompt}], max_tokens=AI_MAX_OUT, json_mode=jm, **kw)
                items = _ai_items_from(_json_from_ai(ans))
                return [e for e in (ground_item(it, chunk) for it in items) if e]
            except Exception as exc:
                last = exc; err = str(exc)
                if any(c in err for c in ('HTTP 401', 'HTTP 402')): break          # retrying cannot help
                if 'HTTP 429' in err: await asyncio.sleep(20 * (attempt + 1)); continue   # free-tier rate limit: wait
                if 'HTTP 400' in err and not minimal: jm, minimal = False, True; continue   # provider rejected an optional field
                await asyncio.sleep(1.5 * (attempt + 1))
        msg = friendly_ai_error(str(last).replace(DEEPSEEK_API_KEY, '[API KEY]'))[:260] if DEEPSEEK_API_KEY else str(last)[:220]
        rep.ai_errors.append(f'الجزء {idx}: {msg}'); return []
    rep.ai_chunks = len(chunks)
    for r in await asyncio.gather(*[one(i + 1, c) for i, c in enumerate(chunks)]): results.extend(r)
    return results


# ---------- orchestration ----------
def _dedupe(entries, rep):
    seen, out = set(), []
    for e in entries:
        k = normalize_key(e['word'])
        if not k: continue
        if k in seen: rep.dup_in_file += 1; continue
        seen.add(k); out.append(e)
    return out


def analyze_document(doc, rep):
    rep.units_read = doc.units_read; rep.units_summary = doc.summary; rep.ocr_pages = doc.ocr_pages; rep.notes.extend(doc.notes)
    if doc.ocr_pages: rep.notes.append('تمت قراءة صفحات بـ OCR وقد يخطئ في الحروف العربية؛ راجع الكلمات المحفوظة.')
    entries = []; state = {}
    for unit in doc.units:
        rows = unit['rows'][:MAX_ROWS_PER_UNIT]
        text = ' '.join(c for r in rows for c in r)
        rep.text_chars += len(text)
        if has_ar(text): rep.has_arabic = True
        if has_lat(text): rep.has_latin = True
        process_rows(rows, rep, entries, state)
    return entries


def explain_failure(rep):
    if rep.text_chars == 0:
        if rep.ext == '.pdf':
            ocr = ' | '.join(n for n in rep.notes if 'OCR' in n or 'Tesseract' in n)
            return 'لم أستطع قراءة أي نص من الـPDF (غالبًا ملف مصوّر).' + (f' {ocr}' if ocr else ' جرّب ملفًا أوضح أو تأكد من تثبيت Tesseract.')
        return 'الملف فارغ أو لا يحتوي على نص قابل للقراءة.'
    if not rep.has_arabic: return 'وجدت نصًا لكن بدون أي حروف عربية، فلا توجد معانٍ عربية لربطها بالكلمات.'
    if not rep.has_latin: return 'وجدت نصًا عربيًا فقط بدون كلمات ألمانية.'
    reason = 'وجدت نصًا ألمانيًا وعربيًا لكن لم أستطع ربط كل كلمة بمعناها بثقة.'
    if rep.ai_errors: reason += ' فشل تحليل AI: ' + rep.ai_errors[0]
    elif not DEEPSEEK_API_KEY: reason += ' تحليل AI غير مفعّل (لا يوجد مفتاح AI في Variables).'
    else: reason += ' لم يجد AI مفردات موثوقة موجودة فعلًا في الملف.'
    return reason


def read_document(path, ext):
    reader = READERS.get(ext.lower())
    if not reader: raise ValueError('صيغة غير مدعومة. الصيغ: PDF وXLSX وCSV وTXT وDOCX وJSON وHTML')
    return reader(path, ext.lower())


async def smart_import(path, ext, filename=''):
    """Returns (entries, report). Entries are deduplicated inside the file but NOT yet saved."""
    rep = ImportReport(filename, ext.lower())
    doc = await asyncio.to_thread(read_document, path, ext)
    entries = await asyncio.to_thread(analyze_document, doc, rep)
    need_ai = (not entries and rep.has_arabic and rep.has_latin) or (rep.arabic_rows >= 4 and len(entries) < 0.4 * rep.arabic_rows and rep.leftover)
    if need_ai and DEEPSEEK_API_KEY:
        rep.ai_used = True
        lines = rep.leftover if entries else [' | '.join(c for c in r if c) for u in doc.units for r in u['rows'] if any(r)]
        ai_entries = await ai_extract(lines, rep)
        before = len(_dedupe(entries, ImportReport()))
        entries = entries + ai_entries
        rep.ai_added = max(0, len(_dedupe(entries, ImportReport())) - before)
    rep.extracted = len(entries)
    entries = _dedupe(entries, rep)
    if not entries: rep.failure_reason = explain_failure(rep)
    return entries, rep


def save_import(uid, entries, rep):
    """Insert entries in one transaction (skips words already in the user's library). Verifies by counting rows."""
    ensure_user(uid); batch = uuid.uuid4().hex[:12]; now = datetime.now(timezone.utc).isoformat()
    with db() as c:
        existing = {normalize_key(r['word']) for r in c.execute('SELECT word FROM words WHERE user_id=?', (uid,))}
        new = []
        for e in entries:
            if normalize_key(e['word']) in existing: rep.dup_in_db += 1; continue
            existing.add(normalize_key(e['word'])); new.append(e)
        before = c.execute('SELECT COUNT(*) FROM words WHERE user_id=?', (uid,)).fetchone()[0]
        c.executemany('INSERT INTO words(user_id,word,meaning,example,translation,created_at,import_batch) VALUES(?,?,?,?,?,?,?)',
                      [(uid, e['word'], e['meaning'], e['example'], e['translation'], now, batch) for e in new])
        after = c.execute('SELECT COUNT(*) FROM words WHERE user_id=?', (uid,)).fetchone()[0]
    rep.saved = after - before; rep.batch = batch
    return rep.saved


def undo_last_import(uid):
    with db() as c:
        row = c.execute('SELECT import_batch FROM words WHERE user_id=? AND import_batch IS NOT NULL ORDER BY id DESC LIMIT 1', (uid,)).fetchone()
        if not row: return 0
        ids = [r['id'] for r in c.execute('SELECT id FROM words WHERE user_id=? AND import_batch=?', (uid, row['import_batch']))]
        c.executemany('DELETE FROM favorites WHERE word_id=?', [(i,) for i in ids])
        c.execute('DELETE FROM words WHERE user_id=? AND import_batch=?', (uid, row['import_batch']))
    update_user(uid, cursor=0)
    return len(ids)


def format_report(rep, saved_entries=()):
    ignored = rep.rows_header + rep.rows_empty + rep.rows_invalid
    lines = [f'📄 <b>{html.escape(rep.filename or "الملف")}</b>', '━━━━━━━━━━━━━━',
             f'📑 المقروء: {html.escape(rep.units_summary or str(rep.units_read))}',
             f'🔎 الصفوف التي تم تحليلها: {rep.rows_analyzed}',
             f'📚 الكلمات المستخرجة: {rep.extracted}',
             f'✅ الكلمات المحفوظة: {rep.saved}',
             f'♻️ المكررة: {rep.dup_in_file + rep.dup_in_db} (داخل الملف {rep.dup_in_file} / موجودة سابقًا {rep.dup_in_db})',
             f'🚫 الصفوف المتجاهلة: {ignored} (عناوين {rep.rows_header} / فارغة {rep.rows_empty} / غير صالحة {rep.rows_invalid})']
    if rep.ai_used:
        lines.append(f'🤖 AI: استُخدم كحل احتياطي ({rep.ai_chunks} جزء، أضاف {rep.ai_added} كلمة)')
        for err in rep.ai_errors[:2]: lines.append('⚠️ ' + html.escape(err))
    elif DEEPSEEK_API_KEY is None or not DEEPSEEK_API_KEY: lines.append('🤖 AI: غير مفعّل')
    for n in rep.notes[:3]: lines.append('ℹ️ ' + html.escape(n))
    if rep.failure_reason: lines.append('\n❌ <b>السبب:</b> ' + html.escape(rep.failure_reason))
    elif saved_entries:
        lines.append('\n<b>أمثلة مما تم حفظه:</b>')
        for e in list(saved_entries)[:5]: lines.append(f"• {html.escape(e['word'])} — {html.escape(e['meaning'])}")
        missing=sum(1 for e in saved_entries if e['example']!='—' and e['translation']=='—')
        if missing: lines.append(f'\n💡 {missing} مثال بدون ترجمة. اكتب /translate_examples لترجمتها بالـAI.')
        lines.append('\nللتراجع عن هذا الاستيراد: /import_cancel')
    elif rep.extracted and not rep.saved: lines.append('\nℹ️ كل الكلمات موجودة مسبقًا في مكتبتك.')
    return '\n'.join(lines)[:3900]


async def upload_prompt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['awaiting_vocab_file'] = True
    await update.effective_message.reply_text('📂 ابعت ملف الكلمات الآن كمستند. الصيغ: PDF وXLSX وCSV وTXT وDOCX وJSON وHTML. سأحاول فهم الأعمدة والعناوين تلقائيًا (مع OCR لملفات PDF المصورة وAI كحل احتياطي) ثم أحفظ الكلمات وأرسل تقريرًا.')


async def file_upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    if not doc: return
    filename = (doc.file_name or '').strip(); ext = Path(filename).suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        await update.message.reply_text('صيغة الملف غير مدعومة. أرسل PDF أو XLSX أو CSV أو TXT أو DOCX أو JSON أو HTML.'); return
    if doc.file_size and doc.file_size > IMPORT_MAX_BYTES:
        await update.message.reply_text(f'حجم الملف أكبر من {IMPORT_MAX_BYTES // 1024 // 1024} ميجابايت.'); return
    status = await update.message.reply_text('⏳ جاري قراءة الملف وتحليل الكلمات...')
    fd, path = tempfile.mkstemp(suffix=ext); os.close(fd)
    try:
        tg_file = await context.bot.get_file(doc.file_id); await tg_file.download_to_drive(path)
        entries, rep = await smart_import(path, ext, filename)
    except Exception as exc:
        log.exception('File import failed')
        await update.message.reply_text(f'تعذر قراءة الملف ({type(exc).__name__}): {str(exc)[:300]}\nتأكد أن الملف غير تالف وغير محمي بكلمة مرور.'); return
    finally:
        if os.path.exists(path): os.remove(path)
    saved_entries = []
    if entries:
        try:
            save_import(update.effective_user.id, entries, rep)
            saved_entries = entries
        except Exception as exc:
            log.exception('Saving imported words failed'); rep.failure_reason = f'فشل الحفظ في قاعدة البيانات: {type(exc).__name__}: {exc}'
    context.user_data.pop('awaiting_vocab_file', None)
    try: await status.delete()
    except Exception: pass
    await update.message.reply_text(format_report(rep, saved_entries if rep.saved else ()), parse_mode='HTML')


async def import_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text('الاستيراد يتم الآن تلقائيًا عند إرسال الملف ويظهر التقرير مباشرة. للتراجع عن آخر استيراد استخدم /import_cancel')


async def import_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    n = undo_last_import(update.effective_user.id)
    await update.effective_message.reply_text(f'↩️ تم حذف {n} كلمة من آخر استيراد.' if n else 'لا يوجد استيراد سابق للتراجع عنه.')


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
async def access_gate(update:Update,context:ContextTypes.DEFAULT_TYPE):
    """Runs before every handler (group -1). Anyone outside the allow-list gets no answer at all."""
    if not access_restricted(): return
    user=update.effective_user
    if user and is_allowed(user.id): return
    log.info('Ignored user %s (not on the allow-list)',user.id if user else None)
    raise ApplicationHandlerStop

async def myid(update:Update,context:ContextTypes.DEFAULT_TYPE):
    uid=update.effective_user.id
    role='👑 مشرف' if uid in ADMIN_IDS else ('✅ مستخدم مسموح' if is_allowed(uid) else '—')
    note='' if uid in ADMIN_IDS or not ADMIN_IDS else '\nلو عايز تبقى مشرف: ضع هذا الرقم في ADMIN_ID في Variables ثم أعد النشر.'
    if not ADMIN_IDS: note='\n⚠️ ADMIN_ID غير مضبوط، فلا يوجد مشرف. ضع رقمك فيه ثم أعد النشر.'
    await update.effective_message.reply_text(f'رقمك على تيليجرام: <code>{uid}</code>\nصلاحيتك: {role}{note}',parse_mode='HTML')

def _admin_only(update): return update.effective_user and update.effective_user.id in ADMIN_IDS

def _target_id(context):
    m=re.fullmatch(r'-?\d+',(context.args[0] if context.args else '').strip())
    return int(m.group()) if m else None

async def allow_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    if not _admin_only(update): await update.effective_message.reply_text('هذا الأمر للمشرف فقط.'); return
    uid=_target_id(context)
    if uid is None: await update.effective_message.reply_text('الاستخدام: /allow 123456789'); return
    if allow_user(uid): await update.effective_message.reply_text(f'✅ تمت إضافة {uid}.')
    else: await update.effective_message.reply_text(f'⛔ اكتمل العدد ({MAX_USERS}). احذف أحدهم بـ /disallow أو ارفع MAX_USERS.')

async def disallow_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    if not _admin_only(update): await update.effective_message.reply_text('هذا الأمر للمشرف فقط.'); return
    uid=_target_id(context)
    if uid is None: await update.effective_message.reply_text('الاستخدام: /disallow 123456789'); return
    if uid in ADMIN_IDS or uid in ALLOWED_IDS: await update.effective_message.reply_text('هذا الرقم مثبّت في متغيرات البيئة (ADMIN_IDS/ALLOWED_USER_IDS)، احذفه من هناك.'); return
    await update.effective_message.reply_text(f'🗑 تم حذف {uid}.' if disallow_user(uid) else 'هذا الرقم غير موجود في القائمة.')

async def users_cmd(update:Update,context:ContextTypes.DEFAULT_TYPE):
    if not _admin_only(update): await update.effective_message.reply_text('هذا الأمر للمشرف فقط.'); return
    ids=effective_allowed()
    await update.effective_message.reply_text(f'المسموح لهم ({len(ids)}/{MAX_USERS}): '+(' ، '.join(f'<code>{i}</code>' for i in ids) if ids else '—'),parse_mode='HTML')

async def scheduler(app:Application):
    while True:
        try:
            with db() as c: users=c.execute('SELECT * FROM users WHERE active=1').fetchall()
            now=datetime.now(timezone.utc)
            for u in users:
                try:
                    if not is_allowed(u['user_id']): continue          # removed from the allow-list: stop sending
                    due=datetime.fromisoformat(u['next_at']) if u['next_at'] else now
                    if due<=now:
                        if get_words(u['user_id']): await deliver_next(app.bot,u['user_id'])
                        update_user(u['user_id'],next_at=(now+timedelta(minutes=int(u['interval_min']))).isoformat())
                except Exception: log.exception('Scheduled delivery failed for %s',u['user_id'])
        except Exception: log.exception('Scheduler loop failed')
        await asyncio.sleep(15)
async def post_init(app:Application):
    commands=[BotCommand('start','تشغيل البوت'),BotCommand('add','إضافة كلمة'),BotCommand('upload','إضافة ملف كلمات'),BotCommand('next','إرسال كلمة الآن'),BotCommand('interval','تغيير المدة: /interval 1'),BotCommand('pause','إيقاف الإرسال'),BotCommand('resume','استكمال الإرسال'),BotCommand('list','كلماتي'),BotCommand('favorites','كلماتي المحفوظة'),BotCommand('ai','اسأل المدرس AI'),BotCommand('stats','إحصائياتي'),BotCommand('myid','معرفة رقمك على تيليجرام'),BotCommand('translate_examples','ترجمة الأمثلة الناقصة بالـAI'),BotCommand('import_cancel','التراجع عن آخر استيراد ملف')]
    await app.bot.set_my_commands(commands); app.create_task(scheduler(app))
def main():
    if not TOKEN: raise RuntimeError('BOT_TOKEN is missing. Set it in the environment variables.')
    init_db(); app=Application.builder().token(TOKEN).post_init(post_init).build()
    conv=ConversationHandler(entry_points=[CommandHandler('add',add_start),MessageHandler(filters.Regex('^➕ إضافة كلمة$'),add_start)],states={WORD:[MessageHandler(filters.TEXT & ~filters.COMMAND & ~MENU_FILTER,add_word_step)],MEANING:[MessageHandler(filters.TEXT & ~filters.COMMAND & ~MENU_FILTER,add_meaning_step)],EXAMPLE:[MessageHandler(filters.TEXT & ~filters.COMMAND & ~MENU_FILTER,add_example_step)],TRANSLATION:[MessageHandler(filters.TEXT & ~filters.COMMAND & ~MENU_FILTER,add_translation_step)]},fallbacks=[CommandHandler('cancel',cancel),MessageHandler(MENU_FILTER,menu_during_conversation)],allow_reentry=True)
    app.add_handler(TypeHandler(Update,access_gate),group=-1)
    app.add_handler(CommandHandler('translate_examples',translate_examples_cmd))
    for name,fn in (('myid',myid),('allow',allow_cmd),('disallow',disallow_cmd),('users',users_cmd)): app.add_handler(CommandHandler(name,fn))
    app.add_handler(CommandHandler('start',start)); app.add_handler(CallbackQueryHandler(callbacks)); app.add_handler(conv)
    app.add_handler(CommandHandler('list',list_words)); app.add_handler(CommandHandler('delete',delete_word)); app.add_handler(CommandHandler('next',next_word)); app.add_handler(CommandHandler('pause',pause)); app.add_handler(CommandHandler('resume',resume)); app.add_handler(CommandHandler('interval',interval)); app.add_handler(CommandHandler('stats',stats)); app.add_handler(CommandHandler('favorites',favorites_list)); app.add_handler(CommandHandler('ai',ai_command)); app.add_handler(CommandHandler('upload',upload_prompt)); app.add_handler(CommandHandler('import_confirm',import_confirm)); app.add_handler(CommandHandler('import_cancel',import_cancel))
    app.add_handler(MessageHandler(filters.Document.ALL,file_upload)); app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,text_router)); app.run_polling(drop_pending_updates=True)
if __name__=='__main__': main()
