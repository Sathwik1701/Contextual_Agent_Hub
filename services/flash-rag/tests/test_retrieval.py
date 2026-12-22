import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from qdrant_client import models

from app.core import auth as auth_mod
from app.db.qdrant import QdrantManager
from app.models.intent import ContentTypeFilter, RetrievalFilters
from app.rag.retrieval_node import HybridRetriever, VectorStoreError, build_qdrant_filter
from app.services.embedding import embedding_service
from main import app

def test_build_qdrant_filter_with_doc_ids():
    filters = RetrievalFilters(
        document_ids=["doc_1", "doc_2"],
        content_type=ContentTypeFilter.TABLE
    )
    q_filter = build_qdrant_filter(filters)
    assert q_filter is not None
    assert len(q_filter.must) == 2
    assert isinstance(q_filter.must[0], models.FieldCondition)
    assert q_filter.must[0].key == "metadata.document_id"
    assert q_filter.must[1].key == "metadata.has_table"

def test_build_qdrant_filter_empty():
    filters = RetrievalFilters(
        document_ids=[],
        content_type=ContentTypeFilter.ANY
    )
    q_filter = build_qdrant_filter(filters)
    assert q_filter is None


def test_hybrid_retriever_propagates_qdrant_exception(monkeypatch):
    class FailingQdrantClient:
        async def query_points(self, **kwargs):
            raise RuntimeError("Qdrant connection refused")

    async def fake_get_client():
        return FailingQdrantClient()

    async def fake_dense(texts, batch_size=32):
        return [[0.1, 0.2, 0.3] for _ in texts]

    def fake_sparse(texts):
        return [{"indices": [1, 2], "values": [0.5, 0.5]} for _ in texts]

    monkeypatch.setattr(QdrantManager, "get_client", fake_get_client)
    monkeypatch.setattr(embedding_service, "get_dense_embeddings", fake_dense)
    monkeypatch.setattr(embedding_service, "get_sparse_embeddings", fake_sparse)

    with pytest.raises(VectorStoreError, match="Qdrant connection refused"):
        asyncio.run(HybridRetriever.retrieve("What is my architecture?"))


def test_hybrid_retriever_sparse_failure_falls_back_to_dense(monkeypatch):
    calls = []

    class DenseOnlyClient:
        async def query_points(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                points=[
                    SimpleNamespace(
                        id="point-1",
                        score=0.91,
                        payload={
                            "text": "Dense fallback chunk text",
                            "metadata": {
                                "document_id": "doc-1",
                                "page_number": 1,
                                "chunk_index": 0,
                            },
                        },
                    )
                ]
            )

    async def fake_get_client():
        return DenseOnlyClient()

    async def fake_dense(texts, batch_size=32):
        return [[0.1, 0.2, 0.3] for _ in texts]

    def failing_sparse(texts):
        raise RuntimeError("Sparse encoder unavailable")

    monkeypatch.setattr(QdrantManager, "get_client", fake_get_client)
    monkeypatch.setattr(embedding_service, "get_dense_embeddings", fake_dense)
    monkeypatch.setattr(embedding_service, "get_sparse_embeddings", failing_sparse)

    chunks = asyncio.run(HybridRetriever.retrieve("fallback query"))
    assert len(chunks) == 1
    assert chunks[0].chunk_id == "point-1"
    assert calls[0]["using"] == "dense"


def test_retrieve_endpoint_returns_503_on_qdrant_failure(monkeypatch):
    class FailingQdrantClient:
        async def query_points(self, **kwargs):
            raise RuntimeError("Qdrant timeout")

    async def fake_get_client():
        return FailingQdrantClient()

    async def fake_dense(texts, batch_size=32):
        return [[0.1, 0.2, 0.3] for _ in texts]

    def fake_sparse(texts):
        return [{"indices": [1], "values": [1.0]} for _ in texts]

    monkeypatch.setattr(QdrantManager, "get_client", fake_get_client)
    monkeypatch.setattr(embedding_service, "get_dense_embeddings", fake_dense)
    monkeypatch.setattr(embedding_service, "get_sparse_embeddings", fake_sparse)
    monkeypatch.setattr(auth_mod.settings, "INTERNAL_API_KEY", "retrieval-test-token")

    client = TestClient(app)
    res = client.post(
        "/api/rag/retrieve",
        headers={"X-Service-Token": "retrieval-test-token"},
        json={"query": "anything"},
    )
    assert res.status_code == 503
    assert res.json()["detail"] == "Vector store unavailable"
