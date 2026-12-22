import hashlib
import json
from typing import List

import pytest
from fastapi.testclient import TestClient
from qdrant_client import AsyncQdrantClient, models

from app.core.config import settings
from app.db.qdrant import QdrantManager
from app.ingestion.text_parser import TextLayoutParser
from app.rag.generator_node import LLMClientManager
from app.services.embedding import embedding_service
from main import app


def _deterministic_dense(texts: List[str], dim: int = 384) -> List[List[float]]:
    """Deterministic unit-normalized 384-dim dense vectors for offline Qdrant tests."""
    vectors: List[List[float]] = []
    for text in texts:
        vec = [0.0] * dim
        tokens = text.lower().split()
        for tok in tokens:
            digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=4).digest()
            idx = int.from_bytes(digest, "big") % dim
            vec[idx] += 1.0
        norm = sum(v * v for v in vec) ** 0.5 or 1.0
        vectors.append([v / norm for v in vec])
    return vectors


@pytest.fixture
def isolated_rag_env(tmp_path, monkeypatch):
    """Configures isolated local Qdrant storage, test service token, and deterministic dense embeddings."""
    qdrant_dir = tmp_path / "qdrant_test"
    qdrant_dir.mkdir(parents=True, exist_ok=True)

    # Reset singleton client so each test gets a fresh isolated local Qdrant store
    QdrantManager._client = None

    monkeypatch.setattr(settings, "QDRANT_URL", "")
    monkeypatch.setattr(settings, "QDRANT_LOCAL_PATH", str(qdrant_dir))
    monkeypatch.setattr(settings, "QDRANT_COLLECTION_NAME", "test_personal_kb")
    monkeypatch.setattr(settings, "INTERNAL_API_KEY", "test-secret-token-123")
    monkeypatch.setattr(settings, "DEFAULT_KNOWLEDGE_SCOPE", "personal")

    async def fake_dense(texts: List[str], batch_size: int = 32) -> List[List[float]]:
        return _deterministic_dense(texts, dim=settings.LOCAL_EMBEDDING_DIM)

    monkeypatch.setattr(embedding_service, "get_dense_embeddings", fake_dense)

    def fail_if_gemini_called():
        raise AssertionError("Gemini LLM generator must NOT be called during retrieval-only tests!")

    monkeypatch.setattr(LLMClientManager, "get_gemini_client", staticmethod(fail_if_gemini_called))

    with TestClient(app) as client:
        yield client

    QdrantManager._client = None


def test_text_layout_parser_preserves_markdown_headings():
    md = "# Career Profile\nSenior Python Engineer\n\n## Skills\nFastAPI | Qdrant | LangGraph"
    pages = TextLayoutParser.parse_text(md)
    assert len(pages) == 2
    assert pages[0].blocks[0]["is_header"] is True
    assert pages[0].blocks[0]["text"] == "Career Profile"
    assert pages[1].blocks[0]["text"] == "Skills"
    assert pages[1].has_tables is True


def test_txt_and_md_ingestion_duplicate_and_listing(isolated_rag_env: TestClient):
    client = isolated_rag_env
    headers = {"X-Service-Token": "test-secret-token-123"}

    profile_md = (
        "# Personal Profile\n"
        "I am a backend AI engineer focused on Python, FastAPI, Qdrant, and agentic workflows.\n\n"
        "## Career Objectives\n"
        "Build reliable production RAG and personal AI operating systems."
    ).encode("utf-8")

    # 1. Upload Markdown with category=profile
    res1 = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "profile", "source_urls": "https://example.com/profile"},
        files={"file": ("my_profile.md", profile_md, "text/markdown")},
    )
    assert res1.status_code == 200, res1.text
    body1 = res1.json()
    assert body1["status"] == "success"
    assert body1["is_duplicate"] is False
    assert body1["category"] == "profile"
    assert body1["knowledge_scope"] == "personal"
    assert body1["version"] == 1
    assert body1["total_chunks"] >= 2
    doc_id = body1["document_id"]

    # 2. Duplicate upload detected via SHA-256
    res_dup = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "profile"},
        files={"file": ("my_profile.md", profile_md, "text/markdown")},
    )
    assert res_dup.status_code == 200
    dup_body = res_dup.json()
    assert dup_body["status"] == "duplicate"
    assert dup_body["is_duplicate"] is True
    assert dup_body["document_id"] == doc_id

    # 3. Upload plain TXT with category=skills
    skills_txt = b"Core technical skills: Python, FastAPI, SQLite, Docker, PyMuPDF, and hybrid search."
    res_txt = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "skills"},
        files={"file": ("skills.txt", skills_txt, "text/plain")},
    )
    assert res_txt.status_code == 200
    assert res_txt.json()["category"] == "skills"

    # 4. List all and filter by category
    list_all = client.get("/api/documents", headers=headers)
    assert list_all.status_code == 200
    assert len(list_all.json()) == 2

    list_skills = client.get("/api/documents?category=skills", headers=headers)
    assert list_skills.status_code == 200
    skills_docs = list_skills.json()
    assert len(skills_docs) == 1
    assert skills_docs[0]["filename"] == "skills.txt"

    # 5. Get document detail
    detail = client.get(f"/api/documents/{doc_id}", headers=headers)
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["document_id"] == doc_id
    assert detail_body["version"] == 1
    assert "Personal Profile" in detail_body["content"]
    assert detail_body["source_urls"] == ["https://example.com/profile"]


