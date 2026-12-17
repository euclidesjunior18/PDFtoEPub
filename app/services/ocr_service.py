"""Hybrid OCR service supporting ultra-low-RAM Tesseract CLI and pure-Python RapidOCR.

Selection priority (configurable via OCR_ENGINE=auto|tesseract|rapidocr):
- In Docker / Linux / Render (512 MB RAM): automatically uses native `tesseract`
  in an isolated subprocess (~35-45 MB RAM, freed immediately after every page).
- Locally on Windows / macOS without Tesseract installed: automatically falls back
  to RapidOCR (ONNX Runtime + Latin PP-OCRv5) with zero OS dependencies.
"""

from __future__ import annotations

import csv
import io
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
from dataclasses import dataclass
from statistics import median
from typing import Any

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

_LANG_TO_TESSERACT = {
    "pt": "por+eng",
    "pt-br": "por+eng",
    "en": "eng",
    "es": "spa+eng",
    "fr": "fra+eng",
    "de": "deu+eng",
    "it": "ita+eng",
}


@dataclass
class OcrBlock:
    """A reconstructed text block (heading or paragraph) produced by OCR."""

    text: str
    kind: str = "p"  # "h2", "h3", or "p"
    confidence: float = 1.0


class OcrService:
    """Thread-safe OCR facade selecting Tesseract (low-RAM) or RapidOCR automatically."""

    _instance: "OcrService | None" = None
    _init_lock = threading.Lock()

    def __init__(self, preferred_engine: str | None = None) -> None:
        self._preferred_engine = (
            (preferred_engine or os.environ.get("OCR_ENGINE", "auto")).strip().lower()
        )
        self._rapid_engine: Any | None = None
        self._engine_lock = threading.Lock()
        self._tesseract_bin: str | None = shutil.which("tesseract")
        self._tesseract_langs: set[str] | None = None

    @classmethod
    def get_shared(cls) -> "OcrService":
        """Return a process-wide singleton."""
        if cls._instance is None:
            with cls._init_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @property
    def active_backend(self) -> str:
        """Report which OCR backend will be used."""
        if self._preferred_engine == "tesseract" and self._tesseract_bin:
            return "tesseract"
        if self._preferred_engine == "rapidocr":
            return "rapidocr"
        return "tesseract" if self._tesseract_bin else "rapidocr"

    def _get_available_tesseract_langs(self) -> set[str]:
        if self._tesseract_langs is not None:
            return self._tesseract_langs
        if not self._tesseract_bin:
            self._tesseract_langs = set()
            return self._tesseract_langs
        try:
            proc = subprocess.run(
                [self._tesseract_bin, "--list-langs"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            langs = {
                line.strip()
                for line in (proc.stdout or "").splitlines()[1:]
                if line.strip()
            }
            self._tesseract_langs = langs
        except Exception:
            self._tesseract_langs = {"eng"}
        return self._tesseract_langs

    def _resolve_tesseract_lang(self, language: str) -> str:
        available = self._get_available_tesseract_langs()
        desired = _LANG_TO_TESSERACT.get((language or "pt-br").strip().lower(), "por+eng")
        selected = [part for part in desired.split("+") if part in available]
        if selected:
            return "+".join(selected)
        if "por" in available and "eng" in available:
            return "por+eng"
        if "eng" in available:
            return "eng"
        return next(iter(available), "eng")

    def _get_rapid_engine(self) -> Any:
        if self._rapid_engine is not None:
            return self._rapid_engine

        with self._engine_lock:
            if self._rapid_engine is not None:
                return self._rapid_engine

            from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

            try:
                logger.info("Initializing RapidOCR with lightweight mobile models...")
                self._rapid_engine = RapidOCR(
                    params={
                        "Det.ocr_version": OCRVersion.PPOCRV4,
                        "Det.model_type": ModelType.MOBILE,
                        "Rec.lang_type": LangRec.LATIN,
                        "Rec.ocr_version": OCRVersion.PPOCRV5,
                        "Rec.model_type": ModelType.MOBILE,
                    }
                )
            except Exception as exc:  # pragma: no cover - fallback
                logger.warning("Falling back to default RapidOCR configuration: %s", exc)
                self._rapid_engine = RapidOCR()
            return self._rapid_engine

    @staticmethod
    def _prepare_pil_image(image: Image.Image) -> Image.Image:
        """Normalize PIL image to clean RGB suitable for OCR."""
        img = ImageOps.exif_transpose(image)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")
        else:
            img = img.copy()

        # Gently upscale very small images so small fonts become legible to OCR
        width, height = img.size
        if max(width, height) < 600 and min(width, height) >= 24:
            scale = min(2.0, 900.0 / max(width, height))
            img = img.resize(
                (int(width * scale), int(height * scale)),
                Image.Resampling.LANCZOS,
            )
        return img

    def extract_blocks(
        self,
        image: Image.Image,
        *,
        min_confidence: float = 0.45,
        language: str = "pt-BR",
    ) -> list[OcrBlock]:
        """Run OCR on a PIL image and reconstruct headings and paragraphs."""
        prepared = self._prepare_pil_image(image)
        try:
            if self.active_backend == "tesseract":
                return self._extract_with_tesseract(
                    prepared,
                    min_confidence=min_confidence,
                    language=language,
                )
            return self._extract_with_rapidocr(
                prepared,
                min_confidence=min_confidence,
            )
        finally:
            prepared.close()

    def _extract_with_tesseract(
        self,
        image: Image.Image,
        *,
        min_confidence: float,
        language: str,
    ) -> list[OcrBlock]:
        """Run native Tesseract CLI in an isolated low-RAM subprocess and parse TSV output."""
        assert self._tesseract_bin is not None
        tess_lang = self._resolve_tesseract_lang(language)

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            tmp_path = tmp.name

        try:
            # Grayscale PNG keeps temp file tiny and speeds up Tesseract
            image.convert("L").save(tmp_path, format="PNG")
            env = dict(os.environ)
            env.setdefault("OMP_THREAD_LIMIT", "1")
            proc = subprocess.run(
                [
                    self._tesseract_bin,
                    tmp_path,
                    "stdout",
                    "-l",
                    tess_lang,
                    "--psm",
                    "3",
                    "tsv",
                ],
                capture_output=True,
                text=True,
                timeout=90,
                env=env,
                check=False,
            )
            if proc.returncode != 0:
                logger.warning("Tesseract exited with %s: %s", proc.returncode, proc.stderr)
                return []
            return _parse_tesseract_tsv(proc.stdout, min_confidence=min_confidence)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    def _extract_with_rapidocr(
        self,
        image: Image.Image,
        *,
        min_confidence: float,
    ) -> list[OcrBlock]:
        """Run pure-Python RapidOCR (used when Tesseract binary is unavailable)."""
        import numpy as np

        engine = self._get_rapid_engine()
        result = engine(np.array(image))

        txts = getattr(result, "txts", None)
        boxes = getattr(result, "boxes", None)
        scores = getattr(result, "scores", None)

        if not txts or boxes is None:
            return []

        lines: list[dict[str, float | str]] = []
        for idx, text in enumerate(txts):
            cleaned = re.sub(r"\s+", " ", str(text or "")).strip()
            if not cleaned:
                continue
            score = float(scores[idx]) if scores is not None and idx < len(scores) else 1.0
            if score < min_confidence:
                continue

            box = boxes[idx]
            xs = [float(pt[0]) for pt in box]
            ys = [float(pt[1]) for pt in box]
            x0, x1 = min(xs), max(xs)
            y0, y1 = min(ys), max(ys)
            height = max(1.0, y1 - y0)

            lines.append(
                {
                    "text": cleaned,
                    "x0": x0,
                    "x1": x1,
                    "y0": y0,
                    "y1": y1,
                    "yc": (y0 + y1) / 2.0,
                    "h": height,
                    "score": score,
                }
            )

        if not lines:
            return []

        return _group_lines_into_blocks(lines)


def _parse_tesseract_tsv(tsv_text: str, *, min_confidence: float = 0.45) -> list[OcrBlock]:
    """Convert Tesseract TSV word rows into line bounding boxes and semantic blocks."""
    if not tsv_text:
        return []

    min_conf_pct = min_confidence * 100.0
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}

    reader = csv.DictReader(io.StringIO(tsv_text), delimiter="\t")
    for row in reader:
        if row.get("level") != "5":
            continue
        word = re.sub(r"\s+", " ", (row.get("text") or "")).strip()
        if not word:
            continue
        try:
            conf = float(row.get("conf", "-1"))
            left = float(row.get("left", "0"))
            top = float(row.get("top", "0"))
            width = float(row.get("width", "0"))
            height = float(row.get("height", "0"))
        except ValueError:
            continue

        if conf < min_conf_pct or width <= 0 or height <= 0:
            continue

        key = (
            row.get("block_num", "0"),
            row.get("par_num", "0"),
            row.get("line_num", "0"),
        )
        grouped.setdefault(key, []).append(
            {
                "text": word,
                "x0": left,
                "x1": left + width,
                "y0": top,
                "y1": top + height,
                "h": height,
                "score": conf / 100.0,
            }
        )

    lines: list[dict[str, Any]] = []
    for words in grouped.values():
        words.sort(key=lambda w: float(w["x0"]))
        line_text = " ".join(str(w["text"]) for w in words).strip()
        if not line_text:
            continue
        x0 = min(float(w["x0"]) for w in words)
        x1 = max(float(w["x1"]) for w in words)
        y0 = min(float(w["y0"]) for w in words)
        y1 = max(float(w["y1"]) for w in words)
        lines.append(
            {
                "text": line_text,
                "x0": x0,
                "x1": x1,
                "y0": y0,
                "y1": y1,
                "yc": (y0 + y1) / 2.0,
                "h": max(1.0, y1 - y0),
                "score": sum(float(w["score"]) for w in words) / len(words),
            }
        )

    if not lines:
        return []
    return _group_lines_into_blocks(lines)


def _group_lines_into_blocks(lines: list[dict[str, Any]]) -> list[OcrBlock]:
    """Sort OCR bounding boxes in reading order and merge adjacent lines into paragraphs."""
    heights = [float(line["h"]) for line in lines]
    median_h = median(heights) if heights else 16.0

    lines.sort(key=lambda item: (float(item["y0"]), float(item["x0"])))

    visual_rows: list[list[dict[str, Any]]] = []
    for line in lines:
        placed = False
        for row in reversed(visual_rows[-4:]):
            row_yc = sum(float(r["yc"]) for r in row) / len(row)
            row_h = max(float(r["h"]) for r in row)
            if abs(float(line["yc"]) - row_yc) <= max(row_h, float(line["h"])) * 0.55:
                row.append(line)
                placed = True
                break
        if not placed:
            visual_rows.append([line])

    merged_rows: list[dict[str, Any]] = []
    for row in visual_rows:
        row.sort(key=lambda item: float(item["x0"]))
        row_text = " ".join(str(item["text"]) for item in row).strip()
        merged_rows.append(
            {
                "text": row_text,
                "x0": min(float(item["x0"]) for item in row),
                "x1": max(float(item["x1"]) for item in row),
                "y0": min(float(item["y0"]) for item in row),
                "y1": max(float(item["y1"]) for item in row),
                "h": max(float(item["h"]) for item in row),
                "score": sum(float(item["score"]) for item in row) / len(row),
            }
        )

    merged_rows.sort(key=lambda item: (float(item["y0"]), float(item["x0"])))

    blocks: list[OcrBlock] = []
    current_texts: list[str] = []
    current_scores: list[float] = []
    current_kind = "p"
    prev_row: dict[str, Any] | None = None

    def _flush() -> None:
        nonlocal current_texts, current_scores, current_kind
        if not current_texts:
            return
        joined = _rejoin_hyphenated_lines(current_texts)
        avg_score = sum(current_scores) / max(1, len(current_scores))
        blocks.append(OcrBlock(text=joined, kind=current_kind, confidence=avg_score))
        current_texts = []
        current_scores = []
        current_kind = "p"

    for row in merged_rows:
        text = str(row["text"])
        row_h = float(row["h"])
        is_heading = row_h >= median_h * 1.38 and len(text) <= 120
        row_kind = "h2" if is_heading else "p"

        if prev_row is not None:
            vertical_gap = float(row["y0"]) - float(prev_row["y1"])
            line_height = max(median_h, float(prev_row["h"]))
            kind_changed = row_kind != current_kind
            large_gap = vertical_gap > line_height * 0.95
            prev_ended_sentence = bool(
                re.search(r"[.!?:;…»”\"']$", str(prev_row["text"]).strip())
            )
            indent_shift = (float(row["x0"]) - float(prev_row["x0"])) > line_height * 1.4

            if kind_changed or large_gap or (prev_ended_sentence and indent_shift):
                _flush()

        current_kind = row_kind
        current_texts.append(text)
        current_scores.append(float(row["score"]))
        prev_row = row

    _flush()
    return blocks


def _rejoin_hyphenated_lines(lines: list[str]) -> str:
    """Join OCR lines while repairing soft end-of-line hyphenation."""
    if not lines:
        return ""
    result = lines[0].strip()
    for nxt in lines[1:]:
        nxt_clean = nxt.strip()
        if not nxt_clean:
            continue
        if (
            result.endswith("-")
            and not result.endswith("--")
            and len(result) >= 2
            and result[-2].isalpha()
            and nxt_clean[0].islower()
        ):
            result = result[:-1] + nxt_clean
        else:
            result = f"{result} {nxt_clean}"
    return re.sub(r"\s+", " ", result).strip()
