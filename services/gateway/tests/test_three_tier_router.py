import asyncio
from pathlib import Path
import sys

from datetime import datetime
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.auth import AuthenticatedUser, get_current_user
from backend.config import settings as cf_settings
import backend.database as db_mod
from backend.database import Base
from backend.main import app as cf_app
import backend.orchestration.nodes as nodes_mod
import backend.orchestration.research_nodes as rnodes_mod
from backend.orchestration.research_schemas import ResearchReference, ResearchReport
from backend.orchestration.time_context import build_live_time_context
from backend.routers.sessions import _serialize_utc_dt
from backend.services.search.base import SearchResponse, SearchResultItem


def _isolated_client(tmp_path, monkeypatch):
    db_file = tmp_path / "router_test.db"
    test_engine = create_engine(f"sqlite:///{db_file}", connect_args={"check_same_thread": False})
    db_mod.attach_sqlite_pragmas(test_engine)
    Base.metadata.create_all(bind=test_engine)
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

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
    return TestClient(cf_app)


def test_live_time_context_contains_utc_and_local_anchor():
    ctx = build_live_time_context()
    assert "LIVE CLOCK CONTEXT" in ctx
    assert "UTC" in ctx
    assert "Local server time" in ctx


def test_three_tier_routing_sample_queries(tmp_path, monkeypatch):
    with _isolated_client(tmp_path, monkeypatch) as client:
        sid = client.post("/api/sessions", json={"title": "3-Tier Check"}).json()["id"]

        # 1. DIRECT_CHAT (fast path + general conceptual chat)
        r_direct = client.post("/api/chat/message", json={"session_id": sid, "text": "hello"})
        assert r_direct.status_code == 200
        assert r_direct.json()["route"] == "DIRECT_CONVERSATION"

        # 2. QUICK_WEB_SEARCH (time-sensitive news lookup bypasses planner & HTML extraction)
        recorded_calls = []

        class SpyQuickProvider:
            name = "spy_tavily"

            async def close(self):
                return None

            async def search(self, query, max_results=5, *, search_depth="advanced", topic=None, time_range=None, days=None):
                recorded_calls.append({
                    "query": query,
                    "max_results": max_results,
                    "search_depth": search_depth,
                    "topic": topic,
                    "time_range": time_range,
                    "days": days,
                })
                return SearchResponse(
                    ok=True,
                    provider=self.name,
                    query=query,
                    results=[
                        SearchResultItem(
                            title="Breaking Tech Update",
                            url="https://news.example.com/today",
                            canonical_url="https://news.example.com/today",
                            domain="news.example.com",
                            snippet="Latest announcement released today with updated benchmarks.",
                            published_date="2026-12-15",
                            score=0.95,
                            subquery=query,
                        )
                    ],
                )

        monkeypatch.setattr(nodes_mod, "get_search_provider", lambda: SpyQuickProvider())
        monkeypatch.setattr(
            rnodes_mod,
            "plan_research_node",
            lambda *a, **k: (_ for _ in ()).throw(AssertionError("Deep planner must NOT run on QUICK_WEB_SEARCH!")),
        )

        r_quick = client.post(
            "/api/chat/message",
            json={"session_id": sid, "text": "What is the latest breaking news in AI today?"},
        )
        assert r_quick.status_code == 200
        q_body = r_quick.json()
        assert q_body["route"] == "QUICK_WEB_SEARCH"
        assert q_body["research_draft_id"] is None
        assert len(recorded_calls) == 1
        assert recorded_calls[0]["search_depth"] == "basic"
        assert recorded_calls[0]["topic"] == "news"
        assert recorded_calls[0]["time_range"] == "day"
        assert recorded_calls[0]["days"] == 1
        assert "Latest announcement" in q_body["reply_text"]

        # 3. EXTERNAL_RESEARCH (explicit deep research triggers multi-step research & draft)
        r_deep = client.post(
            "/api/chat/message",
            json={"session_id": sid, "text": "Research the latest developments in Agentic AI and compare frameworks"},
        )
        assert r_deep.status_code == 200
        d_body = r_deep.json()
        assert d_body["route"] == "EXTERNAL_RESEARCH"
        assert d_body["research_draft_id"] is not None
        assert d_body["research_report"] is not None

    cf_app.dependency_overrides.clear()


