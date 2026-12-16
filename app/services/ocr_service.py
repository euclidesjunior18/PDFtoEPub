"""OCR service powered by RapidOCR (ONNX Runtime) with Latin/Portuguese support.

Runs completely in Python without requiring external OS binaries like Tesseract,
making local setup on Windows/macOS and cloud deployment effortless.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from statistics import median
from typing import Any

import numpy as np
from PIL import Image, ImageOps

logger = logging.getLogger(__name__)


@dataclass
class OcrBlock:
    """A reconstructed text block (heading or paragraph) produced by OCR."""

    text: str
    kind: str = "p"  # "h2", "h3", or "p"
    confidence: float = 1.0


class OcrService:
    """Thread-safe lazy wrapper around RapidOCR for reading text from images."""

    _instance: "OcrService | None" = None
    _init_lock = threading.Lock()

    def __init__(self) -> None:
        self._engine: Any | None = None
        self._engine_lock = threading.Lock()

    @classmethod
    def get_shared(cls) -> "OcrService":
        """Return a process-wide singleton so ONNX models are loaded only once."""
        if cls._instance is None:
            with cls._init_lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    def _get_engine(self) -> Any:
        if self._engine is not None:
            return self._engine

        with self._engine_lock:
            if self._engine is not None:
                return self._engine

            from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

            try:
                logger.info("Initializing RapidOCR with Latin PP-OCRv5 mobile model...")
                self._engine = RapidOCR(
                    params={
                        "Rec.lang_type": LangRec.LATIN,
                        "Rec.ocr_version": OCRVersion.PPOCRV5,
                        "Rec.model_type": ModelType.MOBILE,
                    }
                )
            except Exception as exc:  # pragma: no cover - offline fallback
                logger.warning(
                    "Falling back to default RapidOCR configuration: %s", exc
                )
                self._engine = RapidOCR()
            return self._engine

    @staticmethod
    def _prepare_image(image: Image.Image) -> np.ndarray:
        """Normalize PIL image to clean RGB numpy array suitable for OCR."""
        img = ImageOps.exif_transpose(image)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            background = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            background.paste(rgba, mask=rgba.split()[-1])
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")

        # Gently upscale very small images so small fonts become legible to OCR
        width, height = img.size
        if max(width, height) < 600 and min(width, height) >= 24:
            scale = min(2.0, 900.0 / max(width, height))
            img = img.resize(
                (int(width * scale), int(height * scale)),
                Image.Resampling.LANCZOS,
            )

        return np.array(img)

    def extract_blocks(
        self,
        image: Image.Image,
        *,
        min_confidence: float = 0.45,
    ) -> list[OcrBlock]:
        """Run OCR on a PIL image and reconstruct headings and paragraphs."""
        engine = self._get_engine()
        img_array = self._prepare_image(image)
        result = engine(img_array)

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

        return self._group_lines_into_blocks(lines)

    @staticmethod
    def _group_lines_into_blocks(lines: list[dict[str, Any]]) -> list[OcrBlock]:
        """Sort OCR bounding boxes in reading order and merge adjacent lines into paragraphs."""
        heights = [float(line["h"]) for line in lines]
        median_h = median(heights) if heights else 16.0

        # Sort top-to-bottom first, then merge fragments on the same visual row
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
