FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    OCR_ENGINE=tesseract \
    OMP_THREAD_LIMIT=1 \
    PORT=8000 \
    STORAGE_DIR=/tmp/pdftoepub_jobs

WORKDIR /app

# Ultra-low-RAM native Tesseract OCR with Portuguese + English language packs (~40 MB RAM/page)
RUN apt-get update && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-por \
    tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

COPY requirements-docker.txt .
RUN pip install --upgrade pip && pip install -r requirements-docker.txt

COPY app ./app
COPY wsgi.py run.py ./

RUN mkdir -p /tmp/pdftoepub_jobs \
    && useradd -m -u 1000 appuser \
    && chown -R appuser:appuser /app /tmp/pdftoepub_jobs
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT', '8000')}/health\", timeout=3)" || exit 1

# Single worker + threads keeps in-memory job progress & SSE streams consistent within 512 MB RAM
CMD ["sh", "-c", "gunicorn wsgi:app --workers 1 --threads 4 --timeout 600 --bind 0.0.0.0:${PORT}"]