def test_versioned_update_excludes_stale_chunks_and_supports_deletion(isolated_rag_env: TestClient):
    client = isolated_rag_env
    headers = {"X-Service-Token": "test-secret-token-123"}

    v1_md = b"# Skills\nLegacy stack: Flask and Elasticsearch keyword search."
    up_res = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "skills"},
        files={"file": ("skills.md", v1_md, "text/markdown")},
    )
    assert up_res.status_code == 200
    doc_id = up_res.json()["document_id"]

    # Unchanged PUT returns status='unchanged'
    unchanged_res = client.put(
        f"/api/documents/{doc_id}",
        headers=headers,
        json={"content": v1_md.decode("utf-8"), "filename": "skills.md", "category": "skills"},
    )
    assert unchanged_res.status_code == 200
    assert unchanged_res.json()["status"] == "unchanged"
    assert unchanged_res.json()["version"] == 1

    # Update to v2
    v2_md = "# Skills\nCurrent stack: FastAPI, Qdrant hybrid retrieval, and LangGraph orchestration."
    upd_res = client.put(
        f"/api/documents/{doc_id}",
        headers=headers,
        json={"content": v2_md, "filename": "skills.md", "category": "skills"},
    )
    assert upd_res.status_code == 200, upd_res.text
    upd_body = upd_res.json()
    assert upd_body["status"] == "updated"
    assert upd_body["document_id"] == doc_id
    assert upd_body["version"] == 2

    # Stale v1 term ("Flask Elasticsearch") must NOT appear; v2 term ("LangGraph") MUST appear
    ret_stale = client.post(
        "/api/rag/retrieve",
        headers=headers,
        json={"query": "Flask Elasticsearch legacy", "filters": {"document_ids": [doc_id]}},
    )
    assert ret_stale.status_code == 200
    for chunk in ret_stale.json()["chunks"]:
        assert "Flask" not in chunk["text"]
        assert chunk["version"] == 2

    ret_v2 = client.post(
        "/api/rag/retrieve",
        headers=headers,
        json={"query": "FastAPI Qdrant LangGraph stack", "filters": {"document_ids": [doc_id]}},
    )
    assert ret_v2.status_code == 200
    v2_chunks = ret_v2.json()["chunks"]
    assert len(v2_chunks) == 1
    assert "LangGraph" in v2_chunks[0]["text"]
    assert v2_chunks[0]["version"] == 2

    # Delete document and verify 404 + empty retrieval
    del_res = client.delete(f"/api/documents/{doc_id}", headers=headers)
    assert del_res.status_code == 200
    assert del_res.json()["status"] == "deleted"
    assert del_res.json()["deleted_chunks"] == 1

    assert client.get(f"/api/documents/{doc_id}", headers=headers).status_code == 404
    ret_after_del = client.post(
        "/api/rag/retrieve",
        headers=headers,
        json={"query": "LangGraph", "filters": {"document_ids": [doc_id]}},
    )
    assert ret_after_del.status_code == 200
    assert ret_after_del.json()["chunks"] == []


