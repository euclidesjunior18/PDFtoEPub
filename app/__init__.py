"""Flask MVC Application Factory for PDF to EPUB Converter."""

from __future__ import annotations

import logging
from typing import Type

from flask import Flask, jsonify
from werkzeug.exceptions import RequestEntityTooLarge

from app.config import Config
from app.controllers.conversion_controller import conversion_bp
from app.controllers.main_controller import main_bp
from app.services.epub_builder import EpubBuilder
from app.services.job_manager import JobManager
from app.services.pdf_analyzer import PdfAnalyzer


def create_app(config_class: Type[Config] = Config) -> Flask:
    """Create and configure the Flask MVC application."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    app = Flask(
        __name__,
        template_folder="views/templates",
        static_folder="views/static",
    )
    app.config.from_object(config_class)

    analyzer = PdfAnalyzer(
        ocr_dpi=app.config["OCR_DPI"],
        ocr_auto_char_threshold=app.config["OCR_AUTO_CHAR_THRESHOLD"],
        max_image_width=app.config["MAX_IMAGE_WIDTH"],
        max_image_height=app.config["MAX_IMAGE_HEIGHT"],
        jpeg_quality=app.config["IMAGE_JPEG_QUALITY"],
    )
    builder = EpubBuilder()
    job_manager = JobManager(
        storage_dir=app.config["STORAGE_DIR"],
        max_workers=app.config["MAX_WORKERS"],
        job_ttl_seconds=app.config["JOB_TTL_SECONDS"],
        analyzer=analyzer,
        builder=builder,
    )
    app.extensions["job_manager"] = job_manager

    # Register MVC Controllers (Blueprints)
    app.register_blueprint(main_bp)
    app.register_blueprint(conversion_bp)

    @app.errorhandler(RequestEntityTooLarge)
    def handle_file_too_large(_error: RequestEntityTooLarge):
        max_mb = app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
        return (
            jsonify(
                {
                    "error": f"Arquivo muito grande. O limite máximo permitido é {max_mb} MB."
                }
            ),
            413,
        )

    return app
