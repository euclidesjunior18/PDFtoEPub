"""Application configuration for development, testing, and production."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


class Config:
    """Base configuration loaded from environment variables with sensible defaults."""

    SECRET_KEY: str = os.environ.get("SECRET_KEY", "dev-pdf-to-epub-change-in-production")

    # Max upload size (default 100 MB, adjustable via env var for deploy)
    MAX_CONTENT_LENGTH: int = int(os.environ.get("MAX_UPLOAD_MB", "100")) * 1024 * 1024

    # Working storage for temporary uploads and generated EPUBs
    STORAGE_DIR: Path = Path(os.environ.get("STORAGE_DIR", str(BASE_DIR / "instance" / "jobs")))

    # Concurrency & cleanup settings
    MAX_WORKERS: int = int(os.environ.get("MAX_WORKERS", "2"))
    JOB_TTL_SECONDS: int = int(os.environ.get("JOB_TTL_SECONDS", "3600"))

    # OCR defaults
    OCR_DPI: int = int(os.environ.get("OCR_DPI", "200"))
    OCR_AUTO_CHAR_THRESHOLD: int = int(os.environ.get("OCR_AUTO_CHAR_THRESHOLD", "40"))

    # Kindle image optimization defaults
    MAX_IMAGE_WIDTH: int = int(os.environ.get("MAX_IMAGE_WIDTH", "1200"))
    MAX_IMAGE_HEIGHT: int = int(os.environ.get("MAX_IMAGE_HEIGHT", "1600"))
    IMAGE_JPEG_QUALITY: int = int(os.environ.get("IMAGE_JPEG_QUALITY", "82"))


class TestingConfig(Config):
    """Configuration tailored for automated test suites."""

    TESTING: bool = True
    MAX_WORKERS: int = 1
