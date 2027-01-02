import asyncio
import logging
from typing import List, Optional
from qdrant_client import models
from app.db.qdrant import QdrantManager
from app.core.config import settings
from app.services.embedding import embedding_service
from app.models.intent import RetrievalFilters, ContentTypeFilter
from app.models.retrieval import RetrievedChunk

logger = logging.getLogger(__name__)


class VectorStoreError(Exception):
    """Raised when querying the backing Qdrant vector store fails."""

def build_qdrant_filter(filters: Optional[RetrievalFilters]) -> Optional[models.Filter]:
    """
    Translates Pydantic RetrievalFilters into strict Qdrant payload filters.
    Applies hard scoping before vector distance scoring to eliminate partition bleeding.
    """
    if not filters:
        return None

    must_conditions = []
    must_not_conditions = []

    # Backend-enforced knowledge scope
    if filters.knowledge_scope:
        must_conditions.append(
            models.FieldCondition(
                key="metadata.knowledge_scope",
                match=models.MatchValue(value=filters.knowledge_scope)
            )
        )

    # Filter by active version status
    if filters.require_active:
        must_conditions.append(
            models.FieldCondition(
                key="metadata.is_active",
                match=models.MatchValue(value=True)
            )
        )
    elif filters.exclude_inactive:
        must_not_conditions.append(
            models.FieldCondition(
                key="metadata.is_active",
                match=models.MatchValue(value=False)
            )
        )

    # Filter by specific document IDs
    if filters.document_ids and len(filters.document_ids) > 0:
        if len(filters.document_ids) == 1:
            must_conditions.append(
                models.FieldCondition(
                    key="metadata.document_id",
                    match=models.MatchValue(value=filters.document_ids[0])
                )
            )
        else:
            must_conditions.append(
                models.FieldCondition(
                    key="metadata.document_id",
                    match=models.MatchAny(any=filters.document_ids)
                )
            )

    # Filter by personal knowledge categories
    if filters.categories and len(filters.categories) > 0:
        cat_values = [c.value if hasattr(c, "value") else str(c) for c in filters.categories]
        if len(cat_values) == 1:
            must_conditions.append(
                models.FieldCondition(
                    key="metadata.category",
                    match=models.MatchValue(value=cat_values[0])
                )
            )
        else:
            must_conditions.append(
                models.FieldCondition(
                    key="metadata.category",
                    match=models.MatchAny(any=cat_values)
                )
            )

    # Filter by content type if explicitly requested
    if filters.content_type == ContentTypeFilter.TABLE:
        must_conditions.append(
            models.FieldCondition(
                key="metadata.has_table",
                match=models.MatchValue(value=True)
            )
        )
    elif filters.content_type == ContentTypeFilter.IMAGE:
        must_conditions.append(
            models.FieldCondition(
                key="metadata.has_image",
                match=models.MatchValue(value=True)
            )
        )

    if not must_conditions and not must_not_conditions:
        return None

    return models.Filter(
        must=must_conditions or None,
        must_not=must_not_conditions or None,
    )


class HybridRetriever:
    """
    Executes parallel Dense and Sparse vector retrieval against Qdrant,
    fusing candidate matches using Reciprocal Rank Fusion (RRF).
    """

    @staticmethod
    async def retrieve(
        query: str,
        retrieval_filters: Optional[RetrievalFilters] = None,
        top_k: int = 30
    ) -> List[RetrievedChunk]:
        try:
            client = await QdrantManager.get_client()
        except Exception as e:
            logger.error("Error acquiring Qdrant client: %s", e, exc_info=True)
            raise VectorStoreError(f"Vector store connection failed: {e}") from e
        qdrant_filter = build_qdrant_filter(retrieval_filters)

        # 1. Concurrently generate dense and sparse query embeddings
        dense_task = embedding_service.get_dense_embeddings([query])
        
        # Sparse encoding is sync/CPU-bound: execute in threadpool to avoid blocking event loop
        loop = asyncio.get_running_loop()
        sparse_task = loop.run_in_executor(None, embedding_service.get_sparse_query_embeddings, [query])

        dense_vecs = None
        sparse_vecs = None

        try:
            dense_res, sparse_res = await asyncio.gather(dense_task, sparse_task, return_exceptions=True)
            
            if isinstance(dense_res, Exception):
                logger.error(f"Dense embedding failed: {dense_res}")
                raise dense_res
            else:
                dense_vecs = dense_res[0] if dense_res else None

            if isinstance(sparse_res, Exception):
                logger.warning(f"Sparse embedding failed ({sparse_res}). Degrading to dense-only retrieval.")
                sparse_vecs = None
            else:
                sparse_vecs = sparse_res[0] if sparse_res else None

        except Exception as e:
            logger.error(f"Embedding generation error in retriever: {e}")
            raise

        if not dense_vecs:
            logger.warning("Empty dense vector produced. Returning empty candidates.")
            return []

        # 2. Execute Hybrid Query with RRF (or fallback to Dense if sparse failed)
        try:
            if sparse_vecs and sparse_vecs.get("indices"):
                sparse_query_vector = models.SparseVector(
                    indices=sparse_vecs["indices"],
                    values=sparse_vecs["values"]
                )

                # Qdrant native Reciprocal Rank Fusion query using prefetch
                response = await client.query_points(
                    collection_name=settings.QDRANT_COLLECTION_NAME,
                    prefetch=[
                        models.Prefetch(
                            query=dense_vecs,
                            using="dense",
                            filter=qdrant_filter,
                            limit=top_k
                        ),
                        models.Prefetch(
                            query=sparse_query_vector,
                            using="sparse",
                            filter=qdrant_filter,
                            limit=top_k
                        )
                    ],
                    query=models.FusionQuery(fusion=models.Fusion.RRF),
                    limit=top_k,
                    with_payload=True
                )
            else:
                # Degraded dense-only search
                logger.info("Executing dense-only search fallback.")
                response = await client.query_points(
                    collection_name=settings.QDRANT_COLLECTION_NAME,
                    query=dense_vecs,
                    using="dense",
                    filter=qdrant_filter,
                    limit=top_k,
                    with_payload=True
                )

            # 3. Format into strongly-typed RetrievedChunk objects
            retrieved_chunks: List[RetrievedChunk] = []
            for point in response.points:
                payload = point.payload or {}
                text = payload.get("text", "")
                meta = payload.get("metadata", {})

                chunk = RetrievedChunk(
                    chunk_id=str(point.id),
                    document_id=meta.get("document_id", "unknown"),
                    text=text,
                    page_number=meta.get("page_number", 1),
                    chunk_index=meta.get("chunk_index", 0),
                    section_header=meta.get("section_header"),
                    has_table=meta.get("has_table", False),
                    has_image=meta.get("has_image", False),
                    score=float(point.score) if point.score is not None else 0.0,
                    metadata=meta
                )
                retrieved_chunks.append(chunk)

            logger.info(f"Hybrid retrieval fetched {len(retrieved_chunks)} candidate chunks (Top-{top_k})")
            return retrieved_chunks

        except Exception as e:
            logger.error(f"Error querying Qdrant: {e}", exc_info=True)
            raise VectorStoreError(f"Vector store query failed: {e}") from e
