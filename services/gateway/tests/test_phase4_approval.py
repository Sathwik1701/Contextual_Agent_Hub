import hashlib
import importlib.util
import json
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

GATEWAY_ROOT = Path(__file__).resolve().parent.parent
RAG_BACKEND_ROOT = GATEWAY_ROOT.parent / "flash-rag"

if str(GATEWAY_ROOT) not in sys.path:
    sys.path.insert(0, str(GATEWAY_ROOT))

from backend.auth import AuthenticatedUser, get_current_user  # noqa: E402
from backend.config import settings as cf_settings  # noqa: E402
from backend.database import Base, attach_sqlite_pragmas, ensure_schema_migrations  # noqa: E402
from backend.main import app as cf_app  # noqa: E402
from backend.models import Message, ResearchDraft, Session as ChatSession  # noqa: E402
from backend.services.flash_rag_client import FlashRAGClient  # noqa: E402


def _load_flash_rag_app(tmp_qdrant_dir: Path, monkeypatch):
    """Loads the real Flash RAG FastAPI app wired to an isolated Qdrant directory."""
    if str(RAG_BACKEND_ROOT) not in sys.path:
        sys.path.append(str(RAG_BACKEND_ROOT))

    from app.core.config import settings as rag_settings
    from app.db.qdrant import QdrantManager
    from app.services.embedding import embedding_service

    QdrantManager._client = None
    monkeypatch.setattr(rag_settings, "QDRANT_URL", "")
    monkeypatch.setattr(rag_settings, "QDRANT_LOCAL_PATH", str(tmp_qdrant_dir))
    monkeypatch.setattr(rag_settings, "QDRANT_COLLECTION_NAME", "phase4_approval_kb")
    monkeypatch.setattr(rag_settings, "INTERNAL_API_KEY", "phase4-shared-secret")
    monkeypatch.setattr(rag_settings, "REQUIRE_AUTH_FOR_DOCUMENT_WRITES", True)
    monkeypatch.setattr(rag_settings, "DEFAULT_KNOWLEDGE_SCOPE", "personal")

    def _det_dense(texts: List[str], dim: int = 384) -> List[List[float]]:
        vecs: List[List[float]] = []
        for text_item in texts:
            vec = [0.0] * dim
            for tok in text_item.lower().split():
                d = hashlib.blake2b(tok.encode("utf-8"), digest_size=4).digest()
                vec[int.from_bytes(d, "big") % dim] += 1.0
            norm = sum(v * v for v in vec) ** 0.5 or 1.0
            vecs.append([v / norm for v in vec])
        return vecs

    async def fake_dense(texts: List[str], batch_size: int = 32) -> List[List[float]]:
        return _det_dense(texts, dim=rag_settings.LOCAL_EMBEDDING_DIM)

    monkeypatch.setattr(embedding_service, "get_dense_embeddings", fake_dense)

    spec = importlib.util.spec_from_file_location("flash_rag_phase4_main", RAG_BACKEND_ROOT / "main.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod.app, QdrantManager


@pytest.fixture
def phase4_env(tmp_path, monkeypatch):
    """Isolated SQLite + live Flash RAG ASGI app + isolated Qdrant storage."""
    import backend.database as db_mod
    import backend.orchestration.nodes as nodes_mod
    import backend.orchestration.research_nodes as rnodes_mod
    import backend.routers.chat as chat_mod
    import backend.routers.sessions as sess_mod

    test_db_path = tmp_path / "phase4_test.db"
    test_engine = create_engine(f"sqlite:///{test_db_path}", connect_args={"check_same_thread": False})
    attach_sqlite_pragmas(test_engine)
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)
    ensure_schema_migrations(test_engine)

    def override_get_db():
        db = TestSessionLocal()
        try:
            yield db
        finally:
            db.close()

    monkeypatch.setattr(db_mod, "engine", test_engine)
    monkeypatch.setattr(db_mod, "SessionLocal", TestSessionLocal)
    cf_app.dependency_overrides[db_mod.get_db] = override_get_db
    cf_app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        user_id="00000000-0000-0000-0000-000000000001",
        access_token="test-token",
    )

    monkeypatch.setattr(cf_settings, "USE_SUPABASE_DB", False)
    monkeypatch.setattr(cf_settings, "MOCK_MODE", True)
    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(cf_settings, "SEARCH_PROVIDER", "mock")
    monkeypatch.setattr(cf_settings, "FLASH_RAG_BASE_URL", "http://flash-rag.local")
    monkeypatch.setattr(cf_settings, "FLASH_RAG_API_KEY", "phase4-shared-secret")
    monkeypatch.setattr(cf_settings, "RESEARCH_RATE_LIMIT_PER_SESSION", 10)

    rag_dir = tmp_path / "qdrant_phase4"
    rag_dir.mkdir(parents=True, exist_ok=True)
    flash_rag_app, QdrantManager = _load_flash_rag_app(rag_dir, monkeypatch)

    with TestClient(flash_rag_app) as rag_client:
        asgi_transport = httpx.ASGITransport(app=flash_rag_app)
        FlashRAGClient._client = httpx.AsyncClient(
            transport=asgi_transport,
            base_url="http://flash-rag.local",
        )
        with TestClient(cf_app) as cf_client:
            yield {
                "cf_client": cf_client,
                "rag_client": rag_client,
                "flash_rag_app": flash_rag_app,
                "SessionLocal": TestSessionLocal,
                "monkeypatch": monkeypatch,
                "QdrantManager": QdrantManager,
            }

    cf_app.dependency_overrides.clear()
    FlashRAGClient._client = None
    QdrantManager._client = None


