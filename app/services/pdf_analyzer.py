"""PDF analysis and content extraction service using PyMuPDF + Hybrid OCR.

Extracts structured headings, paragraphs (with inline bold/italic), embedded images,
table of contents, cover image, and seamlessly invokes OCR on scanned/image pages.
"""

from __future__ import annotations

import gc
import hashlib
import html
import io
import logging
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from statistics import median
from typing import Any, Callable

import pymupdf
from PIL import Image

from app.models.epub_options import EpubOptions, OcrMode
from app.services.ocr_service import OcrService

logger = logging.getLogger(__name__)

# Remove XML 1.0 illegal control characters while preserving tab/newline/CR
_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")

ProgressCallback = Callable[[int, str, int, int], None]


@dataclass
class ExtractedImage:
    """Optimized image ready for embedding into EPUB."""

    filename: str
    media_type: str
    data: bytes
    alt: str = "Ilustração"
    width: int = 0
    height: int = 0


@dataclass
class ContentBlock:
    """Single semantic unit inside a page (heading, paragraph, image, or OCR callout)."""

    kind: str  # "h1", "h2", "h3", "p", "img", "ocr_note"
    html_content: str = ""
    plain_text: str = ""
    image: ExtractedImage | None = None


@dataclass
class ExtractedPage:
    """Structured content extracted from a single PDF page."""

    page_number: int  # 1-based
    blocks: list[ContentBlock] = field(default_factory=list)
    used_ocr: bool = False
    word_count: int = 0


@dataclass
class TocEntry:
    """Normalized Table of Contents entry."""

    level: int
    title: str
    page_number: int  # 1-based


@dataclass
class ExtractedDocument:
    """Full intermediate representation of a PDF ready for EPUB assembly."""

    title: str
    author: str
    language: str
    total_pdf_pages: int
    pages: list[ExtractedPage] = field(default_factory=list)
    toc: list[TocEntry] = field(default_factory=list)
    cover_bytes: bytes | None = None
    ocr_pages_count: int = 0
    images_count: int = 0
    word_count: int = 0


