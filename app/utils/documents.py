"""Document text extraction utilities for Cosmagz.

Supports extracting clean readable text from:
- Plain text & programming code files (.txt, .py, .js, .ts, .json, .md, .csv, .log, .yaml, .html, etc.)
- PDF documents (.pdf) via pypdf
"""

from __future__ import annotations

import io
import os
from typing import Any

from app.utils.logging_setup import get_logger

logger = get_logger(__name__)

# File extensions recognized as text / source code
TEXT_EXTENSIONS = {
    ".txt", ".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".yaml", ".yml",
    ".md", ".csv", ".log", ".sh", ".bash", ".zsh", ".sql", ".rs", ".go",
    ".c", ".cpp", ".h", ".hpp", ".java", ".kt", ".rb", ".php", ".html",
    ".css", ".scss", ".xml", ".toml", ".ini", ".env", ".diff", ".patch",
}

# Max characters to extract to protect LLM context
DEFAULT_MAX_DOC_CHARS = 8000


def is_supported_document(file_name: str | None, mime_type: str | None) -> bool:
    """Check if the document is a supported text, code, or PDF format."""
    if file_name:
        ext = os.path.splitext(file_name)[1].lower()
        if ext == ".pdf" or ext in TEXT_EXTENSIONS:
            return True

    if mime_type:
        mime = mime_type.lower()
        if mime == "application/pdf":
            return True
        if mime.startswith("text/") or mime in (
            "application/json",
            "application/xml",
            "application/x-yaml",
            "application/x-sh",
            "application/x-python",
            "application/javascript",
        ):
            return True

    return False


def extract_text_from_pdf(file_bytes: bytes, max_chars: int = DEFAULT_MAX_DOC_CHARS) -> str:
    """Extract text from PDF pages using pypdf."""
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(file_bytes))
        extracted_pages = []
        total_chars = 0

        for page_idx, page in enumerate(reader.pages):
            page_text = (page.extract_text() or "").strip()
            if page_text:
                extracted_pages.append(f"--- صفحه {page_idx + 1} ---\n{page_text}")
                total_chars += len(page_text)
                if total_chars >= max_chars:
                    extracted_pages.append(f"\n...[ادامه صفحات به دلیل محدودیت حجم خلاصه شد (سقف {max_chars} کاراکتر)]")
                    break

        if not extracted_pages:
            return "[فایل PDF اسکن تصویری است یا متن قابل استخراج ندارد]"

        result = "\n\n".join(extracted_pages)
        return result[:max_chars + 150]
    except Exception as exc:
        logger.warning("PDF extraction failed: %s", exc)
        return f"[خطا در استخراج متن فایل PDF: {type(exc).__name__}]"


def extract_text_from_document(
    file_bytes: bytes,
    file_name: str | None = None,
    mime_type: str | None = None,
    max_chars: int = DEFAULT_MAX_DOC_CHARS,
) -> str:
    """Extract and truncate text from a document or code file."""
    if not file_bytes:
        return "[فایل ارسالی خالی است]"

    ext = os.path.splitext(file_name or "")[1].lower()

    if ext == ".pdf" or mime_type == "application/pdf":
        return extract_text_from_pdf(file_bytes, max_chars=max_chars)

    # Decode text with fallbacks
    for encoding in ("utf-8", "utf-8-sig", "latin-1", "cp1256"):
        try:
            text = file_bytes.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = file_bytes.decode("utf-8", errors="replace")

    clean_text = text.strip()
    if len(clean_text) > max_chars:
        clean_text = clean_text[:max_chars] + f"\n\n...[متن فایل به دلیل طولانی بودن به {max_chars} کاراکتر خلاصه شد]"

    return clean_text
