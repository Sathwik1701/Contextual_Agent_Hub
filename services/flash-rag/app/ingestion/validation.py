import hashlib
import re
from pathlib import PurePosixPath
from typing import Tuple


def sanitize_filename(filename: str | None) -> str:
    """Normalizes slashes, strips path traversal/directory components and control chars."""
    normalized = (filename or "").replace("\\", "/").rstrip("/")
    base = PurePosixPath(normalized).name if normalized else ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", base).strip()
    if not cleaned or cleaned in {".", ".."}:
        return "document"
    return cleaned

def calculate_sha256(file_bytes: bytes) -> str:
    """Computes a SHA-256 hash of the incoming binary stream for deduplication."""
    hasher = hashlib.sha256()
    hasher.update(file_bytes)
    return hasher.hexdigest()

def validate_file_size(file_bytes: bytes, max_bytes: int) -> Tuple[bool, str]:
    """Validates that the uploaded payload is non-empty and within max_bytes."""
    if not file_bytes:
        return False, "Uploaded file is empty."
    if len(file_bytes) > max_bytes:
        max_mb = round(max_bytes / (1024 * 1024), 2)
        return False, f"File exceeds maximum allowed upload size of {max_mb} MB."
    return True, "Valid size"


TEXT_EXTENSIONS = (".txt", ".md")
TEXT_CONTENT_TYPES = {
    "text/plain",
    "text/markdown",
    "text/x-markdown",
    "application/octet-stream",
}


def validate_text_file(
    filename: str,
    content_type: str,
    file_bytes: bytes,
    max_bytes: int | None = None,
) -> Tuple[bool, str]:
    """Validates whether the uploaded file is a valid UTF-8 TXT or Markdown file."""
    if max_bytes is not None:
        size_ok, size_msg = validate_file_size(file_bytes, max_bytes)
        if not size_ok:
            return False, size_msg
    elif not file_bytes:
        return False, "Uploaded file is empty."

    safe_filename = sanitize_filename(filename)
    if not safe_filename.lower().endswith(TEXT_EXTENSIONS):
        return False, "File extension must be .txt or .md"

    normalized_ct = content_type.split(";")[0].strip().lower()
    if normalized_ct and normalized_ct not in TEXT_CONTENT_TYPES:
        return False, f"Invalid Content-Type: {content_type}. Must be text/plain or text/markdown"

    if b"\x00" in file_bytes:
        return False, "Binary content detected in text/markdown upload."

    try:
        decoded = file_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return False, "File must be valid UTF-8 encoded text."

    if not decoded.strip():
        return False, "Uploaded text file contains only whitespace."

    return True, "Valid text document"


def validate_pdf_file(
    filename: str,
    content_type: str,
    file_bytes: bytes,
    max_bytes: int | None = None,
) -> Tuple[bool, str]:
    """Validates whether the uploaded file is a valid PDF."""
    if max_bytes is not None:
        size_ok, size_msg = validate_file_size(file_bytes, max_bytes)
        if not size_ok:
            return False, size_msg

    safe_filename = sanitize_filename(filename)
    if not safe_filename.lower().endswith(".pdf"):
        return False, "File extension must be .pdf"

    if content_type not in ["application/pdf", "application/x-pdf", "application/octet-stream"]:
        return False, f"Invalid Content-Type: {content_type}. Must be application/pdf"

    # Check PDF magic bytes (%PDF-)
    if len(file_bytes) < 5 or not file_bytes.startswith(b"%PDF-"):
        return False, "File is missing standard PDF magic bytes (%PDF-)"

    return True, "Valid PDF"
