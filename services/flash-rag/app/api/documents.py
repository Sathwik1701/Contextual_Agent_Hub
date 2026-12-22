import json
from typing import List, Optional
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse

from app.core.auth import ServiceAuthContext, require_document_write_auth, require_service_auth
from app.core.config import settings
from app.db.qdrant import QdrantManager
from app.ingestion.pipeline import DocumentConflictError, ingestion_pipeline
from app.ingestion.validation import sanitize_filename
from app.models.document import (
    DocumentCategory,
    DocumentDeleteResponse,
    DocumentDetailResponse,
    DocumentInfo,
    DocumentUpdateRequest,
    IngestResponse,
)

router = APIRouter(prefix="/api/documents", tags=["documents"])


async def _read_upload_bounded(file: UploadFile) -> bytes:
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    if file.size is not None and file.size > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum allowed upload size of {settings.MAX_UPLOAD_SIZE_MB} MB.",
        )

    chunks_buffer = bytearray()
    read_chunk_size = 1024 * 1024  # 1 MB
    while True:
        chunk = await file.read(read_chunk_size)
        if not chunk:
            break
        chunks_buffer.extend(chunk)
        if len(chunks_buffer) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds maximum allowed upload size of {settings.MAX_UPLOAD_SIZE_MB} MB.",
            )

    file_bytes = bytes(chunks_buffer)
    if not file_bytes:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    return file_bytes


def _parse_source_urls(raw_sources: Optional[str]) -> List[str]:
    if not raw_sources:
        return []
    stripped = raw_sources.strip()
    if not stripped:
        return []
    if stripped.startswith("["):
        parsed = json.loads(stripped)
        if isinstance(parsed, list):
            return [str(u).strip() for u in parsed if str(u).strip()]
    return [part.strip() for part in stripped.split(",") if part.strip()]


