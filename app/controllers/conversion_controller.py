"""Conversion MVC Controller: upload, live SSE progress streaming, status, and EPUB download."""

from __future__ import annotations

import json
from typing import Iterator

from flask import (
    Blueprint,
    Response,
    current_app,
    jsonify,
    request,
    send_file,
    stream_with_context,
)

from app.models.conversion_job import JobStatus
from app.models.epub_options import EpubOptions
from app.services.job_manager import JobManager

conversion_bp = Blueprint("conversion", __name__, url_prefix="/api")


def _get_job_manager() -> JobManager:
    return current_app.extensions["job_manager"]


def _is_valid_pdf_upload(file_storage) -> bool:
    """Verify filename extension and PDF magic bytes (%PDF-)."""
    filename = (file_storage.filename or "").lower()
    if not filename.endswith(".pdf"):
        return False

    stream = file_storage.stream
    pos = stream.tell()
    header = stream.read(1024)
    stream.seek(pos)
    return b"%PDF-" in header


@conversion_bp.post("/convert")
def start_conversion():
    """Accept a PDF upload and enqueue an asynchronous Kindle-ready EPUB conversion."""
    if "file" not in request.files:
        return jsonify({"error": "Nenhum arquivo PDF foi enviado."}), 400

    uploaded_file = request.files["file"]
    if not uploaded_file or not uploaded_file.filename:
        return jsonify({"error": "Selecione um arquivo PDF antes de converter."}), 400

    if not _is_valid_pdf_upload(uploaded_file):
        return (
            jsonify(
                {
                    "error": "Arquivo inválido. Envie um documento PDF válido (.pdf)."
                }
            ),
            400,
        )

    options = EpubOptions.from_form(request.form)
    manager = _get_job_manager()
    job = manager.create_job(
        original_filename=uploaded_file.filename,
        pdf_stream_saver=uploaded_file.save,
        options=options,
    )

    return jsonify(job.to_dict()), 202


@conversion_bp.get("/jobs/<job_id>")
def get_job_status(job_id: str):
    """Return the latest JSON snapshot for a conversion job."""
    job = _get_job_manager().get_job(job_id)
    if job is None:
        return jsonify({"error": "Conversão não encontrada ou expirada."}), 404
    return jsonify(job.to_dict()), 200


@conversion_bp.get("/jobs/<job_id>/stream")
def stream_job_progress(job_id: str):
    """Stream real-time progress events via Server-Sent Events (SSE)."""
    manager = _get_job_manager()
    if manager.get_job(job_id) is None:
        return jsonify({"error": "Conversão não encontrada ou expirada."}), 404

    def _event_stream() -> Iterator[str]:
        for payload in manager.subscribe(job_id):
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    return Response(
        stream_with_context(_event_stream()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@conversion_bp.get("/jobs/<job_id>/download")
def download_epub(job_id: str):
    """Serve the completed EPUB file as an attachment."""
    job = _get_job_manager().get_job(job_id)
    if job is None:
        return jsonify({"error": "Arquivo não encontrado ou expirado."}), 404

    if job.status != JobStatus.COMPLETED or not job.output_path.exists():
        return (
            jsonify({"error": "O arquivo EPUB ainda não está pronto para download."}),
            409,
        )

    return send_file(
        str(job.output_path),
        mimetype="application/epub+zip",
        as_attachment=True,
        download_name=job.output_filename,
    )
