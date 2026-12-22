import asyncio
import hashlib
import importlib.util
import sys
from pathlib import Path
from typing import List

import httpx
import pytest
from fastapi.testclient import TestClient

GATEWAY_ROOT = Path(__file__).resolve().parent.parent
RAG_BACKEND_ROOT = GATEWAY_ROOT.parent / "flash-rag"

if str(GATEWAY_ROOT) not in sys.path:
    sys.path.insert(0, str(GATEWAY_ROOT))

from backend.auth import AuthenticatedUser, get_current_user  # noqa: E402
from backend.config import settings as cf_settings  # noqa: E402
from backend.database import Base, SessionLocal, attach_sqlite_pragmas, engine  # noqa: E402
from backend.main import app as cf_app  # noqa: E402
from backend.models import Message, Session as ChatSession  # noqa: E402
from backend.orchestration import graph as orch_graph  # noqa: E402
from backend.services.flash_rag_client import FlashRAGClient  # noqa: E402


def _load_flash_rag_app(tmp_qdrant_dir: Path, monkeypatch):
    """Loads Flash RAG FastAPI app in an isolated module namespace for true E2E ASGI testing."""
    if str(RAG_BACKEND_ROOT) not in sys.path:
        sys.path.append(str(RAG_BACKEND_ROOT))

    from app.core.config import settings as rag_settings
    from app.db.qdrant import QdrantManager
    from app.services.embedding import embedding_service

    QdrantManager._client = None
    monkeypatch.setattr(rag_settings, "QDRANT_URL", "")
    monkeypatch.setattr(rag_settings, "QDRANT_LOCAL_PATH", str(tmp_qdrant_dir))
    monkeypatch.setattr(rag_settings, "QDRANT_COLLECTION_NAME", "phase2_e2e_personal_kb")
    monkeypatch.setattr(rag_settings, "INTERNAL_API_KEY", "phase2-shared-secret")
    monkeypatch.setattr(rag_settings, "DEFAULT_KNOWLEDGE_SCOPE", "personal")

    def _det_dense(texts: List[str], dim: int = 384) -> List[List[float]]:
        vecs = []
        for text in texts:
            vec = [0.0] * dim
            for tok in text.lower().split():
                d = hashlib.blake2b(tok.encode("utf-8"), digest_size=4).digest()
                vec[int.from_bytes(d, "big") % dim] += 1.0
            norm = sum(v * v for v in vec) ** 0.5 or 1.0
            vecs.append([v / norm for v in vec])
        return vecs

    async def fake_dense(texts: List[str], batch_size: int = 32) -> List[List[float]]:
        return _det_dense(texts, dim=rag_settings.LOCAL_EMBEDDING_DIM)

    monkeypatch.setattr(embedding_service, "get_dense_embeddings", fake_dense)

    spec = importlib.util.spec_from_file_location("flash_rag_main", RAG_BACKEND_ROOT / "main.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod.app, QdrantManager


@pytest.fixture
def integrated_env(tmp_path, monkeypatch):
    """
    Sets up isolated SQLite DB for Clinic Flow AI + real Flash RAG FastAPI app
    backed by isolated local Qdrant storage, wired via httpx.ASGITransport.
    """
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    import backend.database as db_mod
    import backend.orchestration.nodes as nodes_mod
    import backend.routers.chat as chat_mod
    import backend.routers.sessions as sess_mod

    # Isolated SQLite database for Gateway
    test_db_path = tmp_path / "test_phase2.db"
    test_engine = create_engine(f"sqlite:///{test_db_path}", connect_args={"check_same_thread": False})
    attach_sqlite_pragmas(test_engine)
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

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

    # Configure Gateway settings
    monkeypatch.setattr(cf_settings, "USE_SUPABASE_DB", False)
    monkeypatch.setattr(cf_settings, "MOCK_MODE", True)
    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(cf_settings, "FLASH_RAG_BASE_URL", "http://flash-rag.local")
    monkeypatch.setattr(cf_settings, "FLASH_RAG_API_KEY", "phase2-shared-secret")

    # Boot real Flash RAG app and seed personal knowledge docs
    rag_dir = tmp_path / "qdrant_e2e"
    rag_dir.mkdir(parents=True, exist_ok=True)
    flash_rag_app, QdrantManager = _load_flash_rag_app(rag_dir, monkeypatch)

    with TestClient(flash_rag_app) as rag_test_client:
        rag_headers = {"X-Service-Token": "phase2-shared-secret"}
        up1 = rag_test_client.post(
            "/api/documents/upload",
            headers=rag_headers,
            data={"category": "profile"},
            files={
                "file": (
                    "my_profile.md",
                    b"# Personal Profile\nSathwik is an AI Systems Engineer specializing in Python, FastAPI, Qdrant, and LangGraph orchestration.",
                    "text/markdown",
                )
            },
        )
        assert up1.status_code == 200, up1.text

        up2 = rag_test_client.post(
            "/api/documents/upload",
            headers=rag_headers,
            data={"category": "skills"},
            files={
                "file": (
                    "skills.md",
                    b"# Technical Skills\nCore stack includes FastAPI, Qdrant hybrid search, LangGraph state machines, and React TypeScript.",
                    "text/markdown",
                )
            },
        )
        assert up2.status_code == 200, up2.text

        # Point Clinic Flow AI's FlashRAGClient to the live Flash RAG ASGI app
        asgi_transport = httpx.ASGITransport(app=flash_rag_app)
        FlashRAGClient._client = httpx.AsyncClient(
            transport=asgi_transport,
            base_url="http://flash-rag.local",
        )

        with TestClient(cf_app) as cf_client:
            yield cf_client, monkeypatch

    cf_app.dependency_overrides.clear()
    FlashRAGClient._client = None
    QdrantManager._client = None


def _create_session(client: TestClient, title: str = "Phase 2 Session") -> str:
    res = client.post("/api/sessions", json={"title": title})
    assert res.status_code == 201
    return res.json()["id"]


def test_1_direct_text_conversation(integrated_env):
    cf_client, _ = integrated_env
    sid = _create_session(cf_client)

    res = cf_client.post("/api/chat/message", json={"session_id": sid, "text": "Hello, how are you?"})
    assert res.status_code == 200
    body = res.json()
    assert body["route"] == "DIRECT_CONVERSATION"
    assert body["citations"] == []
    assert body["rag_unavailable"] is False
    assert "Personal AI" in body["reply_text"]


def test_2_text_query_personal_rag_retrieval(integrated_env):
    cf_client, _ = integrated_env
    sid = _create_session(cf_client)

    res = cf_client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "What do you know about my profile and LangGraph skills?"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["route"] == "PERSONAL_RAG"
    assert body["rag_unavailable"] is False
    assert len(body["citations"]) >= 1
    cited_files = {c["filename"] for c in body["citations"]}
    assert cited_files & {"my_profile.md", "skills.md"}
    assert "Python" in body["reply_text"] or "LangGraph" in body["reply_text"]


def test_3_chat_sse_stream_personal_rag_citations(integrated_env):
    cf_client, _ = integrated_env
    sid = _create_session(cf_client)

    res = cf_client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Tell me about my profile and technical skills.", "stream": True},
    )
    assert res.status_code == 200
    assert "PERSONAL_RAG" in res.text
    assert "my_profile.md" in res.text
    assert '"type": "done"' in res.text


