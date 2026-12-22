import logging
from typing import List, Dict, Any, Optional
import httpx
from openai import AsyncOpenAI
from app.core.config import settings
from app.models.rerank import RankedChunk
from app.models.generation import CitationBadge

logger = logging.getLogger(__name__)

class LLMClientManager:
    """
    Singleton manager maintaining persistent httpx connection pools with HTTP keep-alive.
    Avoids expensive TCP/TLS handshake latency on every request.
    """
    _gemini_client: Optional[AsyncOpenAI] = None
    _shared_http_client: Optional[httpx.AsyncClient] = None

    @classmethod
    def get_http_client(cls) -> httpx.AsyncClient:
        if cls._shared_http_client is None or cls._shared_http_client.is_closed:
            cls._shared_http_client = httpx.AsyncClient(
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                timeout=httpx.Timeout(settings.GEMINI_TIMEOUT, connect=3.0),
                limits=httpx.Limits(max_keepalive_connections=20, max_connections=50, keepalive_expiry=30.0)
            )
        return cls._shared_http_client

    @classmethod
    def get_gemini_client(cls) -> AsyncOpenAI:
        if cls._gemini_client is None:
            http_client = cls.get_http_client()
            cls._gemini_client = AsyncOpenAI(
                api_key=settings.GEMINI_API_KEY,
                base_url=settings.GEMINI_BASE_URL,
                http_client=http_client,
                max_retries=1
            )
        return cls._gemini_client


def prepare_context_and_citations(reranked_chunks: List[Dict[str, Any]], max_chunks: int = 6) -> tuple[str, List[CitationBadge]]:
    """
    Context assembler: Expands context window to top 6 chunks for rich synthesis.
    """
    if not reranked_chunks:
        return "NO_RELEVANT_CONTEXT_FOUND", []

    context_pieces = []
    badges = []

    # Selected chunks up to max_chunks
    selected_chunks = reranked_chunks[:max_chunks]

    for idx, chunk_dict in enumerate(selected_chunks):
        citation_id = idx + 1
        chunk = RankedChunk(**chunk_dict)
        doc_id = chunk.document_id
        page = chunk.page_number
        meta = chunk.metadata or {}
        filename = meta.get("filename", "document.pdf")

        block = (
            f"--- Context Block [{citation_id}] ---\n"
            f"Document ID: {doc_id}\n"
            f"Filename: {filename}\n"
            f"Page Number: {page}\n"
            f"Section: {chunk.section_header or 'General'}\n"
            f"Content:\n{chunk.text}\n"
        )
        context_pieces.append(block)

        badges.append(
            CitationBadge(
                citation_id=citation_id,
                chunk_id=chunk.chunk_id,
                document_id=doc_id,
                filename=filename,
                page_number=page,
                section_header=chunk.section_header,
                preview_text=chunk.text[:180] + ("..." if len(chunk.text) > 180 else ""),
                relevance_score=chunk.relevance_score
            )
        )

    return "\n".join(context_pieces), badges