def _seed_session_and_draft(
    SessionLocal,
    topic: str = "FastAPI vs Litestar Architecture",
    status: str = "AWAITING_USER_REVIEW",
    draft_id: str | None = None,
) -> tuple[str, str]:
    sid = str(uuid.uuid4())
    did = draft_id or str(uuid.uuid4())
    report = {
        "topic": topic,
        "domain": "ai_tech",
        "executive_summary": f"Structured analysis on {topic} covering throughput and typing.",
        "key_findings": [
            {
                "finding": "FastAPI integrates Pydantic v2 and Starlette cleanly for async APIs.",
                "evidence_basis": "vendor documentation",
                "recency": "2025",
                "source_ids": [1],
            }
        ],
        "technology_comparison": [
            {
                "name": "FastAPI",
                "strengths": "Mature ecosystem, Pydantic v2, OpenAPI out of the box",
                "limitations": "Relies on Starlette routing conventions",
                "best_use_case": "Production microservices and AI gateways",
            }
        ],
        "conflicting_findings": [],
        "warnings": [],
        "references": [
            {
                "id": 1,
                "title": "FastAPI Official Docs",
                "url": "https://fastapi.tiangolo.com/async/",
                "source_type": "official_docs",
                "published_date": "2025-02-14",
                "content_depth": "full_page",
            }
        ],
    }
    sources = [
        {
            "url": "https://fastapi.tiangolo.com/async/",
            "title": "FastAPI Official Docs",
            "retrieved_at": "2026-12-04T10:00:00Z",
            "published_date": "2025-02-14",
            "source_type": "official_docs",
        }
    ]
    with SessionLocal() as db:
        db.add(ChatSession(id=sid, title="Research Session"))
        db.add(
            ResearchDraft(
                id=did,
                session_id=sid,
                topic=topic,
                query_hash=hashlib.sha256(topic.encode("utf-8")).hexdigest(),
                domain="ai_tech",
                status=status,
                report_json=json.dumps(report),
                sources_json=json.dumps(sources),
            )
        )
        db.commit()
    return sid, did


def test_save_draft_happy_path_and_idempotent_repeat(phase4_env):
    cf = phase4_env["cf_client"]
    rag = phase4_env["rag_client"]
    sid, did = _seed_session_and_draft(phase4_env["SessionLocal"])

    expected_doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"research_draft:{did}"))

    save1 = cf.post(f"/api/research/{did}/save", json={"session_id": sid, "category": "research"})
    assert save1.status_code == 200, save1.text
    b1 = save1.json()
    assert b1["status"] == "SAVED"
    assert b1["document_id"] == expected_doc_id
    assert b1["version"] == 1
    assert b1["total_chunks"] >= 1
    assert b1["is_duplicate"] is False

    rag_headers = {"X-Service-Token": "phase4-shared-secret"}

    # Confirm Qdrant + Flash RAG stored it
    doc_detail = rag.get(f"/api/documents/{expected_doc_id}", headers=rag_headers)
    assert doc_detail.status_code == 200
    chunk_count = doc_detail.json()["total_chunks"]
    assert chunk_count >= 1

    # Repeat save must be idempotent with 0 duplicate chunks
    save2 = cf.post(f"/api/research/{did}/save", json={"session_id": sid})
    assert save2.status_code == 200
    b2 = save2.json()
    assert b2["status"] == "SAVED"
    assert b2["is_duplicate"] is True
    assert b2["document_id"] == expected_doc_id

    docs_list = rag.get("/api/documents", headers=rag_headers).json()
    assert len(docs_list) == 1
    assert docs_list[0]["total_chunks"] == chunk_count


def test_edit_preview_save_and_source_url_date_survival(phase4_env):
    cf = phase4_env["cf_client"]
    sid, did = _seed_session_and_draft(phase4_env["SessionLocal"])

    edited_body = (
        "## Custom Notes\n"
        "ZephyrQuantumLatencyBenchmark shows sub-5ms FastAPI gateway overhead.\n"
        "Human verified notes without typing out references manually."
    )
    edit_res = cf.put(
        f"/api/research/{did}/edit",
        json={
            "session_id": sid,
            "edited_title": "Custom FastAPI Benchmark Study",
            "edited_markdown": edited_body,
            "category": "learning_notes",
        },
    )
    assert edit_res.status_code == 200, edit_res.text
    edited = edit_res.json()
    assert edited["status"] == "EDITED"
    assert edited["category"] == "learning_notes"
    assert "# Custom FastAPI Benchmark Study" in edited["rendered_markdown"]
    assert "ZephyrQuantumLatencyBenchmark" in edited["rendered_markdown"]
    assert "https://fastapi.tiangolo.com/async/" in edited["rendered_markdown"]
    assert "2025-02-14" in edited["rendered_markdown"]

    save_res = cf.post(f"/api/research/{did}/save", json={"session_id": sid})
    assert save_res.status_code == 200, save_res.text
    doc_id = save_res.json()["document_id"]

    # Retrieve via Flash RAG proxy/gateway /api/rag/test
    rag_res = cf.get("/api/rag/test", params={"q": "ZephyrQuantumLatencyBenchmark FastAPI", "top_k": 5})
    assert rag_res.status_code == 200, rag_res.text
    rag_body = rag_res.json()
    assert rag_body["count"] >= 1
    combined_chunks = "\n".join(c.get("text", "") for c in rag_body["results"])
    assert "ZephyrQuantumLatencyBenchmark" in combined_chunks

    # Confirm source URL & date survived in the saved document chunks/content
    stored = cf.get(f"/api/knowledge/documents/{doc_id}").json()
    assert "https://fastapi.tiangolo.com/async/" in stored["source_urls"]
    assert "https://fastapi.tiangolo.com/async/" in stored["content"]
    assert "2025-02-14" in stored["content"]