def test_6_flash_rag_authentication_failure(integrated_env):
    cf_client, monkeypatch = integrated_env
    sid = _create_session(cf_client)

    monkeypatch.setattr(cf_settings, "FLASH_RAG_API_KEY", "wrong-service-token")
    res = cf_client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "What is in my profile?"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["rag_unavailable"] is True
    assert "403" in (body["rag_error"] or "")
    assert "could not retrieve" in body["reply_text"].lower()


def test_7_flash_rag_timeout_and_unavailable_handling(integrated_env):
    cf_client, monkeypatch = integrated_env
    sid = _create_session(cf_client)

    class TimeoutClient:
        async def post(self, *args, **kwargs):
            raise httpx.TimeoutException("Timed out")

    monkeypatch.setattr(FlashRAGClient, "get_http_client", classmethod(lambda cls: TimeoutClient()))
    res_timeout = cf_client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Summarize my resume and skills."},
    )
    assert res_timeout.status_code == 200
    assert res_timeout.json()["rag_unavailable"] is True
    assert "timed out" in res_timeout.json()["rag_error"].lower()

    class ConnectErrClient:
        async def post(self, *args, **kwargs):
            raise httpx.ConnectError("Connection refused")

    monkeypatch.setattr(FlashRAGClient, "get_http_client", classmethod(lambda cls: ConnectErrClient()))
    res_down = cf_client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Summarize my projects."},
    )
    assert res_down.status_code == 200
    assert res_down.json()["rag_unavailable"] is True
    assert "unreachable" in res_down.json()["rag_error"].lower()


