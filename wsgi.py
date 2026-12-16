"""Production WSGI entrypoint (Gunicorn on Linux / Waitress on Windows)."""

from __future__ import annotations

from app import create_app

app = create_app()