def test_discard_draft_zero_writes_and_blocks_later_save(phase4_env):
    cf = phase4_env["cf_client"]
    sid, did = _seed_session_and_draft(phase4_env["SessionLocal"])

    disc = cf.post(f"/api/research/{did}/discard", json={"session_id": sid})
    assert disc.status_code == 200
    assert disc.json()["status"] == "DISCARDED"

    # Active session draft listing must exclude DISCARDED drafts by default, while include_discarded=true keeps audit access
    assert [d["draft_id"] for d in cf.get(f"/api/research/session/{sid}").json()] == []
    assert [d["draft_id"] for d in cf.get(f"/api/research/session/{sid}?include_discarded=true").json()] == [did]
    assert cf.get(f"/api/research/{did}?session_id={sid}").json()["status"] == "DISCARDED"

    # 0 documents written
    assert cf.get("/api/knowledge/documents").json() == []

    # Subsequent save and edit must return 409 Conflict
    later_save = cf.post(f"/api/research/{did}/save", json={"session_id": sid})
    assert later_save.status_code == 409

    later_edit = cf.put(
        f"/api/research/{did}/edit",
        json={"session_id": sid, "edited_markdown": "Should fail"},
    )
    assert later_edit.status_code == 409
    assert cf.get("/api/knowledge/documents").json() == []


def test_timeout_after_remote_commit_reconciles_to_saved_zero_duplicates(phase4_env):
    cf = phase4_env["cf_client"]
    rag = phase4_env["rag_client"]
    flash_rag_app = phase4_env["flash_rag_app"]
    sid, did = _seed_session_and_draft(phase4_env["SessionLocal"])

    real_transport = httpx.ASGITransport(app=flash_rag_app)

    class CommitThenTimeoutTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            resp = await real_transport.handle_async_request(request)
            if request.url.path == "/api/documents/upload":
                # Commit succeeded on Flash RAG side, then response times out in transit
                raise httpx.ReadTimeout("Simulated socket read timeout after commit")
            return resp

    FlashRAGClient._client = httpx.AsyncClient(
        transport=CommitThenTimeoutTransport(),
        base_url="http://flash-rag.local",
    )

    save_res = cf.post(f"/api/research/{did}/save", json={"session_id": sid})
    assert save_res.status_code == 504, save_res.text
    assert save_res.json()["status"] == "INGESTION_UNKNOWN"
    doc_id = save_res.json()["document_id"]

    # Edit, Discard, Save must all be blocked (409) while INGESTION_UNKNOWN
    assert cf.put(f"/api/research/{did}/edit", json={"session_id": sid, "edited_markdown": "x"}).status_code == 409
    assert cf.post(f"/api/research/{did}/discard", json={"session_id": sid}).status_code == 409
    assert cf.post(f"/api/research/{did}/save", json={"session_id": sid}).status_code == 409

    # Restore healthy transport and reconcile -> resolves to SAVED without re-uploading
    FlashRAGClient._client = httpx.AsyncClient(
        transport=real_transport,
        base_url="http://flash-rag.local",
    )
    rec_res = cf.post(f"/api/research/{did}/reconcile", json={"session_id": sid})
    assert rec_res.status_code == 200, rec_res.text
    assert rec_res.json()["status"] == "SAVED"
    assert rec_res.json()["document_id"] == doc_id

    docs = rag.get("/api/documents", headers={"X-Service-Token": "phase4-shared-secret"}).json()
    assert len(docs) == 1
    assert docs[0]["document_id"] == doc_id
    assert docs[0]["version"] == 1


def test_timeout_before_commit_reconciles_to_failed_and_retries_frozen_snapshot(phase4_env):
    cf = phase4_env["cf_client"]
    flash_rag_app = phase4_env["flash_rag_app"]
    sid, did = _seed_session_and_draft(phase4_env["SessionLocal"])

    real_transport = httpx.ASGITransport(app=flash_rag_app)

    class PreCommitTimeoutTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/documents/upload":
                raise httpx.ReadTimeout("Timeout before request reached Flash RAG")
            return await real_transport.handle_async_request(request)

    FlashRAGClient._client = httpx.AsyncClient(
        transport=PreCommitTimeoutTransport(),
        base_url="http://flash-rag.local",
    )

    save1 = cf.post(f"/api/research/{did}/save", json={"session_id": sid, "category": "projects"})
    assert save1.status_code == 504
    assert save1.json()["status"] == "INGESTION_UNKNOWN"
    frozen_hash = save1.json()["draft"]["pending_snapshot_hash"]
    frozen_md = save1.json()["draft"]["rendered_markdown"]
    assert frozen_hash
    assert frozen_md
    with phase4_env["SessionLocal"]() as db:
        row = db.query(ResearchDraft).filter(ResearchDraft.id == did).first()
        assert row.pending_snapshot_markdown == frozen_md
        assert row.pending_snapshot_hash == frozen_hash

    # Restore healthy transport and reconcile -> Flash RAG returns 404 -> INGESTION_FAILED
    FlashRAGClient._client = httpx.AsyncClient(
        transport=real_transport,
        base_url="http://flash-rag.local",
    )
    rec = cf.post(f"/api/research/{did}/reconcile", json={"session_id": sid})
    assert rec.status_code == 200, rec.text
    assert rec.json()["status"] == "INGESTION_FAILED"

    # Retry save must upload the exact frozen snapshot hash (ignoring changed category if passed)
    save2 = cf.post(f"/api/research/{did}/save", json={"session_id": sid, "category": "general"})
    assert save2.status_code == 200, save2.text
    assert save2.json()["status"] == "SAVED"
    assert save2.json()["file_hash"] == frozen_hash
    assert save2.json()["draft"]["pending_category"] == "projects"


