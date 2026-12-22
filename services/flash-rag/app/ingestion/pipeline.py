import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Callable, List, Optional

from qdrant_client import models

from app.core.config import settings
from app.db.qdrant import QdrantManager
from app.ingestion.chunker import HierarchicalChunker
from app.ingestion.layout_parser import PDFLayoutParser
from app.ingestion.text_parser import TextLayoutParser
from app.ingestion.validation import (
    calculate_sha256,
    validate_pdf_file,
    validate_text_file,
)
from app.models.document import (
    ChunkPayload,
    DocumentCategory,
    IngestResponse,
)
from app.services.embedding import embedding_service

logger = logging.getLogger(__name__)


def _resolve_stored_category(meta: dict, fallback: DocumentCategory) -> DocumentCategory:
    raw_cat = meta.get("category")
    if raw_cat:
        try:
            return DocumentCategory(raw_cat)
        except ValueError:
            pass
    return fallback


class DocumentConflictError(Exception):
    """Raised when a caller-supplied document_id already exists with a different content hash."""

    def __init__(self, document_id: str, existing_hash: str, new_hash: str):
        self.document_id = document_id
        self.existing_hash = existing_hash
        self.new_hash = new_hash
        super().__init__(
            f"Document ID '{document_id}' already exists with a different content hash."
        )