class PdfAnalyzer:
    """Reads a PDF and extracts reflowable, Kindle-ready structured content."""

    def __init__(
        self,
        *,
        ocr_service: OcrService | None = None,
        ocr_dpi: int = 200,
        ocr_auto_char_threshold: int = 40,
        max_image_width: int = 1200,
        max_image_height: int = 1600,
        jpeg_quality: int = 82,
    ) -> None:
        self.ocr_service = ocr_service or OcrService.get_shared()
        self.ocr_dpi = ocr_dpi
        self.ocr_auto_char_threshold = ocr_auto_char_threshold
        self.max_image_width = max_image_width
        self.max_image_height = max_image_height
        self.jpeg_quality = jpeg_quality

    @staticmethod
    def inspect_metadata(pdf_path: Path) -> dict[str, Any]:
        """Quickly inspect PDF page count, title, author, and scan estimate."""
        with pymupdf.open(str(pdf_path)) as doc:
            meta = doc.metadata or {}
            total_pages = len(doc)
            sample_count = min(total_pages, 5)
            low_text_pages = 0
            for idx in range(sample_count):
                text_len = len(doc[idx].get_text("text").strip())
                if text_len < 40:
                    low_text_pages += 1

            return {
                "pages": total_pages,
                "title": _clean_text(meta.get("title") or ""),
                "author": _clean_text(meta.get("author") or ""),
                "has_toc": len(doc.get_toc()) > 0,
                "likely_scanned": sample_count > 0 and low_text_pages >= max(1, sample_count // 2),
            }

    def extract(
        self,
        pdf_path: Path,
        options: EpubOptions,
        *,
        fallback_title: str = "Documento Convertido",
        on_progress: ProgressCallback | None = None,
    ) -> ExtractedDocument:
        """Analyze the PDF and extract text, OCR, images, cover, and TOC."""
        with pymupdf.open(str(pdf_path)) as doc:
            total_pdf_pages = len(doc)
            if total_pdf_pages == 0:
                raise ValueError("O arquivo PDF não contém páginas.")

            start_idx = max(0, (options.start_page or 1) - 1)
            end_idx = min(total_pdf_pages, options.end_page or total_pdf_pages)
            if start_idx >= end_idx:
                start_idx, end_idx = 0, total_pdf_pages

            page_indices = list(range(start_idx, end_idx))
            selected_count = len(page_indices)

            if on_progress:
                on_progress(5, "Analisando estrutura e metadados do PDF...", 0, selected_count)

            meta = doc.metadata or {}
            title = options.title or _clean_text(meta.get("title") or "") or fallback_title
            author = options.author or _clean_text(meta.get("author") or "") or "Autor Desconhecido"
            language = options.language or "pt-BR"

            # Render crisp cover from page 1 (or first selected page)
            cover_bytes: bytes | None = None
            if options.generate_cover:
                if on_progress:
                    on_progress(8, "Gerando capa otimizada para Kindle...", 0, selected_count)
                cover_bytes = self._render_cover(doc[page_indices[0]])

            # Estimate body font size & repeated running headers/footers across sampled pages
            body_font_size = self._estimate_body_font_size(doc, page_indices)
            repeated_edges: set[str] = set()
            if options.remove_headers_footers and selected_count >= 3:
                repeated_edges = self._detect_repeated_headers_footers(doc, page_indices)

            # Parse and sanitize PDF Table of Contents
            toc = self._extract_toc(doc, start_idx + 1, end_idx)

            extracted_pages: list[ExtractedPage] = []
            seen_image_hashes: set[str] = set()
            image_counter = 0
            ocr_pages_count = 0
            total_words = 0

            for step, page_idx in enumerate(page_indices, start=1):
                page = doc[page_idx]
                page_num = page_idx + 1

                # Map page extraction to 10%..85% of overall progress
                pct = 10 + int((step - 1) / max(1, selected_count) * 75)

                needs_ocr = self._should_ocr_page(page, options.ocr_mode)
                if on_progress:
                    action = (
                        f"Executando OCR na página {step}/{selected_count}..."
                        if needs_ocr
                        else f"Extraindo página {step}/{selected_count}..."
                    )
                    on_progress(pct, action, step, selected_count)

                blocks: list[ContentBlock] = []
                used_ocr = False

                if needs_ocr:
                    used_ocr = True
                    ocr_pages_count += 1
                    ocr_blocks = self._extract_page_with_ocr(page, language=language)
                    blocks.extend(ocr_blocks)
                    # If OCR yields nothing on a purely graphic page (e.g., cover/ad), preserve image
                    if not ocr_blocks and options.include_images:
                        rendered = self._render_page_as_image(page, page_num)
                        if rendered:
                            image_counter += 1
                            rendered.filename = f"img_{image_counter:04d}.jpg"
                            blocks.append(ContentBlock(kind="img", image=rendered))
                else:
                    native_blocks = self._extract_native_text_blocks(
                        page,
                        body_font_size=body_font_size,
                        repeated_edges=repeated_edges,
                        remove_headers_footers=options.remove_headers_footers,
                    )
                    blocks.extend(native_blocks)

                    if options.include_images or options.ocr_embedded_images:
                        img_blocks, image_counter = self._extract_page_images(
                            doc,
                            page,
                            page_num=page_num,
                            seen_hashes=seen_image_hashes,
                            image_counter=image_counter,
                            include_images=options.include_images,
                            ocr_embedded_images=options.ocr_embedded_images,
                            language=language,
                        )
                        blocks.extend(img_blocks)

                page_words = sum(
                    len(block.plain_text.split()) for block in blocks if block.plain_text
                )
                total_words += page_words
                extracted_pages.append(
                    ExtractedPage(
                        page_number=page_num,
                        blocks=blocks,
                        used_ocr=used_ocr,
                        word_count=page_words,
                    )
                )

                if step % 5 == 0:
                    pymupdf.TOOLS.store_shrink(100)
                if step % 10 == 0:
                    gc.collect()

            if on_progress:
                on_progress(86, "Organizando capítulos e imagens...", selected_count, selected_count)

            return ExtractedDocument(
                title=title,
                author=author,
                language=language,
                total_pdf_pages=total_pdf_pages,
                pages=extracted_pages,
                toc=toc,
                cover_bytes=cover_bytes,
                ocr_pages_count=ocr_pages_count,
                images_count=image_counter,
                word_count=total_words,
            )

    def _should_ocr_page(self, page: pymupdf.Page, ocr_mode: OcrMode) -> bool:
        if ocr_mode == OcrMode.FORCE:
            return True
        if ocr_mode == OcrMode.OFF:
            return False

        # AUTO mode: detect scanned / image-only / corrupted-font pages
        text = _clean_text(page.get_text("text"))
        alnum_chars = sum(1 for ch in text if ch.isalnum())
        if alnum_chars >= self.ocr_auto_char_threshold:
            # Also detect garbled private-use-area Unicode fonts (common in broken PDFs)
            pua_chars = sum(1 for ch in text if "\ue000" <= ch <= "\uf8ff" or ch == "\ufffd")
            if pua_chars > max(10, len(text) * 0.25):
                return True
            return False

        # Few or zero selectable chars: run OCR if the page actually has visual content
        images = page.get_images(full=False)
        drawings = page.get_drawings()
        return bool(images or len(drawings) > 5)

    def _extract_page_with_ocr(
        self, page: pymupdf.Page, *, language: str = "pt-BR"
    ) -> list[ContentBlock]:
        """Render the PDF page at OCR DPI and reconstruct semantic blocks via OCR."""
        zoom = self.ocr_dpi / 72.0
        matrix = pymupdf.Matrix(zoom, zoom)
        pix = page.get_pixmap(matrix=matrix, alpha=False)
        pil_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        del pix

        ocr_blocks = self.ocr_service.extract_blocks(pil_img, language=language)
        pil_img.close()
        result: list[ContentBlock] = []
        for item in ocr_blocks:
            clean = _clean_text(item.text)
            if not clean:
                continue
            escaped = html.escape(clean)
            result.append(
                ContentBlock(
                    kind=item.kind,
                    html_content=escaped,
                    plain_text=clean,
                )
            )
        return result

    def _extract_native_text_blocks(
        self,
        page: pymupdf.Page,
        *,
        body_font_size: float,
        repeated_edges: set[str],
        remove_headers_footers: bool,
    ) -> list[ContentBlock]:
        """Extract text blocks with column-aware ordering, headings, and inline emphasis."""
        page_dict = page.get_text("dict")
        page_width = float(page.rect.width) or 600.0
        page_height = float(page.rect.height) or 800.0

        raw_blocks: list[dict[str, Any]] = []
        for blk in page_dict.get("blocks", []):
            if blk.get("type") != 0:  # 0 = text block
                continue
            lines = blk.get("lines", [])
            if not lines:
                continue

            bbox = blk.get("bbox", (0, 0, 0, 0))
            plain, rich_html, max_size, avg_size, is_bold_block = self._render_block_lines(
                lines, body_font_size
            )
            if not plain:
                continue

            # Filter repetitive headers/footers and standalone page numbers in margins
            if remove_headers_footers and self._is_header_or_footer(
                plain, bbox, page_height, repeated_edges
            ):
                continue

            raw_blocks.append(
                {
                    "bbox": bbox,
                    "plain": plain,
                    "html": rich_html,
                    "max_size": max_size,
                    "avg_size": avg_size,
                    "is_bold": is_bold_block,
                }
            )

        if not raw_blocks:
            return []

        ordered = _sort_blocks_reading_order(raw_blocks, page_width)
        merged = _merge_drop_caps_and_fragments(ordered)

        content_blocks: list[ContentBlock] = []
        for blk in merged:
            plain = blk["plain"]
            rich_html = blk["html"]
            avg_size = float(blk["avg_size"])
            is_bold = bool(blk["is_bold"])

            kind = "p"
            if len(plain) <= 140:
                if avg_size >= body_font_size * 1.65:
                    kind = "h1"
                elif avg_size >= body_font_size * 1.32:
                    kind = "h2"
                elif avg_size >= body_font_size * 1.15 and is_bold:
                    kind = "h3"

            content_blocks.append(
                ContentBlock(
                    kind=kind,
                    html_content=rich_html if kind == "p" else html.escape(plain),
                    plain_text=plain,
                )
            )
        return content_blocks

    @staticmethod
    def _render_block_lines(
        lines: list[dict[str, Any]],
        body_font_size: float,
    ) -> tuple[str, str, float, float, bool]:
        """Convert PyMuPDF text lines/spans into clean plain text and safe inline HTML."""
        line_plain_parts: list[str] = []
        line_html_parts: list[str] = []
        weighted_sizes: list[tuple[float, int]] = []
        bold_chars = 0
        total_chars = 0

        for line in lines:
            span_plain: list[str] = []
            span_html: list[str] = []

            for span in line.get("spans", []):
                raw = _clean_text(span.get("text", ""), collapse_ws=False)
                if not raw:
                    continue
                size = float(span.get("size", body_font_size))
                flags = int(span.get("flags", 0))
                font_name = str(span.get("font", "")).lower()

                is_bold = bool(flags & 16) or "bold" in font_name or "black" in font_name
                is_italic = bool(flags & 2) or "italic" in font_name or "oblique" in font_name

                stripped_len = len(raw.strip())
                if stripped_len:
                    weighted_sizes.append((size, stripped_len))
                    total_chars += stripped_len
                    if is_bold:
                        bold_chars += stripped_len

                escaped = html.escape(raw)
                if is_bold and is_italic:
                    escaped = f"<strong><em>{escaped}</em></strong>"
                elif is_bold:
                    escaped = f"<strong>{escaped}</strong>"
                elif is_italic:
                    escaped = f"<em>{escaped}</em>"

                span_plain.append(raw)
                span_html.append(escaped)

            joined_plain = re.sub(r"\s+", " ", "".join(span_plain)).strip()
            joined_html = re.sub(r"\s+", " ", "".join(span_html)).strip()
            if joined_plain:
                line_plain_parts.append(joined_plain)
                line_html_parts.append(joined_html)

        if not line_plain_parts:
            return "", "", body_font_size, body_font_size, False

        plain = _rejoin_lines_with_hyphen_fix(line_plain_parts)
        rich_html = _rejoin_lines_with_hyphen_fix(line_html_parts, is_html=True)

        max_size = max((sz for sz, _ in weighted_sizes), default=body_font_size)
        avg_size = (
            sum(sz * cnt for sz, cnt in weighted_sizes) / max(1, total_chars)
            if weighted_sizes
            else body_font_size
        )
        is_bold_block = total_chars > 0 and (bold_chars / total_chars) >= 0.75
        return plain, rich_html, max_size, avg_size, is_bold_block

    @staticmethod
    def _is_header_or_footer(
        plain: str,
        bbox: tuple[float, float, float, float],
        page_height: float,
        repeated_edges: set[str],
    ) -> bool:
        y0, y1 = float(bbox[1]), float(bbox[3])
        in_top_margin = y1 <= page_height * 0.085
        in_bottom_margin = y0 >= page_height * 0.915
        if not (in_top_margin or in_bottom_margin):
            return False

        compact = plain.strip()
        # Standalone page number (e.g. "03", "14", "- 14 -", "Página 12")
        if re.fullmatch(r"[-–—\s]*(?:p(?:ág(?:ina)?|age)?\.?\s*)?\d{1,4}[-–—\s]*", compact, re.I):
            return True

        normalized = _normalize_edge_key(compact)
        return normalized in repeated_edges

    def _detect_repeated_headers_footers(
        self,
        doc: pymupdf.Document,
        page_indices: list[int],
    ) -> set[str]:
        """Find short edge texts that repeat across multiple pages (running headers/footers)."""
        sample_indices = page_indices
        if len(sample_indices) > 40:
            step = max(1, len(sample_indices) // 40)
            sample_indices = sample_indices[::step]

        counter: Counter[str] = Counter()
        for idx in sample_indices:
            page = doc[idx]
            h = float(page.rect.height) or 800.0
            seen_on_page: set[str] = set()
            for blk in page.get_text("blocks"):
                if len(blk) < 5:
                    continue
                y0, y1, text = float(blk[1]), float(blk[3]), str(blk[4]).strip()
                if not text or len(text) > 90:
                    continue
                if y1 <= h * 0.085 or y0 >= h * 0.915:
                    key = _normalize_edge_key(text)
                    if key and key not in seen_on_page:
                        seen_on_page.add(key)
                        counter[key] += 1

        threshold = max(3, int(len(sample_indices) * 0.25))
        return {key for key, count in counter.items() if count >= threshold}

    @staticmethod
    def _estimate_body_font_size(doc: pymupdf.Document, page_indices: list[int]) -> float:
        """Compute the median font size of body text across sampled pages."""
        sample_indices = page_indices
        if len(sample_indices) > 25:
            step = max(1, len(sample_indices) // 25)
            sample_indices = sample_indices[::step]

        sizes: list[float] = []
        for idx in sample_indices:
            page_dict = doc[idx].get_text("dict")
            for blk in page_dict.get("blocks", []):
                if blk.get("type") != 0:
                    continue
                for line in blk.get("lines", []):
                    for span in line.get("spans", []):
                        txt = str(span.get("text", "")).strip()
                        if len(txt) >= 4:
                            sizes.append(round(float(span.get("size", 11.0)), 1))

        if not sizes:
            return 11.0
        return float(median(sizes))

    def _extract_page_images(
        self,
        doc: pymupdf.Document,
        page: pymupdf.Page,
        *,
        page_num: int,
        seen_hashes: set[str],
        image_counter: int,
        include_images: bool,
        ocr_embedded_images: bool,
        language: str = "pt-BR",
    ) -> tuple[list[ContentBlock], int]:
        """Extract meaningful raster images from a page, optionally OCRing text inside them."""
        blocks: list[ContentBlock] = []
        img_infos = page.get_images(full=True)
        seen_xrefs_on_page: set[int] = set()

        for info in img_infos:
            xref = int(info[0])
            if xref in seen_xrefs_on_page:
                continue
            seen_xrefs_on_page.add(xref)

            try:
                base_image = doc.extract_image(xref)
            except Exception:
                continue

            raw_bytes = base_image.get("image")
            width = int(base_image.get("width", 0))
            height = int(base_image.get("height", 0))
            if not raw_bytes or width < 90 or height < 90:
                continue

            # Skip ultra-thin decorative divider strips
            aspect = max(width, height) / max(1, min(width, height))
            if aspect > 12:
                continue

            digest = hashlib.sha1(raw_bytes).hexdigest()
            if digest in seen_hashes:
                continue
            seen_hashes.add(digest)

            try:
                with Image.open(io.BytesIO(raw_bytes)) as pil_img:
                    pil_rgb = _to_kindle_rgb(pil_img)

                    # Skip near-solid background fills (low pixel variance)
                    if _is_near_solid_image(pil_rgb):
                        continue

                    if ocr_embedded_images and min(pil_rgb.size) >= 120:
                        ocr_blocks = self.ocr_service.extract_blocks(
                            pil_rgb, min_confidence=0.6, language=language
                        )
                        extracted_text = " ".join(b.text for b in ocr_blocks).strip()
                        if len(extracted_text) >= 25:
                            clean_ocr = _clean_text(extracted_text)
                            blocks.append(
                                ContentBlock(
                                    kind="ocr_note",
                                    html_content=html.escape(clean_ocr),
                                    plain_text=clean_ocr,
                                )
                            )

                    if include_images:
                        jpeg_bytes, out_w, out_h = self._optimize_for_kindle(pil_rgb)
                        image_counter += 1
                        blocks.append(
                            ContentBlock(
                                kind="img",
                                image=ExtractedImage(
                                    filename=f"img_{image_counter:04d}.jpg",
                                    media_type="image/jpeg",
                                    data=jpeg_bytes,
                                    alt=f"Imagem da página {page_num}",
                                    width=out_w,
                                    height=out_h,
                                ),
                            )
                        )
            except Exception as exc:
                logger.debug("Skipping unreadable image xref=%s on page %s: %s", xref, page_num, exc)

        return blocks, image_counter

    def _render_cover(self, page: pymupdf.Page) -> bytes | None:
        """Render the first page as a crisp Kindle-compatible RGB JPEG cover."""
        try:
            zoom = min(2.0, self.max_image_height / max(1.0, float(page.rect.height)))
            zoom = max(1.0, zoom)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            pil_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            jpeg_bytes, _, _ = self._optimize_for_kindle(pil_img)
            return jpeg_bytes
        except Exception as exc:
            logger.warning("Failed to render cover image: %s", exc)
            return None

    def _render_page_as_image(self, page: pymupdf.Page, page_num: int) -> ExtractedImage | None:
        """Fallback rasterization for graphic-only pages with no detectable text."""
        try:
            zoom = min(1.8, self.max_image_width / max(1.0, float(page.rect.width)))
            zoom = max(1.0, zoom)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
            pil_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            jpeg_bytes, w, h = self._optimize_for_kindle(pil_img)
            return ExtractedImage(
                filename=f"page_{page_num:04d}.jpg",
                media_type="image/jpeg",
                data=jpeg_bytes,
                alt=f"Página {page_num}",
                width=w,
                height=h,
            )
        except Exception:
            return None

    def _optimize_for_kindle(self, pil_img: Image.Image) -> tuple[bytes, int, int]:
        """Resize oversized images and encode as baseline RGB JPEG compatible with all Kindles."""
        img = pil_img.copy()
        img.thumbnail((self.max_image_width, self.max_image_height), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=self.jpeg_quality, optimize=True, progressive=False)
        return buf.getvalue(), img.width, img.height

    @staticmethod
    def _extract_toc(doc: pymupdf.Document, start_page: int, end_page: int) -> list[TocEntry]:
        """Normalize the PDF outline into clean, readable TOC entries within the page range."""
        entries: list[TocEntry] = []
        raw_toc = doc.get_toc() or []
        seen: set[tuple[str, int]] = set()

        for item in raw_toc:
            if len(item) < 3:
                continue
            level, raw_title, page_num = int(item[0]), str(item[1]), int(item[2])
            if page_num < start_page or page_num > end_page:
                continue
            title = _beautify_toc_title(raw_title)
            if not title:
                continue
            key = (title.lower(), page_num)
            if key in seen:
                continue
            seen.add(key)
            entries.append(TocEntry(level=max(1, min(3, level)), title=title, page_number=page_num))

        return entries


def _clean_text(text: str, *, collapse_ws: bool = True) -> str:
    """Remove illegal XML control characters and normalize whitespace."""
    if not text:
        return ""
    cleaned = _XML_ILLEGAL_RE.sub("", text)
    if collapse_ws:
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _normalize_edge_key(text: str) -> str:
    """Normalize header/footer text ignoring digits so 'Page 1 - Title' matches across pages."""
    lowered = re.sub(r"\d+", "#", text.lower())
    return re.sub(r"\s+", " ", lowered).strip()


def _beautify_toc_title(raw_title: str) -> str:
    """Clean InDesign/export filename artifacts from TOC labels while preserving normal titles."""
    title = _clean_text(raw_title)
    if not title:
        return ""

    # Detect InDesign-style bookmark names like '010-013_MagPi#86_SHOWCASE_MudPi_NK_PK_RZ'
    if "_" in title and re.match(r"^\d{2,4}(?:-\d{2,4})?_", title):
        parts = [p.strip() for p in title.split("_") if p.strip()]
        # Drop leading page-range token
        if parts and re.fullmatch(r"\d{2,4}(?:-\d{2,4})?", parts[0]):
            parts = parts[1:]
        # Drop trailing reviewer initials (2-3 uppercase chars/digits like NK, PK2, RZ)
        while len(parts) > 1 and re.fullmatch(r"[A-Z]{2,3}\d?", parts[-1]):
            parts.pop()
        # Drop repetitive magazine issue prefix if more descriptive tokens follow
        if len(parts) > 1 and re.match(r"^[A-Za-z]+#?\d+$", parts[0]):
            parts = parts[1:]
        cleaned = " — ".join(parts).strip()
        if cleaned:
            return cleaned

    return title


def _rejoin_lines_with_hyphen_fix(lines: list[str], *, is_html: bool = False) -> str:
    """Rejoin lines inside a PDF text block while repairing end-of-line hyphenation."""
    if not lines:
        return ""
    output = lines[0]
    for nxt in lines[1:]:
        if not nxt:
            continue
        prev_probe = re.sub(r"<[^>]+>", "", output) if is_html else output
        next_probe = re.sub(r"<[^>]+>", "", nxt) if is_html else nxt
        if (
            prev_probe.endswith("-")
            and not prev_probe.endswith("--")
            and len(prev_probe) >= 2
            and prev_probe[-2].isalpha()
            and next_probe
            and next_probe[0].islower()
        ):
            # Remove trailing hyphen (safely even if wrapped in closing inline tag)
            output = re.sub(r"-((?:</(?:strong|em)>)*)$", r"\1", output) + nxt
        else:
            output = f"{output} {nxt}"
    return re.sub(r"\s+", " ", output).strip()


def _sort_blocks_reading_order(
    blocks: list[dict[str, Any]],
    page_width: float,
) -> list[dict[str, Any]]:
    """Order blocks naturally across single- and multi-column PDF layouts.

    Full-width banners (titles/headers) partition the page vertically; narrow blocks
    within each vertical band are read column-by-column left-to-right.
    """
    if len(blocks) <= 1:
        return blocks

    wide_threshold = page_width * 0.58

    def _is_wide(blk: dict[str, Any]) -> bool:
        x0, _, x1, _ = blk["bbox"]
        return (float(x1) - float(x0)) >= wide_threshold

    # Check if this page actually uses multiple side-by-side columns
    narrow_blocks = [b for b in blocks if not _is_wide(b)]
    left_narrow = [b for b in narrow_blocks if float(b["bbox"][2]) <= page_width * 0.54]
    right_narrow = [b for b in narrow_blocks if float(b["bbox"][0]) >= page_width * 0.46]
    is_multicolumn = len(left_narrow) >= 2 and len(right_narrow) >= 2

    if not is_multicolumn:
        return sorted(blocks, key=lambda b: (round(float(b["bbox"][1]), 1), float(b["bbox"][0])))

    # Split page into vertical bands separated by full-width blocks
    wide_blocks = sorted(
        [b for b in blocks if _is_wide(b)],
        key=lambda b: float(b["bbox"][1]),
    )

    ordered: list[dict[str, Any]] = []
    remaining_narrow = list(narrow_blocks)

    def _sort_narrow_band(band: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if not band:
            return []
        # Detect 2 or 3 columns using block center-X buckets
        cols: dict[int, list[dict[str, Any]]] = {0: [], 1: [], 2: []}
        has_third = any(
            page_width * 0.34 <= (float(b["bbox"][0]) + float(b["bbox"][2])) / 2.0 <= page_width * 0.66
            and (float(b["bbox"][2]) - float(b["bbox"][0])) < page_width * 0.36
            for b in band
        )
        for b in band:
            cx = (float(b["bbox"][0]) + float(b["bbox"][2])) / 2.0
            if has_third:
                col_idx = 0 if cx < page_width / 3.0 else (1 if cx < page_width * 2.0 / 3.0 else 2)
            else:
                col_idx = 0 if cx < page_width * 0.5 else 1
            cols[col_idx].append(b)

        result: list[dict[str, Any]] = []
        for idx in (0, 1, 2):
            result.extend(sorted(cols[idx], key=lambda item: (float(item["bbox"][1]), float(item["bbox"][0]))))
        return result

    for wb in wide_blocks:
        wy0 = float(wb["bbox"][1])
        above = [b for b in remaining_narrow if float(b["bbox"][1]) < wy0 - 4.0]
        remaining_narrow = [b for b in remaining_narrow if b not in above]
        ordered.extend(_sort_narrow_band(above))
        ordered.append(wb)

    ordered.extend(_sort_narrow_band(remaining_narrow))
    return ordered


def _merge_drop_caps_and_fragments(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge standalone decorative drop-cap letters (e.g. 'W' + 'e like...') into the next paragraph."""
    if len(blocks) <= 1:
        return blocks

    merged: list[dict[str, Any]] = []
    idx = 0
    while idx < len(blocks):
        cur = blocks[idx]
        if (
            idx + 1 < len(blocks)
            and len(cur["plain"]) == 1
            and cur["plain"].isalpha()
            and cur["plain"].isupper()
            and blocks[idx + 1]["plain"]
            and blocks[idx + 1]["plain"][0].islower()
        ):
            nxt = dict(blocks[idx + 1])
            nxt["plain"] = cur["plain"] + nxt["plain"]
            nxt["html"] = html.escape(cur["plain"]) + nxt["html"]
            merged.append(nxt)
            idx += 2
            continue

        merged.append(cur)
        idx += 1

    return merged


def _to_kindle_rgb(pil_img: Image.Image) -> Image.Image:
    """Convert any PIL image mode (CMYK, RGBA, Palette, Grayscale) to clean RGB."""
    if pil_img.mode in ("RGBA", "LA") or (pil_img.mode == "P" and "transparency" in pil_img.info):
        bg = Image.new("RGB", pil_img.size, (255, 255, 255))
        rgba = pil_img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if pil_img.mode != "RGB":
        return pil_img.convert("RGB")
    return pil_img


def _is_near_solid_image(pil_rgb: Image.Image) -> bool:
    """Return True if an image is almost entirely a single flat color (e.g. decorative box)."""
    small = pil_rgb.resize((24, 24), Image.Resampling.BILINEAR)
    extrema = small.getextrema()
    return all((hi - lo) < 12 for lo, hi in extrema)
