"""Model representing the lifecycle and progress of a conversion job."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from app.models.epub_options import EpubOptions


class JobStatus(str, Enum):
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass
class ConversionStats:
    """Summary metrics reported after conversion completes."""

    total_pages: int = 0
    processed_pages: int = 0
    ocr_pages: int = 0
    chapters_count: int = 0
    images_count: int = 0
    word_count: int = 0
    output_size_bytes: int = 0
    elapsed_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_pages": self.total_pages,
            "processed_pages": self.processed_pages,
            "ocr_pages": self.ocr_pages,
            "chapters_count": self.chapters_count,
            "images_count": self.images_count,
            "word_count": self.word_count,
            "output_size_bytes": self.output_size_bytes,
            "elapsed_seconds": round(self.elapsed_seconds, 2),
        }


@dataclass
class ConversionJob:
    """State model for an asynchronous PDF-to-EPUB conversion task."""

    job_id: str
    original_filename: str
    input_path: Path
    output_path: Path
    output_filename: str
    options: EpubOptions
    status: JobStatus = JobStatus.QUEUED
    progress: int = 0
    stage: str = "Na fila para conversão..."
    current_page: int = 0
    total_pages: int = 0
    error: str | None = None
    stats: ConversionStats = field(default_factory=ConversionStats)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    finished_at: float | None = None

    def update_progress(
        self,
        progress: int,
        stage: str,
        *,
        current_page: int | None = None,
        total_pages: int | None = None,
    ) -> None:
        self.progress = max(0, min(100, int(progress)))
        self.stage = stage
        if current_page is not None:
            self.current_page = current_page
        if total_pages is not None:
            self.total_pages = total_pages
        self.updated_at = time.time()

    def mark_completed(self, stats: ConversionStats) -> None:
        self.status = JobStatus.COMPLETED
        self.progress = 100
        self.stage = "Conversão concluída! Pronto para download."
        self.stats = stats
        self.finished_at = time.time()
        self.updated_at = self.finished_at

    def mark_failed(self, error_message: str) -> None:
        self.status = JobStatus.FAILED
        self.stage = "Falha na conversão."
        self.error = error_message
        self.finished_at = time.time()
        self.updated_at = self.finished_at

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "original_filename": self.original_filename,
            "output_filename": self.output_filename,
            "status": self.status.value,
            "progress": self.progress,
            "stage": self.stage,
            "current_page": self.current_page,
            "total_pages": self.total_pages,
            "error": self.error,
            "stats": self.stats.to_dict(),
            "download_url": (
                f"/api/jobs/{self.job_id}/download"
                if self.status == JobStatus.COMPLETED
                else None
            ),
        }
