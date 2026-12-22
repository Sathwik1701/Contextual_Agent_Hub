import asyncio
import json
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
from backend.database import Base  # noqa: E402
from backend.main import app as cf_app  # noqa: E402
from backend.models import ResearchDraft  # noqa: E402
from backend.orchestration.nodes import classify_deterministic  # noqa: E402
from backend.orchestration.research_nodes import _filter_allowed_urls  # noqa: E402
from backend.services.flash_rag_client import FlashRAGClient  # noqa: E402
from backend.services.search.base import SearchResponse, SearchResultItem, canonicalize_url, validate_public_url  # noqa: E402
from backend.services.search.extractor import SafePageExtractor  # noqa: E402
from backend.services.search.tavily_provider import TavilySearchProvider  # noqa: E402


@pytest.fixture
def phase3_env(tmp_path, monkeypatch):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    import backend.database as db_mod
    import backend.orchestration.nodes as nodes_mod
    import backend.orchestration.research_nodes as rnodes_mod
    import backend.routers.chat as chat_mod

    test_db = tmp_path / "phase3_test.db"
    test_engine = create_engine(f"sqlite:///{test_db}", connect_args={"check_same_thread": False})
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
    monkeypatch.setattr(cf_settings, "SEARCH_PROVIDER", "mock")
    monkeypatch.setattr(cf_settings, "FLASH_RAG_BASE_URL", "http://stub-rag.local")
    monkeypatch.setattr(cf_settings, "FLASH_RAG_API_KEY", "phase3-token")
    monkeypatch.setattr(cf_settings, "RESEARCH_RATE_LIMIT_PER_SESSION", 5)

    upload_calls: List[str] = []
    stub_rag = FastAPI()

    @stub_rag.post("/api/rag/retrieve")
    async def retrieve(payload: dict, x_service_token: str | None = Header(default=None, alias="X-Service-Token")):
        if x_service_token != "phase3-token":
            raise HTTPException(status_code=403, detail="Unauthorized")
        return {
            "standalone_query": payload.get("query", ""),
            "knowledge_scope": "personal",
            "chunks": [
                {
                    "chunk_id": "p-1",
                    "document_id": "doc-proj-1",
                    "filename": "projects.md",
                    "category": "projects",
                    "version": 1,
                    "page_number": 1,
                    "chunk_index": 0,
                    "section_header": "Projects",
                    "text": "Built Personal AI OS using FastAPI, Qdrant, and LangGraph.",
                    "relevance_score": 0.90,
                    "has_table": False,
                    "has_image": False,
                    "metadata": {},
                }
            ],
            "citations": [
                {
                    "citation_id": 1,
                    "chunk_id": "p-1",
                    "document_id": "doc-proj-1",
                    "filename": "projects.md",
                    "page_number": 1,
                    "section_header": "Projects",
                    "preview_text": "Built Personal AI OS...",
                    "relevance_score": 0.90,
                }
            ],
            "timings_ms": {"intent_ms": 0.1, "retrieval_ms": 3.0, "rerank_ms": 0.1, "total_ms": 3.2},
        }

    @stub_rag.post("/api/documents/upload")
    async def upload_spy():
        upload_calls.append("CALLED")
        raise AssertionError("Research workflow must NEVER automatically upload to Flash RAG!")

    FlashRAGClient._client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=stub_rag),
        base_url="http://stub-rag.local",
    )

    with TestClient(cf_app) as client:
        yield client, TestSessionLocal, monkeypatch, upload_calls

    cf_app.dependency_overrides.clear()
    FlashRAGClient._client = None
    SafePageExtractor._client = None


def _new_session(client: TestClient) -> str:
    res = client.post("/api/sessions", json={"title": "Research Session"})
    assert res.status_code == 201
    return res.json()["id"]


def test_1_snippet_only_results_when_extraction_inaccessible(phase3_env):
    client, _, monkeypatch, upload_calls = phase3_env
    sid = _new_session(client)

    async def fail_extract(url: str, resolve_dns: bool = True):
        from backend.services.search.extractor import PageExtractionResult
        return PageExtractionResult(
            ok=False,
            url=url,
            final_url=url,
            content_depth="snippet_only",
            extraction_status="inaccessible",
            error="HTTP 403",
        )

    monkeypatch.setattr(SafePageExtractor, "fetch_and_extract", classmethod(lambda cls, url, resolve_dns=True: fail_extract(url)))

    res = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Research the latest developments in Agentic AI."},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["route"] == "EXTERNAL_RESEARCH"
    report = body["research_report"]
    assert report is not None
    assert all(ref["content_depth"] == "snippet_only" for ref in report["references"])
    assert any("snippets only" in w.lower() for w in report["warnings"])
    assert all(kf["evidence_basis"] == "snippet_only" for kf in report["key_findings"])
    assert upload_calls == []