def test_http_500_maps_to_ingestion_unknown(phase4_env):
    cf = phase4_env["cf_client"]
    flash_rag_app = phase4_env["flash_rag_app"]
    sid, did = _seed_session_and_draft(phase4_env["SessionLocal"])
    real_transport = httpx.ASGITransport(app=flash_rag_app)

    class Error500Transport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/documents/upload":
                return httpx.Response(500, json={"detail": "Internal server error after commit"})
            return await real_transport.handle_async_request(request)

    FlashRAGClient._client = httpx.AsyncClient(
        transport=Error500Transport(),
        base_url="http://flash-rag.local",
    )

    res = cf.post(f"/api/research/{did}/save", json={"session_id": sid})
    assert res.status_code == 502, res.text
    assert res.json()["status"] == "INGESTION_UNKNOWN"
    assert cf.post(f"/api/research/{did}/discard", json={"session_id": sid}).status_code == 409

    # Restore transport and reconcile -> 404 -> INGESTION_FAILED
    FlashRAGClient._client = httpx.AsyncClient(transport=real_transport, base_url="http://flash-rag.local")
    rec = cf.post(f"/api/research/{did}/reconcile", json={"session_id": sid})
    assert rec.status_code == 200
    assert rec.json()["status"] == "INGESTION_FAILED"


def test_409_hash_conflict_blocks_overwrite_on_save_and_reconcile(phase4_env):
    cf = phase4_env["cf_client"]
    rag = phase4_env["rag_client"]
    sid, did1 = _seed_session_and_draft(phase4_env["SessionLocal"], topic="Topic One")
    det_doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"research_draft:{did1}"))

    # Seed conflicting document in Flash RAG under the same deterministic ID
    pre = rag.post(
        "/api/documents/upload",
        headers={"X-Service-Token": "phase4-shared-secret"},
        data={"category": "research", "document_id": det_doc_id},
        files={"file": ("existing_conflict.md", b"# Preexisting Authoritative Content\nDo not overwrite me.", "text/markdown")},
    )
    assert pre.status_code == 200, pre.text
    existing_hash = pre.json()["file_hash"]

    # 1. Direct save sees 409 from Flash RAG -> INGESTION_CONFLICT
    save_res = cf.post(f"/api/research/{did1}/save", json={"session_id": sid})
    assert save_res.status_code == 409, save_res.text
    assert save_res.json()["status"] == "INGESTION_CONFLICT"

    # Verify original Flash RAG document remained untouched
    check_doc = rag.get(
        f"/api/documents/{det_doc_id}",
        headers={"X-Service-Token": "phase4-shared-secret"},
    ).json()
    assert check_doc["file_hash"] == existing_hash
    assert "Do not overwrite me" in check_doc["content"]

    # 2. Reconcile mismatch case: INGESTION_UNKNOWN with different remote hash -> INGESTION_CONFLICT
    did2 = str(uuid.uuid4())
    det_doc_id2 = str(uuid.uuid5(uuid.NAMESPACE_URL, f"research_draft:{did2}"))
    pre2 = rag.post(
        "/api/documents/upload",
        headers={"X-Service-Token": "phase4-shared-secret"},
        data={"category": "research", "document_id": det_doc_id2},
        files={"file": ("other.md", b"# Other Content\nDifferent payload hash.", "text/markdown")},
    )
    assert pre2.status_code == 200

    with phase4_env["SessionLocal"]() as db:
        db.add(
            ResearchDraft(
                id=did2,
                session_id=sid,
                topic="Topic Two",
                query_hash=hashlib.sha256(b"Topic Two").hexdigest(),
                domain="ai_tech",
                status="INGESTION_UNKNOWN",
                target_document_id=det_doc_id2,
                pending_snapshot_markdown="# Different Snapshot",
                pending_snapshot_hash=hashlib.sha256(b"# Different Snapshot").hexdigest(),
                pending_filename="topic_two.md",
                pending_category="research",
            )
        )
        db.commit()

    rec_res = cf.post(f"/api/research/{did2}/reconcile", json={"session_id": sid})
    assert rec_res.status_code == 409, rec_res.text
    assert rec_res.json()["status"] == "INGESTION_CONFLICT"


def test_session_validation_and_ownership_checks(phase4_env):
    cf = phase4_env["cf_client"]
    sid_a, did_a = _seed_session_and_draft(phase4_env["SessionLocal"])
    sid_b, _ = _seed_session_and_draft(phase4_env["SessionLocal"])

    # Missing session -> 404
    assert cf.get("/api/research/session/does-not-exist").status_code == 404
    assert cf.post(f"/api/research/{did_a}/save", json={"session_id": "does-not-exist"}).status_code == 404

    # Cross-session draft access -> 403
    assert cf.get(f"/api/research/{did_a}", params={"session_id": sid_b}).status_code == 403
    assert cf.put(f"/api/research/{did_a}/edit", json={"session_id": sid_b, "edited_markdown": "hijack"}).status_code == 403
    assert cf.post(f"/api/research/{did_a}/save", json={"session_id": sid_b}).status_code == 403
    assert cf.post(f"/api/research/{did_a}/discard", json={"session_id": sid_b}).status_code == 403
    assert cf.post(f"/api/research/{did_a}/reconcile", json={"session_id": sid_b}).status_code == 403


