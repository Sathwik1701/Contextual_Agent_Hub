import logging
from typing import List
from app.models.retrieval import RetrievedChunk
from app.models.rerank import RankedChunk
from app.services.rrf_reranker import algorithmic_reranker

logger = logging.getLogger(__name__)

class CrossEncoderReranker:
    """
    Reranks candidate chunks using Algorithmic Reciprocal Rank Fusion & Lexical Density.
    Consumes 0 MB of extra memory, preventing Render 512 MB OOM crashes.
    """

    @staticmethod
    async def rerank(
        query: str,
        candidate_chunks: List[RetrievedChunk],
        top_n: int = 6,
        score_threshold: float = 0.20,
        allow_threshold_fallback: bool = False,
    ) -> List[RankedChunk]:
        return algorithmic_reranker.rerank(
            query=query,
            candidate_chunks=candidate_chunks,
            top_n=top_n,
            score_threshold=score_threshold,
            allow_threshold_fallback=allow_threshold_fallback,
        )