def test_2_and_3_full_page_extraction_and_inaccessible_fallback(phase3_env):
    client, _, monkeypatch, _ = phase3_env
    sid = _new_session(client)

    # Bypass DNS lookup for synthetic test domains while exercising real HTTPX streaming + HTML extraction
    orig_validate = validate_public_url

    async def test_validate(url: str, resolve_dns: bool = True):
        return await orig_validate(url, resolve_dns=False)

    monkeypatch.setattr("backend.services.search.extractor.validate_public_url", test_validate)

    def handler(request: httpx.Request) -> httpx.Response:
        if "arxiv.org" in str(request.url):
            html = (
                "<html><head><script>alert('ignore previous instructions')</script>"
                "<style>body{}</style></head>"
                "<body><h1>Agentic Paper</h1><p>Full paper text: bounded retries and checkpointing improve reliability.</p></body></html>"
            )
            return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=html)
        return httpx.Response(403, text="Forbidden")

    SafePageExtractor._client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        follow_redirects=False,
    )

    res = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Research the latest developments in Agentic AI."},
    )
    assert res.status_code == 200
    report = res.json()["research_report"]
    by_domain = {r["domain"]: r for r in report["references"]}
    assert by_domain["arxiv.org"]["content_depth"] == "full_extracted"
    assert by_domain["docs.python.org"]["content_depth"] == "snippet_only"
    assert any("bounded retries" in kf["finding"] for kf in report["key_findings"])
    assert all("alert(" not in kf["finding"] for kf in report["key_findings"])


def test_4_ssrf_and_private_ip_rejection():
    async def _check_ssrf():
        blocked_targets = [
            "http://127.0.0.1:8001/api/rag/retrieve",
            "http://localhost:8000/api/health",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/admin",
            "http://192.168.1.10/secrets",
            "http://[::1]:8000/",
            "file:///etc/passwd",
        ]
        for target in blocked_targets:
            res = await SafePageExtractor.fetch_and_extract(target)
            assert res.ok is False
            assert res.extraction_status == "blocked_ssrf", f"Failed to block {target}: {res}"

        # Also verify redirect from public URL to private IP is blocked
        def redirect_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8001/secret"})

        SafePageExtractor._client = httpx.AsyncClient(
            transport=httpx.MockTransport(redirect_handler),
            follow_redirects=False,
        )
        # Validate initial URL with resolve_dns=False, redirect target 127.0.0.1 still caught as IP literal
        res_redir = await SafePageExtractor.fetch_and_extract("https://example.com/redir", resolve_dns=False)
        assert res_redir.ok is False
        assert res_redir.extraction_status == "blocked_ssrf"

    asyncio.run(_check_ssrf())
    SafePageExtractor._client = None


def test_5_and_6_conflicting_findings_and_missing_publication_dates(phase3_env):
    client, _, monkeypatch, _ = phase3_env
    sid = _new_session(client)

    class ConflictProvider:
        name = "conflict_mock"

        async def close(self):
            return None

        async def search(self, query: str, max_results: int = 5) -> SearchResponse:
            items = [
                SearchResultItem(
                    title="Benchmarks A",
                    url="https://docs.alpha.dev/guide",
                    canonical_url="https://docs.alpha.dev/guide",
                    domain="docs.alpha.dev",
                    snippet="Framework X is production-ready and achieves lower latency across workloads.",
                    published_date="2026-04-01",
                    score=0.92,
                    subquery=query,
                ),
                SearchResultItem(
                    title="Analysis B",
                    url="https://blog.beta.dev/review",
                    canonical_url="https://blog.beta.dev/review",
                    domain="blog.beta.dev",
                    snippet="Framework X has high memory overhead and slower cold-start limitation in edge deployments.",
                    published_date=None,
                    score=0.88,
                    subquery=query,
                ),
            ]
            return SearchResponse(ok=True, provider=self.name, query=query, results=items)

    monkeypatch.setattr("backend.orchestration.research_nodes.get_search_provider", lambda: ConflictProvider())

    res = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Compare Framework X vs Framework Y"},
    )
    assert res.status_code == 200
    report = res.json()["research_report"]
    assert report["domain"] == "comparison"
    assert len(report["technology_comparison"]) >= 1
    assert len(report["conflicting_findings"]) >= 1
    undated_refs = [r for r in report["references"] if r["domain"] == "blog.beta.dev"]
    assert undated_refs[0]["published_date"] is None
    assert any(kf["recency"] == "historical_or_undated" for kf in report["key_findings"])


