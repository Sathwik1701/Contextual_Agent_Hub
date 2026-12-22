import json
import logging
import re
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_db
from backend.db import session_repository
from backend.services.flash_rag_client import FlashRAGClient

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_UPLOAD_BYTES = 25 * 1024 * 1024
READ_CHUNK_BYTES = 1024 * 1024  # 1 MB


def _sanitize_upload_filename(raw_filename: Optional[str], fallback: str = "document.md") -> str:
    """Strips directory components and control characters from uploaded filenames."""
    normalized = (raw_filename or "").replace("\\", "/").rstrip("/")
    base = PurePosixPath(normalized).name if normalized else ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]", "", base).strip()
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned


class UpdateKnowledgeDocumentRequest(BaseModel):
    content: str = Field(..., min_length=1)
    filename: Optional[str] = None
    category: Optional[str] = None
    source_urls: Optional[List[str]] = None


def _parse_source_urls(raw: Optional[str]) -> Optional[List[str]]:
    if not raw:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, list):
            return [str(u).strip() for u in parsed if str(u).strip()]
    except Exception:
        pass
    return [part.strip() for part in stripped.split(",") if part.strip()]


@router.get("/documents")
async def list_knowledge_documents(
    category: Optional[str] = Query(None, description="Optional personal knowledge category filter"),
    _current_user: AuthenticatedUser = Depends(get_current_user),
) -> List[Dict[str, Any]]:
    """Lists active personal knowledge documents via Flash RAG without exposing service tokens."""
    ok, docs, err = await FlashRAGClient.list_documents(category=category)
    if not ok:
        raise HTTPException(status_code=502, detail=err or "Failed to list knowledge documents.")
    return docs


@router.post("/documents/upload")
async def upload_knowledge_document(
    file: UploadFile = File(...),
    category: str = Form("general"),
    document_id: Optional[str] = Form(None),
    source_urls: Optional[str] = Form(None),
    _current_user: AuthenticatedUser = Depends(get_current_user),
) -> Dict[str, Any]:
    """Proxies document upload to Flash RAG using server-side X-Service-Token."""
    if file.size is not None and file.size > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File exceeds 25 MB limit")

    chunks_buf = bytearray()
    while True:
        chunk = await file.read(READ_CHUNK_BYTES)
        if not chunk:
            break
        chunks_buf.extend(chunk)
        if len(chunks_buf) > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="File exceeds 25 MB limit")

    raw_bytes = bytes(chunks_buf)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file cannot be empty.")

    safe_filename = _sanitize_upload_filename(file.filename)

    res = await FlashRAGClient.upload_markdown_document(
        filename=safe_filename,
        content_bytes=raw_bytes,
        category=category,
        document_id=document_id,
        source_urls=_parse_source_urls(source_urls),
        content_type=file.content_type or "text/markdown",
    )
    if res.outcome == "saved":
        return {
            "status": res.status or "success",
            "document_id": res.document_id,
            "filename": res.filename,
            "file_hash": res.file_hash,
            "total_pages": res.total_pages,
            "total_chunks": res.total_chunks,
            "is_duplicate": res.is_duplicate,
            "category": category,
            "version": res.version,
            "message": res.message,
        }
    if res.outcome == "conflict":
        raise HTTPException(status_code=409, detail=res.error or "Document ID hash conflict.")
    raise HTTPException(
        status_code=res.status_code or 502,
        detail=res.error or "Knowledge document upload failed.",
    )


@router.get("/documents/{document_id}")
async def get_knowledge_document(
    document_id: str,
    _current_user: AuthenticatedUser = Depends(get_current_user),
) -> Dict[str, Any]:
    """Retrieves full metadata, text content, and chunks for a saved knowledge document."""
    lookup = await FlashRAGClient.get_document(document_id)
    if lookup.state == "found" and lookup.document is not None:
        return lookup.document
    if lookup.state == "not_found":
        raise HTTPException(status_code=404, detail="Knowledge document not found.")
    raise HTTPException(
        status_code=lookup.status_code or 502,
        detail=lookup.error or "Failed to load knowledge document.",
    )


@router.put("/documents/{document_id}")
async def update_knowledge_document(
    document_id: str,
    payload: UpdateKnowledgeDocumentRequest,
    _current_user: AuthenticatedUser = Depends(get_current_user),
) -> Dict[str, Any]:
    """Updates an existing saved knowledge document via Flash RAG versioned update API."""
    res = await FlashRAGClient.update_document(
        document_id=document_id,
        content=payload.content,
        filename=payload.filename,
        category=payload.category,
        source_urls=payload.source_urls,
    )
    if res.outcome == "saved":
        return {
            "status": res.status or "updated",
            "document_id": res.document_id or document_id,
            "filename": res.filename,
            "file_hash": res.file_hash,
            "total_pages": res.total_pages,
            "total_chunks": res.total_chunks,
            "version": res.version,
            "message": res.message or "Document updated successfully.",
        }
    if res.outcome == "conflict":
        raise HTTPException(status_code=409, detail=res.error or "Document update conflict.")
    raise HTTPException(
        status_code=res.status_code or 502,
        detail=res.error or "Failed to update knowledge document.",
    )


@router.delete("/documents/{document_id}")
async def delete_knowledge_document(
    document_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Deletes a personal knowledge document from Flash RAG and resets linked ResearchDraft rows."""
    ok, code, err = await FlashRAGClient.delete_document(document_id)
    if not ok:
        raise HTTPException(status_code=code or 502, detail=err or "Failed to delete knowledge document.")

    try:
        await session_repository.run_repo(
            session_repository.reset_drafts_for_deleted_document,
            db,
            document_id,
            user_id=current_user.user_id,
            access_token=current_user.access_token,
        )
    except Exception as exc:
        logger.warning("Failed to sync ResearchDraft rows after deleting document '%s': %s", document_id, exc)
        if db is not None:
            db.rollback()

    return {
        "status": "deleted",
        "document_id": document_id,
        "message": "Document deleted from personal knowledge base.",
    }