def test_chat_originated_research_save_and_personal_rag_retrieval(phase4_env):
    cf = phase4_env["cf_client"]
    sess_res = cf.post("/api/sessions", json={"title": "Chat Research Flow"})
    assert sess_res.status_code in (200, 201)
    sid = sess_res.json()["id"]

    # Trigger external research over SSE /api/chat/message stream=True
    sse_res = cf.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Research PyTorch vs JAX trade-offs for edge AI", "stream": True},
    )
    assert sse_res.status_code == 200
    events = [
        json.loads(line.removeprefix("data: "))
        for line in sse_res.text.splitlines()
        if line.startswith("data: ")
    ]
    report_events = [e for e in events if e.get("type") == "report_ready"]
    assert len(report_events) == 1
    draft_id = report_events[0].get("draft_id")
    assert draft_id

    # Before saving, nothing should exist in Flash RAG
    assert cf.get("/api/knowledge/documents").json() == []

    # Approve and save draft
    save_res = cf.post(f"/api/research/{draft_id}/save", json={"session_id": sid})
    assert save_res.status_code == 200, save_res.text
    assert save_res.json()["status"] == "SAVED"

    # Follow-up PERSONAL_RAG chat must retrieve from the newly approved research doc
    chat_res = cf.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "From my personal knowledge base, summarize PyTorch vs JAX trade-offs"},
    )
    assert chat_res.status_code == 200, chat_res.text
    chat_body = chat_res.json()
    assert chat_body["route"] == "PERSONAL_RAG"
    assert len(chat_body["citations"]) >= 1


def test_flash_rag_write_auth_failure_does_not_leak_token(phase4_env):
    cf = phase4_env["cf_client"]
    rag = phase4_env["rag_client"]
    monkeypatch = phase4_env["monkeypatch"]
    sid, did = _seed_session_and_draft(phase4_env["SessionLocal"])

    wrong_secret = "wrong-super-secret-token-value-xyz"
    monkeypatch.setattr(cf_settings, "FLASH_RAG_API_KEY", wrong_secret)

    res = cf.post(f"/api/research/{did}/save", json={"session_id": sid})
    assert res.status_code == 403, res.text
    raw_text = res.text
    body = res.json()
    assert body["status"] == "INGESTION_FAILED"
    assert wrong_secret not in raw_text
    assert "phase4-shared-secret" not in raw_text
    # Gateway proxy read also fails closed (502 upstream 403) without leaking secrets
    proxy_list = cf.get("/api/knowledge/documents")
    assert proxy_list.status_code == 502
    assert wrong_secret not in proxy_list.text
    assert rag.get("/api/documents", headers={"X-Service-Token": "phase4-shared-secret"}).json() == []


def test_knowledge_proxy_crud_and_post_save_versioned_update(phase4_env):
    cf = phase4_env["cf_client"]

    # Upload via gateway proxy
    up = cf.post(
        "/api/knowledge/documents/upload",
        data={"category": "learning_notes"},
        files={"file": ("study_note.md", b"# Study Note\nOriginal NebulaVectorDB latency is 18ms.", "text/markdown")},
    )
    assert up.status_code == 200, up.text
    doc_id = up.json()["document_id"]
    assert up.json()["version"] == 1

    # List via proxy
    listed = cf.get("/api/knowledge/documents").json()
    assert len(listed) == 1
    assert listed[0]["document_id"] == doc_id

    # Post-save versioned edit via proxy PUT -> version increments to 2
    upd = cf.put(
        f"/api/knowledge/documents/{doc_id}",
        json={
            "content": "# Study Note\nUpdated NebulaVectorDB latency is 7ms after index tuning.",
            "filename": "study_note.md",
            "category": "learning_notes",
        },
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["version"] == 2

    fetched = cf.get(f"/api/knowledge/documents/{doc_id}").json()
    assert fetched["version"] == 2
    assert "7ms after index tuning" in fetched["content"]

    # Retrieval reflects v2 content
    ret = cf.get("/api/rag/test", params={"q": "NebulaVectorDB index tuning latency"}).json()
    assert ret["count"] >= 1
    assert "7ms" in "\n".join(c["text"] for c in ret["results"])

    # Delete via proxy
    dele = cf.delete(f"/api/knowledge/documents/{doc_id}")
    assert dele.status_code == 200
    assert cf.get("/api/knowledge/documents").json() == []


def test_existing_sqlite_migration_preserves_phase3_rows(tmp_path):
    legacy_db = tmp_path / "legacy_phase3.db"
    legacy_engine = create_engine(f"sqlite:///{legacy_db}", connect_args={"check_same_thread": False})

    with legacy_engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE sessions (id VARCHAR(36) PRIMARY KEY, title VARCHAR(255) NOT NULL, created_at DATETIME NOT NULL)"
        ))
        conn.execute(text(
            "CREATE TABLE research_drafts ("
            "id VARCHAR(36) PRIMARY KEY, session_id VARCHAR(36) NOT NULL, topic VARCHAR(500) NOT NULL, "
            "query_hash VARCHAR(64) NOT NULL, domain VARCHAR(50) NOT NULL, status VARCHAR(32) NOT NULL, "
            "report_json TEXT, sources_json TEXT, error_message TEXT, partial_failure INTEGER NOT NULL DEFAULT 0, "
            "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        ))
        now_s = datetime.utcnow().isoformat()
        conn.execute(
            text("INSERT INTO sessions (id, title, created_at) VALUES (:id, :t, :c)"),
            {"id": "sess-1", "t": "Old Session", "c": now_s},
        )
        conn.execute(
            text(
                "INSERT INTO research_drafts (id, session_id, topic, query_hash, domain, status, partial_failure, created_at, updated_at) "
                "VALUES (:id, :sid, :top, :qh, :dom, :st, 0, :c, :u)"
            ),
            {
                "id": "draft-1",
                "sid": "sess-1",
                "top": "Legacy Phase 3 Draft",
                "qh": "abc123",
                "dom": "ai_tech",
                "st": "AWAITING_USER_REVIEW",
                "c": now_s,
                "u": now_s,
            },
        )

    ensure_schema_migrations(legacy_engine)

    with legacy_engine.connect() as conn:
        cols = {row[1] for row in conn.execute(text("PRAGMA table_info(research_drafts)")).fetchall()}
        for expected in (
            "edited_markdown",
            "edited_title",
            "category",
            "target_document_id",
            "pending_snapshot_markdown",
            "pending_snapshot_hash",
            "pending_filename",
            "pending_category",
            "saved_document_id",
            "saved_version",
            "ingestion_error",
            "ingestion_started_at",
            "approved_at",
            "saved_at",
            "discarded_at",
        ):
            assert expected in cols
        row = conn.execute(text("SELECT id, topic, status, category FROM research_drafts WHERE id='draft-1'")).fetchone()
        assert row is not None
        assert row[1] == "Legacy Phase 3 Draft"
        assert row[2] == "AWAITING_USER_REVIEW"
        assert row[3] == "research"


def test_gateway_crash_after_remote_commit_recovers_to_saved_on_restart(phase4_env):
    """
    Simulates:
    1. Gateway freezes snapshot, records ingestion_started_at, and sets INGESTING.
    2. Flash RAG commits the document to Qdrant.
    3. Gateway crashes BEFORE updating SQLite from INGESTING to SAVED.
    4. Fresh gateway startup recovers stale INGESTING -> INGESTION_UNKNOWN -> SAVED with 0 duplicates.
    """
    from backend.services.research_approval import build_draft_markdown

    rag = phase4_env["rag_client"]
    SessionLocal = phase4_env["SessionLocal"]
    sid, did = _seed_session_and_draft(SessionLocal, topic="Crash Recovery Topic", status="EDITED")
    target_doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"research_draft:{did}"))

    with SessionLocal() as db:
        draft = db.query(ResearchDraft).filter(ResearchDraft.id == did).first()
        snapshot_md = build_draft_markdown(draft, category_override="research")
        snapshot_hash = hashlib.sha256(snapshot_md.encode("utf-8")).hexdigest()
        filename = "crash_recovery_topic.md"

        # Flash RAG committed the document before gateway crashed
        up = rag.post(
            "/api/documents/upload",
            headers={"X-Service-Token": "phase4-shared-secret"},
            data={"category": "research", "document_id": target_doc_id},
            files={"file": (filename, snapshot_md.encode("utf-8"), "text/markdown")},
        )
        assert up.status_code == 200, up.text
        committed_chunks = up.json()["total_chunks"]

        # Simulate gateway DB left stranded in INGESTING before crash
        draft.status = "INGESTING"
        draft.target_document_id = target_doc_id
        draft.pending_snapshot_markdown = snapshot_md
        draft.pending_snapshot_hash = snapshot_hash
        draft.pending_filename = filename
        draft.pending_category = "research"
        draft.ingestion_started_at = datetime.utcnow()
        db.commit()

    # Simulate gateway restart (new FastAPI lifespan startup)
    with TestClient(cf_app) as restarted_cf:
        res = restarted_cf.get(f"/api/research/{did}", params={"session_id": sid})
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["status"] == "SAVED"
        assert body["saved_document_id"] == target_doc_id
        assert body["pending_snapshot_hash"] == snapshot_hash
        assert body["rendered_markdown"] == snapshot_md
        assert body["ingestion_started_at"] is not None

    # Confirm 0 duplicate Qdrant chunks were created during startup recovery
    docs = rag.get("/api/documents", headers={"X-Service-Token": "phase4-shared-secret"}).json()
    assert len(docs) == 1
    assert docs[0]["document_id"] == target_doc_id
    assert docs[0]["total_chunks"] == committed_chunks


