FROM python:3.11-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN apt-get update && apt-get install -y --no-install-recommends poppler-utils && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .
COPY pdf_vocab_horof_jar.json .
CMD ["sh", "-c", "python -u -X faulthandler main.py; echo BOT_EXIT_CODE=$?; sleep 300"]
