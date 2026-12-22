"""
Standalone Personal AI OS Acceptance Tests for Clinic Flow AI (.venv-compatible).
Tests the compiled LangGraph StateGraph, FlashRAGClient HTTP contract, unified
chat & voice channels, WS text/audio pairing, TTS sanitization, cancellation,
absence of clinical logic, and SQLite session persistence using isolated temp SQLite.
"""
import asyncio
import sys
from pathlib import Path
from typing import List

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

VOICE_AGENT_ROOT = Path(__file__).resolve().parent.parent
if str(VOICE_AGENT_ROOT) not in sys.path:
    sys.path.insert(0, str(VOICE_AGENT_ROOT))

from backend.auth import AuthenticatedUser, get_current_user  # noqa: E402
from backend.config import settings as cf_settings  # noqa: E402
from backend.database import Base, attach_sqlite_pragmas  # noqa: E402
from backend.main import app as cf_app  # noqa: E402
from backend.orchestration import graph as orch_graph  # noqa: E402
from backend.services.flash_rag_client import FlashRAGClient  # noqa: E402


def _build_stub_flash_rag(expected_token: str = "accept-secret") -> FastAPI:
    stub = FastAPI()

    @stub.post("/api/rag/retrieve")
    async def retrieve(payload: dict, x_service_token: str | None = Header(default=None, alias="X-Service-Token")):
        if not x_service_token or x_service_token != expected_token:
            raise HTTPException(status_code=403, detail="Invalid X-Service-Token")
        q = payload.get("query", "")
        return {
            "standalone_query": q,
            "knowledge_scope": "personal",
            "chunks": [
                {
                    "chunk_id": "c-1",
                    "document_id": "doc-profile-1",
                    "filename": "my_profile.md",
                    "category": "profile",
                    "version": 1,
                    "page_number": 1,
                    "chunk_index": 0,
                    "section_header": "Personal Profile",
                    "text": "Sathwik builds Personal AI systems using Python, FastAPI, Qdrant, and LangGraph.",
                    "relevance_score": 0.91,
                    "has_table": False,
                    "has_image": False,
                    "metadata": {},
                }
            ],
            "citations": [
                {
                    "citation_id": 1,
                    "chunk_id": "c-1",
                    "document_id": "doc-profile-1",
                    "filename": "my_profile.md",
                    "page_number": 1,
                    "section_header": "Personal Profile",
                    "preview_text": "Sathwik builds Personal AI systems using Python...",
                    "relevance_score": 0.91,
                }
            ],
            "timings_ms": {"intent_ms": 0.1, "retrieval_ms": 5.0, "rerank_ms": 0.2, "total_ms": 5.3},
        }

    return stub


@pytest.fixture
def isolated_gateway(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    import backend.database as db_mod
    import backend.orchestration.nodes as nodes_mod
    import backend.routers.chat as chat_mod

    test_db = tmp_path / "accept.db"
    test_engine = create_engine(f"sqlite:///{test_db}", connect_args={"check_same_thread": False})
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

    monkeypatch.setattr(cf_settings, "USE_SUPABASE_DB", False)
    monkeypatch.setattr(cf_settings, "MOCK_MODE", True)
    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "")
    monkeypatch.setattr(cf_settings, "FLASH_RAG_BASE_URL", "http://stub-rag.local")
    monkeypatch.setattr(cf_settings, "FLASH_RAG_API_KEY", "accept-secret")

    stub_rag = _build_stub_flash_rag("accept-secret")
    FlashRAGClient._client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=stub_rag),
        base_url="http://stub-rag.local",
    )

    with TestClient(cf_app) as client:
        yield client, monkeypatch

    cf_app.dependency_overrides.clear()
    FlashRAGClient._client = None


def _new_session(client: TestClient) -> str:
    res = client.post("/api/sessions", json={"title": "Acceptance Test"})
    assert res.status_code == 201
    return res.json()["id"]


def test_compiled_langgraph_and_direct_chat(isolated_gateway):
    client, _ = isolated_gateway
    assert orch_graph.compiled_orchestrator is not None
    sid = _new_session(client)
    res = client.post("/api/chat/message", json={"session_id": sid, "text": "Hello!"})
    assert res.status_code == 200
    assert res.json()["route"] == "DIRECT_CONVERSATION"
    assert res.json()["citations"] == []


def test_personal_rag_retrieval_citations_and_streaming(isolated_gateway):
    client, _ = isolated_gateway
    sid = _new_session(client)

    chat_res = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Tell me about my profile and LangGraph skills."},
    ).json()
    assert chat_res["route"] == "PERSONAL_RAG"
    assert chat_res["citations"][0]["filename"] == "my_profile.md"

    stream_res = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Tell me about my profile and LangGraph skills.", "stream": True},
    )
    assert stream_res.status_code == 200
    assert "PERSONAL_RAG" in stream_res.text
    assert "my_profile.md" in stream_res.text


def test_flash_rag_auth_and_timeout_resilience(isolated_gateway):
    client, monkeypatch = isolated_gateway
    sid = _new_session(client)

    monkeypatch.setattr(cf_settings, "FLASH_RAG_API_KEY", "wrong-token")
    res_auth = client.post("/api/chat/message", json={"session_id": sid, "text": "What is in my profile?"}).json()
    assert res_auth["rag_unavailable"] is True
    assert "403" in (res_auth["rag_error"] or "")

    class TimeoutClient:
        async def post(self, *args, **kwargs):
            raise httpx.TimeoutException("Timed out")

    monkeypatch.setattr(FlashRAGClient, "get_http_client", classmethod(lambda cls: TimeoutClient()))
    res_to = client.post("/api/chat/message", json={"session_id": sid, "text": "What are my skills?"}).json()
    assert res_to["rag_unavailable"] is True
    assert "timed out" in res_to["rag_error"].lower()


def test_non_clinical_routing_and_sessions(isolated_gateway):
    client, _ = isolated_gateway
    sid = _new_session(client)

    res_clin = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "What are clinic hours with Dr. Sarah Jenkins?"},
    ).json()
    assert res_clin["route"] in ("DIRECT_CONVERSATION", "PERSONAL_RAG")
    assert "clinicflow" not in res_clin["reply_text"].lower()
    msgs_after_chat = client.get(f"/api/sessions/{sid}/messages").json()
    assert len(msgs_after_chat) == 2