def test_gateway_restart_when_remote_document_absent_recovers_to_failed_and_allows_retry(phase4_env):
    """
    Simulates gateway crash while INGESTING when the write never reached Flash RAG:
    startup transitions INGESTING -> INGESTION_UNKNOWN first, then reconciles 404 -> INGESTION_FAILED,
    preserving the frozen snapshot for retry.
    """
    from backend.services import research_approval
    from backend.services.research_approval import build_draft_markdown

    SessionLocal = phase4_env["SessionLocal"]
    monkeypatch = phase4_env["monkeypatch"]
    sid, did = _seed_session_and_draft(SessionLocal, topic="Absent Remote Crash", status="EDITED")
    target_doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"research_draft:{did}"))

    with SessionLocal() as db:
        draft = db.query(ResearchDraft).filter(ResearchDraft.id == did).first()
        snapshot_md = build_draft_markdown(draft, category_override="projects")
        snapshot_hash = hashlib.sha256(snapshot_md.encode("utf-8")).hexdigest()
        draft.status = "INGESTING"
        draft.target_document_id = target_doc_id
        draft.pending_snapshot_markdown = snapshot_md
        draft.pending_snapshot_hash = snapshot_hash
        draft.pending_filename = "absent_remote_crash.md"
        draft.pending_category = "projects"
        draft.category = "projects"
        draft.ingestion_started_at = datetime.utcnow()
        db.commit()

    # Spy on reconcile_draft to prove intermediate status is INGESTION_UNKNOWN, never direct INGESTION_FAILED
    observed_pre_reconcile_statuses: List[str] = []
    orig_reconcile = research_approval.reconcile_draft

    async def spy_reconcile(db, draft_id: str, session_id: str):
        row = db.query(ResearchDraft).filter(ResearchDraft.id == draft_id).first()
        observed_pre_reconcile_statuses.append(row.status)
        return await orig_reconcile(db, draft_id=draft_id, session_id=session_id)

    monkeypatch.setattr(research_approval, "reconcile_draft", spy_reconcile)

    with TestClient(cf_app) as restarted_cf:
        assert observed_pre_reconcile_statuses == ["INGESTION_UNKNOWN"]
        get_res = restarted_cf.get(f"/api/research/{did}", params={"session_id": sid})
        assert get_res.status_code == 200
        draft_body = get_res.json()
        assert draft_body["status"] == "INGESTION_FAILED"
        assert draft_body["pending_snapshot_hash"] == snapshot_hash
        assert draft_body["pending_category"] == "projects"

        # Retry save must reuse exact frozen snapshot and succeed
        retry_res = restarted_cf.post(f"/api/research/{did}/save", json={"session_id": sid})
        assert retry_res.status_code == 200, retry_res.text
        assert retry_res.json()["status"] == "SAVED"
        assert retry_res.json()["file_hash"] == snapshot_hash


