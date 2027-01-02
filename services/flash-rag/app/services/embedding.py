import os
import logging
import time
from typing import List, Dict, Any, Optional
import asyncio
import httpx
from openai import AsyncOpenAI
from fastembed import TextEmbedding
from app.core.config import settings
from app.services.sparse_encoder import fast_sparse_encoder

logger = logging.getLogger(__name__)

class EmbeddingService:
    """
    High-Throughput Dual Embedding Engine:
    - Dense: Gemini Embeddings API (gemini-embedding-001, 768d) / OpenAI / FastEmbed ONNX fallback
    - Sparse: FastBM25SparseEncoder (Sub-millisecond hashing, 0% OOM probability)
    """

    def __init__(self):
        self._openai_client: Optional[AsyncOpenAI] = None
        self._local_dense_model: Optional[TextEmbedding] = None

    async def _get_gemini_embeddings(self, texts: List[str], batch_size: int = 100) -> List[List[float]]:
        model_name = settings.GEMINI_EMBEDDING_MODEL.strip()
        if not model_name.startswith("models/"):
            model_name = f"models/{model_name}"
        base_url = settings.GEMINI_EMBED_API_BASE_URL.rstrip("/")
        url = f"{base_url}/{model_name}:batchEmbedContents"
        headers = {
            "x-goog-api-key": settings.GEMINI_API_KEY.strip(),
            "Content-Type": "application/json",
        }
        all_embeddings: List[List[float]] = []
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, connect=10.0)) as client:
            for start in range(0, len(texts), batch_size):
                chunk = texts[start : start + batch_size]
                payload = {
                    "requests": [
                        {
                            "model": model_name,
                            "content": {"parts": [{"text": text}]},
                            "outputDimensionality": int(settings.GEMINI_EMBEDDING_DIM),
                        }
                        for text in chunk
                    ]
                }
                resp = await client.post(url, headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                embeddings = data.get("embeddings") or []
                if len(embeddings) != len(chunk):
                    raise RuntimeError(
                        f"Gemini embedding count mismatch: expected {len(chunk)}, got {len(embeddings)}"
                    )
                all_embeddings.extend(item["values"] for item in embeddings)
        return all_embeddings

    @property
    def openai_client(self) -> AsyncOpenAI:
        if self._openai_client is None:
            self._openai_client = AsyncOpenAI(api_key=settings.OPENAI_API_KEY)
        return self._openai_client

    @property
    def local_dense_model(self) -> TextEmbedding:
        if self._local_dense_model is None:
            logger.info(f"Loading Dense Embedding Model: {settings.LOCAL_EMBEDDING_MODEL}")
            self._local_dense_model = TextEmbedding(
                model_name=settings.LOCAL_EMBEDDING_MODEL,
                threads=4
            )
        return self._local_dense_model

    def _get_dense_batch(self, texts: List[str], batch_size: int = 32) -> List[List[float]]:
        dense_embs = self.local_dense_model.embed(texts, batch_size=batch_size)
        return [emb.tolist() for emb in dense_embs]

    async def warmup(self) -> None:
        """Pre-loads the local FastEmbed ONNX model off the event loop when in huggingface mode."""
        if settings.EMBEDDING_PROVIDER != "huggingface":
            logger.info(
                "Skipping local dense model warmup (EMBEDDING_PROVIDER=%s).",
                settings.EMBEDDING_PROVIDER,
            )
            return
        t0 = time.perf_counter()
        try:
            await asyncio.to_thread(lambda: self.local_dense_model)
            elapsed_ms = (time.perf_counter() - t0) * 1000
            logger.info(
                "Local dense embedding model '%s' warmed up in %.1f ms.",
                settings.LOCAL_EMBEDDING_MODEL,
                elapsed_ms,
            )
        except Exception as exc:
            logger.warning("Local dense model warmup failed (continuing startup): %s", exc, exc_info=True)

    async def get_dense_embeddings(self, texts: List[str], batch_size: int = 32) -> List[List[float]]:
        if not texts:
            return []

        if settings.EMBEDDING_PROVIDER == "gemini" and settings.GEMINI_API_KEY:
            return await self._get_gemini_embeddings(texts)
        if settings.EMBEDDING_PROVIDER == "openai" and settings.OPENAI_API_KEY:
            response = await self.openai_client.embeddings.create(
                input=texts,
                model=settings.DENSE_EMBEDDING_MODEL
            )
            return [item.embedding for item in response.data]
        else:
            loop = asyncio.get_running_loop()
            return await loop.run_in_executor(None, self._get_dense_batch, texts, batch_size)

    def get_sparse_embeddings(self, texts: List[str]) -> List[Dict[str, Any]]:
        """Ultra-fast Okapi BM25 document sparse hashing (IDF computed live by Qdrant)."""
        return fast_sparse_encoder.encode(texts)

    def get_sparse_query_embeddings(self, texts: List[str]) -> List[Dict[str, Any]]:
        """Ultra-fast Okapi BM25 query sparse hashing (unique terms, no length norm)."""
        return fast_sparse_encoder.encode_queries(texts)

    async def get_sparse_embeddings_async(self, texts: List[str]) -> List[Dict[str, Any]]:
        if not texts:
            return []
        return await asyncio.to_thread(fast_sparse_encoder.encode, texts)

embedding_service = EmbeddingService()
