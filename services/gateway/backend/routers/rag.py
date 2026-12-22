from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query

from backend.auth import AuthenticatedUser, get_current_user
from backend.services.flash_rag_client import FlashRAGClient

router = APIRouter()


@router.get("/test")
async def test_rag_retrieval(
    q: str = Query(..., description="Query text to search personal knowledge base via Flash RAG"),
    top_k: int = Query(3, ge=1, le=10, description="Number of top chunks to return"),
    category: Optional[str] = Query(None, description="Optional personal knowledge category filter"),
    _current_user: AuthenticatedUser = Depends(get_current_user),
) -> Dict[str, Any]:
    """Verification endpoint delegating retrieval to Flash RAG POST /api/rag/retrieve."""
    categories: List[str] = [category] if category else []
    result = await FlashRAGClient.retrieve_personal_knowledge(
        query=q,
        categories=categories,
        top_n=top_k,
    )
    if not result.ok:
        raise HTTPException(
            status_code=result.status_code or 503,
            detail=result.error or "Flash RAG retrieval failed.",
        )

    return {
        "query": q,
        "standalone_query": result.standalone_query,
        "count": len(result.chunks),
        "results": result.chunks,
        "citations": result.citations,
        "timings_ms": result.timings_ms,
    }
