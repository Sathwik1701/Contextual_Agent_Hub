import math
import re
import logging
from typing import List, Dict, Any, Set
from app.models.retrieval import RetrievedChunk
from app.models.rerank import RankedChunk
from app.core.config import settings

logger = logging.getLogger(__name__)

_STOPWORDS = frozenset({
    "the", "and", "for", "are", "but", "not", "you", "all", "can", "had", "her",
    "was", "one", "our", "out", "has", "his", "how", "its", "may", "new", "now",
    "old", "see", "way", "who", "did", "get", "let", "put", "say", "she", "too",
    "use", "what", "when", "where", "which", "whom", "whose", "why", "with",
    "from", "that", "this", "they", "them", "their", "there", "these", "those",
    "have", "been", "being", "will", "would", "could", "should", "into", "about",
    "more", "such", "than", "only", "also", "does", "doing", "done", "between",
    "within", "across", "against", "your", "yours", "mine", "any", "some", "many",
    "much", "most", "other", "same", "very", "just", "over", "under", "after",
    "before", "during", "each", "both", "few", "own", "then", "here", "there",
})

_GENERIC_DOC_META_WORDS = frozenset({
    "personal", "document", "documents", "doc", "docs", "audit", "audits",
    "report", "reports", "file", "files", "my", "info", "information",
})

_IGNORED_QUERY_TOKENS = _STOPWORDS | _GENERIC_DOC_META_WORDS


class AlgorithmicRRFReranker:
    """
    Zero-Memory Algorithmic Reciprocal Rank Fusion (RRF) & Lexical Score Fusion Engine.
    
    Eliminates all local heavy neural cross-encoders (FlashRank, PyTorch, ONNX) to prevent
    Render Free-Tier 512 MB Out-Of-Memory (OOM) crashes.
    
    Executes in < 1 ms with 0 MB model overhead.
    """

    @staticmethod
    def _tokenize(text: str) -> Set[str]:
        """Fast regex token extractor preserving percentages, decimals, and numeric tokens."""
        lowered = text.lower()
        tokens: Set[str] = set()
        for tok in re.findall(r"\d+(?:\.\d+)?%|\b\d+(?:\.\d+)?\b|\b[a-z0-9_]{3,}\b", lowered):
            tokens.add(tok)
            if tok.endswith("%"):
                tokens.add(tok[:-1])
        return tokens

    @classmethod
    def _tokenize_meaningful(cls, text: str) -> Set[str]:
        """Extracts non-stopword, non-generic-meta tokens for accurate query-chunk relevance."""
        tokens = cls._tokenize(text)
        filtered = {t for t in tokens if t not in _IGNORED_QUERY_TOKENS}
        return filtered if filtered else tokens

    @staticmethod
    def _to_ranked_chunk(score: float, chunk: RetrievedChunk) -> RankedChunk:
        return RankedChunk(
            chunk_id=chunk.chunk_id,
            document_id=chunk.document_id,
            text=chunk.text,
            page_number=chunk.page_number,
            chunk_index=chunk.chunk_index,
            section_header=chunk.section_header,
            has_table=chunk.has_table,
            has_image=chunk.has_image,
            relevance_score=round(score, 4),
            metadata=chunk.metadata,
        )

    @classmethod
    def rerank(
        cls,
        query: str,
        candidate_chunks: List[RetrievedChunk],
        top_n: int = 6,
        score_threshold: float = 0.05,
        cormack_k: int = 60,
        allow_threshold_fallback: bool = False,
    ) -> List[RankedChunk]:
        """
        Fuses native Qdrant RRF retrieval ranks with exact keyword density and heading boosts:
        Score = RRF_Rank_Score + Lexical_Jaccard_Bonus + Heading_Match_Bonus
        """
        if not candidate_chunks:
            return []

        raw_query_tokens = cls._tokenize(query)
        query_tokens = {t for t in raw_query_tokens if t not in _IGNORED_QUERY_TOKENS}
        if not query_tokens:
            query_tokens = raw_query_tokens
        scored_candidates: List[tuple[float, RetrievedChunk]] = []

        # Candidate chunks arrive ordered by Qdrant hybrid prefetch RRF
        for rank_idx, chunk in enumerate(candidate_chunks):
            # 1. Base Cormack RRF score: 1 / (k + rank)
            # Higher rank (0, 1, 2...) gets highest score
            rrf_score = 1.0 / (cormack_k + (rank_idx + 1))

            # 2. Pure Python Lexical Overlap Bonus (ignoring stopwords & generic doc meta-words)
            chunk_tokens = cls._tokenize_meaningful(chunk.text)
            if query_tokens and chunk_tokens:
                intersection = query_tokens.intersection(chunk_tokens)
                jaccard = len(intersection) / len(query_tokens.union(chunk_tokens))
                coverage = len(intersection) / len(query_tokens)
            else:
                intersection = set()
                jaccard = 0.0
                coverage = 0.0

            # 3. Structural Heading Match Bonus
            heading_boost = 0.0
            if chunk.section_header:
                heading_tokens = cls._tokenize_meaningful(chunk.section_header)
                if query_tokens.intersection(heading_tokens):
                    heading_boost = 0.15

            # 4. Fused Composite Score
            # Dampen weak single-token coincidence on multi-term queries (e.g. out-of-scope queries sharing 1 common word)
            if len(query_tokens) >= 4 and len(intersection) <= 1 and heading_boost == 0.0:
                fused_score = (rrf_score * 10.0) + (coverage * 0.20) + (jaccard * 0.15)
            else:
                fused_score = (rrf_score * 10.0) + (coverage * 0.45) + (jaccard * 0.25) + heading_boost

            # Clamp cleanly to [0.0, 0.99] so score_threshold (e.g. 0.20) genuinely filters low-relevance hits
            normalized_score = min(0.99, max(0.0, fused_score))
            scored_candidates.append((normalized_score, chunk))

        # Sort descending by fused score
        scored_candidates.sort(key=lambda x: x[0], reverse=True)

        ranked_list: List[RankedChunk] = [
            cls._to_ranked_chunk(score, chunk)
            for score, chunk in scored_candidates
            if score >= score_threshold
        ]

        final_ranked = ranked_list[:top_n]
        if allow_threshold_fallback and scored_candidates and len(final_ranked) < top_n:
            final_ranked = [
                cls._to_ranked_chunk(score, chunk)
                for score, chunk in scored_candidates[:top_n]
            ]
            logger.info(
                "Scoped rerank returned top %d/%d candidates (passed_threshold=%d, top_n=%d).",
                len(final_ranked),
                len(candidate_chunks),
                len(ranked_list),
                top_n,
            )
        else:
            top_score = scored_candidates[0][0] if scored_candidates else 0.0
            logger.info(
                "Algorithmic RRF reranked %d candidates -> Kept %d chunks "
                "(top_n=%d, threshold=%.2f, max_score=%.4f, query_tokens=%d, 0 MB RAM)",
                len(candidate_chunks),
                len(final_ranked),
                top_n,
                score_threshold,
                top_score,
                len(query_tokens),
            )
        return final_ranked

algorithmic_reranker = AlgorithmicRRFReranker()