class IngestionPipeline:
    """
    High-Throughput Ingestion Pipeline:
    1. SHA-256 Deduplication check across active documents
    2. Layout-aware parsing for PDF (PyMuPDF) and TXT/MD (TextLayoutParser)
    3. Hierarchical chunking with category, scope, and version metadata
    4. Concurrent Dense & Sparse Vectorization via asyncio.gather
    5. Concurrent Chunk Bulk Upsert to Qdrant + safe staged version replacement
    """

    def __init__(self):
        self.layout_parser = PDFLayoutParser()
        self.text_parser = TextLayoutParser()
        self.chunker = HierarchicalChunker(chunk_size=900, chunk_overlap=100)

    async def _build_and_upsert_points(
        self,
        chunks: List[ChunkPayload],
        wait: bool = True,
    ) -> int:
        chunk_texts = [chunk.text for chunk in chunks]
        dense_task = embedding_service.get_dense_embeddings(chunk_texts, batch_size=32)
        sparse_task = embedding_service.get_sparse_embeddings_async(chunk_texts)

        dense_embeddings, sparse_embeddings = await asyncio.gather(dense_task, sparse_task)

        client = await QdrantManager.get_client()
        points = []

        for idx, chunk in enumerate(chunks):
            meta = chunk.metadata
            point_seed = f"{meta.document_id}:v{meta.version}:{meta.file_hash}:{meta.chunk_index}"
            point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, point_seed))
            dense_vec = dense_embeddings[idx]
            sparse_dict = sparse_embeddings[idx]

            point = models.PointStruct(
                id=point_id,
                vector={
                    "dense": dense_vec,
                    "sparse": models.SparseVector(
                        indices=sparse_dict["indices"],
                        values=sparse_dict["values"],
                    ),
                },
                payload={
                    "text": chunk.text,
                    "metadata": chunk.metadata.model_dump(mode="json"),
                },
            )
            points.append(point)

        batch_size = 256
        upsert_tasks = []
        for i in range(0, len(points), batch_size):
            batch = points[i : i + batch_size]
            upsert_tasks.append(
                client.upsert(
                    collection_name=settings.QDRANT_COLLECTION_NAME,
                    points=batch,
                    wait=wait,
                )
            )

        results = await asyncio.gather(*upsert_tasks, return_exceptions=True)
        for res in results:
            if isinstance(res, Exception):
                raise res
        return len(points)

    async def _upsert_with_rollback(
        self,
        chunks: List[ChunkPayload],
        document_id: str,
        version: int,
    ) -> int:
        """Upsert all chunk batches with wait=True and remove partial writes if any batch fails."""
        try:
            return await self._build_and_upsert_points(chunks, wait=True)
        except Exception:
            try:
                await QdrantManager.delete_document_points(
                    document_id=document_id,
                    version=version,
                    op="eq",
                )
            except Exception as rollback_err:
                logger.warning(
                    "Rollback cleanup failed for document_id=%s version=%s: %s",
                    document_id,
                    version,
                    rollback_err,
                )
            raise

    async def ingest_pdf(
        self,
        filename: str,
        content_type: str,
        file_bytes: bytes,
        progress_callback: Optional[Callable[[str, int], None]] = None,
        category: DocumentCategory = DocumentCategory.GENERAL,
        knowledge_scope: Optional[str] = None,
        document_id: Optional[str] = None,
        source_urls: Optional[List[str]] = None,
    ) -> IngestResponse:
        t0 = time.perf_counter()
        scope = knowledge_scope or settings.DEFAULT_KNOWLEDGE_SCOPE

        is_valid, validation_msg = validate_pdf_file(filename, content_type, file_bytes)
        if not is_valid:
            raise ValueError(f"File validation failed: {validation_msg}")

        file_hash = calculate_sha256(file_bytes)
        if document_id:
            existing_for_id = await QdrantManager.get_document_points(
                document_id=document_id,
                knowledge_scope=scope,
                active_only=True,
            )
            if existing_for_id:
                existing_meta = (existing_for_id[0].payload or {}).get("metadata", {})
                existing_hash = existing_meta.get("file_hash", "")
                if existing_hash == file_hash:
                    return IngestResponse(
                        status="duplicate",
                        document_id=document_id,
                        filename=existing_meta.get("filename", filename),
                        file_hash=file_hash,
                        total_pages=0,
                        total_chunks=0,
                        message="Document with identical document_id and hash already indexed in Qdrant.",
                        is_duplicate=True,
                        knowledge_scope=scope,
                        category=_resolve_stored_category(existing_meta, category),
                        version=int(existing_meta.get("version", 1)),
                    )
                raise DocumentConflictError(
                    document_id=document_id,
                    existing_hash=existing_hash,
                    new_hash=file_hash,
                )

        existing_doc_id = await QdrantManager.check_hash_exists(file_hash, knowledge_scope=scope)
        if existing_doc_id:
            dup_points = await QdrantManager.get_document_points(
                document_id=existing_doc_id,
                knowledge_scope=scope,
                active_only=True,
            )
            dup_meta = ((dup_points[0].payload or {}).get("metadata", {}) if dup_points else {})
            logger.info("Duplicate document detected: %s (%s) in %.2fs", filename, file_hash, time.perf_counter() - t0)
            return IngestResponse(
                status="duplicate",
                document_id=existing_doc_id,
                filename=dup_meta.get("filename", filename),
                file_hash=file_hash,
                total_pages=0,
                total_chunks=0,
                message="Document with identical hash already indexed in Qdrant.",
                is_duplicate=True,
                knowledge_scope=scope,
                category=_resolve_stored_category(dup_meta, category),
                version=int(dup_meta.get("version", 1)),
            )

        target_doc_id = document_id or str(uuid.uuid4())
        parsed_pages = await asyncio.to_thread(self.layout_parser.parse_pdf, file_bytes)
        total_pages = len(parsed_pages)

        now_iso = datetime.now(timezone.utc).isoformat()
        chunks = self.chunker.chunk_document(
            document_id=target_doc_id,
            filename=filename,
            file_hash=file_hash,
            pages=parsed_pages,
            knowledge_scope=scope,
            category=category,
            version=1,
            is_active=True,
            created_at=now_iso,
            updated_at=now_iso,
            source_urls=source_urls,
        )

        if not chunks:
            raise ValueError("No extractable text or content found in the PDF.")

        await self._upsert_with_rollback(chunks, document_id=target_doc_id, version=1)

        total_time = time.perf_counter() - t0
        return IngestResponse(
            status="success",
            document_id=target_doc_id,
            filename=filename,
            file_hash=file_hash,
            total_pages=total_pages,
            total_chunks=len(chunks),
            message=f"Indexed {total_pages} pages ({len(chunks)} chunks) in {total_time:.2f}s.",
            is_duplicate=False,
            knowledge_scope=scope,
            category=category,
            version=1,
        )

    async def ingest_text(
        self,
        filename: str,
        content_type: str,
        file_bytes: bytes,
        category: DocumentCategory = DocumentCategory.GENERAL,
        knowledge_scope: Optional[str] = None,
        document_id: Optional[str] = None,
        source_urls: Optional[List[str]] = None,
    ) -> IngestResponse:
        """Ingests a UTF-8 TXT or Markdown document into Qdrant with category & version metadata."""
        t0 = time.perf_counter()
        scope = knowledge_scope or settings.DEFAULT_KNOWLEDGE_SCOPE

        is_valid, validation_msg = validate_text_file(filename, content_type, file_bytes)
        if not is_valid:
            raise ValueError(f"File validation failed: {validation_msg}")

        file_hash = calculate_sha256(file_bytes)
        if document_id:
            existing_for_id = await QdrantManager.get_document_points(
                document_id=document_id,
                knowledge_scope=scope,
                active_only=True,
            )
            if existing_for_id:
                existing_meta = (existing_for_id[0].payload or {}).get("metadata", {})
                existing_hash = existing_meta.get("file_hash", "")
                if existing_hash == file_hash:
                    return IngestResponse(
                        status="duplicate",
                        document_id=document_id,
                        filename=existing_meta.get("filename", filename),
                        file_hash=file_hash,
                        total_pages=0,
                        total_chunks=0,
                        message="Document with identical document_id and hash already indexed in Qdrant.",
                        is_duplicate=True,
                        knowledge_scope=scope,
                        category=_resolve_stored_category(existing_meta, category),
                        version=int(existing_meta.get("version", 1)),
                    )
                raise DocumentConflictError(
                    document_id=document_id,
                    existing_hash=existing_hash,
                    new_hash=file_hash,
                )

        existing_doc_id = await QdrantManager.check_hash_exists(file_hash, knowledge_scope=scope)
        if existing_doc_id:
            dup_points = await QdrantManager.get_document_points(
                document_id=existing_doc_id,
                knowledge_scope=scope,
                active_only=True,
            )
            dup_meta = ((dup_points[0].payload or {}).get("metadata", {}) if dup_points else {})
            return IngestResponse(
                status="duplicate",
                document_id=existing_doc_id,
                filename=dup_meta.get("filename", filename),
                file_hash=file_hash,
                total_pages=0,
                total_chunks=0,
                message="Document with identical hash already indexed in Qdrant.",
                is_duplicate=True,
                knowledge_scope=scope,
                category=_resolve_stored_category(dup_meta, category),
                version=int(dup_meta.get("version", 1)),
            )

        text_content = file_bytes.decode("utf-8")
        parsed_pages = await asyncio.to_thread(self.text_parser.parse_text, text_content)
        total_pages = len(parsed_pages)

        target_doc_id = document_id or str(uuid.uuid4())
        now_iso = datetime.now(timezone.utc).isoformat()
        chunks = self.chunker.chunk_document(
            document_id=target_doc_id,
            filename=filename,
            file_hash=file_hash,
            pages=parsed_pages,
            knowledge_scope=scope,
            category=category,
            version=1,
            is_active=True,
            created_at=now_iso,
            updated_at=now_iso,
            source_urls=source_urls,
        )

        if not chunks:
            raise ValueError("No indexable text chunks produced from the uploaded file.")

        await self._upsert_with_rollback(chunks, document_id=target_doc_id, version=1)

        total_time = time.perf_counter() - t0
        return IngestResponse(
            status="success",
            document_id=target_doc_id,
            filename=filename,
            file_hash=file_hash,
            total_pages=total_pages,
            total_chunks=len(chunks),
            message=f"Indexed {total_pages} section(s) ({len(chunks)} chunks) in {total_time:.2f}s.",
            is_duplicate=False,
            knowledge_scope=scope,
            category=category,
            version=1,
        )

    async def update_text_document(
        self,
        document_id: str,
        file_bytes: bytes,
        filename: Optional[str] = None,
        content_type: str = "text/markdown",
        category: Optional[DocumentCategory] = None,
        source_urls: Optional[List[str]] = None,
        knowledge_scope: Optional[str] = None,
    ) -> IngestResponse:
        """
        Safe staged replacement for an existing document:
        1. Verify active document exists.
        2. Insert version N+1 chunks with is_active=False (wait=True).
        3. Activate version N+1 and verify active point count matches.
        4. Deactivate and delete superseded version <= N chunks.
        On any error before deactivation completes, roll back N+1 so N remains active.
        """
        scope = knowledge_scope or settings.DEFAULT_KNOWLEDGE_SCOPE
        existing_records = await QdrantManager.get_document_points(
            document_id=document_id,
            knowledge_scope=scope,
            active_only=True,
        )
        if not existing_records:
            raise FileNotFoundError(f"Document '{document_id}' not found.")

        first_meta = (existing_records[0].payload or {}).get("metadata", {})
        current_version = max(
            int(((r.payload or {}).get("metadata") or {}).get("version", 1))
            for r in existing_records
        )
        current_hash = first_meta.get("file_hash", "")
        effective_filename = filename or first_meta.get("filename", f"{document_id}.md")
        if effective_filename.lower().endswith(".pdf"):
            effective_filename = f"{effective_filename[:-4]}.md"
        raw_cat = first_meta.get("category", DocumentCategory.GENERAL.value)
        effective_category = category or DocumentCategory(raw_cat)
        effective_sources = source_urls if source_urls is not None else list(first_meta.get("source_urls", []))
        created_at = first_meta.get("created_at") or datetime.now(timezone.utc).isoformat()

        is_valid, validation_msg = validate_text_file(effective_filename, content_type, file_bytes)
        if not is_valid:
            raise ValueError(f"File validation failed: {validation_msg}")

        new_hash = calculate_sha256(file_bytes)
        if (
            new_hash == current_hash
            and effective_filename == first_meta.get("filename")
            and effective_category.value == raw_cat
            and effective_sources == list(first_meta.get("source_urls", []))
        ):
            return IngestResponse(
                status="unchanged",
                document_id=document_id,
                filename=effective_filename,
                file_hash=new_hash,
                total_pages=max(
                    int(((r.payload or {}).get("metadata") or {}).get("page_number", 1))
                    for r in existing_records
                ),
                total_chunks=len(existing_records),
                message="Document content and metadata are unchanged.",
                is_duplicate=True,
                knowledge_scope=scope,
                category=effective_category,
                version=current_version,
            )

        text_content = file_bytes.decode("utf-8")
        parsed_pages = await asyncio.to_thread(self.text_parser.parse_text, text_content)
        total_pages = len(parsed_pages)
        new_version = current_version + 1
        now_iso = datetime.now(timezone.utc).isoformat()

        chunks = self.chunker.chunk_document(
            document_id=document_id,
            filename=effective_filename,
            file_hash=new_hash,
            pages=parsed_pages,
            knowledge_scope=scope,
            category=effective_category,
            version=new_version,
            is_active=False,
            created_at=created_at,
            updated_at=now_iso,
            source_urls=effective_sources,
        )
        if not chunks:
            raise ValueError("No indexable text chunks produced from the updated document.")

        # Stage 1: Upsert new version as inactive (is_active=False)
        await self._upsert_with_rollback(chunks, document_id=document_id, version=new_version)

        # Stage 2: Activate new version and verify exact chunk count
        try:
            await QdrantManager.set_document_version_active(
                document_id=document_id,
                version=new_version,
                is_active=True,
                op="eq",
            )
            active_new_count = await QdrantManager.count_document_version_points(
                document_id=document_id,
                version=new_version,
                is_active=True,
            )
            if active_new_count != len(chunks):
                raise RuntimeError(
                    f"Version activation verification failed: expected {len(chunks)}, found {active_new_count}."
                )
        except Exception:
            await QdrantManager.set_document_version_active(
                document_id=document_id,
                version=new_version,
                is_active=False,
                op="eq",
            )
            await QdrantManager.delete_document_points(document_id=document_id, version=new_version, op="eq")
            raise

        # Stage 3: Deactivate old version(s), rolling back N+1 if deactivation fails
        try:
            await QdrantManager.set_document_version_active(
                document_id=document_id,
                version=current_version,
                is_active=False,
                op="lte",
            )
        except Exception:
            await QdrantManager.set_document_version_active(
                document_id=document_id,
                version=new_version,
                is_active=False,
                op="eq",
            )
            await QdrantManager.delete_document_points(document_id=document_id, version=new_version, op="eq")
            raise

        # Stage 4: Delete superseded version(s) so stale chunks do not remain
        await QdrantManager.delete_document_points(
            document_id=document_id,
            version=current_version,
            op="lte",
        )

        return IngestResponse(
            status="updated",
            document_id=document_id,
            filename=effective_filename,
            file_hash=new_hash,
            total_pages=total_pages,
            total_chunks=len(chunks),
            message=f"Updated document to version {new_version} ({len(chunks)} chunks).",
            is_duplicate=False,
            knowledge_scope=scope,
            category=effective_category,
            version=new_version,
        )

    async def delete_document(
        self,
        document_id: str,
        knowledge_scope: Optional[str] = None,
    ) -> int:
        scope = knowledge_scope or settings.DEFAULT_KNOWLEDGE_SCOPE
        existing = await QdrantManager.get_document_points(
            document_id=document_id,
            knowledge_scope=scope,
            active_only=False,
        )
        if not existing:
            raise FileNotFoundError(f"Document '{document_id}' not found.")
        return await QdrantManager.delete_document_points(
            document_id=document_id,
            knowledge_scope=scope,
        )


ingestion_pipeline = IngestionPipeline()