@router.post("/upload", response_model=IngestResponse)
@router.post("/upload/", response_model=IngestResponse)
async def upload_document(
    file: UploadFile = File(...),
    category: DocumentCategory = Form(DocumentCategory.GENERAL),
    document_id: Optional[str] = Form(None),
    source_urls: Optional[str] = Form(None),
    _auth: ServiceAuthContext = Depends(require_document_write_auth),
):
    """
    Ingest a PDF, TXT, or Markdown document:
    Validates file size & format, checks SHA-256 hash, chunks, embeds (Dense+Sparse),
    and indexes to Qdrant with category, scope, and version metadata.
    """
    file_bytes = await _read_upload_bounded(file)
    filename = sanitize_filename(file.filename) if file.filename else "unknown.txt"
    content_type = file.content_type or "application/octet-stream"
    parsed_sources = _parse_source_urls(source_urls)

    try:
        if filename.lower().endswith(".pdf"):
            return await ingestion_pipeline.ingest_pdf(
                filename=filename,
                content_type=content_type,
                file_bytes=file_bytes,
                category=category,
                document_id=document_id,
                source_urls=parsed_sources,
            )
        return await ingestion_pipeline.ingest_text(
            filename=filename,
            content_type=content_type,
            file_bytes=file_bytes,
            category=category,
            document_id=document_id,
            source_urls=parsed_sources,
        )
    except HTTPException:
        raise
    except DocumentConflictError as dce:
        return JSONResponse(
            status_code=409,
            content={
                "code": "document_id_hash_conflict",
                "detail": str(dce),
                "document_id": dce.document_id,
                "existing_hash": dce.existing_hash,
                "new_hash": dce.new_hash,
            },
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Ingestion failed: {str(e)}")


@router.get("", response_model=List[DocumentInfo])
async def list_documents(
    category: Optional[DocumentCategory] = Query(default=None),
    file_hash: Optional[str] = Query(default=None),
    _auth: ServiceAuthContext = Depends(require_service_auth),
):
    """
    List all active indexed documents in Qdrant with chunk counts, categories, and versions.
    Optionally filter by category and/or SHA-256 file_hash.
    """
    try:
        client = await QdrantManager.get_client()
        docs_map = {}
        next_offset = None

        while True:
            records, next_offset = await client.scroll(
                collection_name=settings.QDRANT_COLLECTION_NAME,
                limit=1000,
                offset=next_offset,
                with_payload=True,
                with_vectors=False,
            )

            for record in records:
                meta = (record.payload or {}).get("metadata", {})
                if meta.get("is_active") is False:
                    continue
                doc_id = meta.get("document_id")
                if not doc_id:
                    continue
                doc_cat = meta.get("category", DocumentCategory.GENERAL.value)
                if category is not None and doc_cat != category.value:
                    continue
                if file_hash is not None and meta.get("file_hash") != file_hash:
                    continue

                if doc_id not in docs_map:
                    docs_map[doc_id] = {
                        "document_id": doc_id,
                        "filename": meta.get("filename", "unknown"),
                        "file_hash": meta.get("file_hash", ""),
                        "total_pages": meta.get("page_number", 1),
                        "total_chunks": 1,
                        "knowledge_scope": meta.get("knowledge_scope", settings.DEFAULT_KNOWLEDGE_SCOPE),
                        "category": doc_cat,
                        "version": int(meta.get("version", 1)),
                        "created_at": meta.get("created_at"),
                        "updated_at": meta.get("updated_at"),
                    }
                else:
                    docs_map[doc_id]["total_chunks"] += 1
                    docs_map[doc_id]["total_pages"] = max(
                        docs_map[doc_id]["total_pages"],
                        meta.get("page_number", 1),
                    )
                    docs_map[doc_id]["version"] = max(
                        docs_map[doc_id]["version"],
                        int(meta.get("version", 1)),
                    )

            if next_offset is None:
                break

        return [DocumentInfo(**data) for data in docs_map.values()]
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to list documents: {str(e)}")


@router.get("/{document_id}", response_model=DocumentDetailResponse)
async def get_document(
    document_id: str,
    _auth: ServiceAuthContext = Depends(require_service_auth),
):
    """Retrieve metadata and active chunks for a specific document_id."""
    records = await QdrantManager.get_document_points(
        document_id=document_id,
        knowledge_scope=settings.DEFAULT_KNOWLEDGE_SCOPE,
        active_only=True,
    )
    if not records:
        raise HTTPException(status_code=404, detail=f"Document '{document_id}' not found.")

    first_meta = (records[0].payload or {}).get("metadata", {})
    chunks = []
    text_parts = []
    max_page = 1
    max_version = 1

    for rec in records:
        payload = rec.payload or {}
        meta = payload.get("metadata", {})
        text = payload.get("text", "")
        text_parts.append(text)
        max_page = max(max_page, int(meta.get("page_number", 1)))
        max_version = max(max_version, int(meta.get("version", 1)))
        chunks.append({
            "chunk_id": str(rec.id),
            "chunk_index": meta.get("chunk_index", 0),
            "page_number": meta.get("page_number", 1),
            "section_header": meta.get("section_header"),
            "version": meta.get("version", 1),
            "text": text,
        })

    return DocumentDetailResponse(
        document_id=document_id,
        filename=first_meta.get("filename", "unknown"),
        file_hash=first_meta.get("file_hash", ""),
        total_pages=max_page,
        total_chunks=len(records),
        knowledge_scope=first_meta.get("knowledge_scope", settings.DEFAULT_KNOWLEDGE_SCOPE),
        category=first_meta.get("category", DocumentCategory.GENERAL.value),
        version=max_version,
        created_at=first_meta.get("created_at"),
        updated_at=first_meta.get("updated_at"),
        source_urls=first_meta.get("source_urls", []),
        content="\n\n".join(text_parts),
        chunks=chunks,
    )


@router.put("/{document_id}", response_model=IngestResponse)
async def update_document(
    document_id: str,
    request: Request,
    file: Optional[UploadFile] = File(default=None),
    category: Optional[DocumentCategory] = Form(default=None),
    source_urls: Optional[str] = Form(default=None),
    _auth: ServiceAuthContext = Depends(require_document_write_auth),
):
    """
    Safely replace an existing document using staged versioning (supports multipart file or JSON body).
    """
    content_type_header = (request.headers.get("content-type") or "").lower()
    if "application/json" in content_type_header:
        raw_body = await request.body()
        max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
        if len(raw_body) > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Payload exceeds maximum allowed upload size of {settings.MAX_UPLOAD_SIZE_MB} MB.",
            )
        payload = DocumentUpdateRequest.model_validate_json(raw_body)
        file_bytes = payload.content.encode("utf-8")
        filename = sanitize_filename(payload.filename) if payload.filename is not None else None
        if filename and filename.lower().endswith(".pdf"):
            filename = f"{filename[:-4]}.md"
        upload_ct = "text/markdown"
        parsed_category = payload.category
        parsed_sources = payload.source_urls
    else:
        if file is None:
            raise HTTPException(status_code=400, detail="Either JSON body or multipart 'file' is required.")
        file_bytes = await _read_upload_bounded(file)
        filename = sanitize_filename(file.filename) if file.filename is not None else None
        upload_ct = file.content_type or "text/markdown"
        parsed_category = category
        parsed_sources = _parse_source_urls(source_urls) if source_urls is not None else None

    try:
        return await ingestion_pipeline.update_text_document(
            document_id=document_id,
            file_bytes=file_bytes,
            filename=filename,
            content_type=upload_ct,
            category=parsed_category,
            source_urls=parsed_sources,
        )
    except FileNotFoundError as fnf:
        raise HTTPException(status_code=404, detail=str(fnf))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Update failed: {str(e)}")


@router.delete("/{document_id}", response_model=DocumentDeleteResponse)
async def delete_document(
    document_id: str,
    _auth: ServiceAuthContext = Depends(require_document_write_auth),
):
    """Delete all vectors belonging to document_id."""
    try:
        deleted_count = await ingestion_pipeline.delete_document(document_id=document_id)
        return DocumentDeleteResponse(
            status="deleted",
            document_id=document_id,
            deleted_chunks=deleted_count,
            message=f"Deleted {deleted_count} chunks for document '{document_id}'.",
        )
    except FileNotFoundError as fnf:
        raise HTTPException(status_code=404, detail=str(fnf))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Delete failed: {str(e)}")
