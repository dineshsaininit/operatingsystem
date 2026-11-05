"""Reads plain text out of uploaded task documents."""
import csv
import io
from pathlib import PurePath

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph
from openpyxl import load_workbook
from pypdf import PdfReader

MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_TEXT_CHARS = 120_000
SUPPORTED = ".pdf, .docx, .xlsx, .csv, .txt, .md"


class DocumentError(ValueError):
    """The file cannot be used; the message is shown to the admin."""


def _pdf(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted and not reader.decrypt(""):
        raise DocumentError("This PDF is password protected.")
    return "\n\n".join(page.extract_text() or "" for page in reader.pages)


def _docx(data: bytes) -> str:
    # Walk the body in order so tables stay next to the text that introduces them.
    document = Document(io.BytesIO(data))
    lines = []
    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            lines.append(block.text)
        elif isinstance(block, Table):
            lines.extend(" | ".join(cell.text.strip() for cell in row.cells) for row in block.rows)
    return "\n".join(lines)


def _xlsx(data: bytes) -> str:
    workbook = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    lines = []
    for sheet in workbook.worksheets:
        lines.append(f"Sheet: {sheet.title}")
        for row in sheet.iter_rows(values_only=True):
            cells = ["" if value is None else str(value) for value in row]
            if any(cells):
                lines.append(" | ".join(cells))
    return "\n".join(lines)


def _plain(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _csv(data: bytes) -> str:
    return "\n".join(" | ".join(row) for row in csv.reader(io.StringIO(_plain(data))) if any(row))


READERS = {".pdf": _pdf, ".docx": _docx, ".xlsx": _xlsx, ".csv": _csv, ".txt": _plain, ".md": _plain}


def extract_text(filename: str, data: bytes) -> str:
    suffix = PurePath(filename).suffix.lower()
    reader = READERS.get(suffix)
    if reader is None:
        raise DocumentError(f"Unsupported file type. Use one of: {SUPPORTED}.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise DocumentError("File is larger than the 10 MB limit.")
    try:
        text = reader(data).strip()
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError(f"Could not read this file. It may be damaged. ({type(exc).__name__})") from exc
    if not text:
        raise DocumentError(
            "No text found in this file. If it is a scanned PDF, it needs OCR first."
        )
    if len(text) > MAX_TEXT_CHARS:
        raise DocumentError(
            f"This document has {len(text):,} characters; the limit is {MAX_TEXT_CHARS:,}. "
            "Upload the task section on its own."
        )
    return text