def test_staged_update_rollback_preserves_previous_active_version(isolated_rag_env: TestClient, monkeypatch):
    client = isolated_rag_env
    headers = {"X-Service-Token": "test-secret-token-123"}

    v1_md = b"# Projects\nProject Alpha uses Python and SQLite for local persistence."
    up_res = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "projects"},
        files={"file": ("projects.md", v1_md, "text/markdown")},
    )
    doc_id = up_res.json()["document_id"]

    # Simulate failure during activation count verification
    async def fail_verify_count(document_id: str, version: int, is_active=None) -> int:
        return 0

    monkeypatch.setattr(QdrantManager, "count_document_version_points", fail_verify_count)

    upd_res = client.put(
        f"/api/documents/{doc_id}",
        headers=headers,
        json={"content": "# Projects\nBroken v2 replacement that must roll back."},
    )
    assert upd_res.status_code == 500

    # Verify v1 is still active and retrievable, and broken v2 is absent
    detail = client.get(f"/api/documents/{doc_id}", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["version"] == 1
    assert "Project Alpha" in detail.json()["content"]

    ret_res = client.post(
        "/api/rag/retrieve",
        headers=headers,
        json={"query": "Project Alpha SQLite"},
    )
    assert ret_res.status_code == 200
    chunks = ret_res.json()["chunks"]
    assert len(chunks) == 1
    assert chunks[0]["version"] == 1
    assert "Broken v2" not in chunks[0]["text"]


def test_retrieve_category_filtering_citations_and_auth_enforcement(isolated_rag_env: TestClient, monkeypatch):
    client = isolated_rag_env
    headers = {"X-Service-Token": "test-secret-token-123"}

    # Upload 2 documents in different categories
    client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "skills"},
        files={"file": ("skills.md", b"# Core Skills\nVector databases Qdrant and BGE embeddings.", "text/markdown")},
    )
    client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "projects"},
        files={"file": ("projects.md", b"# Portfolio\nBuilt Qdrant voice assistant integration.", "text/markdown")},
    )

    # Category filter restricts results to 'skills' only
    res_cat = client.post(
        "/api/rag/retrieve",
        headers=headers,
        json={
            "query": "Qdrant",
            "filters": {"categories": ["skills"]},
            "top_n": 5,
        },
    )
    assert res_cat.status_code == 200
    body = res_cat.json()
    assert body["knowledge_scope"] == "personal"
    assert len(body["chunks"]) == 1
    assert body["chunks"][0]["category"] == "skills"
    assert body["chunks"][0]["filename"] == "skills.md"
    assert len(body["citations"]) == 1
    assert body["citations"][0]["filename"] == "skills.md"
    assert body["timings_ms"]["total_ms"] >= 0

    # Caller-supplied mismatched knowledge_scope must be rejected with 403
    res_scope_override = client.post(
        "/api/rag/retrieve",
        headers=headers,
        json={"query": "Qdrant", "filters": {"knowledge_scope": "other_tenant"}},
    )
    assert res_scope_override.status_code == 403

    # Missing token -> 401
    assert client.post("/api/rag/retrieve", json={"query": "Qdrant"}).status_code == 401

    # Invalid token -> 403
    assert (
        client.post(
            "/api/rag/retrieve",
            headers={"X-Service-Token": "wrong-token"},
            json={"query": "Qdrant"},
        ).status_code
        == 403
    )

    # Server key unconfigured -> fail closed with 401
    monkeypatch.setattr(settings, "INTERNAL_API_KEY", "")
    assert client.post("/api/rag/retrieve", headers=headers, json={"query": "Qdrant"}).status_code == 401


def test_oversized_and_invalid_text_uploads(isolated_rag_env: TestClient, monkeypatch):
    client = isolated_rag_env
    from app.api import documents as docs_api
    headers = {"X-Service-Token": "test-secret-token-123"}

    # Invalid file extension
    bad_ext = client.post(
        "/api/documents/upload",
        headers=headers,
        files={"file": ("malware.exe", b"MZbinary", "application/octet-stream")},
    )
    assert bad_ext.status_code == 400

    # Empty text file
    empty_txt = client.post(
        "/api/documents/upload",
        headers=headers,
        files={"file": ("empty.md", b"   \n  ", "text/markdown")},
    )
    assert empty_txt.status_code == 400

    # Oversized upload -> 413
    monkeypatch.setattr(docs_api.settings, "MAX_UPLOAD_SIZE_MB", 1)
    big_md = b"# Big\n" + (b"x" * (1024 * 1024 + 64))
    oversized = client.post(
        "/api/documents/upload",
        headers=headers,
        files={"file": ("big.md", big_md, "text/markdown")},
    )
    assert oversized.status_code == 413


