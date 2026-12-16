"""Model representing user-configurable PDF-to-EPUB conversion options."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any


class OcrMode(str, Enum):
    """Controls how OCR is applied to pages and embedded images."""

    AUTO = "auto"      # Use native text when present; OCR scanned/image-only pages automatically
    FORCE = "force"    # Render every page and run OCR (ideal for scanned books or broken fonts)
    OFF = "off"        # Native text extraction only (fastest)


@dataclass
class EpubOptions:
    """Validated options for a single PDF-to-EPUB conversion job."""

    title: str = ""
    author: str = ""
    language: str = "pt-BR"
    ocr_mode: OcrMode = OcrMode.AUTO
    ocr_embedded_images: bool = False
    include_images: bool = True
    generate_cover: bool = True
    remove_headers_footers: bool = True
    kindle_optimize: bool = True
    start_page: int | None = None
    end_page: int | None = None

    @classmethod
    def from_form(cls, form_data: dict[str, Any]) -> "EpubOptions":
        """Build sanitized options from HTTP form fields."""

        def _as_bool(key: str, default: bool) -> bool:
            raw = form_data.get(key)
            if raw is None:
                return default
            return str(raw).strip().lower() in {"1", "true", "on", "yes"}

        def _as_optional_int(key: str) -> int | None:
            raw = str(form_data.get(key, "")).strip()
            if not raw:
                return None
            try:
                value = int(raw)
                return value if value >= 1 else None
            except ValueError:
                return None

        raw_ocr = str(form_data.get("ocr_mode", OcrMode.AUTO.value)).strip().lower()
        try:
            ocr_mode = OcrMode(raw_ocr)
        except ValueError:
            ocr_mode = OcrMode.AUTO

        language = str(form_data.get("language", "pt-BR")).strip() or "pt-BR"
        if len(language) > 16:
            language = "pt-BR"

        start_page = _as_optional_int("start_page")
        end_page = _as_optional_int("end_page")
        if start_page and end_page and end_page < start_page:
            start_page, end_page = end_page, start_page

        return cls(
            title=str(form_data.get("title", "")).strip()[:200],
            author=str(form_data.get("author", "")).strip()[:200],
            language=language,
            ocr_mode=ocr_mode,
            ocr_embedded_images=_as_bool("ocr_embedded_images", False),
            include_images=_as_bool("include_images", True),
            generate_cover=_as_bool("generate_cover", True),
            remove_headers_footers=_as_bool("remove_headers_footers", True),
            kindle_optimize=_as_bool("kindle_optimize", True),
            start_page=start_page,
            end_page=end_page,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "author": self.author,
            "language": self.language,
            "ocr_mode": self.ocr_mode.value,
            "ocr_embedded_images": self.ocr_embedded_images,
            "include_images": self.include_images,
            "generate_cover": self.generate_cover,
            "remove_headers_footers": self.remove_headers_footers,
            "kindle_optimize": self.kindle_optimize,
            "start_page": self.start_page,
            "end_page": self.end_page,
        }
