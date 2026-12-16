"""Integration tests for the Flask MVC routes, progress streaming, and EPUB download."""

from __future__ import annotations

import io
import time
from pathlib import Path

import pymupdf

from app import create_app
from app.config import TestingConfig
from tests.test_converter import assert_kindle_valid_epub


def _make_sample_pdf_bytes() -> bytes:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 100), "Teste de Integração MVC", fontsize=20)
    page.insert_text(
        (50, 160),
        "Arquivo PDF gerado dinamicamente para validar upload, barra de progresso e download EPUB.",
        fontsize=12,
    )
    data = doc.tobytes()
    doc.close()
    return data


def test_mvc_index_and_health(tmp_path: Path) -> None:
    class LocalTestConfig(TestingConfig):
        STORAGE_DIR = tmp_path / "jobs"

    app = create_app(LocalTestConfig)
    client = app.test_client()

    res_index = client.get("/")
    assert res_index.status_code == 200
    body = res_index.data.decode("utf-8")
    assert "Converter para EPUB" in body
    assert 'role="progressbar"' in body

    res_health = client.get("/health")
    assert res_health.status_code == 200
    assert res_health.get_json()["status"] == "ok"


def test_rejects_invalid_non_pdf_upload(tmp_path: Path) -> None:
    class LocalTestConfig(TestingConfig):
        STORAGE_DIR = tmp_path / "jobs"

    app = create_app(LocalTestConfig)
    client = app.test_client()

    res = client.post(
        "/api/convert",
        data={"file": (io.BytesIO(b"not a pdf"), "fake.txt")},
        content_type="multipart/form-data",
    )
    assert res.status_code == 400
    assert "error" in res.get_json()


def test_full_upload_progress_and_download_flow(tmp_path: Path) -> None:
    class LocalTestConfig(TestingConfig):
        STORAGE_DIR = tmp_path / "jobs"

    app = create_app(LocalTestConfig)
    client = app.test_client()

    pdf_bytes = _make_sample_pdf_bytes()
    res = client.post(
        "/api/convert",
        data={
            "file": (io.BytesIO(pdf_bytes), "meu_livro.pdf"),
            "title": "Livro MVC",
            "author": "Autora Web",
            "language": "pt-BR",
            "ocr_mode": "auto",
        },
        content_type="multipart/form-data",
    )
    assert res.status_code == 202
    job_id = res.get_json()["job_id"]

    # Wait for background conversion to finish via status endpoint
    deadline = time.time() + 30
    status_data = {}
    while time.time() < deadline:
        poll = client.get(f"/api/jobs/{job_id}")
        assert poll.status_code == 200
        status_data = poll.get_json()
        if status_data["status"] in ("completed", "failed"):
            break
        time.sleep(0.1)

    assert status_data["status"] == "completed", status_data.get("error")
    assert status_data["progress"] == 100
    assert status_data["download_url"] == f"/api/jobs/{job_id}/download"

    # Also verify SSE stream endpoint delivers a valid data frame without WSGI hop-by-hop headers
    sse = client.get(f"/api/jobs/{job_id}/stream")
    assert sse.status_code == 200
    assert "text/event-stream" in sse.content_type
    assert "Connection" not in sse.headers
    assert b'"status": "completed"' in sse.data

    # Download generated EPUB and validate strictly for Kindle
    dl = client.get(status_data["download_url"])
    assert dl.status_code == 200
    assert "application/epub+zip" in dl.content_type

    downloaded_epub = tmp_path / "downloaded.epub"
    downloaded_epub.write_bytes(dl.data)
    text = assert_kindle_valid_epub(downloaded_epub)
    assert "Teste de Integração MVC" in text