def test_meta_feedback_and_personal_research_routing(tmp_path, monkeypatch):
    client = _isolated_client(tmp_path, monkeypatch)
    with client:
        sid = client.post("/api/sessions", json={"title": "Feedback & Resume Test"}).json()["id"]

        # 1. Local date/time queries must route directly to DIRECT_CHAT (not QUICK_WEB_SEARCH)
        for q_time in ("current time", "what is todays date"):
            dt_fast = nodes_mod._high_confidence_deterministic_route(q_time)
            assert dt_fast is not None
            assert dt_fast.route_tier == "DIRECT_CHAT"
            assert dt_fast.needs_rag is False
            r_time = client.post("/api/chat/message", json={"session_id": sid, "text": q_time})
            assert r_time.status_code == 200
            assert r_time.json()["route"] == "DIRECT_CONVERSATION"

        # 2. Broad deterministic fast-path must NOT intercept non-trivial queries;
        # complaints mentioning "research" route to DIRECT_CHAT (never EXTERNAL_RESEARCH)
        assert nodes_mod._high_confidence_deterministic_route("the research you did is terrible") is None
        r_complaint = client.post(
            "/api/chat/message",
            json={"session_id": sid, "text": "the research you did is terrible"},
        )
        assert r_complaint.status_code == 200
        c_body = r_complaint.json()
        assert c_body["route"] == "DIRECT_CONVERSATION"
        assert c_body["research_draft_id"] is None

        # 3. Personal resume + external research sets needs_rag=True AND wires gather_context -> plan_research
        decision = nodes_mod.classify_structured_deterministic(
            "based on my resume, research companies hiring for my skills"
        )
        assert decision.route_tier == "EXTERNAL_RESEARCH"
        assert decision.needs_rag is True

        # Verify graph edge routes intent_router -> gather_context -> plan_research
        import backend.orchestration.graph as graph_mod
        assert graph_mod._route_after_intent({"route_tier": "EXTERNAL_RESEARCH", "needs_rag": True}) == "gather_context"
        assert graph_mod._route_after_gather_context({"route_tier": "EXTERNAL_RESEARCH", "needs_rag": True}) == "plan_research"

        # Verify plan_research_node injects RAG chunks even if called directly with needs_rag=True
        async def fake_retrieve_personal(state):
            return {
                "retrieved_chunks": [
                    {
                        "document_id": "resume-1",
                        "filename": "Sathwik_Resume.pdf",
                        "category": "career",
                        "score": 0.91,
                        "text": "Skills: Python, FastAPI, LangGraph, React, Qdrant",
                    }
                ],
                "citations": [{"document_id": "resume-1", "filename": "Sathwik_Resume.pdf"}],
            }

        monkeypatch.setattr(nodes_mod, "retrieve_personal_knowledge_node", fake_retrieve_personal)
        planned = asyncio.run(
            rnodes_mod.plan_research_node(
                {
                    "session_id": sid,
                    "user_query": "based on my resume, research companies hiring for my skills",
                    "needs_rag": True,
                    "intent_categories": ["career"],
                }
            )
        )
        assert planned["retrieved_chunks"]
        assert "Sathwik_Resume.pdf" in planned["retrieved_chunks"][0]["filename"]

        # Personal KB comparison query ("vs") must stay in PERSONAL_RAG, not trigger external web research
        kb_cmp = nodes_mod.classify_structured_deterministic(
            "From my personal knowledge base, summarize PyTorch vs JAX trade-offs"
        )
        assert kb_cmp.route_tier == "DIRECT_CHAT"
        assert kb_cmp.needs_rag is True

    cf_app.dependency_overrides.clear()


