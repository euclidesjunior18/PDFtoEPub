"""Unit and integration tests for PDF analysis, OCR on image-based PDFs, and Kindle EPUB validation."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pymupdf
import pytest
from lxml import etree
from PIL import Image, ImageDraw, ImageFont

from app.models.epub_options import EpubOptions, OcrMode
from app.services.epub_builder import EpubBuilder
from app.services.pdf_analyzer import PdfAnalyzer

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
SAMPLE_MAGPI_PDF = WORKSPACE_ROOT / "MagPi86.pdf"


def assert_kindle_valid_epub(epub_path: Path) -> str:
    """Strictly validate EPUB structure for Amazon Kindle & Send-to-Kindle compatibility.

    Returns concatenated plain text from all chapter XHTML files.
    """
    assert epub_path.exists() and epub_path.stat().st_size > 0

    all_xhtml_text: list[str] = []
    xml_parser = etree.XMLParser(resolve_entities=False, no_network=True)

    with zipfile.ZipFile(epub_path, "r") as zf:
        assert zf.testzip() is None, "EPUB ZIP archive is corrupted"
        infos = zf.infolist()
        assert len(infos) > 0

        # Rule 1: mimetype must be first entry, stored uncompressed
        first = infos[0]
        assert first.filename == "mimetype"
        assert first.compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"

        names = set(zf.namelist())
        assert "META-INF/container.xml" in names

        # Rule 2: container.xml points to valid OPF
        container_xml = etree.fromstring(zf.read("META-INF/container.xml"), parser=xml_parser)
        rootfiles = container_xml.xpath("//*[local-name()='rootfile']/@full-path")
        assert rootfiles, "Missing rootfile in container.xml"
        opf_path = rootfiles[0]
        assert opf_path in names

        # Rule 3: OPF metadata (title, identifier, language, creator, cover)
        opf_xml = etree.fromstring(zf.read(opf_path), parser=xml_parser)
        titles = opf_xml.xpath("//*[local-name()='title']/text()")
        languages = opf_xml.xpath("//*[local-name()='language']/text()")
        identifiers = opf_xml.xpath("//*[local-name()='identifier']/text()")
        creators = opf_xml.xpath("//*[local-name()='creator']/text()")
        assert titles and titles[0].strip()
        assert languages and languages[0].strip()
        assert identifiers and identifiers[0].strip()
        assert creators and creators[0].strip()

        # Rule 4: Both NCX (EPUB2) and NAV (EPUB3) present and valid XML
        ncx_files = [n for n in names if n.endswith(".ncx")]
        nav_files = [n for n in names if n.endswith("nav.xhtml")]
        assert ncx_files, "Missing EPUB2 toc.ncx required by Kindle"
        assert nav_files, "Missing EPUB3 nav.xhtml required by Kindle"
        etree.fromstring(zf.read(ncx_files[0]), parser=xml_parser)
        etree.fromstring(zf.read(nav_files[0]), parser=xml_parser)

        # Rule 5: Every XHTML file must be strictly well-formed XML
        xhtml_files = [n for n in names if n.endswith(".xhtml")]
        assert len(xhtml_files) >= 2
        for xh in xhtml_files:
            tree = etree.fromstring(zf.read(xh), parser=xml_parser)
            if "/chapters/" in xh or xh.startswith("chapters/"):
                all_xhtml_text.append(" ".join(tree.itertext()))

        # Rule 6: Every JPEG image must be Kindle-safe RGB (never CMYK)
        for img_name in [n for n in names if n.lower().endswith((".jpg", ".jpeg"))]:
            with Image.open(io.BytesIO(zf.read(img_name))) as im:
                assert im.mode == "RGB", f"Image {img_name} has non-RGB mode {im.mode}"

        # Rule 7: Kindle CSS must not lock body font-family or foreground color
        css_files = [n for n in names if n.endswith("kindle.css")]
        assert css_files
        css_text = zf.read(css_files[0]).decode("utf-8")
        assert "font-family" not in css_text

    return "\n".join(all_xhtml_text)


def _create_native_text_pdf(pdf_path: Path) -> None:
    """Create a multi-page native text PDF with headings, hyphenation, and headers/footers."""
    doc = pymupdf.open()
    for page_num in range(1, 5):
        page = doc.new_page(width=595, height=842)
        # Running header & page number footer
        page.insert_text((50, 35), "Revista Técnica Digital", fontsize=9)
        page.insert_text((290, 815), f"{page_num}", fontsize=9)

        # Heading & body with hyphenated word break
        page.insert_text((50, 120), f"Capítulo {page_num}: Leitura no Kindle", fontsize=20)
        body = (
            "Este parágrafo demonstra a conversão de docu-\n"
            "mentos digitais para leitura confortável em e-readers.\n"
            "O texto deve fluir perfeitamente com fontes ajustáveis."
        )
        page.insert_text((50, 170), body, fontsize=11)

    doc.set_metadata({"title": "Guia Prático de EPUB", "author": "Equipe Teste"})
    doc.save(str(pdf_path))
    doc.close()


def _create_scanned_image_pdf(pdf_path: Path) -> None:
    """Create a PDF whose page contains ONLY a raster image with Portuguese text (no text layer)."""
    img = Image.new("RGB", (1200, 600), "white")
    draw = ImageDraw.Draw(img)
    try:
        font_title = ImageFont.truetype("arial.ttf", 44)
        font_body = ImageFont.truetype("arial.ttf", 32)
    except Exception:
        font_title = ImageFont.load_default()
        font_body = ImageFont.load_default()

    draw.text((60, 80), "Capítulo Escaneado em Imagem", fill="black", font=font_title)
    draw.text(
        (60, 190),
        "Atenção: este texto está dentro de uma imagem JPEG.",
        fill="black",
        font=font_body,
    )
    draw.text(
        (60, 260),
        "O conversor com OCR transforma páginas escaneadas para Kindle.",
        fill="black",
        font=font_body,
    )

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    jpeg_bytes = buf.getvalue()

    doc = pymupdf.open()
    page = doc.new_page(width=600, height=300)
    page.insert_image(page.rect, stream=jpeg_bytes)
    doc.save(str(pdf_path))
    doc.close()


def test_native_pdf_to_kindle_epub(tmp_path: Path) -> None:
    pdf_path = tmp_path / "native.pdf"
    epub_path = tmp_path / "native.epub"
    _create_native_text_pdf(pdf_path)

    analyzer = PdfAnalyzer()
    builder = EpubBuilder()
    options = EpubOptions(ocr_mode=OcrMode.AUTO, remove_headers_footers=True)

    extracted = analyzer.extract(pdf_path, options)
    chapters = builder.build(extracted, epub_path, options)

    assert extracted.title == "Guia Prático de EPUB"
    assert extracted.author == "Equipe Teste"
    assert extracted.ocr_pages_count == 0
    assert chapters >= 1

    text = assert_kindle_valid_epub(epub_path)
    assert "documentos digitais" in text
    assert "Leitura no Kindle" in text
    # Running header repeated across all 4 pages should be stripped
    assert "Revista Técnica Digital" not in text


def test_scanned_image_pdf_uses_ocr_automatically(tmp_path: Path) -> None:
    pdf_path = tmp_path / "scanned.pdf"
    epub_path = tmp_path / "scanned.epub"
    _create_scanned_image_pdf(pdf_path)

    # Confirm the PDF truly has zero selectable native text
    with pymupdf.open(str(pdf_path)) as doc:
        assert doc[0].get_text("text").strip() == ""

    analyzer = PdfAnalyzer()
    builder = EpubBuilder()
    options = EpubOptions(
        title="Livro Escaneado",
        author="Autor OCR",
        language="pt-BR",
        ocr_mode=OcrMode.AUTO,
    )

    extracted = analyzer.extract(pdf_path, options)
    builder.build(extracted, epub_path, options)

    assert extracted.ocr_pages_count == 1
    assert extracted.word_count >= 10

    text = assert_kindle_valid_epub(epub_path)
    lowered = text.lower()
    assert "escanead" in lowered
    assert "kindle" in lowered
    assert "ocr" in lowered


@pytest.mark.skipif(not SAMPLE_MAGPI_PDF.exists(), reason="MagPi86.pdf sample not found in workspace")
def test_real_magpi86_pdf_conversion(tmp_path: Path) -> None:
    """Validate real-world conversion on the provided MagPi86.pdf magazine (pages 1-12)."""
    epub_path = tmp_path / "MagPi86_sample.epub"

    progress_events: list[int] = []

    def _track(pct: int, _stage: str, _cur: int, _tot: int) -> None:
        progress_events.append(pct)

    analyzer = PdfAnalyzer()
    builder = EpubBuilder()
    options = EpubOptions(
        title="The MagPi Issue 86",
        author="Raspberry Pi Press",
        language="en",
        ocr_mode=OcrMode.AUTO,
        include_images=True,
        generate_cover=True,
        start_page=1,
        end_page=12,
    )

    extracted = analyzer.extract(SAMPLE_MAGPI_PDF, options, on_progress=_track)
    chapters = builder.build(extracted, epub_path, options, on_progress=_track)

    assert len(extracted.pages) == 12
    assert chapters >= 4  # Uses cleaned MagPi TOC chapters
    assert extracted.cover_bytes is not None
    assert extracted.images_count >= 1
    assert extracted.word_count > 500
    assert progress_events and progress_events[-1] >= 95

    text = assert_kindle_valid_epub(epub_path)
    # Drop cap "W" + "e like to think" on page 3 should be cleanly joined!
    assert "We like to think" in text


def test_tesseract_tsv_parser_reconstructs_headings_and_paragraphs() -> None:
    from app.services.ocr_service import _parse_tesseract_tsv

    sample_tsv = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t50\t40\t120\t36\t95\tCapítulo\n"
        "5\t1\t1\t1\t1\t2\t180\t40\t80\t36\t94\tUm\n"
        "5\t1\t2\t1\t1\t1\t50\t120\t90\t18\t92\tCon-\n"
        "5\t1\t2\t1\t2\t1\t50\t145\t140\t18\t93\tversão\n"
        "5\t1\t2\t1\t2\t2\t200\t145\t90\t18\t96\tKindle.\n"
    )
    blocks = _parse_tesseract_tsv(sample_tsv)
    assert len(blocks) == 2
    assert blocks[0].kind == "h2"
    assert blocks[0].text == "Capítulo Um"
    assert blocks[1].kind == "p"
    assert blocks[1].text == "Conversão Kindle."