def test_document_write_auth_and_conflict_guard(isolated_rag_env: TestClient):
    """Verify REQUIRE_AUTH_FOR_DOCUMENT_WRITES=true and 409 document_id_hash_conflict."""
    client = isolated_rag_env
    headers = {"X-Service-Token": "test-secret-token-123"}
    bad_headers = {"X-Service-Token": "invalid"}

    # Unauthenticated writes/deletes must be rejected
    assert (
        client.post(
            "/api/documents/upload",
            files={"file": ("a.md", b"# Doc A\nHello world content here.", "text/markdown")},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/documents/upload",
            headers=bad_headers,
            files={"file": ("a.md", b"# Doc A\nHello world content here.", "text/markdown")},
        ).status_code
        == 403
    )
    assert client.put("/api/documents/doc-1", json={"content": "# Updated content here"}).status_code == 401
    assert client.delete("/api/documents/doc-1", headers=bad_headers).status_code == 403

    # Stable document_id with same content -> 200 duplicate; different content -> 409 conflict
    stable_id = "stable-doc-id-123"
    r1 = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "research", "document_id": stable_id},
        files={"file": ("res.md", b"# Report\nOriginal approved research content.", "text/markdown")},
    )
    assert r1.status_code == 200
    assert r1.json()["document_id"] == stable_id

    r_same = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "research", "document_id": stable_id},
        files={"file": ("res.md", b"# Report\nOriginal approved research content.", "text/markdown")},
    )
    assert r_same.status_code == 200
    assert r_same.json()["status"] == "duplicate"

    r_conflict = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "research", "document_id": stable_id},
        files={"file": ("res.md", b"# Report\nCompletely different modified content.", "text/markdown")},
    )
    assert r_conflict.status_code == 409
    assert r_conflict.json()["code"] == "document_id_hash_conflict"
    assert r_conflict.json()["document_id"] == stable_id


def test_rag_stream_removed_and_inactive_points_excluded(isolated_rag_env: TestClient):
    """
    Verify standalone POST /api/rag/stream returns 404 while active personal-scoped points
    are retrieved via POST /api/rag/retrieve and is_active=False points are excluded.
    """
    import asyncio

    assert (
        isolated_rag_env.post(
            "/api/rag/stream",
            json={"query": "hello", "chat_history": [], "selected_documents": []},
        ).status_code
        == 404
    )

    async def _seed_active_and_inactive():
        client = await QdrantManager.get_client()
        active_text = "Active PDF specification: transformer attention uses scaled dot product."
        inactive_text = "Superseded stale draft: transformer attention uses deprecated kernel."
        vecs = _deterministic_dense([active_text, inactive_text], dim=settings.LOCAL_EMBEDDING_DIM)
        from app.services.sparse_encoder import fast_sparse_encoder

        sparse = fast_sparse_encoder.encode([active_text, inactive_text])
        await client.upsert(
            collection_name=settings.QDRANT_COLLECTION_NAME,
            points=[
                models.PointStruct(
                    id="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
                    vector={
                        "dense": vecs[0],
                        "sparse": models.SparseVector(indices=sparse[0]["indices"], values=sparse[0]["values"]),
                    },
                    payload={
                        "text": active_text,
                        "metadata": {
                            "document_id": "active-pdf-1",
                            "filename": "active_architecture.pdf",
                            "file_hash": "activehash",
                            "page_number": 3,
                            "chunk_index": 0,
                            "section_header": "Attention",
                            "knowledge_scope": "personal",
                            "category": "research",
                            "version": 1,
                            "is_active": True,
                        },
                    },
                ),
                models.PointStruct(
                    id="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
                    vector={
                        "dense": vecs[1],
                        "sparse": models.SparseVector(indices=sparse[1]["indices"], values=sparse[1]["values"]),
                    },
                    payload={
                        "text": inactive_text,
                        "metadata": {
                            "document_id": "inactive-doc-1",
                            "filename": "stale_draft.md",
                            "file_hash": "stalehash",
                            "page_number": 1,
                            "chunk_index": 0,
                            "knowledge_scope": "personal",
                            "category": "research",
                            "version": 1,
                            "is_active": False,
                        },
                    },
                ),
            ],
            wait=True,
        )

    asyncio.run(_seed_active_and_inactive())

    res = isolated_rag_env.post(
        "/api/rag/retrieve",
        headers={"X-Service-Token": "test-secret-token-123"},
        json={"query": "transformer attention scaled dot product"},
    )
    assert res.status_code == 200
    cited_docs = [c["document_id"] for c in res.json()["chunks"]]
    assert "active-pdf-1" in cited_docs
    assert "inactive-doc-1" not in cited_docs