def test_normalize_str_list_and_utc_serialization():
    assert rnodes_mod._normalize_str_list("1. First takeaway\n2. Second takeaway") == [
        "First takeaway",
        "Second takeaway",
    ]
    assert rnodes_mod._normalize_str_list("Single application summary.") == [
        "Single application summary."
    ]
    # String passed directly into ResearchReport Pydantic model & rendered in Markdown never splits characters
    report = ResearchReport(
        topic="Companies hiring for Python & LangGraph",
        generated_at="2026-12-15T14:20:00Z",
        executive_summary="Targeted roles match your stack.",
        spoken_summary="Here are companies hiring for your stack.",
        practical_applications="AI startup roles building agentic workflows",
        recommendations="Tailor your resume to highlight FastAPI and Qdrant projects",
        references=[
            ResearchReference(
                id=1,
                title="AI Engineering Jobs",
                url="https://jobs.example.com/ai",
                domain="jobs.example.com",
                source_type="general_web",
                published_date="2026-12-15",
                retrieved_date="2026-12-15",
                content_depth="snippet_only",
                relevance_score=0.9,
            )
        ],
    )
    assert report.practical_applications == ["AI startup roles building agentic workflows"]
    md = rnodes_mod._format_report_markdown(report)
    assert "- AI startup roles building agentic workflows" in md
    assert "\n- A\n- I\n" not in md

    # Adaptive markdown synthesis renders cleanly without forcing rigid academic headings
    adaptive = ResearchReport(
        topic="Companies hiring for my skillset",
        generated_at="2026-12-15T14:20:00Z",
        executive_summary="Several AI-native companies match your FastAPI and LangGraph profile.",
        spoken_summary="Found matching companies.",
        adaptive_markdown=(
            "### Top Matching Companies\n"
            "| Company | Role | Skill Fit |\n"
            "| :--- | :--- | :--- |\n"
            "| ExampleAI | Backend AI Engineer | Python, FastAPI, LangGraph [1] |\n"
        ),
        references=report.references,
    )
    adaptive_md = rnodes_mod._format_report_markdown(adaptive)
    assert "### Top Matching Companies" in adaptive_md
    assert "### Conflicting Findings" not in adaptive_md
    assert "### Practical Applications" not in adaptive_md
    assert "### References" in adaptive_md

    assert _serialize_utc_dt(datetime(2026, 12, 15, 14, 20, 0)) == "2026-12-15T14:20:00Z"

    # Context block and fallback citations preserve page numbers
    chunks = [
        {
            "filename": "architecture.pdf",
            "category": "research",
            "page_number": 4,
            "section_header": "Hybrid RAG",
            "text": "Qdrant RRF fuses dense and sparse hits.",
        }
    ]
    ctx = nodes_mod._build_context_block(chunks)
    assert "Source: architecture.pdf, Page: 4" in ctx
    reply = nodes_mod._mock_or_fallback_reply({"route": "PERSONAL_RAG", "retrieved_chunks": chunks})
    assert "[Doc: architecture.pdf, Page: 4]" in reply


def test_build_context_block_enforces_budget_and_preserves_rank_and_pages():
    import backend.orchestration.nodes as nodes_mod

    chunks = [
        {
            "filename": "rank1.pdf",
            "category": "research",
            "page_number": 2,
            "section_header": "Overview",
            "text": "High priority first chunk that fits intact.",
        },
        {
            "filename": "rank2.pdf",
            "category": "projects",
            "page_number": 7,
            "section_header": "Details",
            "text": "Second ranked chunk " + ("detail " * 40),
        },
        {
            "filename": "rank3.pdf",
            "category": "notes",
            "page_number": 11,
            "section_header": "Appendix",
            "text": "Lowest priority chunk that must be omitted once budget is reached.",
        },
    ]

    # Budget allows chunk 1 intact and truncates chunk 2 cleanly while omitting chunk 3
    budget = 260
    ctx = nodes_mod._build_context_block(chunks, max_chars=budget)
    assert len(ctx) <= budget
    assert "[1] Source: rank1.pdf, Page: 2" in ctx
    assert "High priority first chunk that fits intact." in ctx
    assert "[2] Source: rank2.pdf, Page: 7" in ctx
    assert ctx.endswith("...")
    assert "[3] Source: rank3.pdf, Page: 11" not in ctx
    assert "Lowest priority chunk" not in ctx

    # Tiny budget where no chunk text fits cleanly returns empty string
    assert nodes_mod._build_context_block(chunks, max_chars=40) == ""


