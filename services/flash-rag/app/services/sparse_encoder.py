import logging
from typing import Any, Dict, List, Optional
from fastembed import SparseTextEmbedding

logger = logging.getLogger(__name__)

BM25_MODEL_NAME = "Qdrant/bm25"


class FastBM25SparseEncoder:
    """
    Wrapper around Qdrant's official native BM25 encoder (`fastembed.SparseTextEmbedding("Qdrant/bm25")`).
    Handles stemming, stopword filtering, and BM25 TF + length normalization via the library,
    paired with Qdrant's server-side `Modifier.IDF` for live corpus IDF.
    """

    def __init__(self, model_name: str = BM25_MODEL_NAME):
        self.model_name = model_name
        self._model: Optional[SparseTextEmbedding] = None

    @property
    def model(self) -> SparseTextEmbedding:
        if self._model is None:
            logger.info("Loading Qdrant native BM25 sparse encoder: %s", self.model_name)
            self._model = SparseTextEmbedding(model_name=self.model_name)
        return self._model

    @staticmethod
    def _to_qdrant_dict(sparse_embedding: Any) -> Dict[str, Any]:
        return {
            "indices": [int(i) for i in sparse_embedding.indices.tolist()],
            "values": [float(v) for v in sparse_embedding.values.tolist()],
        }

    def encode(self, texts: List[str]) -> List[Dict[str, Any]]:
        """Encodes document chunks using Qdrant/bm25 (`embed`)."""
        if not texts:
            return []
        return [self._to_qdrant_dict(emb) for emb in self.model.embed(texts)]

    def encode_queries(self, texts: List[str]) -> List[Dict[str, Any]]:
        """Encodes search queries using Qdrant/bm25 (`query_embed`)."""
        if not texts:
            return []
        return [self._to_qdrant_dict(emb) for emb in self.model.query_embed(texts)]


fast_sparse_encoder = FastBM25SparseEncoder()
