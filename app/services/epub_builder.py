"""Kindle-optimized EPUB3/EPUB2 builder using EbookLib + LXML validation.

Generates EPUB files strictly compliant with Amazon Send-to-Kindle, Calibre, and
Kindle e-reader firmware:
- Uncompressed first-entry mimetype
- Valid Dublin Core metadata (identifier, title, creator, language)
- RGB JPEG cover image registered for both EPUB2 (<meta name="cover">) & EPUB3
- Reflowable CSS respecting user font choice, font size, margins, and Dark/Sepia themes
- Dual navigation (EPUB2 toc.ncx + EPUB3 nav.xhtml)
- Strict XML well-formedness check on every generated XHTML chapter
"""

from __future__ import annotations

import html
import logging
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from ebooklib import epub
from lxml import etree

from app.models.epub_options import EpubOptions
from app.services.pdf_analyzer import ContentBlock, ExtractedDocument, ExtractedPage

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, str, int, int], None]

# Kindle-safe reflowable CSS: intentionally omits body font-family, fixed body font-size,
# and hardcoded foreground/background colors so Kindle themes and sliders work natively.
KINDLE_CSS = """\
@charset "utf-8";

body {
    line-height: 1.45;
    margin: 0;
    padding: 0;
    text-align: left;
    widows: 2;
    orphans: 2;
}

h1, h2, h3 {
    font-weight: bold;
    line-height: 1.25;
    page-break-after: avoid;
    break-after: avoid;
    margin-top: 1.2em;
    margin-bottom: 0.5em;
}

h1 {
    font-size: 1.55em;
    border-bottom: 1px solid currentColor;
    padding-bottom: 0.25em;
}

h2 {
    font-size: 1.28em;
}

h3 {
    font-size: 1.1em;
}

p {
    margin-top: 0;
    margin-bottom: 0.75em;
    text-indent: 0;
}

figure.epub-figure {
    margin: 1em 0;
    padding: 0;
    text-align: center;
    page-break-inside: avoid;
    break-inside: avoid;
}

figure.epub-figure img {
    max-width: 100%;
    height: auto;
    display: inline-block;
}

figcaption {
    font-size: 0.85em;
    font-style: italic;
    margin-top: 0.35em;
}

blockquote.ocr-extract {
    margin: 0.8em 0.5em;
    padding: 0.5em 0.8em;
    border-left: 3px solid currentColor;
    font-size: 0.94em;
}

hr.page-sep {
    border: 0;
    border-top: 1px solid currentColor;
    opacity: 0.25;
    margin: 1.2em 0;
}

.title-page {
    text-align: center;
    margin-top: 18%;
}

.title-page h1 {
    border-bottom: none;
    font-size: 1.8em;
}

.title-page .author {
    font-size: 1.15em;
    font-style: italic;
    margin-top: 0.8em;
}

.title-page .meta-note {
    font-size: 0.85em;
    margin-top: 2em;
}
"""


@dataclass
class _ChapterDraft:
    title: str
    pages: list[ExtractedPage]