def test_gateway_restart_while_flash_rag_unavailable_retains_ingestion_unknown(phase4_env):
    """
    If Flash RAG is unreachable during gateway restart recovery, stale INGESTING records
    transition to INGESTION_UNKNOWN and stay INGESTION_UNKNOWN until Flash RAG recovers.
    """
    from backend.services.research_approval import build_draft_markdown

    SessionLocal = phase4_env["SessionLocal"]
    flash_rag_app = phase4_env["flash_rag_app"]
    sid, did = _seed_session_and_draft(SessionLocal, topic="Unavailable RAG Crash", status="EDITED")
    target_doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"research_draft:{did}"))

    with SessionLocal() as db:
        draft = db.query(ResearchDraft).filter(ResearchDraft.id == did).first()
        snapshot_md = build_draft_markdown(draft, category_override="research")
        snapshot_hash = hashlib.sha256(snapshot_md.encode("utf-8")).hexdigest()
        draft.status = "INGESTING"
        draft.target_document_id = target_doc_id
        draft.pending_snapshot_markdown = snapshot_md
        draft.pending_snapshot_hash = snapshot_hash
        draft.pending_filename = "unavailable_rag.md"
        draft.pending_category = "research"
        draft.ingestion_started_at = datetime.utcnow()
        db.commit()

    class OfflineTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Flash RAG down during gateway boot")

    FlashRAGClient._client = httpx.AsyncClient(transport=OfflineTransport(), base_url="http://flash-rag.local")

    with TestClient(cf_app) as restarted_cf:
        res = restarted_cf.get(f"/api/research/{did}", params={"session_id": sid})
        assert res.status_code == 200
        body = res.json()
        assert body["status"] == "INGESTION_UNKNOWN"
        assert body["pending_snapshot_hash"] == snapshot_hash
        assert restarted_cf.post(f"/api/research/{did}/discard", json={"session_id": sid}).status_code == 409

        # Restore healthy Flash RAG and reconcile manually
        FlashRAGClient._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=flash_rag_app),
            base_url="http://flash-rag.local",
        )
        rec = restarted_cf.post(f"/api/research/{did}/reconcile", json={"session_id": sid})
        assert rec.status_code == 200
        assert rec.json()["status"] == "INGESTION_FAILED"


def test_content_hash_duplicate_under_different_id_on_save_and_lost_response_reconciliation(phase4_env):
    """
    Tests Flash RAG content-hash deduplication when identical Markdown already exists
    under a DIFFERENT document_id:
    1. Direct save records the actual existing document_id returned by Flash RAG.
    2. Lost upload response -> target_document_id returns 404, yet /reconcile resolves via
       content hash to SAVED with the actual existing document_id and blocks unsafe discard.
    """
    from backend.services.research_approval import build_draft_markdown

    cf = phase4_env["cf_client"]
    rag = phase4_env["rag_client"]
    SessionLocal = phase4_env["SessionLocal"]
    flash_rag_app = phase4_env["flash_rag_app"]

    sid, did1 = _seed_session_and_draft(SessionLocal, topic="Identical Content Dedup")
    with SessionLocal() as db:
        draft1 = db.query(ResearchDraft).filter(ResearchDraft.id == did1).first()
        shared_md = build_draft_markdown(draft1, category_override="research")
        shared_hash = hashlib.sha256(shared_md.encode("utf-8")).hexdigest()

    # Seed pre-existing document under an unrelated ID (UUID A) with exact same Markdown content
    up = cf.post(
        "/api/knowledge/documents/upload",
        data={"category": "research"},
        files={"file": ("preexisting_doc.md", shared_md.encode("utf-8"), "text/markdown")},
    )
    assert up.status_code == 200, up.text
    existing_doc_id = up.json()["document_id"]
    assert existing_doc_id != str(uuid.uuid5(uuid.NAMESPACE_URL, f"research_draft:{did1}"))

    # Part 1: Direct save gets duplicate response with existing_doc_id -> stores actual saved_document_id
    save1 = cf.post(f"/api/research/{did1}/save", json={"session_id": sid})
    assert save1.status_code == 200, save1.text
    b1 = save1.json()
    assert b1["status"] == "SAVED"
    assert b1["is_duplicate"] is True
    assert b1["document_id"] == existing_doc_id
    assert b1["draft"]["saved_document_id"] == existing_doc_id

    # Part 2: Another draft D2 with identical Markdown hits timeout during upload (lost duplicate response)
    sid2, did2 = _seed_session_and_draft(SessionLocal, topic="Identical Content Dedup")
    det_id_2 = str(uuid.uuid5(uuid.NAMESPACE_URL, f"research_draft:{did2}"))
    assert det_id_2 != existing_doc_id
    with SessionLocal() as db:
        d2 = db.query(ResearchDraft).filter(ResearchDraft.id == did2).first()
        # Match created_at/edited_markdown so rendered_markdown hash equals shared_hash identically
        d2.edited_markdown = shared_md
        db.commit()

    real_transport = httpx.ASGITransport(app=flash_rag_app)

    class LostDuplicateResponseTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            resp = await real_transport.handle_async_request(request)
            if request.url.path == "/api/documents/upload":
                raise httpx.ReadTimeout("Timeout losing Flash RAG duplicate response")
            return resp

    FlashRAGClient._client = httpx.AsyncClient(
        transport=LostDuplicateResponseTransport(),
        base_url="http://flash-rag.local",
    )

    save2 = cf.post(f"/api/research/{did2}/save", json={"session_id": sid2})
    assert save2.status_code == 504
    assert save2.json()["status"] == "INGESTION_UNKNOWN"
    assert save2.json()["draft"]["pending_snapshot_hash"] == shared_hash

    rag_headers = {"X-Service-Token": "phase4-shared-secret"}
    # Confirm target det_id_2 returns 404 directly on Flash RAG
    assert rag.get(f"/api/documents/{det_id_2}", headers=rag_headers).status_code == 404

    # Restore healthy transport and reconcile -> finds existing_doc_id by content hash -> SAVED!
    FlashRAGClient._client = httpx.AsyncClient(transport=real_transport, base_url="http://flash-rag.local")
    rec2 = cf.post(f"/api/research/{did2}/reconcile", json={"session_id": sid2})
    assert rec2.status_code == 200, rec2.text
    rec_body = rec2.json()
    assert rec_body["status"] == "SAVED"
    assert rec_body["document_id"] == existing_doc_id
    assert rec_body["draft"]["saved_document_id"] == existing_doc_id
    assert rec_body["file_hash"] == shared_hash

    # Unsafe discard must now be blocked (409) and Qdrant holds only the single original doc
    assert cf.post(f"/api/research/{did2}/discard", json={"session_id": sid2}).status_code == 409
    assert len(rag.get("/api/documents", headers=rag_headers).json()) == 1


