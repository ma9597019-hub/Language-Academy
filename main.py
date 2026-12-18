# استبدل قسم File import helpers القديم بهذا القسم.
# يدعم: PDF النصي، XLSX، CSV، TXT، DOCX، JSON، HTML.
# يعتمد على الدالة call_deepseek الموجودة بالفعل في البوت كحل احتياطي للجداول غير الواضحة.

import json, csv, re, html
from pathlib import Path


def clean_cell(v):
    if v is None:
        return ''
    return re.sub(r'\s+', ' ', str(v)).strip()


def normalize_header(value):
    value = clean_cell(value).casefold()
    value = re.sub(r'[ًٌٍَُِّْـ]', '', value)
    value = value.replace('أ', 'ا').replace('إ', 'ا').replace('آ', 'ا').replace('ة', 'ه')
    value = value.replace('ى', 'ي')
    return re.sub(r'[ _\-–—]+', ' ', value).strip()


ALIASES = {
    'word': (
        'word', 'german', 'deutsch', 'الكلمه', 'الكلمه الالمانيه', 'الالماني',
        'الفعل', 'الفعل الالماني', 'الفعل حرف الجر', 'الفعل حرف الجر',
        'الفعل مع حرف الجر', 'الفعل حرف جر', 'verb', 'ausdruck', 'wort'
    ),
    'meaning': (
        'meaning', 'arabic', 'المعنى', 'معنى', 'معنى الكلمه', 'الترجمه العربيه',
        'بالعربي', 'erklarung', 'bedeutung'
    ),
    'example': (
        'example', 'sentence', 'beispiel', 'مثال', 'مثال سريع', 'الجمله',
        'مثال بالالماني', 'المثال الالماني', 'satz'
    ),
    'translation': (
        'translation', 'ترجمه المثال', 'ترجمه الجمله', 'ترجمه',
        'المعنى العربي للمثال', 'ترجمة المثال', 'satzubersetzung'
    ),
}


def _find_columns(header):
    normalized = [normalize_header(x) for x in header]
    found = {}
    for key, names in ALIASES.items():
        aliases = [normalize_header(x) for x in names]
        for i, cell in enumerate(normalized):
            if cell and any(cell == a or (len(a) >= 4 and a in cell) for a in aliases):
                found[key] = i
                break
    return found


def _split_row(row):
    vals = [clean_cell(x) for x in row]
    if len(vals) == 1:
        # يدعم السطر المكتوب كأعمدة مفصولة بعلامة | أو ; أو tab.
        parts = re.split(r'\s*[|;\t]\s*', vals[0])
        if len(parts) > 1:
            vals = [clean_cell(x) for x in parts]
    return vals


def _rows_to_items(rows):
    rows = [_split_row(r) for r in rows if r and any(clean_cell(x) for x in r)]
    if not rows:
        return []

    # ابحث عن صف العناوين في أول 5 صفوف، وليس الصف الأول فقط.
    header_index, columns = None, {}
    for i, row in enumerate(rows[:5]):
        candidate = _find_columns(row)
        if 'word' in candidate and 'meaning' in candidate:
            header_index, columns = i, candidate
            break

    output = []
    if header_index is not None:
        for row in rows[header_index + 1:]:
            def get(key):
                idx = columns.get(key)
                return clean_cell(row[idx]) if idx is not None and idx < len(row) else ''
            word, meaning = get('word'), get('meaning')
            example, translation = get('example'), get('translation')
            if word and meaning:
                output.append({
                    'word': word, 'meaning': meaning,
                    'example': example or '—',
                    'translation': translation or 'غير متوفرة في الملف'
                })
        return output

    # بدون عناوين: يقبل 4 أعمدة بالترتيب القياسي، أو 3 أعمدة (كلمة، معنى، مثال).
    for row in rows:
        if len(row) < 2:
            continue
        normalized = [normalize_header(x) for x in row]
        if any(x in ('word', 'german', 'deutsch', 'الكلمه', 'المعنى', 'معني') for x in normalized):
            continue
        if len(row) >= 4:
            word, meaning, example, translation = row[:4]
        elif len(row) == 3:
            word, meaning, example = row
            translation = ''
        else:
            word, meaning = row[:2]
            example, translation = '', ''
        if word and meaning:
            output.append({
                'word': word, 'meaning': meaning,
                'example': example or '—',
                'translation': translation or 'غير متوفرة في الملف'
            })
    return output


