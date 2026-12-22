import logging
import time
from fastapi import APIRouter, Depends, HTTPException, status

from app.core.auth import ServiceAuthContext, require_service_auth
from app.models.intent import RetrievalFilters
from app.models.retrieval import (
    RetrieveChunkItem,
    RetrieveRequest,
    RetrieveResponse,
    RetrieveTimings,
)
from app.rag.generator_node import prepare_context_and_citations
from app.rag.intent_node import resolve_standalone_query
from app.rag.reranker_node import CrossEncoderReranker
from app.rag.retrieval_node import HybridRetriever, VectorStoreError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/rag", tags=["rag"])


@router.post("/retrieve", response_model=RetrieveResponse)
async def retrieve_only(
    request: RetrieveRequest,
    auth_ctx: ServiceAuthContext = Depends(require_service_auth),
):
    """
    Retrieval-Only API (authenticated via X-Service-Token):
    Executes Hybrid Dense + Sparse RRF Retrieval and Algorithmic Reranking,
    returning ranked chunks, citation metadata, and latency timings without invoking Gemini.
    """
    t_start = time.perf_counter()

    # Do not trust caller-supplied scope values as authorization
    requested_scope = request.filters.knowledge_scope
    if requested_scope is not None and requested_scope != auth_ctx.authorized_scope:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Caller-supplied knowledge_scope is not authorized for this service token.",
        )

    t_intent = time.perf_counter()
    standalone_query = (
        resolve_standalone_query(request.query, request.chat_history)
        if request.resolve_coreferences
        else request.query.strip()
    )
    intent_ms = (time.perf_counter() - t_intent) * 1000

    enforced_filters = RetrievalFilters(
        document_ids=request.filters.document_ids,
        categories=request.filters.categories,
        knowledge_scope=auth_ctx.authorized_scope,
        require_active=True,
        content_type=request.filters.content_type,
    )

    t_ret = time.perf_counter()
    try:
        raw_candidates = await HybridRetriever.retrieve(
            query=standalone_query,
            retrieval_filters=enforced_filters,
            top_k=request.top_k_candidates,
        )
    except VectorStoreError as exc:
        logger.error("Vector store unavailable during retrieval: %s", exc, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Vector store unavailable",
        ) from exc
    retrieval_ms = (time.perf_counter() - t_ret) * 1000

    t_rerank = time.perf_counter()
    ranked_chunks = await CrossEncoderReranker.rerank(
        query=standalone_query,
        candidate_chunks=raw_candidates,
        top_n=request.top_n,
        score_threshold=request.score_threshold,
        allow_threshold_fallback=bool(enforced_filters.document_ids),
    )
    rerank_ms = (time.perf_counter() - t_rerank) * 1000

    chunk_dicts = [c.model_dump() for c in ranked_chunks]
    _, badges = prepare_context_and_citations(chunk_dicts, max_chunks=request.top_n)

    chunk_items = []
    for c in ranked_chunks:
        meta = c.metadata or {}
        chunk_items.append(
            RetrieveChunkItem(
                chunk_id=c.chunk_id,
                document_id=c.document_id,
                filename=meta.get("filename", "unknown"),
                category=str(meta.get("category", "general")),
                version=int(meta.get("version", 1)),
                page_number=c.page_number,
                chunk_index=c.chunk_index,
                section_header=c.section_header,
                text=c.text,
                relevance_score=c.relevance_score,
                has_table=c.has_table,
                has_image=c.has_image,
                metadata=meta,
            )
        )

    total_ms = (time.perf_counter() - t_start) * 1000
    logger.info(
        "[RAG API] retrieve kept=%d/%d scoped_docs=%d categories=%d intent_ms=%.1f retrieval_ms=%.1f rerank_ms=%.1f total_ms=%.1f",
        len(chunk_items),
        len(raw_candidates),
        len(enforced_filters.document_ids or []),
        len(enforced_filters.categories or []),
        intent_ms,
        retrieval_ms,
        rerank_ms,
        total_ms,
    )

    return RetrieveResponse(
        standalone_query=standalone_query,
        knowledge_scope=auth_ctx.authorized_scope,
        chunks=chunk_items,
        citations=badges,
        timings_ms=RetrieveTimings(
            intent_ms=round(intent_ms, 2),
            retrieval_ms=round(retrieval_ms, 2),
            rerank_ms=round(rerank_ms, 2),
            total_ms=round(total_ms, 2),
        ),
    )