def test_delete_session_cascades_to_research_drafts_and_sqlite_pragmas(phase4_env):
    """
    Verifies SQLite connection pragmas (WAL, busy_timeout=5000, foreign_keys=ON)
    and confirms DELETE /api/sessions/{id} cleanly cascades to both messages and research_drafts.
    """
    cf = phase4_env["cf_client"]
    SessionLocal = phase4_env["SessionLocal"]
    sid, did = _seed_session_and_draft(SessionLocal, topic="Cascade Verification Draft")

    with SessionLocal() as db:
        fk = db.execute(text("PRAGMA foreign_keys;")).scalar()
        bt = db.execute(text("PRAGMA busy_timeout;")).scalar()
        jm = str(db.execute(text("PRAGMA journal_mode;")).scalar() or "").lower()
        assert fk == 1
        assert bt == 5000
        assert jm == "wal"

        db.add(Message(session_id=sid, role="user", content="Cascade check message"))
        db.commit()

        assert db.query(ResearchDraft).filter(ResearchDraft.session_id == sid).count() == 1
        assert db.query(Message).filter(Message.session_id == sid).count() == 1

    del_res = cf.delete(f"/api/sessions/{sid}")
    assert del_res.status_code == 200, del_res.text

    with SessionLocal() as db:
        assert db.query(ChatSession).filter(ChatSession.id == sid).count() == 0
        assert db.query(ResearchDraft).filter(ResearchDraft.session_id == sid).count() == 0
        assert db.query(Message).filter(Message.session_id == sid).count() == 0


def test_category_enum_validation_and_delete_document_draft_sync(phase4_env):
    cf = phase4_env["cf_client"]
    SessionLocal = phase4_env["SessionLocal"]
    sid, did = _seed_session_and_draft(SessionLocal, topic="Category And Delete Sync")

    # 1. Invalid category fails fast with HTTP 422 on both /edit and /save
    bad_edit = cf.put(
        f"/api/research/{did}/edit",
        json={"session_id": sid, "category": "invalid_bucket"},
    )
    assert bad_edit.status_code == 422

    bad_save = cf.post(
        f"/api/research/{did}/save",
        json={"session_id": sid, "category": "not_a_category"},
    )
    assert bad_save.status_code == 422

    empty_edit = cf.put(
        f"/api/research/{did}/edit",
        json={"session_id": sid, "category": "   "},
    )
    assert empty_edit.status_code == 422

    # Valid case-insensitive category normalizes cleanly
    ok_edit = cf.put(
        f"/api/research/{did}/edit",
        json={"session_id": sid, "category": "  LEARNING_NOTES  "},
    )
    assert ok_edit.status_code == 200, ok_edit.text
    assert ok_edit.json()["category"] == "learning_notes"

    # 2. Save draft -> status SAVED with saved_document_id
    save_res = cf.post(f"/api/research/{did}/save", json={"session_id": sid})
    assert save_res.status_code == 200, save_res.text
    saved_doc_id = save_res.json()["document_id"]
    assert save_res.json()["status"] == "SAVED"
    assert saved_doc_id

    # 3. Delete document via knowledge proxy -> resets linked ResearchDraft row cleanly
    del_res = cf.delete(f"/api/knowledge/documents/{saved_doc_id}")
    assert del_res.status_code == 200, del_res.text

    with SessionLocal() as db:
        refreshed = db.query(ResearchDraft).filter(ResearchDraft.id == did).first()
        assert refreshed is not None
        assert refreshed.saved_document_id is None
        assert refreshed.saved_version is None
        assert refreshed.saved_at is None
        assert refreshed.status == "AWAITING_USER_REVIEW"

    # Draft can now be discarded or re-saved without 409 SAVED lock
    draft_after = cf.get(f"/api/research/{did}", params={"session_id": sid})
    assert draft_after.status_code == 200
    assert draft_after.json()["status"] == "AWAITING_USER_REVIEW"
    assert draft_after.json()["saved_document_id"] is None

    # Deleting a document with no linked drafts still succeeds cleanly
    up_other = cf.post(
        "/api/knowledge/documents/upload",
        data={"category": "general"},
        files={"file": ("unlinked.md", b"# Unlinked\nStandalone document.", "text/markdown")},
    )
    assert up_other.status_code == 200
    assert cf.delete(f"/api/knowledge/documents/{up_other.json()['document_id']}").status_code == 200
