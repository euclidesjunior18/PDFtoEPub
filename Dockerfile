FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    OMP_NUM_THREADS=2 \
    PORT=7860 \
    STORAGE_DIR=/tmp/pdftoepub_jobs

WORKDIR /app

# Minimal system libraries required by opencv-python-headless & lxml
RUN apt-get update && apt-get install -y --no-install-recommends \
    libglib2.0-0 \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --upgrade pip && pip install -r requirements.txt

# Pre-download all RapidOCR ONNX models (det, cls, and Latin PP-OCRv5 rec) during image build
RUN python -c "import numpy as np; from PIL import Image, ImageDraw; from rapidocr import RapidOCR, LangRec, ModelType, OCRVersion; img = Image.new('RGB', (320, 80), 'white'); ImageDraw.Draw(img).text((10, 20), 'Kindle OCR warmup 123', fill='black'); engine = RapidOCR(params={'Rec.lang_type': LangRec.LATIN, 'Rec.ocr_version': OCRVersion.PPOCRV5, 'Rec.model_type': ModelType.MOBILE}); engine(np.array(img))"

COPY app ./app
COPY wsgi.py run.py ./

RUN mkdir -p /tmp/pdftoepub_jobs \
    && useradd -m -u 1000 appuser \
    && chown -R appuser:appuser /app /tmp/pdftoepub_jobs /usr/local/lib/python3.11/site-packages/rapidocr/models
USER appuser

EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f\"http://127.0.0.1:{os.environ.get('PORT', '7860')}/health\", timeout=3)" || exit 1

# Single worker + multiple threads keeps in-memory job progress & SSE streams consistent
CMD ["sh", "-c", "gunicorn wsgi:app --workers 1 --threads 4 --timeout 600 --bind 0.0.0.0:${PORT}"]
