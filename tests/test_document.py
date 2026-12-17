import io

import pytest
from PIL import Image
from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from invoice_extractor.reading.document import (
    FileKind,
    Limits,
    RejectedFileError,
    inspect,
    normalize_for_match,
)
from tests.conftest import DATASET


def pdf(
    pages: int = 1,
    text: str = "Facture FA-1 du 20/11/2026, Total TTC : 12,00 €, échéance 20/12/2026",
) -> bytes:
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=True)
    for _ in range(pages):
        canvas.drawString(50, 800, text)
        canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def image(kind: str, size: tuple[int, int] = (40, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, kind)
    return buffer.getvalue()


def rejected(content: bytes, limits: Limits | None = None) -> str:
    with pytest.raises(RejectedFileError) as error:
        inspect(content, limits or Limits())
    return error.value.code


def test_reads_a_pdf_with_a_text_layer() -> None:
    document = inspect(pdf(2))
    assert document.kind is FileKind.PDF
    assert document.pages == 2
    assert "FA-1" in document.text
    assert not document.is_scan
    assert document.embedded_xml is None
    assert len(document.sha256) == 64


def test_a_pdf_without_text_is_a_scan() -> None:
    assert inspect(pdf(text="")).is_scan


@pytest.mark.parametrize(("kind", "expected"), [("PNG", FileKind.PNG), ("JPEG", FileKind.JPEG)])
def test_reads_images_as_scans(kind: str, expected: FileKind) -> None:
    document = inspect(image(kind))
    assert document.kind is expected
    assert document.pages == 1
    assert document.is_scan


def test_finds_the_embedded_factur_x() -> None:
    assert inspect((DATASET / "facturx.pdf").read_bytes()).embedded_xml is not None


def test_refuses_an_empty_file() -> None:
    assert rejected(b"") == "EMPTY_FILE"


def test_refuses_a_file_too_large() -> None:
    assert rejected(pdf(), Limits(max_bytes=100)) == "FILE_TOO_LARGE"


@pytest.mark.parametrize(
    "content", [b"MZ\x90\x00 executable", b"<html><script>x</script></html>", b"%PDX-1.7"]
)
def test_judges_the_type_by_the_content_not_the_name(content: bytes) -> None:
    assert rejected(content) == "UNSUPPORTED_TYPE"


def test_refuses_a_corrupted_pdf() -> None:
    assert rejected(b"%PDF-1.7\n this is not a PDF at all") == "CORRUPTED_PDF"


def test_refuses_an_encrypted_pdf() -> None:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf())))
    writer.encrypt("secret")
    buffer = io.BytesIO()
    writer.write(buffer)
    assert rejected(buffer.getvalue()) == "ENCRYPTED_PDF"


def test_refuses_too_many_pages() -> None:
    assert rejected(pdf(3), Limits(max_pages=2)) == "TOO_MANY_PAGES"


def test_refuses_a_corrupted_image() -> None:
    assert rejected(image("PNG")[:40]) == "CORRUPTED_IMAGE"


def test_refuses_an_image_too_large_to_decode_safely() -> None:
    assert rejected(image("PNG", (300, 300)), Limits(max_image_pixels=10_000)) == "IMAGE_TOO_LARGE"


def test_matching_ignores_spacing_case_and_apostrophes() -> None:
    assert normalize_for_match("1 234,56 €") == normalize_for_match("1\u202f234,56 €")
    assert normalize_for_match("L\u2019Entrepôt") == normalize_for_match("l'entrepôt")