def _read_file_as_rows(path, ext):
    ext = ext.lower()
    if ext == '.xlsx':
        from openpyxl import load_workbook
        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            # افحص كل الشيتات، مش أول شيت بس.
            all_rows = []
            for ws in wb.worksheets:
                all_rows.extend(list(ws.iter_rows(values_only=True)))
            return all_rows
        finally:
            wb.close()

    if ext == '.csv':
        raw = Path(path).read_text(encoding='utf-8-sig', errors='replace')
        try:
            dialect = csv.Sniffer().sniff(raw[:8000], delimiters=',;\t|')
        except csv.Error:
            dialect = csv.excel
        return list(csv.reader(raw.splitlines(), dialect))

    if ext == '.txt':
        lines = Path(path).read_text(encoding='utf-8-sig', errors='replace').splitlines()
        return [re.split(r'\s*[|;\t]\s*', line.strip()) for line in lines if line.strip() and not line.strip().startswith('#')]

    if ext == '.pdf':
        import fitz
        doc = fitz.open(path)
        try:
            text = '\n'.join(page.get_text('text') for page in doc)
        finally:
            doc.close()
        rows = []
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            parts = re.split(r'\s*[|;\t]\s*', line) if re.search(r'[|;\t]', line) else re.split(r'\s{2,}', line)
            if len(parts) >= 2:
                rows.append(parts)
        return rows

    if ext == '.docx':
        from docx import Document
        doc = Document(path)
        rows = []
        for table in doc.tables:
            for row in table.rows:
                rows.append([cell.text for cell in row.cells])
        if not rows:
            rows = [[line] for line in '\n'.join(p.text for p in doc.paragraphs).splitlines() if line.strip()]
        return rows

    if ext == '.json':
        data = json.loads(Path(path).read_text(encoding='utf-8-sig', errors='replace'))
        if isinstance(data, dict):
            data = data.get('words', data.get('data', [data]))
        if isinstance(data, list) and data and isinstance(data[0], dict):
            keys = list(dict.fromkeys(k for obj in data for k in obj.keys()))
            return [keys] + [[obj.get(k, '') for k in keys] for obj in data]
        return data if isinstance(data, list) else []

    if ext in ('.html', '.htm'):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(Path(path).read_text(encoding='utf-8', errors='replace'), 'html.parser')
        return [[cell.get_text(' ', strip=True) for cell in tr.find_all(['th', 'td'])]
                for tr in soup.find_all('tr')]

    raise ValueError('صيغة غير مدعومة. الصيغ: PDF وXLSX وCSV وTXT وDOCX وJSON وHTML')


def extract_upload_words(path, ext):
    rows = _read_file_as_rows(path, ext)
    return _rows_to_items(rows)


async def extract_upload_words_smart(path, ext):
    """محاولة قراءة منظمة أولاً، ثم استخدام DeepSeek لترتيب النص إذا كان الجدول غير واضح."""
    items = extract_upload_words(path, ext)
    if items:
        return items

    # جهّز نصًا خامًا من الملفات النصية وPDF وDOCX وExcel/CSV.
    rows = _read_file_as_rows(path, ext)
    raw = '\n'.join(' | '.join(clean_cell(x) for x in row) for row in rows)
    raw = raw[:24000]
    if not raw.strip():
        return []

    if not DEEPSEEK_API_KEY:
        raise RuntimeError('لم أستطع تحديد الأعمدة تلقائيًا. أضف DEEPSEEK_API_KEY لتفعيل تنظيم الملفات غير القياسية.')

    prompt = (
        'حوّل محتوى الملف التالي إلى JSON فقط، على هيئة مصفوفة من كائنات. '
        'كل كائن يجب أن يحتوي المفاتيح word وmeaning وexample وtranslation. '
        'word هو الكلمة/الفعل الألماني، meaning معناها العربي، example المثال الألماني، '
        'translation ترجمة المثال بالعربية. استنتج الأعمدة من أسماء مثل: الفعل + حرف الجر، '
        'المعنى، مثال سريع. إذا لم توجد ترجمة للمثال اترك translation فارغًا. '
        'لا تخترع كلمات أو بيانات، وتجاهل العناوين وأرقام الصفحات. أعد JSON صالحًا فقط.\n\n'
        + raw
    )
    answer = await call_deepseek([
        {'role': 'system', 'content': 'أنت أداة لاستخراج وتنظيم بيانات الجداول. لا تضف أي بيانات غير موجودة.'},
        {'role': 'user', 'content': prompt}
    ])
    answer = re.sub(r'^```(?:json)?\s*|\s*```$', '', answer.strip(), flags=re.I)
    data = json.loads(answer)
    if isinstance(data, dict):
        data = data.get('words', data.get('data', []))
    result = []
    for obj in data if isinstance(data, list) else []:
        if not isinstance(obj, dict):
            continue
        word = clean_cell(obj.get('word'))
        meaning = clean_cell(obj.get('meaning'))
        if word and meaning:
            result.append({
                'word': word, 'meaning': meaning,
                'example': clean_cell(obj.get('example')) or '—',
                'translation': clean_cell(obj.get('translation')) or 'غير متوفرة في الملف'
            })
    return result

# تعديل مهم داخل file_upload:
# بدّل السطر:
#     items=extract_upload_words(path,ext)
# بالسطر:
#     items=await extract_upload_words_smart(path,ext)
# ووسّع مجموعة الامتدادات إلى:
#     {'.pdf','.csv','.xlsx','.txt','.docx','.json','.html','.htm'}
# أضف إلى requirements.txt: openpyxl pymupdf python-docx beautifulsoup4
