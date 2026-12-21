from __future__ import annotations

import mimetypes
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from io import BytesIO
from pathlib import Path

from fastapi import HTTPException, status

from app.config import get_settings
from app.docx_io import parse_docx_to_content_json

ALLOWED_EXTENSIONS: dict[str, set[str]] = {
    ".pdf": {"application/pdf"},
    ".docx": {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/octet-stream",  # some browsers/tools send octet-stream for docx
    },
    ".txt": {"text/plain"},
    ".md": {"text/markdown", "text/plain"},
}

DOCX_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def sanitize_filename(raw_name: str | None) -> str:
    """Strip directory traversal segments and unsafe control chars while preserving unicode."""
    name = Path(raw_name or "document").name
    name = re.sub(r'[\x00-\x1f\x7f<>:"/\\|?*]+', "_", name).strip(" .")
    if not name:
        return "document"
    return name[:200]


def validate_upload(filename: str, content_type: str | None, data: bytes) -> tuple[str, str]:
    """Validate uploaded filename, extension, MIME type, and file size."""
    settings = get_settings()
    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()

    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type. Allowed extensions: {', '.join(sorted(ALLOWED_EXTENSIONS.keys()))}.",
        )

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    if len(data) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty.",
        )
    if len(data) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds the {settings.max_upload_size_mb} MB upload limit.",
        )

    normalized_mime = (content_type or "").split(";")[0].strip().lower()
    if normalized_mime and normalized_mime not in ALLOWED_EXTENSIONS[ext]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File MIME type does not match its extension.",
        )

    # Canonical MIME type by extension.
    if ext == ".pdf":
        if not data.startswith(b"%PDF"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File content does not appear to be a valid PDF.",
            )
        return safe_name, "application/pdf"
    if ext == ".docx":
        if not zipfile.is_zipfile(BytesIO(data)):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="File content does not appear to be a valid DOCX archive.",
            )
        with zipfile.ZipFile(BytesIO(data)) as zf:
            if "word/document.xml" not in zf.namelist():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Uploaded DOCX archive is missing word/document.xml.",
                )
        return safe_name, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    if ext == ".md":
        return safe_name, "text/markdown"
    if ext == ".txt":
        return safe_name, "text/plain"

    guessed, _ = mimetypes.guess_type(safe_name)
    return safe_name, guessed or "application/octet-stream"


def _block_id(seed_prefix: str, index: int, text: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"{seed_prefix}:{index}:{text[:80]}"))


def extract_docx_blocks(raw_bytes: bytes, seed_prefix: str) -> tuple[dict, str]:
    """Extract structured blocks (with bold/italic/lists/Hindi) from a DOCX file."""
    return parse_docx_to_content_json(raw_bytes, seed_prefix=seed_prefix)


def extract_pdf_text(raw_bytes: bytes) -> str:
    """Extract searchable plain text from a PDF using pdfplumber (with pypdf fallback)."""
    try:
        import pdfplumber

        with pdfplumber.open(BytesIO(raw_bytes)) as pdf:
            pages = [page.extract_text() or "" for page in pdf.pages]
        return "\n\n".join(p.strip() for p in pages if p.strip())
    except ImportError:
        pass
    except Exception:
        return ""

    try:
        from pypdf import PdfReader

        reader = PdfReader(BytesIO(raw_bytes))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n\n".join(p.strip() for p in pages if p.strip())
    except Exception:
        return ""


def extract_text_for_file(filename: str, raw_bytes: bytes, seed_prefix: str) -> tuple[dict | None, str]:
    ext = Path(filename).suffix.lower()
    if ext == ".docx":
        return extract_docx_blocks(raw_bytes, seed_prefix)
    if ext == ".pdf":
        return None, extract_pdf_text(raw_bytes)
    if ext in (".txt", ".md"):
        text = raw_bytes.decode("utf-8", errors="replace")
        blocks = [
            {
                "block_id": _block_id(seed_prefix, idx, line),
                "type": "paragraph",
                "style": "Normal",
                "text": line,
            }
            for idx, line in enumerate(p.strip() for p in text.splitlines() if p.strip())
        ]
        return {"schema_version": 1, "blocks": blocks}, text
    return None, ""