def test_list_documents_filters_by_file_hash_and_duplicate_returns_actual_metadata(isolated_rag_env: TestClient):
    client = isolated_rag_env
    headers = {"X-Service-Token": "test-secret-token-123"}
    body = b"# Canonical Note\nExact markdown payload for deduplication verification."

    up = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "research"},
        files={"file": ("canonical_note.md", body, "text/markdown")},
    )
    assert up.status_code == 200, up.text
    orig_id = up.json()["document_id"]
    orig_hash = up.json()["file_hash"]

    # Update to v2 with a different content, then upload another v2 duplicate check
    v2_body = "# Canonical Note v2\nUpdated deterministic payload for hash lookup verification."
    upd = client.put(
        f"/api/documents/{orig_id}",
        headers=headers,
        json={"content": v2_body, "filename": "canonical_note.md", "category": "research"},
    )
    assert upd.status_code == 200, upd.text
    v2_hash = upd.json()["file_hash"]
    assert upd.json()["version"] == 2

    # Upload identical content under a DIFFERENT requested document_id -> returns orig_id + version 2
    dup = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "research", "document_id": "different-requested-id"},
        files={"file": ("new_alias.md", v2_body.encode("utf-8"), "text/markdown")},
    )
    assert dup.status_code == 200, dup.text
    dup_json = dup.json()
    assert dup_json["status"] == "duplicate"
    assert dup_json["is_duplicate"] is True
    assert dup_json["document_id"] == orig_id
    assert dup_json["version"] == 2
    assert dup_json["filename"] == "canonical_note.md"

    # Query ?file_hash=... matches v2_hash and excludes non-matching hashes
    by_hash = client.get("/api/documents", params={"file_hash": v2_hash}, headers=headers)
    assert by_hash.status_code == 200
    assert len(by_hash.json()) == 1
    assert by_hash.json()[0]["document_id"] == orig_id

    no_match = client.get("/api/documents", params={"file_hash": orig_hash}, headers=headers)
    assert no_match.status_code == 200
    assert no_match.json() == []

    # Document read endpoints enforce X-Service-Token
    assert client.get("/api/documents").status_code == 401
    assert client.get(f"/api/documents/{orig_id}").status_code == 401
    assert client.get("/api/documents", headers={"X-Service-Token": "invalid"}).status_code == 403
    assert client.get(f"/api/documents/{orig_id}", headers={"X-Service-Token": "invalid"}).status_code == 403


