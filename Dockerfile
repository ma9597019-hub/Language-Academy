# syntax=docker/dockerfile:1
FROM python:3.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data \
    TEMP_DIR=/tmp/telegram_bot_temp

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

COPY requirements.txt ./requirements.txt
RUN python -m pip install --upgrade pip \
    && python -m pip install -r requirements.txt

COPY . .
RUN mkdir -p /data /tmp/telegram_bot_temp

CMD ["python", "-u", "main.py"]