def test_10_no_clinical_responses_or_routing(integrated_env):
    cf_client, _ = integrated_env
    sid = _create_session(cf_client)

    for q in (
        "What are the clinic operating hours?",
        "Book an appointment with Dr. Sarah Jenkins",
        "I have fever and headache, what is the triage category?",
    ):
        res = cf_client.post("/api/chat/message", json={"session_id": sid, "text": q})
        assert res.status_code == 200
        body = res.json()
        assert body["route"] in ("DIRECT_CONVERSATION", "PERSONAL_RAG")
        assert body["route"] not in ("RAG_PLUS_LLM", "DIRECT_LLM")
        lowered = body["reply_text"].lower()
        assert "clinicflow" not in lowered
        assert "dr. sarah jenkins" not in lowered
        assert "dr. rajiv patel" not in lowered
        assert "urgent care walk-in" not in lowered


def test_11_session_history_continues_to_work(integrated_env):
    cf_client, _ = integrated_env
    sid = _create_session(cf_client, "New Voice Session")

    cf_client.post("/api/chat/message", json={"session_id": sid, "text": "Remember my favorite stack is Python"})
    cf_client.post("/api/chat/message", json={"session_id": sid, "text": "What are my skills?"})

    sessions = cf_client.get("/api/sessions").json()
    assert any(s["id"] == sid and s["title"].startswith("Remember my favorite") for s in sessions)

    msgs = cf_client.get(f"/api/sessions/{sid}/messages").json()
    assert len(msgs) == 4
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant"]

    del_res = cf_client.delete(f"/api/sessions/{sid}")
    assert del_res.status_code == 200
    assert cf_client.get(f"/api/sessions/{sid}/messages").status_code == 404


def test_12_category_fallback_recovers_general_docs_and_confirms_active_documents(integrated_env):
    cf_client, _ = integrated_env
    up_gen = cf_client.post(
        "/api/knowledge/documents/upload",
        data={"category": "general"},
        files={
            "file": (
                "certifications_note.md",
                b"# Certifications\nAWS Certified Solutions Architect and Kubernetes CKA credentials.",
                "text/markdown",
            )
        },
    )
    assert up_gen.status_code == 200

    sid = _create_session(cf_client, "Category Fallback")
    # Heuristic infers category 'resume' for 'certification', while document is stored under 'general'
    res = cf_client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "What certification credentials are in my uploaded notes?"},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["route"] == "PERSONAL_RAG"
    assert len(body["citations"]) >= 1
    assert any(d["filename"] == "certifications_note.md" for d in body["active_documents"])


def test_13_fast_path_greeting_and_sliding_window(integrated_env, monkeypatch):
    import backend.orchestration.nodes as nodes_mod
    from backend.config import settings as cf_settings

    cf_client, _ = integrated_env
    sid = _create_session(cf_client, "Latency Check")

    orig_load = nodes_mod.load_recent_history

    def fail_history(*args, **kwargs):
        raise AssertionError("load_recent_history must be bypassed on fast-path greetings!")

    monkeypatch.setattr(nodes_mod, "load_recent_history", fail_history)
    greet = cf_client.post("/api/chat/message", json={"session_id": sid, "text": "hello"})
    assert greet.status_code == 200
    g_body = greet.json()
    assert g_body["route"] == "DIRECT_CONVERSATION"
    assert g_body["citations"] == []
    assert g_body["active_documents"] == []
    assert any(
        s.get("node") == "normalize_input" and s.get("stage") == "fast_path"
        for s in g_body["workflow_steps"]
    )

    monkeypatch.setattr(nodes_mod, "load_recent_history", orig_load)
    monkeypatch.setattr(cf_settings, "CHAT_HISTORY_WINDOW", 4)
    for i in range(4):
        cf_client.post("/api/chat/message", json={"session_id": sid, "text": f"Note item {i}: working on project {i}."})

    windowed = nodes_mod.load_recent_history(sid)
    assert len(windowed) == 4