class EpubBuilder:
    """Assembles an ExtractedDocument into a validated, Kindle-ready EPUB file."""

    # Keep individual XHTML files compact (Amazon recommends < 300 KB per spine item)
    MAX_PAGES_PER_FALLBACK_CHAPTER = 10

    def build(
        self,
        document: ExtractedDocument,
        output_path: Path,
        options: EpubOptions,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> int:
        """Write the EPUB to output_path and return the number of chapters created."""
        total_pages = len(document.pages)
        if on_progress:
            on_progress(88, "Montando estrutura EPUB compatível com Kindle...", total_pages, total_pages)

        book = epub.EpubBook()
        book.set_identifier(f"urn:uuid:{uuid.uuid4()}")
        book.set_title(document.title)
        book.set_language(document.language)
        book.add_author(document.author)

        # Register Kindle-safe stylesheet
        css_item = epub.EpubItem(
            uid="style_kindle",
            file_name="styles/kindle.css",
            media_type="text/css",
            content=KINDLE_CSS.encode("utf-8"),
        )
        book.add_item(css_item)

        spine: list[object] = []
        toc_links: list[epub.Link] = []

        # Cover image + cover XHTML page
        if document.cover_bytes:
            book.set_cover("images/cover.jpg", document.cover_bytes, create_page=True)
            # Ensure cover page is first in the spine
            spine.append("cover")

        # Clean title page so readers see title/author even without cover view
        title_page = self._create_title_page(document, css_item)
        book.add_item(title_page)
        spine.append(title_page)

        # Include navigable HTML Table of Contents in spine for Kindle "Go To -> Table of Contents"
        spine.append("nav")

        # Group extracted pages into logical chapters
        chapter_drafts = self._split_into_chapters(document)

        if on_progress:
            on_progress(92, f"Gerando {len(chapter_drafts)} capítulos XHTML válidos...", total_pages, total_pages)

        added_images: set[str] = set()
        for ch_idx, draft in enumerate(chapter_drafts, start=1):
            chapter_file = f"chapters/chap_{ch_idx:03d}.xhtml"
            body_html_parts: list[str] = [f"<h1>{html.escape(draft.title)}</h1>"]

            for page_pos, page in enumerate(draft.pages):
                if page_pos > 0 and len(draft.pages) > 1 and page.blocks:
                    body_html_parts.append('<hr class="page-sep" />')

                for blk in page.blocks:
                    rendered = self._render_block_xhtml(blk, book, added_images)
                    if rendered:
                        body_html_parts.append(rendered)

            if len(body_html_parts) == 1:
                body_html_parts.append("<p>&#160;</p>")

            full_xhtml = _wrap_strict_xhtml(
                title=draft.title,
                lang=document.language,
                css_href="../styles/kindle.css",
                body_inner="\n".join(body_html_parts),
            )
            _assert_valid_xml(full_xhtml, chapter_file)

            chapter_item = epub.EpubHtml(
                uid=f"chap_{ch_idx:03d}",
                title=draft.title,
                file_name=chapter_file,
                lang=document.language,
            )
            chapter_item.set_content(full_xhtml.encode("utf-8"))
            chapter_item.add_item(css_item)

            book.add_item(chapter_item)
            spine.append(chapter_item)
            toc_links.append(epub.Link(chapter_file, draft.title, f"chap_{ch_idx:03d}"))

        # Guarantee non-empty TOC (required by Kindle/EPUBCheck)
        if not toc_links:
            toc_links.append(epub.Link(title_page.file_name, document.title, "title_page"))

        book.toc = tuple(toc_links)
        book.add_item(epub.EpubNcx())
        nav_item = epub.EpubNav()
        nav_item.add_item(css_item)
        book.add_item(nav_item)
        book.spine = spine

        if on_progress:
            on_progress(97, "Compactando e validando arquivo EPUB final...", total_pages, total_pages)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        epub.write_epub(str(output_path), book, {})
        return len(chapter_drafts)

    def _create_title_page(
        self,
        document: ExtractedDocument,
        css_item: epub.EpubItem,
    ) -> epub.EpubHtml:
        ocr_note = (
            f" · {document.ocr_pages_count} pág. com OCR"
            if document.ocr_pages_count > 0
            else ""
        )
        body_inner = (
            '<div class="title-page">'
            f"<h1>{html.escape(document.title)}</h1>"
            f'<p class="author">{html.escape(document.author)}</p>'
            f'<p class="meta-note">Convertido para leitura em e-reader ({len(document.pages)} páginas{ocr_note})</p>'
            "</div>"
        )
        xhtml = _wrap_strict_xhtml(
            title=document.title,
            lang=document.language,
            css_href="styles/kindle.css",
            body_inner=body_inner,
        )
        _assert_valid_xml(xhtml, "title.xhtml")

        page = epub.EpubHtml(
            uid="title_page",
            title=document.title,
            file_name="title.xhtml",
            lang=document.language,
        )
        page.set_content(xhtml.encode("utf-8"))
        page.add_item(css_item)
        return page

    def _render_block_xhtml(
        self,
        block: ContentBlock,
        book: epub.EpubBook,
        added_images: set[str],
    ) -> str:
        if block.kind in ("h1", "h2", "h3"):
            # Demote h1 inside chapter body to h2 so each chapter has a single top-level h1
            tag = "h2" if block.kind in ("h1", "h2") else "h3"
            return f"<{tag}>{block.html_content}</{tag}>"

        if block.kind == "p":
            return f"<p>{block.html_content}</p>"

        if block.kind == "ocr_note":
            return (
                '<blockquote class="ocr-extract">'
                f"<p><strong>Texto da imagem (OCR):</strong> {block.html_content}</p>"
                "</blockquote>"
            )

        if block.kind == "img" and block.image is not None:
            img = block.image
            epub_img_path = f"images/{img.filename}"
            if epub_img_path not in added_images:
                img_item = epub.EpubImage(
                    uid=img.filename.replace(".", "_"),
                    file_name=epub_img_path,
                    media_type=img.media_type,
                    content=img.data,
                )
                book.add_item(img_item)
                added_images.add(epub_img_path)

            alt = html.escape(img.alt or "Ilustração")
            return (
                '<figure class="epub-figure">'
                f'<img src="../{epub_img_path}" alt="{alt}" />'
                "</figure>"
            )

        return ""

    def _split_into_chapters(self, document: ExtractedDocument) -> list[_ChapterDraft]:
        """Split document pages into chapters using PDF TOC or smart size-bounded chunks."""
        pages = document.pages
        if not pages:
            return [_ChapterDraft(title=document.title, pages=[])]

        page_map = {p.page_number: idx for idx, p in enumerate(pages)}

        # Prefer level-1 (or level-1/2 if few) PDF outline entries mapped to valid pages
        toc_starts: list[tuple[int, str]] = []
        seen_idx: set[int] = set()
        for entry in document.toc:
            if entry.level > 2:
                continue
            idx = page_map.get(entry.page_number)
            if idx is None or idx in seen_idx:
                continue
            seen_idx.add(idx)
            toc_starts.append((idx, entry.title))

        toc_starts.sort(key=lambda item: item[0])

        if len(toc_starts) >= 2:
            drafts: list[_ChapterDraft] = []
            if toc_starts[0][0] > 0:
                drafts.append(
                    _ChapterDraft(
                        title="Início",
                        pages=pages[: toc_starts[0][0]],
                    )
                )
            for pos, (start_idx, title) in enumerate(toc_starts):
                end_idx = toc_starts[pos + 1][0] if pos + 1 < len(toc_starts) else len(pages)
                chunk = pages[start_idx:end_idx]
                if chunk:
                    drafts.append(_ChapterDraft(title=title, pages=chunk))
            return drafts

        # Fallback: split by detected top-level headings or every N pages to stay Kindle-fast
        drafts = []
        chunk_size = self.MAX_PAGES_PER_FALLBACK_CHAPTER
        for start in range(0, len(pages), chunk_size):
            chunk = pages[start : start + chunk_size]
            heading = _find_first_heading(chunk)
            if heading:
                title = heading
            elif len(pages) <= chunk_size:
                title = document.title
            else:
                p_start = chunk[0].page_number
                p_end = chunk[-1].page_number
                title = f"Páginas {p_start}–{p_end}" if p_start != p_end else f"Página {p_start}"
            drafts.append(_ChapterDraft(title=title, pages=chunk))

        return drafts


def _find_first_heading(pages: list[ExtractedPage]) -> str:
    for page in pages:
        for blk in page.blocks:
            if blk.kind in ("h1", "h2") and 3 <= len(blk.plain_text) <= 90:
                return blk.plain_text
    return ""


def _wrap_strict_xhtml(*, title: str, lang: str, css_href: str, body_inner: str) -> str:
    """Wrap body fragment in a strict EPUB3/XHTML document."""
    safe_title = html.escape(title or "Capítulo")
    safe_lang = html.escape(lang or "pt-BR")
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<!DOCTYPE html>\n'
        f'<html xmlns="http://www.w3.org/1999/xhtml" '
        f'xmlns:epub="http://www.idpf.org/2007/ops" '
        f'xml:lang="{safe_lang}" lang="{safe_lang}">\n'
        "<head>\n"
        '  <meta charset="utf-8" />\n'
        f"  <title>{safe_title}</title>\n"
        f'  <link rel="stylesheet" type="text/css" href="{css_href}" />\n'
        "</head>\n"
        "<body>\n"
        f"{body_inner}\n"
        "</body>\n"
        "</html>\n"
    )


def _assert_valid_xml(xhtml_str: str, filename: str) -> None:
    """Verify strict XML well-formedness so Kindle / Send-to-Kindle never rejects the file."""
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    try:
        etree.fromstring(xhtml_str.encode("utf-8"), parser=parser)
    except etree.XMLSyntaxError as exc:
        logger.error("Generated invalid XHTML in %s: %s", filename, exc)
        raise RuntimeError(f"Erro interno de validação XHTML em {filename}: {exc}") from exc
