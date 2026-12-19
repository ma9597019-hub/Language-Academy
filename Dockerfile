
# syntax=docker/dockerfile:1
FROM python:3.11-slim-bookworm
 
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    TEMP_DIR=/tmp/telegram_bot_temp \
    OCR_LANGS=deu+ara+eng
 
WORKDIR /app
 
# Tesseract + German/Arabic/English language packs enable OCR for scanned PDFs.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       tesseract-ocr \
       tesseract-ocr-deu \
       tesseract-ocr-ara \
       tesseract-ocr-eng \
       libgomp1 \
       libffi8 \
    && rm -rf /var/lib/apt/lists/*
 
# Fail the build early if OCR languages are missing (otherwise scanned PDFs would silently import nothing).
RUN tesseract --list-langs 2>&1 | grep -qx deu \
    && tesseract --list-langs 2>&1 | grep -qx ara \
    && tesseract --list-langs 2>&1 | grep -qx eng
 
COPY requirements.txt ./requirements.txt
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements.txt
 
COPY . .
RUN python -m py_compile main.py && mkdir -p /data /tmp/telegram_bot_temp
 
CMD ["python", "-u", "main.py"]
 
