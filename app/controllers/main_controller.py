"""Main MVC Controller: serves browser views and deployment health check."""

from __future__ import annotations

from flask import Blueprint, current_app, jsonify, render_template

from app.services.ocr_service import OcrService

main_bp = Blueprint("main", __name__)


@main_bp.get("/")
def index():
    """Render the primary PDF-to-EPUB browser interface."""
    max_upload_mb = current_app.config["MAX_CONTENT_LENGTH"] // (1024 * 1024)
    return render_template("index.html", max_upload_mb=max_upload_mb)


@main_bp.get("/health")
def health():
    """Health check endpoint for Docker, Render, Railway, and load balancers."""
    return (
        jsonify(
            {
                "status": "ok",
                "service": "pdf-to-epub-converter",
                "ocr_backend": OcrService.get_shared().active_backend,
            }
        ),
        200,
    )
