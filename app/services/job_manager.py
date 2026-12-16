"""Background job manager coordinating PDF-to-EPUB conversions and live progress updates."""

from __future__ import annotations

import logging
import queue
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator

from app.models.conversion_job import ConversionJob, ConversionStats, JobStatus
from app.models.epub_options import EpubOptions
from app.services.epub_builder import EpubBuilder
from app.services.pdf_analyzer import PdfAnalyzer

logger = logging.getLogger(__name__)


class JobManager:
    """Thread-safe manager for queuing, tracking, streaming, and cleaning up conversion jobs."""

    def __init__(
        self,
        storage_dir: Path,
        *,
        max_workers: int = 2,
        job_ttl_seconds: int = 3600,
        analyzer: PdfAnalyzer | None = None,
        builder: EpubBuilder | None = None,
    ) -> None:
        self.storage_dir = Path(storage_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        self.job_ttl_seconds = job_ttl_seconds
        self.analyzer = analyzer or PdfAnalyzer()
        self.builder = builder or EpubBuilder()

        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="epub-worker")
        self._jobs: dict[str, ConversionJob] = {}
        self._subscribers: dict[str, list[queue.Queue[dict[str, Any]]]] = {}
        self._lock = threading.Lock()

    def create_job(
        self,
        original_filename: str,
        pdf_stream_saver: Any,
        options: EpubOptions,
    ) -> ConversionJob:
        """Persist the uploaded PDF, register a new job, and schedule background conversion."""
        self.cleanup_expired_jobs()

        job_id = uuid.uuid4().hex[:12]
        job_dir = self.storage_dir / job_id
        job_dir.mkdir(parents=True, exist_ok=True)

        safe_stem = _safe_filename_stem(original_filename)
        input_path = job_dir / f"{safe_stem}.pdf"
        output_filename = f"{safe_stem}.epub"
        output_path = job_dir / output_filename

        # Save uploaded file to isolated job directory
        pdf_stream_saver(str(input_path))

        job = ConversionJob(
            job_id=job_id,
            original_filename=original_filename,
            input_path=input_path,
            output_path=output_path,
            output_filename=output_filename,
            options=options,
        )

        with self._lock:
            self._jobs[job_id] = job
            self._subscribers[job_id] = []

        self._executor.submit(self._run_job, job_id)
        return job

    def get_job(self, job_id: str) -> ConversionJob | None:
        with self._lock:
            return self._jobs.get(job_id)

    def subscribe(self, job_id: str) -> Iterator[dict[str, Any]]:
        """Yield job snapshots in real time until the conversion completes or fails."""
        q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=64)

        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            initial = job.to_dict()
            is_terminal = job.status in (JobStatus.COMPLETED, JobStatus.FAILED)
            if not is_terminal:
                self._subscribers.setdefault(job_id, []).append(q)

        yield initial
        if is_terminal:
            return

        try:
            while True:
                try:
                    payload = q.get(timeout=15.0)
                    yield payload
                    if payload.get("status") in (JobStatus.COMPLETED.value, JobStatus.FAILED.value):
                        break
                except queue.Empty:
                    # Send heartbeat snapshot so proxies/browsers keep SSE alive
                    current = self.get_job(job_id)
                    if current is None:
                        break
                    snap = current.to_dict()
                    yield snap
                    if current.status in (JobStatus.COMPLETED, JobStatus.FAILED):
                        break
        finally:
            with self._lock:
                subs = self._subscribers.get(job_id)
                if subs and q in subs:
                    subs.remove(q)

    def _notify(self, job: ConversionJob) -> None:
        snapshot = job.to_dict()
        with self._lock:
            subs = list(self._subscribers.get(job.job_id, []))
        for q in subs:
            try:
                q.put_nowait(snapshot)
            except queue.Full:
                try:
                    q.get_nowait()
                    q.put_nowait(snapshot)
                except queue.Empty:
                    pass

    def _run_job(self, job_id: str) -> None:
        job = self.get_job(job_id)
        if job is None:
            return

        started = time.perf_counter()
        job.status = JobStatus.PROCESSING
        job.update_progress(2, "Iniciando leitura do arquivo PDF...")
        self._notify(job)

        last_emitted_pct = -1
        last_emitted_time = 0.0

        def _on_progress(pct: int, stage: str, current_page: int, total_pages: int) -> None:
            nonlocal last_emitted_pct, last_emitted_time
            now = time.monotonic()
            job.update_progress(pct, stage, current_page=current_page, total_pages=total_pages)
            # Throttle SSE bursts while always emitting meaningful changes
            if pct != last_emitted_pct or (now - last_emitted_time) >= 0.35 or pct >= 95:
                last_emitted_pct = pct
                last_emitted_time = now
                self._notify(job)

        try:
            fallback_title = Path(job.original_filename).stem.replace("_", " ").replace("-", " ").strip()
            document = self.analyzer.extract(
                job.input_path,
                job.options,
                fallback_title=fallback_title or "Documento",
                on_progress=_on_progress,
            )

            chapters_count = self.builder.build(
                document,
                job.output_path,
                job.options,
                on_progress=_on_progress,
            )

            elapsed = time.perf_counter() - started
            output_size = job.output_path.stat().st_size if job.output_path.exists() else 0

            stats = ConversionStats(
                total_pages=document.total_pdf_pages,
                processed_pages=len(document.pages),
                ocr_pages=document.ocr_pages_count,
                chapters_count=chapters_count,
                images_count=document.images_count,
                word_count=document.word_count,
                output_size_bytes=output_size,
                elapsed_seconds=elapsed,
            )
            job.mark_completed(stats)
            self._notify(job)
            logger.info(
                "Job %s completed in %.2fs (%d pages, %d OCR, %d bytes)",
                job_id,
                elapsed,
                stats.processed_pages,
                stats.ocr_pages,
                output_size,
            )
        except Exception as exc:
            logger.exception("Job %s failed: %s", job_id, exc)
            job.mark_failed(str(exc) or "Erro inesperado durante a conversão.")
            self._notify(job)
        finally:
            # Remove uploaded source PDF after processing to save disk space in deploy
            try:
                if job.input_path.exists():
                    job.input_path.unlink()
            except OSError:
                pass

    def cleanup_expired_jobs(self) -> None:
        """Delete finished jobs older than JOB_TTL_SECONDS to keep disk usage bounded."""
        now = time.time()
        expired_ids: list[str] = []

        with self._lock:
            for job_id, job in self._jobs.items():
                if (
                    job.status in (JobStatus.COMPLETED, JobStatus.FAILED)
                    and job.finished_at is not None
                    and (now - job.finished_at) > self.job_ttl_seconds
                ):
                    expired_ids.append(job_id)

            for job_id in expired_ids:
                self._jobs.pop(job_id, None)
                self._subscribers.pop(job_id, None)

        for job_id in expired_ids:
            job_dir = self.storage_dir / job_id
            if job_dir.exists():
                shutil.rmtree(job_dir, ignore_errors=True)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


def _safe_filename_stem(filename: str) -> str:
    """Create a filesystem-safe stem preserving readable characters."""
    stem = Path(filename or "documento").stem
    cleaned = re.sub(r"[^\w\-. ]+", "", stem, flags=re.UNICODE).strip(" .-_")
    cleaned = re.sub(r"\s+", "_", cleaned)
    return (cleaned or "documento")[:80]