def test_14_gateway_upload_size_limit_filename_sanitization_and_prompt_cap(integrated_env):
    cf_client, _ = integrated_env

    # 1. Empty upload -> 400
    empty_res = cf_client.post(
        "/api/knowledge/documents/upload",
        data={"category": "general"},
        files={"file": ("empty.md", b"", "text/markdown")},
    )
    assert empty_res.status_code == 400

    # 2. Oversized upload (>25 MB) rejected in Gateway with 413
    oversized_bytes = b"x" * (25 * 1024 * 1024 + 64)
    big_res = cf_client.post(
        "/api/knowledge/documents/upload",
        data={"category": "general"},
        files={"file": ("too_big.md", oversized_bytes, "text/markdown")},
    )
    assert big_res.status_code == 413
    assert "25 MB" in big_res.json()["detail"]

    # 3. Path traversal & control characters stripped before forwarding/indexing
    from backend.routers.knowledge import _sanitize_upload_filename

    assert _sanitize_upload_filename("..\\..\\secret/sub\\clean\x00\n_note.md") == "clean_note.md"
    assert _sanitize_upload_filename("../../") == "document.md"

    dirty_name = "..\\..\\secret/sub\\clean_note.md"
    clean_res = cf_client.post(
        "/api/knowledge/documents/upload",
        data={"category": "general"},
        files={"file": (dirty_name, b"# Clean\nSanitized filename verification content.", "text/markdown")},
    )
    assert clean_res.status_code == 200, clean_res.text
    body = clean_res.json()
    assert body["filename"] == "clean_note.md"
    detail = cf_client.get(f"/api/knowledge/documents/{body['document_id']}")
    assert detail.status_code == 200
    assert detail.json()["filename"] == "clean_note.md"

    # 4. ChatMessageRequest.text > 16000 chars rejected with 422
    sid = _create_session(cf_client, "Prompt Cap")
    too_long = cf_client.post("/api/chat/message", json={"session_id": sid, "text": "a" * 16001})
    assert too_long.status_code == 422


def test_15_sse_stream_headers_and_midstream_error_framing(integrated_env, monkeypatch):
    import json
    import backend.routers.chat as chat_mod

    cf_client, _ = integrated_env
    sid = _create_session(cf_client, "SSE Hardening")

    # 1. Verify SSE proxy headers on normal streaming response
    with cf_client.stream(
        "POST",
        "/api/chat/message",
        json={"session_id": sid, "text": "hello", "stream": True},
    ) as resp:
        assert resp.status_code == 200
        assert resp.headers.get("cache-control") == "no-cache"
        assert resp.headers.get("x-accel-buffering") == "no"
        assert resp.headers.get("connection") == "keep-alive"
        list(resp.iter_lines())

    # 2. Verify mid-stream exception emits structured SSE error event
    async def failing_turn(**kwargs):
        yield {"type": "workflow_step", "node": "intent_router", "stage": "started"}
        raise RuntimeError("Simulated mid-stream crash")

    monkeypatch.setattr(chat_mod, "run_orchestrated_turn", failing_turn)

    events = []
    with cf_client.stream(
        "POST",
        "/api/chat/message",
        json={"session_id": sid, "text": "trigger error", "stream": True},
    ) as err_resp:
        assert err_resp.status_code == 200
        for line in err_resp.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

    assert any(
        ev.get("type") == "error"
        and ev.get("message") == "An internal error occurred while generating the response."
        for ev in events
    )


def test_16_sse_stream_emits_error_without_done_on_gemini_truncation(integrated_env, monkeypatch):
    import json
    import backend.routers.chat as chat_mod
    from backend.services.gemini_client import GeminiStreamError

    cf_client, _ = integrated_env
    sid = _create_session(cf_client, "SSE Truncation Guard")

    async def truncated_turn(**kwargs):
        yield {"type": "token", "content": "**Client Implementation"}
        raise GeminiStreamError("Response generation ended early (MAX_TOKENS).", finish_reason="MAX_TOKENS", emitted=True)

    monkeypatch.setattr(chat_mod, "run_orchestrated_turn", truncated_turn)

    events = []
    with cf_client.stream(
        "POST",
        "/api/chat/message",
        json={"session_id": sid, "text": "trigger truncation", "stream": True},
    ) as resp:
        assert resp.status_code == 200
        for line in resp.iter_lines():
            if line.startswith("data: "):
                events.append(json.loads(line[6:]))

    assert any(
        ev.get("type") == "error" and "MAX_TOKENS" in (ev.get("message") or "")
        for ev in events
    )
    assert not any(ev.get("type") == "done" for ev in events)