def test_clock_fast_path_and_hybrid_web_rag_routing():
    import backend.orchestration.nodes as nodes_mod

    assert nodes_mod.is_fast_chitchat("What is today's date and current time?") is True
    clock_reply = nodes_mod._fast_chitchat_reply("What is today's date and current time?")
    assert "Today is " in clock_reply and "UTC" in clock_reply

    hybrid = nodes_mod.classify_structured_deterministic(
        "Compare the latest Qdrant release version online with the minimum qdrant-client version listed in my Flash RAG audit."
    )
    assert hybrid.route_tier == "QUICK_WEB_SEARCH"
    assert hybrid.needs_rag is True


def test_scoped_document_ids_force_needs_rag(monkeypatch):
    import backend.orchestration.nodes as nodes_mod
    from backend.config import settings as cf_settings

    # 1. Deterministic fallback forces needs_rag=True when document_ids is non-empty
    det = nodes_mod.classify_structured_deterministic(
        "Summarize the main security gaps.",
        document_ids=["doc-audit-1"],
    )
    assert det.route_tier == "DIRECT_CHAT"
    assert det.needs_rag is True

    # Chitchat remains fast-path without triggering RAG even if document_ids are selected
    chitchat = nodes_mod.classify_structured_deterministic(
        "Hey there!",
        document_ids=["doc-audit-1"],
    )
    assert chitchat.needs_rag is False

    # 2. intent_router_node forces needs_rag=True even if Gemini returns needs_rag=False or None
    monkeypatch.setattr(nodes_mod, "get_stream_writer", lambda: (lambda _ev: None))
    monkeypatch.setattr(cf_settings, "MOCK_MODE", False)
    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "test-key")

    async def fake_llm_false(**_kwargs):
        return {
            "route_tier": "DIRECT_CHAT",
            "needs_rag": False,
            "is_time_sensitive": False,
            "response_style": "concise",
            "search_query": "Summarize the main security gaps.",
            "categories": [],
        }

    monkeypatch.setattr(nodes_mod.GeminiClient, "generate_json", staticmethod(fake_llm_false))
    out_llm_false = asyncio.run(
        nodes_mod.intent_router_node(
            {
                "session_id": "",
                "user_query": "Summarize the main security gaps.",
                "normalized_query": "Summarize the main security gaps.",
                "fast_path": False,
                "document_ids": ["doc-audit-1"],
                "chat_history": [],
            }
        )
    )
    assert out_llm_false["needs_rag"] is True
    assert out_llm_false["route"] == "PERSONAL_RAG"

    async def fake_llm_none(**_kwargs):
        return None

    monkeypatch.setattr(nodes_mod.GeminiClient, "generate_json", staticmethod(fake_llm_none))
    out_llm_none = asyncio.run(
        nodes_mod.intent_router_node(
            {
                "session_id": "",
                "user_query": "Summarize the main security gaps.",
                "normalized_query": "Summarize the main security gaps.",
                "fast_path": False,
                "document_ids": ["doc-audit-1"],
                "chat_history": [],
            }
        )
    )
    assert out_llm_none["needs_rag"] is True
    assert out_llm_none["route"] == "PERSONAL_RAG"