def test_deterministic_uuid5_point_ids_and_version_seed_isolation(isolated_rag_env: TestClient):
    import asyncio
    import uuid

    client = isolated_rag_env
    headers = {"X-Service-Token": "test-secret-token-123"}
    raw_bytes = b"# Architecture\nDeterministic UUID5 point identity verification content."

    up = client.post(
        "/api/documents/upload",
        headers=headers,
        data={"category": "research"},
        files={"file": ("arch.md", raw_bytes, "text/markdown")},
    )
    assert up.status_code == 200, up.text
    doc_id = up.json()["document_id"]
    file_hash = up.json()["file_hash"]

    async def _fetch_points():
        return await QdrantManager.get_document_points(document_id=doc_id, active_only=True)

    v1_points = asyncio.run(_fetch_points())
    assert len(v1_points) == 1
    expected_v1_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_id}:v1:{file_hash}:0"))
    assert str(v1_points[0].id) == expected_v1_id

    # Metadata-only update keeps the same file_hash; version in seed prevents staging collision
    upd = client.put(
        f"/api/documents/{doc_id}",
        headers=headers,
        json={"content": raw_bytes.decode("utf-8"), "filename": "arch_v2.md", "category": "projects"},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["version"] == 2

    v2_points = asyncio.run(_fetch_points())
    assert len(v2_points) == 1
    expected_v2_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{doc_id}:v2:{file_hash}:0"))
    assert str(v2_points[0].id) == expected_v2_id
    assert expected_v2_id != expected_v1_id


def test_pdf_wait_true_and_multibatch_rollback_on_failure(isolated_rag_env: TestClient, monkeypatch):
    import asyncio
    from app.ingestion import pipeline as pipeline_mod
    from app.ingestion.layout_parser import ParsedPage

    client = isolated_rag_env
    inst = pipeline_mod.ingestion_pipeline

    monkeypatch.setattr(pipeline_mod, "validate_pdf_file", lambda *args, **kwargs: (True, "ok"))
    monkeypatch.setattr(
        inst.layout_parser,
        "parse_pdf",
        lambda _bytes: [
            ParsedPage(
                page_number=1,
                text="Chunk body " * 20,
                blocks=[{"text": "Chunk body " * 20, "is_header": False}],
                has_images=False,
                has_tables=False,
            )
        ],
    )

    # 1. Verify ingest_pdf upserts with wait=True
    q_client = asyncio.run(QdrantManager.get_client())
    orig_upsert = q_client.upsert
    recorded_waits = []

    async def spy_upsert(*args, **kwargs):
        recorded_waits.append(kwargs.get("wait"))
        return await orig_upsert(*args, **kwargs)

    monkeypatch.setattr(q_client, "upsert", spy_upsert)

    res_ok = asyncio.run(
        inst.ingest_pdf(
            filename="sample.pdf",
            content_type="application/pdf",
            file_bytes=b"%PDF-1.4\nsample-ok",
        )
    )
    assert res_ok.status == "success"
    assert recorded_waits and all(w is True for w in recorded_waits)

    # 2. Simulate >256 chunks (2 batches): batch 1 commits, batch 2 fails -> rollback removes batch 1
    orig_chunk_doc = inst.chunker.chunk_document

    def many_chunks(*args, **kwargs):
        base = orig_chunk_doc(*args, **kwargs)[0]
        from app.models.document import ChunkPayload

        out = []
        for idx in range(260):
            meta = base.metadata.model_copy(update={"chunk_index": idx})
            out.append(ChunkPayload(text=f"Chunk {idx}: {base.text}", metadata=meta))
        return out

    monkeypatch.setattr(inst.chunker, "chunk_document", many_chunks)

    call_count = {"n": 0}

    async def fail_second_batch(*args, **kwargs):
        call_count["n"] += 1
        if call_count["n"] == 2:
            raise RuntimeError("Simulated batch 2 Qdrant failure")
        return await orig_upsert(*args, **kwargs)

    monkeypatch.setattr(q_client, "upsert", fail_second_batch)

    fail_pdf_doc_id = "pdf-rollback-doc-1"
    with pytest.raises(RuntimeError, match="Simulated batch 2 Qdrant failure"):
        asyncio.run(
            inst.ingest_pdf(
                filename="big.pdf",
                content_type="application/pdf",
                file_bytes=b"%PDF-1.4\nbig-doc",
                document_id=fail_pdf_doc_id,
            )
        )

    assert call_count["n"] == 2
    remaining_pdf = asyncio.run(QdrantManager.get_document_points(fail_pdf_doc_id, active_only=False))
    assert remaining_pdf == []

    # 3. Same multi-batch rollback verification for ingest_text
    call_count["n"] = 0
    fail_text_doc_id = "txt-rollback-doc-1"
    with pytest.raises(RuntimeError, match="Simulated batch 2 Qdrant failure"):
        asyncio.run(
            inst.ingest_text(
                filename="big.md",
                content_type="text/markdown",
                file_bytes=b"# Big\nMulti-batch rollback test document payload.",
                document_id=fail_text_doc_id,
            )
        )

    assert call_count["n"] == 2
    remaining_txt = asyncio.run(QdrantManager.get_document_points(fail_text_doc_id, active_only=False))
    assert remaining_txt == []


def test_ingest_pdf_offloads_parse_pdf_via_to_thread(isolated_rag_env: TestClient, monkeypatch):
    import asyncio
    from app.ingestion import pipeline as pipeline_mod
    from app.ingestion.layout_parser import ParsedPage

    inst = pipeline_mod.ingestion_pipeline
    monkeypatch.setattr(pipeline_mod, "validate_pdf_file", lambda *args, **kwargs: (True, "ok"))

    def fake_parse_pdf(_bytes):
        return [
            ParsedPage(
                page_number=1,
                text="Offloaded PDF parser content for event loop safety.",
                blocks=[{"text": "Offloaded PDF parser content", "is_header": False}],
                has_images=False,
                has_tables=False,
            )
        ]

    monkeypatch.setattr(inst.layout_parser, "parse_pdf", fake_parse_pdf)

    offloaded_funcs = []
    orig_to_thread = asyncio.to_thread

    async def spy_to_thread(func, /, *args, **kwargs):
        offloaded_funcs.append(func)
        return await orig_to_thread(func, *args, **kwargs)

    monkeypatch.setattr(pipeline_mod.asyncio, "to_thread", spy_to_thread)

    res = asyncio.run(
        inst.ingest_pdf(
            filename="offloaded.pdf",
            content_type="application/pdf",
            file_bytes=b"%PDF-1.4\noffloaded-parse-test",
        )
    )
    assert res.status == "success"
    assert fake_parse_pdf in offloaded_funcs


def test_json_update_on_pdf_record_and_ingest_pdf_duplicate_metadata(isolated_rag_env: TestClient, monkeypatch):
    import asyncio
    from app.ingestion import pipeline as pipeline_mod
    from app.ingestion.layout_parser import ParsedPage
    from app.models.document import DocumentCategory

    client = isolated_rag_env
    headers = {"X-Service-Token": "test-secret-token-123"}
    inst = pipeline_mod.ingestion_pipeline

    monkeypatch.setattr(pipeline_mod, "validate_pdf_file", lambda *args, **kwargs: (True, "ok"))
    monkeypatch.setattr(
        inst.layout_parser,
        "parse_pdf",
        lambda _bytes: [
            ParsedPage(
                page_number=1,
                text="Initial PDF resume text for update and duplicate verification.",
                blocks=[{"text": "Initial PDF resume text", "is_header": False}],
                has_images=False,
                has_tables=False,
            )
        ],
    )

    # 1. Ingest a .pdf document under category='resume'
    pdf_bytes = b"%PDF-1.4\nresume-binary-v1"
    pdf_res = asyncio.run(
        inst.ingest_pdf(
            filename="resume.pdf",
            content_type="application/pdf",
            file_bytes=pdf_bytes,
            category=DocumentCategory.RESUME,
        )
    )
    assert pdf_res.status == "success"
    assert pdf_res.filename == "resume.pdf"
    assert pdf_res.version == 1
    pdf_doc_id = pdf_res.document_id

    # 2. JSON PUT update on the .pdf record (both without filename and with .pdf filename) succeeds
    upd1 = client.put(
        f"/api/documents/{pdf_doc_id}",
        headers=headers,
        json={"content": "# Resume\nUpdated text from JSON editor.", "category": "resume"},
    )
    assert upd1.status_code == 200, upd1.text
    assert upd1.json()["version"] == 2
    assert upd1.json()["filename"] == "resume.md"

    upd2 = client.put(
        f"/api/documents/{pdf_doc_id}",
        headers=headers,
        json={"content": "# Resume\nUpdated again keeping pdf suffix.", "filename": "resume.pdf", "category": "projects"},
    )
    assert upd2.status_code == 200, upd2.text
    assert upd2.json()["version"] == 3
    assert upd2.json()["filename"] == "resume.md"
    assert upd2.json()["category"] == "projects"

    # 3. Duplicate ingest_pdf returns stored version, filename, and category instead of hardcoded defaults
    monkeypatch.setattr(
        pipeline_mod.QdrantManager,
        "check_hash_exists",
        classmethod(lambda cls, h, knowledge_scope=None: asyncio.sleep(0, result=pdf_doc_id)),
    )
    dup_res = asyncio.run(
        inst.ingest_pdf(
            filename="reupload.pdf",
            content_type="application/pdf",
            file_bytes=b"%PDF-1.4\nany-duplicate-bytes",
            category=DocumentCategory.GENERAL,
        )
    )
    assert dup_res.status == "duplicate"
    assert dup_res.is_duplicate is True
    assert dup_res.document_id == pdf_doc_id
    assert dup_res.version == 3
    assert dup_res.category == DocumentCategory.PROJECTS
    assert dup_res.filename == "resume.md"


