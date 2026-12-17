"""First look at an uploaded file: is it something we can and should read?

Everything here is defensive. The file comes from outside: it may be huge, malformed, encrypted,
an image pretending to be a PDF, or a decompression bomb.
"""

from __future__ import annotations

import hashlib
import io
import logging
import unicodedata
from dataclasses import dataclass
from enum import StrEnum

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

log = logging.getLogger(__name__)

_FACTURX_NAMES = ("factur-x.xml", "zugferd-invoice.xml", "xrechnung.xml")
_SCAN_CHARS_PER_PAGE = 40


class FileKind(StrEnum):
    PDF = "application/pdf"
    PNG = "image/png"
    JPEG = "image/jpeg"


class RejectedFileError(Exception):
    """The file is refused before any reading. The code is shown to the user."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Limits:
    max_bytes: int = 10 * 1024 * 1024
    max_pages: int = 20
    max_image_pixels: int = 40_000_000


@dataclass(frozen=True)
class IncomingDocument:
    """A file that passed the checks, with what can be read from it without AI."""

    content: bytes
    kind: FileKind
    sha256: str
    pages: int
    text: str
    """Text layer of the PDF, empty for images and scans."""
    embedded_xml: bytes | None
    """Structured invoice embedded in the PDF (Factur-X / ZUGFeRD), if any."""

    @property
    def is_scan(self) -> bool:
        """No usable text layer: what is read cannot be checked against the text."""
        return len(self.text.strip()) < _SCAN_CHARS_PER_PAGE * self.pages


def inspect(content: bytes, limits: Limits = Limits()) -> IncomingDocument:
    if not content:
        raise RejectedFileError("EMPTY_FILE", "The file is empty")
    if len(content) > limits.max_bytes:
        raise RejectedFileError(
            "FILE_TOO_LARGE", f"The file is larger than {limits.max_bytes // (1024 * 1024)} MB"
        )
    sha256 = hashlib.sha256(content).hexdigest()
    kind = _sniff(content)
    if kind is FileKind.PDF:
        return _pdf(content, sha256, limits)
    _check_image(content, limits)
    return IncomingDocument(content, kind, sha256, pages=1, text="", embedded_xml=None)


def _sniff(content: bytes) -> FileKind:
    """The real type, from the first bytes; the file name and the declared type are not trusted."""
    if content.startswith(b"%PDF-"):
        return FileKind.PDF
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return FileKind.PNG
    if content.startswith(b"\xff\xd8\xff"):
        return FileKind.JPEG
    raise RejectedFileError("UNSUPPORTED_TYPE", "Only PDF, PNG and JPEG files are accepted")


def _pdf(content: bytes, sha256: str, limits: Limits) -> IncomingDocument:
    reader = _open_pdf(content)
    pages = len(reader.pages)
    if pages == 0:
        raise RejectedFileError("CORRUPTED_PDF", "The PDF has no page")
    if pages > limits.max_pages:
        raise RejectedFileError("TOO_MANY_PAGES", f"More than {limits.max_pages} pages")
    return IncomingDocument(
        content,
        FileKind.PDF,
        sha256,
        pages=pages,
        text=_text(reader),
        embedded_xml=_embedded_invoice(reader),
    )


def _open_pdf(content: bytes) -> PdfReader:
    try:
        reader = PdfReader(io.BytesIO(content))
        decrypted = not reader.is_encrypted or bool(reader.decrypt(""))
    except (PdfReadError, ValueError, KeyError, TypeError) as e:
        raise RejectedFileError("CORRUPTED_PDF", "The PDF cannot be opened") from e
    if not decrypted:
        raise RejectedFileError("ENCRYPTED_PDF", "The PDF is protected by a password")
    try:
        _ = len(reader.pages)
    except (PdfReadError, ValueError, KeyError, TypeError) as e:
        raise RejectedFileError("CORRUPTED_PDF", "The PDF cannot be opened") from e
    return reader


def _text(reader: PdfReader) -> str:
    parts = []
    for page in reader.pages:
        try:
            parts.append(page.extract_text() or "")
        except Exception:
            log.warning("A page of the PDF has no readable text layer")
    return "\n".join(parts)


def _embedded_invoice(reader: PdfReader) -> bytes | None:
    try:
        attachments = reader.attachments
    except Exception:
        return None
    for name, contents in attachments.items():
        if name.lower() in _FACTURX_NAMES and contents:
            return contents[0]
    return None


def _check_image(content: bytes, limits: Limits) -> None:
    try:
        with Image.open(io.BytesIO(content)) as image:
            width, height = image.size
            image.verify()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise RejectedFileError("CORRUPTED_IMAGE", "The image cannot be opened") from e
    if width * height > limits.max_image_pixels:
        raise RejectedFileError("IMAGE_TOO_LARGE", "The image has too many pixels")


def normalize_for_match(text: str) -> str:
    """Text compared without case, spacing or typographic variants ("1 234,56" = "1234,56")."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(c for c in folded if not c.isspace() and c not in "'\u2019")