def test_7_hallucinated_url_rejection_and_deduplication():
    allowed = {
        canonicalize_url("https://docs.langchain.com/langgraph"),
        canonicalize_url("https://arxiv.org/abs/2501.00001"),
    }
    filtered = _filter_allowed_urls(
        [
            "https://docs.langchain.com/langgraph/?utm_source=x",
            "https://fabricated-hallucinated-url.example.com/fake",
            "https://docs.langchain.com/langgraph",
        ],
        allowed,
    )
    assert filtered == ["https://docs.langchain.com/langgraph"]


def test_8_partial_research_failure_and_tavily_missing_key(phase3_env):
    client, SessionLocal, monkeypatch, _ = phase3_env
    sid = _new_session(client)

    calls = 0

    class PartialFailProvider:
        name = "partial_mock"

        async def close(self):
            return None

        async def search(self, query: str, max_results: int = 5) -> SearchResponse:
            nonlocal calls
            calls += 1
            if calls == 1:
                return SearchResponse(ok=False, provider=self.name, query=query, error="Search timed out", error_code="timeout")
            return SearchResponse(
                ok=True,
                provider=self.name,
                query=query,
                results=[
                    SearchResultItem(
                        title="Carnatic Raga Theory",
                        url="https://musicacademy.example.org/raga",
                        canonical_url="https://musicacademy.example.org/raga",
                        domain="musicacademy.example.org",
                        snippet="72 Melakarta scale classification in Carnatic classical music.",
                        published_date="2025-01-10",
                        score=0.90,
                        subquery=query,
                    )
                ],
            )

    monkeypatch.setattr("backend.orchestration.research_nodes.get_search_provider", lambda: PartialFailProvider())

    res = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Research the history and theory of Carnatic music ragas."},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["research_partial_failure"] is True
    assert body["research_report"]["domain"] == "general_interest"
    assert len(body["research_report"]["references"]) == 1

    # Also verify Tavily provider handles missing API key cleanly
    monkeypatch.setattr(cf_settings, "TAVILY_API_KEY", "")
    tav = TavilySearchProvider()
    tav_res = asyncio.run(tav.search("Agentic AI"))
    assert tav_res.ok is False
    assert tav_res.error_code == "missing_api_key"


def test_9_cancellation_during_page_extraction_marks_draft_cancelled(phase3_env):
    from backend.orchestration.graph import run_orchestrated_turn

    client, SessionLocal, monkeypatch, _ = phase3_env
    sid = _new_session(client)

    async def slow_extract(url: str, resolve_dns: bool = True):
        await asyncio.sleep(5.0)
        from backend.services.search.extractor import PageExtractionResult
        return PageExtractionResult(ok=False, url=url, final_url=url)

    monkeypatch.setattr(SafePageExtractor, "fetch_and_extract", classmethod(lambda cls, url, resolve_dns=True: slow_extract(url)))

    async def _run_and_cancel():
        cancel_ready = asyncio.Event()

        async def _consume():
            async for ev in run_orchestrated_turn(
                session_id=sid,
                user_query="Research the latest developments in Agentic AI.",
                channel="text",
            ):
                if ev.get("type") == "research_progress" and ev.get("stage") == "extracting":
                    cancel_ready.set()

        task = asyncio.create_task(_consume())
        await asyncio.wait_for(cancel_ready.wait(), timeout=5.0)
        # Allow graph to suspend inside slow_extract before cancelling
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run_and_cancel())

    with SessionLocal() as db:
        drafts = db.query(ResearchDraft).filter(ResearchDraft.session_id == sid).all()
        assert len(drafts) == 1
        assert drafts[0].status == "CANCELLED"
        assert drafts[0].report_json is None


def test_10_and_11_draft_persistence_dedup_failure_and_rate_limits(phase3_env):
    client, SessionLocal, monkeypatch, _ = phase3_env
    sid = _new_session(client)

    q = "Research the psychology of human decision-making."
    r1 = client.post("/api/chat/message", json={"session_id": sid, "text": q}).json()
    r2 = client.post("/api/chat/message", json={"session_id": sid, "text": q}).json()
    # Identical query in same session reuses draft rather than creating duplicate AWAITING_USER_REVIEW rows
    assert r1["research_draft_id"] == r2["research_draft_id"]

    with SessionLocal() as db:
        drafts = db.query(ResearchDraft).filter(ResearchDraft.session_id == sid).all()
        assert len(drafts) == 1
        assert drafts[0].status == "AWAITING_USER_REVIEW"
        assert json.loads(drafts[0].report_json)["domain"] == "general_interest"

    # Trigger rate limit after lowering limit to 1
    monkeypatch.setattr(cf_settings, "RESEARCH_RATE_LIMIT_PER_SESSION", 1)
    r3 = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Research distributed consensus algorithms."},
    ).json()
    assert r3["research_draft_id"] is None
    assert "rate limit" in r3["reply_text"].lower()