def test_adaptive_responder_prompt_guards_empty_rag_and_hybrid_web(monkeypatch):
    import backend.orchestration.nodes as nodes_mod
    from backend.config import settings as cf_settings

    # (a) Empty retrieved_chunks prompt omits [Doc: <filename>] citation format and forbids fake doc citations
    empty_rag_prompt = nodes_mod._build_adaptive_system_prompt(
        response_style="concise",
        channel="text",
        has_personal_chunks=False,
        has_web_hits=False,
        needs_rag=True,
    )
    assert "[Doc: <filename>" not in empty_rag_prompt
    assert "Do NOT emit any [Doc: ...] citations" in empty_rag_prompt
    assert "No personal documents matched this query." in empty_rag_prompt

    # Short-circuit on needs_rag=True with empty retrieved_chunks and no quick_hits emits zero [Doc: ...] tags
    monkeypatch.setattr(nodes_mod, "get_stream_writer", lambda: (lambda _ev: None))
    short_out = asyncio.run(
        nodes_mod.adaptive_responder_node(
            {
                "session_id": "",
                "user_query": "What is my blood group?",
                "normalized_query": "What is my blood group?",
                "route": "PERSONAL_RAG",
                "route_tier": "DIRECT_CHAT",
                "needs_rag": True,
                "retrieved_chunks": [],
                "quick_search_results": [],
                "chat_history": [],
                "channel": "text",
            }
        )
    )
    assert "[Doc:" not in short_out["response_text"]

    # (b) Hybrid web + RAG prompt forbids citing untrusted_web_snippet and enforces [Title](url)
    captured_messages = []

    async def fake_stream_text(*, messages, **_kwargs):
        captured_messages.append(messages)
        yield "Ok"

    monkeypatch.setattr(cf_settings, "MOCK_MODE", False)
    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(nodes_mod.GeminiClient, "stream_text", staticmethod(fake_stream_text))

    asyncio.run(
        nodes_mod.adaptive_responder_node(
            {
                "session_id": "",
                "user_query": "Compare latest Qdrant release online with my Flash RAG audit.",
                "normalized_query": "Compare latest Qdrant release online with my Flash RAG audit.",
                "route": "QUICK_WEB_SEARCH",
                "route_tier": "QUICK_WEB_SEARCH",
                "response_style": "comparison",
                "needs_rag": True,
                "retrieved_chunks": [
                    {
                        "chunk_id": "c1",
                        "document_id": "d1",
                        "filename": "flashrag.pdf",
                        "category": "general",
                        "page_number": 4,
                        "text": "Minimum qdrant-client>=1.11.0",
                        "relevance_score": 0.48,
                    }
                ],
                "quick_search_results": [
                    {
                        "title": "Qdrant Releases",
                        "url": "https://github.com/qdrant/qdrant/releases",
                        "domain": "github.com",
                        "snippet": "Latest release v1.20.3",
                    }
                ],
                "chat_history": [],
                "channel": "text",
            }
        )
    )
    assert len(captured_messages) == 1
    hybrid_sys_prompt = captured_messages[0][0]["content"]
    assert "NEVER be cited as [Doc: untrusted_web_snippet" in hybrid_sys_prompt
    assert "NEVER" in hybrid_sys_prompt and "untrusted_web_snippet" in hybrid_sys_prompt
    assert "[Source Title](https://...)" in hybrid_sys_prompt
    assert "[Doc: <filename>, Page: <page_number>]" in hybrid_sys_prompt


def test_scoped_docs_skip_categories_on_first_rag_call(monkeypatch):
    from backend.services.flash_rag_client import FlashRAGResult

    calls = []

    async def fake_retrieve(**kwargs):
        calls.append(kwargs)
        return FlashRAGResult(
            ok=True,
            chunks=[
                {
                    "chunk_id": "c-scoped",
                    "document_id": "doc-123",
                    "filename": "architecture.pdf",
                    "category": "general",
                    "page_number": 1,
                    "text": "Architecture details.",
                    "relevance_score": 0.41,
                }
            ],
            citations=[],
        )

    monkeypatch.setattr(nodes_mod, "get_stream_writer", lambda: (lambda _ev: None))
    monkeypatch.setattr(nodes_mod.FlashRAGClient, "retrieve_personal_knowledge", staticmethod(fake_retrieve))

    out = asyncio.run(
        nodes_mod.retrieve_personal_knowledge_node(
            {
                "session_id": "s1",
                "user_query": "summarize my uploaded research file",
                "normalized_query": "summarize my uploaded research file",
                "search_query": "summarize uploaded file",
                "categories": ["research", "general"],
                "document_ids": ["doc-123"],
                "chat_history": [],
            }
        )
    )
    assert len(calls) == 1
    assert calls[0]["document_ids"] == ["doc-123"]
    assert calls[0]["categories"] == []
    assert len(out["retrieved_chunks"]) == 1


def test_deterministic_fallback_routes_external_search_and_released_models():
    d1 = nodes_mod.classify_structured_deterministic(
        "explore the google new models that are released and what are its best capabilities , explain in a clear way"
    )
    assert d1.route_tier == "EXTERNAL_RESEARCH"

    d2 = nodes_mod.classify_structured_deterministic(
        "perform an external search on it, explore the google new models that are released and what are its best capabilities"
    )
    assert d2.route_tier == "EXTERNAL_RESEARCH"

    d_dev = nodes_mod.classify_structured_deterministic("create a new React hook for debouncing")
    assert d_dev.route_tier == "DIRECT_CHAT"