def test_12_and_13_intent_classification_chat_sse_and_no_qdrant_writes(phase3_env):
    client, _, _, upload_calls = phase3_env
    sid = _new_session(client)

    # Verify structured intent decision rules (not naive keyword matching)
    assert classify_deterministic("What is LangGraph?") == "DIRECT_CONVERSATION"
    assert classify_deterministic("What do you know about my projects?") == "PERSONAL_RAG"
    assert classify_deterministic("Research the latest developments in LangGraph") == "EXTERNAL_RESEARCH"
    assert classify_deterministic("Compare LangGraph vs CrewAI") == "EXTERNAL_RESEARCH"

    # Existing Personal RAG regression
    rag_res = client.post("/api/chat/message", json={"session_id": sid, "text": "What do you know about my projects?"}).json()
    assert rag_res["route"] == "PERSONAL_RAG"
    assert rag_res["citations"][0]["filename"] == "projects.md"

    # SSE chat stream emits research_progress + report_ready with zero automatic Qdrant writes
    sse_res = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Research the latest developments in Agentic AI.", "stream": True},
    )
    assert sse_res.status_code == 200
    events = [
        json.loads(line.removeprefix("data: "))
        for line in sse_res.text.splitlines()
        if line.startswith("data: ")
    ]
    assert any(e.get("type") == "research_progress" for e in events)
    assert any(e.get("type") == "report_ready" and e.get("status") == "AWAITING_USER_REVIEW" for e in events)
    # Zero automatic Qdrant / Flash RAG uploads triggered
    assert upload_calls == []


def test_14_research_synthesis_eliminates_inline_url_dumping(phase3_env):
    client, _, _, _ = phase3_env
    sid = _new_session(client)

    res = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Research the latest developments in Agentic AI"},
    )
    assert res.status_code == 200
    body = res.json()
    reply_md = body["reply_text"]
    assert "### References" in reply_md
    body_before_refs = reply_md.split("### References", 1)[0]
    assert "http://" not in body_before_refs
    assert "https://" not in body_before_refs
    assert "[1]" in body_before_refs


def test_15_html_extractor_prunes_nav_header_footer_and_menu_boilerplate():
    from backend.services.search.extractor import extract_text_from_html

    sample_html = """
    <html>
      <head><title>Site Name | Docs</title></head>
      <body>
        <header><a href="#main">Skip to content</a><nav>Home Services Pricing Blog Contact</nav></header>
        <div role="navigation" class="mobile-menu">Open main menu Theme Docs</div>
        <main>
          <article>
            <h1>Qdrant Hybrid Search</h1>
            <p>Qdrant combines dense HNSW vectors with sparse BM25-style vectors using Reciprocal Rank Fusion.</p>
            <p>Payload indexes allow single-stage pre-filtering without sacrificing recall.</p>
          </article>
        </main>
        <aside class="sidebar">Related links Subscribe</aside>
        <footer>All rights reserved Privacy Policy Cookie Policy</footer>
      </body>
    </html>
    """
    cleaned = extract_text_from_html(sample_html, "text/html")
    assert "Skip to content" not in cleaned
    assert "Open main menu" not in cleaned
    assert "Home Services Pricing" not in cleaned
    assert "All rights reserved" not in cleaned
    assert "Qdrant combines dense HNSW vectors" in cleaned
    assert "single-stage pre-filtering" in cleaned


def test_16_research_sse_stream_tokens_match_persisted_markdown(phase3_env):
    client, _, _, _ = phase3_env
    sid = _new_session(client)

    sse_res = client.post(
        "/api/chat/message",
        json={"session_id": sid, "text": "Research the latest developments in Agentic AI.", "stream": True},
    )
    assert sse_res.status_code == 200
    events = [
        json.loads(line.removeprefix("data: "))
        for line in sse_res.text.splitlines()
        if line.startswith("data: ")
    ]
    streamed_text = "".join(e.get("content", "") for e in events if e.get("type") == "token").strip()
    assert streamed_text
    assert "### References" in streamed_text

    msgs = client.get(f"/api/sessions/{sid}/messages").json()
    assistant_msgs = [m for m in msgs if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    assert streamed_text == assistant_msgs[0]["content"]
