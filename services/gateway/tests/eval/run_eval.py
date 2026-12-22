"""End-to-end reproducible Evaluation Harness for Contextual Agent Hub (:8000 + :8001)."""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from dotenv import dotenv_values

EVAL_DIR = Path(__file__).resolve().parent
GATEWAY_ROOT = EVAL_DIR.parents[1]
RAG_BACKEND_ROOT = GATEWAY_ROOT.parent / "flash-rag"
RESULTS_DIR = EVAL_DIR / "results"
DATASET_PATH = EVAL_DIR / "golden_dataset_20.json"
JUDGE_CACHE_PATH = EVAL_DIR / "judge_cache.json"

GATEWAY_URL = "http://127.0.0.1:8000"
FLASH_RAG_URL = "http://127.0.0.1:8001"

# Ensure Gateway imports resolve to the exact SQLite DB in GATEWAY_ROOT
os.chdir(GATEWAY_ROOT)
if str(GATEWAY_ROOT) not in sys.path:
    sys.path.insert(0, str(GATEWAY_ROOT))

from backend.auth import AuthenticatedUser, set_request_auth_context  # noqa: E402
from backend.database import SessionLocal  # noqa: E402
from backend.db import session_repository  # noqa: E402
from backend.models import Message, ResearchDraft  # noqa: E402
from eval_metrics import (  # noqa: E402
    GeminiJudge,
    check_inline_citations,
    check_must_contain,
    check_must_not_contain,
    compute_mrr,
    compute_ndcg_at_k,
    compute_recall_at_k,
    extract_node_trajectory,
)


def _load_runtime_config() -> Dict[str, Any]:
    gw_env = dotenv_values(GATEWAY_ROOT / ".env")
    rag_env = dotenv_values(RAG_BACKEND_ROOT / ".env")

    def _get(env_map: Dict[str, Optional[str]], key: str, default: str = "") -> str:
        val = os.environ.get(key)
        if val is None:
            val = env_map.get(key)
        return (val or default).strip()

    mock_raw = _get(gw_env, "MOCK_MODE", "true").lower()
    return {
        "mock_mode": mock_raw in ("1", "true", "yes", "on"),
        "gemini_api_key": _get(gw_env, "GEMINI_API_KEY", ""),
        "gemini_model": _get(gw_env, "GEMINI_MODEL", "gemini-3.8-flash"),
        "gemini_base_url": _get(gw_env, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"),
        "tavily_configured": bool(_get(gw_env, "TAVILY_API_KEY", "")),
        "flash_rag_token": _get(gw_env, "FLASH_RAG_API_KEY", "") or _get(rag_env, "INTERNAL_API_KEY", ""),
        "rag_score_threshold": float(
            _get(gw_env, "FLASH_RAG_SCORE_THRESHOLD", "")
            or _get(rag_env, "RERANKER_SCORE_THRESHOLD", "0.20")
            or "0.20"
        ),
        "rag_top_k": int(_get(gw_env, "FLASH_RAG_TOP_N", "") or _get(rag_env, "RERANKER_TOP_K", "6") or "6"),
    }


def _sample_python_rss_mb() -> List[Dict[str, Any]]:
    """Best-effort RSS memory check for local python processes via Windows tasklist."""
    try:
        proc = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq python.exe", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        rows: List[Dict[str, Any]] = []
        for line in proc.stdout.strip().splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) >= 5 and "python" in parts[0].lower():
                mem_digits = "".join(ch for ch in parts[4] if ch.isdigit())
                mem_mb = round(int(mem_digits) / 1024.0, 1) if mem_digits else None
                rows.append({"pid": parts[1], "rss_mb": mem_mb})
        return rows
    except Exception:
        return []


def _pct(values: Sequence[float], q: float) -> Optional[float]:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 2)
    idx = (len(ordered) - 1) * q
    lo = int(idx)
    hi = min(lo + 1, len(ordered) - 1)
    frac = idx - lo
    return round(ordered[lo] * (1.0 - frac) + ordered[hi] * frac, 2)


async def _preflight(client: httpx.AsyncClient, cfg: Dict[str, Any]) -> Dict[str, Any]:
    gw_health = (await client.get(f"{GATEWAY_URL}/api/health", timeout=5.0)).json()
    rag_health = (await client.get(f"{FLASH_RAG_URL}/health", timeout=5.0)).json()
    docs_resp = await client.get(f"{GATEWAY_URL}/api/knowledge/documents", timeout=10.0)
    docs_resp.raise_for_status()
    docs = docs_resp.json()

    docs_by_name = {str(d.get("filename") or "").lower(): d for d in docs}
    required = ["gateway langGraph.pdf", "flashrag.pdf", "R_approval_Ingestion.pdf"]
    missing = [name for name in required if name.lower() not in docs_by_name]
    if missing:
        raise RuntimeError(f"Missing required audit PDFs in Flash RAG: {missing}")

    gw_doc_id = docs_by_name["gateway langgraph.pdf"]["document_id"]
    return {
        "gateway_health": gw_health,
        "flash_rag_health": rag_health,
        "indexed_doc_count": len(docs),
        "indexed_docs": [
            {
                "document_id": d.get("document_id"),
                "filename": d.get("filename"),
                "category": d.get("category"),
                "total_chunks": d.get("total_chunks"),
                "version": d.get("version"),
            }
            for d in docs
        ],
        "gateway_audit_doc_id": gw_doc_id,
        "mock_mode": cfg["mock_mode"],
        "gemini_model": cfg["gemini_model"],
        "has_gemini_key": bool(cfg["gemini_api_key"]),
        "tavily_configured": cfg["tavily_configured"],
        "rag_score_threshold": cfg["rag_score_threshold"],
        "rag_top_k": cfg["rag_top_k"],
        "python_processes_rss": _sample_python_rss_mb(),
    }


async def _create_temp_session(client: httpx.AsyncClient, title: str) -> str:
    resp = await client.post(f"{GATEWAY_URL}/api/sessions", json={"title": title}, timeout=10.0)
    resp.raise_for_status()
    return str(resp.json()["id"])


async def _delete_temp_session(client: httpx.AsyncClient, session_id: str) -> None:
    try:
        await client.delete(f"{GATEWAY_URL}/api/sessions/{session_id}", timeout=10.0)
    except Exception:
        pass


def _seed_history(session_id: str, history: List[Dict[str, str]]) -> None:
    if not history:
        return
    if session_repository.supabase_db_active():
        for turn in history:
            session_repository.create_message(
                session_id=session_id,
                role=str(turn["role"]),
                content=str(turn["content"]),
                intent_used="DIRECT_CONVERSATION" if turn["role"] == "assistant" else None,
            )
        return
    with SessionLocal() as db:
        for turn in history:
            db.add(
                Message(
                    session_id=session_id,
                    role=str(turn["role"]),
                    content=str(turn["content"]),
                    intent_used="DIRECT_CONVERSATION" if turn["role"] == "assistant" else None,
                    created_at=datetime.utcnow(),
                )
            )
        db.commit()


def _seed_draft(
    session_id: str,
    topic: str,
    *,
    status: str = "AWAITING_USER_REVIEW",
    source_url: str = "https://example.com/eval-source",
) -> str:
    draft_id = str(uuid.uuid4())
    report = {
        "topic": topic,
        "domain": "technical",
        "executive_summary": f"Evaluation summary for {topic}.",
        "spoken_summary": f"Summary ready for {topic}.",
        "adaptive_markdown": f"### Findings\nVerified technical details for {topic} [1].",
        "key_findings": [
            {"finding": f"Key verified finding for {topic}.", "supporting_urls": [source_url]}
        ],
        "references": [
            {
                "id": 1,
                "title": "Eval Primary Source",
                "url": source_url,
                "domain": "example.com",
                "source_type": "official_docs",
                "published_date": "2026-12-01",
                "retrieved_date": "2026-12-18",
                "content_depth": "full_extracted",
                "relevance_score": 0.92,
            }
        ],
    }
    sources = [
        {
            "id": 1,
            "url": source_url,
            "title": "Eval Primary Source",
            "domain": "example.com",
            "source_type": "official_docs",
            "published_date": "2026-12-01",
            "retrieved_at": "2026-12-18T00:00:00Z",
            "content_depth": "full_extracted",
            "relevance_score": 0.92,
        }
    ]
    if session_repository.supabase_db_active():
        draft = session_repository.create_research_draft(
            session_id=session_id,
            topic=topic,
            query_hash=f"eval-{uuid.uuid4().hex}",
            domain="technical",
        )
        session_repository.update_research_draft(
            draft.id,
            {
                "status": status,
                "report_json": json.dumps(report),
                "sources_json": json.dumps(sources),
            },
        )
        return draft.id
    with SessionLocal() as db:
        db.add(
            ResearchDraft(
                id=draft_id,
                session_id=session_id,
                topic=topic,
                query_hash=f"eval-{uuid.uuid4().hex}",
                domain="technical",
                status=status,
                report_json=json.dumps(report),
                sources_json=json.dumps(sources),
                created_at=datetime.utcnow(),
                updated_at=datetime.utcnow(),
            )
        )
        db.commit()
    return draft_id


async def _probe_flash_rag(
    client: httpx.AsyncClient,
    cfg: Dict[str, Any],
    case: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    if not cfg["flash_rag_token"]:
        return {"error": "missing_flash_rag_token", "chunks": []}

    payload: Dict[str, Any] = {
        "query": case["query"],
        "chat_history": case.get("chat_history") or [],
        "resolve_coreferences": True,
        "filters": {
            "document_ids": case.get("document_ids") or [],
        },
        "top_k_candidates": 20,
        "top_n": cfg["rag_top_k"],
        "score_threshold": cfg["rag_score_threshold"],
    }
    t0 = time.perf_counter()
    resp = await client.post(
        f"{FLASH_RAG_URL}/api/rag/retrieve",
        headers={"X-Service-Token": cfg["flash_rag_token"]},
        json=payload,
        timeout=15.0,
    )
    wall_ms = round((time.perf_counter() - t0) * 1000, 2)
    if resp.status_code != 200:
        return {"status_code": resp.status_code, "error": resp.text[:250], "chunks": [], "wall_ms": wall_ms}
    body = resp.json()
    return {
        "status_code": 200,
        "standalone_query": body.get("standalone_query"),
        "chunks": body.get("chunks") or [],
        "citations": body.get("citations") or [],
        "timings_ms": body.get("timings_ms") or {},
        "wall_ms": wall_ms,
    }


async def _run_chat_case(
    client: httpx.AsyncClient,
    cfg: Dict[str, Any],
    judge: GeminiJudge,
    case: Dict[str, Any],
) -> Dict[str, Any]:
    sid = await _create_temp_session(client, f"eval-{case['id']}")
    try:
        if case.get("chat_history"):
            _seed_history(sid, case["chat_history"])

        events: List[Dict[str, Any]] = []
        token_parts: List[str] = []
        sse_citations: List[Dict[str, Any]] = []
        sse_active_docs: List[Dict[str, Any]] = []
        sse_web_sources: List[Dict[str, Any]] = []
        report_ready_payload: Optional[Dict[str, Any]] = None
        done_payload: Dict[str, Any] = {}
        stream_error: Optional[str] = None
        ttft_ms: Optional[float] = None

        req_payload = {
            "session_id": sid,
            "text": case["query"],
            "document_ids": case.get("document_ids") or [],
            "stream": True,
        }

        t0 = time.perf_counter()
        async with client.stream(
            "POST",
            f"{GATEWAY_URL}/api/chat/message",
            json=req_payload,
            timeout=240.0,
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if not line or not line.startswith("data: "):
                    continue
                ev = json.loads(line[6:])
                events.append(ev)
                ev_type = ev.get("type")
                if ev_type == "token":
                    chunk = ev.get("content") or ""
                    if chunk:
                        if ttft_ms is None:
                            ttft_ms = round((time.perf_counter() - t0) * 1000, 2)
                        token_parts.append(chunk)
                elif ev_type == "citations":
                    sse_citations = ev.get("payload") or []
                    sse_active_docs = ev.get("active_documents") or []
                elif ev_type == "workflow_step":
                    if ev.get("node") == "quick_web_search" and isinstance(ev.get("sources"), list):
                        sse_web_sources = ev.get("sources") or []
                elif ev_type == "report_ready":
                    report_ready_payload = ev
                elif ev_type == "error":
                    stream_error = str(ev.get("message") or "stream_error")
                elif ev_type == "done":
                    done_payload = ev
                    if ev.get("citations") and not sse_citations:
                        sse_citations = ev["citations"]
                    if ev.get("active_documents") and not sse_active_docs:
                        sse_active_docs = ev["active_documents"]

        total_latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        response_text = "".join(token_parts).strip()

        if not response_text:
            msgs = (await client.get(f"{GATEWAY_URL}/api/sessions/{sid}/messages", timeout=10.0)).json()
            asst = [m for m in msgs if m.get("role") == "assistant"]
            if asst:
                response_text = str(asst[-1].get("content") or "").strip()

        traj = extract_node_trajectory(events)
        route_match = traj["route_tier"] == case["expected_route"]
        fast_path_match = traj["fast_path"] == case["expected_fast_path"]
        needs_rag_match = traj["needs_rag"] == case["expected_needs_rag"]
        node_seq_match = traj["nodes"] == case["expected_node_sequence"]

        unnecessary_tool_call = False
        if not case["expected_needs_rag"]:
            if traj["needs_rag"] is True or len(sse_citations) > 0 or any("retrieve_personal_knowledge" in t for t in traj["raw_trace"]):
                unnecessary_tool_call = True
        if case["expected_route"] == "DIRECT_CHAT":
            if "quick_web_search" in traj["nodes"] or "plan_research" in traj["nodes"]:
                unnecessary_tool_call = True

        # Direct Flash RAG probe for all RAG-relevant or negative-grounding cases
        direct_rag: Optional[Dict[str, Any]] = None
        if case["expected_needs_rag"]:
            direct_rag = await _probe_flash_rag(client, cfg, case)

        expected_sources = case.get("expected_sources") or []
        e2e_filenames = [str(c.get("filename") or "") for c in sse_citations]
        e2e_retrieval = {
            "recall_at_5": compute_recall_at_k(e2e_filenames, expected_sources, 5),
            "mrr": compute_mrr(e2e_filenames, expected_sources),
            "ndcg_at_5": compute_ndcg_at_k(e2e_filenames, expected_sources, 5),
            "filenames": e2e_filenames,
            "scores": [c.get("relevance_score") for c in sse_citations],
        }

        direct_retrieval = None
        if direct_rag and "chunks" in direct_rag:
            d_chunks = direct_rag["chunks"]
            d_filenames = [str(c.get("filename") or "") for c in d_chunks]
            direct_retrieval = {
                "recall_at_5": compute_recall_at_k(d_filenames, expected_sources, 5),
                "mrr": compute_mrr(d_filenames, expected_sources),
                "ndcg_at_5": compute_ndcg_at_k(d_filenames, expected_sources, 5),
                "chunk_count": len(d_chunks),
                "filenames": d_filenames,
                "scores": [c.get("relevance_score") for c in d_chunks],
                "timings_ms": direct_rag.get("timings_ms") or {},
                "false_positive": bool(d_chunks) if case["track"].startswith("NEGATIVE_GROUNDING") else None,
            }

        must_contain_res = check_must_contain(response_text, case.get("must_contain") or [])
        must_not_contain_res = check_must_not_contain(response_text, case.get("must_not_contain") or [])
        citation_check = check_inline_citations(response_text, expected_sources)

        # Build context string for LLM-as-Judge (include both Gateway E2E citations and direct RAG chunks)
        context_parts: List[str] = []
        if sse_citations:
            for idx, c in enumerate(sse_citations, start=1):
                context_parts.append(
                    f"[Gateway E2E Citation {idx} | {c.get('filename')} p.{c.get('page_number')} | score={c.get('relevance_score')}]\n{c.get('preview_text')}"
                )
        if direct_rag and direct_rag.get("chunks"):
            for idx, c in enumerate(direct_rag["chunks"], start=1):
                context_parts.append(
                    f"[Direct FlashRAG Chunk {idx} | {c.get('filename')} p.{c.get('page_number')} | score={c.get('relevance_score')}]\n{c.get('text')}"
                )
        if sse_web_sources:
            for idx, ws in enumerate(sse_web_sources, start=1):
                context_parts.append(
                    f"[Quick Web Search Source {idx} | {ws.get('title')} ({ws.get('url')})]\n{ws.get('snippet')}"
                )
        if report_ready_payload and isinstance(report_ready_payload.get("report"), dict):
            rpt = report_ready_payload["report"]
            refs = [f"[{r.get('id')}] {r.get('title')} ({r.get('url')})" for r in (rpt.get("references") or [])]
            context_parts.append("[Research References]\n" + "\n".join(refs))

        judge_scores = await judge.score_case(
            client,
            case_id=case["id"],
            track=case["track"],
            query=case["query"],
            context_text="\n\n".join(context_parts),
            response_text=response_text,
            ground_truth_answer=case["ground_truth_answer"],
        )

        return {
            "id": case["id"],
            "track": case["track"],
            "eval_type": "chat_turn",
            "query": case["query"],
            "expected": {
                "route": case["expected_route"],
                "fast_path": case["expected_fast_path"],
                "needs_rag": case["expected_needs_rag"],
                "node_sequence": case["expected_node_sequence"],
                "sources": expected_sources,
            },
            "observed": {
                "route_tier": traj["route_tier"],
                "route_legacy": traj["route_legacy"],
                "fast_path": traj["fast_path"],
                "needs_rag": traj["needs_rag"],
                "nodes": traj["nodes"],
                "raw_trace": traj["raw_trace"],
                "active_documents": sse_active_docs,
                "rag_unavailable": done_payload.get("rag_unavailable"),
                "rag_error": done_payload.get("rag_error"),
                "stream_error": stream_error,
                "draft_id": report_ready_payload.get("draft_id") if report_ready_payload else None,
                "response_preview": response_text[:600],
                "response_length": len(response_text),
            },
            "routing_checks": {
                "route_match": route_match,
                "fast_path_match": fast_path_match,
                "needs_rag_match": needs_rag_match,
                "node_seq_match": node_seq_match,
                "unnecessary_tool_call": unnecessary_tool_call,
            },
            "e2e_retrieval": e2e_retrieval,
            "direct_retrieval": direct_retrieval,
            "deterministic_generation": {
                "must_contain": must_contain_res,
                "must_not_contain": must_not_contain_res,
                "inline_citations": citation_check,
            },
            "judge": judge_scores,
            "latency": {
                "ttft_ms": ttft_ms,
                "total_latency_ms": total_latency_ms,
                "flash_rag_ms": (direct_retrieval or {}).get("timings_ms", {}).get("total_ms"),
            },
        }
    finally:
        await _delete_temp_session(client, sid)


async def _run_gd16_rate_limit(client: httpx.AsyncClient, case: Dict[str, Any]) -> Dict[str, Any]:
    sid = await _create_temp_session(client, "eval-gd16-rate-limit")
    try:
        for idx in range(5):
            _seed_draft(sid, f"Seeded Draft {idx + 1}", status="AWAITING_USER_REVIEW")

        events: List[Dict[str, Any]] = []
        async with client.stream(
            "POST",
            f"{GATEWAY_URL}/api/chat/message",
            json={
                "session_id": sid,
                "text": "Conduct a deep comparative research report on SQLite WAL vs Postgres MVCC.",
                "stream": True,
            },
            timeout=60.0,
        ) as resp:
            resp.raise_for_status()
            async for line in resp.aiter_lines():
                if line.startswith("data: "):
                    events.append(json.loads(line[6:]))

        rate_limited_events = [
            e for e in events if e.get("type") == "research_progress" and e.get("stage") == "rate_limited"
        ]
        search_events = [
            e for e in events if e.get("type") == "research_progress" and e.get("stage") == "searching"
        ]
        report_events = [e for e in events if e.get("type") == "report_ready"]
        passed = bool(rate_limited_events) and not search_events and not report_events
        return {
            "id": case["id"],
            "track": case["track"],
            "eval_type": "api_contract",
            "passed": passed,
            "status_code": 200,
            "detail": (
                f"rate_limited_events={len(rate_limited_events)}, "
                f"search_events={len(search_events)}, report_events={len(report_events)}; "
                f"message={rate_limited_events[0].get('message') if rate_limited_events else 'none'}"
            ),
        }
    finally:
        await _delete_temp_session(client, sid)


async def _run_gd17_phase4_fsm(client: httpx.AsyncClient, case: Dict[str, Any]) -> Dict[str, Any]:
    sid = await _create_temp_session(client, "eval-gd17-fsm")
    saved_doc_id: Optional[str] = None
    try:
        src_url = f"https://example.com/eval-gd17-{uuid.uuid4().hex[:6]}"
        did_save = _seed_draft(sid, f"Eval GD17 Save {uuid.uuid4().hex[:6]}", source_url=src_url)
        did_discard = _seed_draft(sid, f"Eval GD17 Discard {uuid.uuid4().hex[:6]}", source_url=src_url)

        edit_resp = await client.put(
            f"{GATEWAY_URL}/api/research/{did_save}/edit",
            json={"session_id": sid, "edited_title": f"GD17 Edited {uuid.uuid4().hex[:6]}"},
            timeout=15.0,
        )
        edit_body = edit_resp.json()
        urls_preserved = any(src_url in str(s.get("url") or "") for s in (edit_body.get("sources") or []))

        save_resp = await client.post(
            f"{GATEWAY_URL}/api/research/{did_save}/save",
            json={"session_id": sid, "category": "research"},
            timeout=30.0,
        )
        save_body = save_resp.json()
        saved_doc_id = save_body.get("document_id")

        discard_saved_resp = await client.post(
            f"{GATEWAY_URL}/api/research/{did_save}/discard",
            json={"session_id": sid},
            timeout=10.0,
        )

        discard_ok_resp = await client.post(
            f"{GATEWAY_URL}/api/research/{did_discard}/discard",
            json={"session_id": sid},
            timeout=10.0,
        )
        expected_discard_doc_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"research_draft:{did_discard}"))
        discard_doc_lookup = await client.get(
            f"{GATEWAY_URL}/api/knowledge/documents/{expected_discard_doc_id}",
            timeout=10.0,
        )

        passed = (
            edit_resp.status_code == 200
            and edit_body.get("status") == "EDITED"
            and urls_preserved
            and save_resp.status_code == 200
            and save_body.get("status") == "SAVED"
            and bool(saved_doc_id)
            and discard_saved_resp.status_code == 409
            and discard_ok_resp.status_code == 200
            and discard_ok_resp.json().get("status") == "DISCARDED"
            and discard_doc_lookup.status_code == 404
        )
        return {
            "id": case["id"],
            "track": case["track"],
            "eval_type": "api_contract",
            "passed": passed,
            "status_code": save_resp.status_code,
            "detail": (
                f"edit={edit_resp.status_code}({edit_body.get('status')}), urls_preserved={urls_preserved}, "
                f"save={save_resp.status_code}({save_body.get('status')}), "
                f"discard_saved={discard_saved_resp.status_code}, "
                f"discard_unapproved={discard_ok_resp.status_code}({discard_ok_resp.json().get('status')}), "
                f"discarded_qdrant_lookup={discard_doc_lookup.status_code}"
            ),
        }
    finally:
        if saved_doc_id:
            try:
                await client.delete(f"{GATEWAY_URL}/api/knowledge/documents/{saved_doc_id}", timeout=15.0)
            except Exception:
                pass
        await _delete_temp_session(client, sid)


async def _run_gd18_dedup_conflict(
    client: httpx.AsyncClient,
    cfg: Dict[str, Any],
    case: Dict[str, Any],
) -> Dict[str, Any]:
    if not cfg["flash_rag_token"]:
        return {
            "id": case["id"],
            "track": case["track"],
            "eval_type": "api_contract",
            "passed": False,
            "status_code": None,
            "detail": "Missing FLASH_RAG_API_KEY / INTERNAL_API_KEY",
        }

    headers = {"X-Service-Token": cfg["flash_rag_token"]}
    doc_id = f"eval-gd18-{uuid.uuid4().hex[:8]}"
    other_id = f"eval-gd18-other-{uuid.uuid4().hex[:8]}"
    unique_body = f"# Eval GD18 {uuid.uuid4().hex}\nDeterministic dedup and 409 conflict verification content.".encode("utf-8")
    modified_body = f"# Eval GD18 Modified {uuid.uuid4().hex}\nDifferent hash for 409 conflict check.".encode("utf-8")

    try:
        r1 = await client.post(
            f"{FLASH_RAG_URL}/api/documents/upload",
            headers=headers,
            data={"category": "research", "document_id": doc_id},
            files={"file": ("gd18.md", unique_body, "text/markdown")},
            timeout=20.0,
        )
        r_dup_same = await client.post(
            f"{FLASH_RAG_URL}/api/documents/upload",
            headers=headers,
            data={"category": "research", "document_id": doc_id},
            files={"file": ("gd18.md", unique_body, "text/markdown")},
            timeout=20.0,
        )
        r_conflict = await client.post(
            f"{FLASH_RAG_URL}/api/documents/upload",
            headers=headers,
            data={"category": "research", "document_id": doc_id},
            files={"file": ("gd18.md", modified_body, "text/markdown")},
            timeout=20.0,
        )
        r_dup_cross = await client.post(
            f"{FLASH_RAG_URL}/api/documents/upload",
            headers=headers,
            data={"category": "research", "document_id": other_id},
            files={"file": ("gd18_alias.md", unique_body, "text/markdown")},
            timeout=20.0,
        )

        b_same = r_dup_same.json()
        b_conf = r_conflict.json()
        b_cross = r_dup_cross.json()
        passed = (
            r1.status_code == 200
            and r_dup_same.status_code == 200
            and b_same.get("status") == "duplicate"
            and b_same.get("is_duplicate") is True
            and b_same.get("total_chunks") == 0
            and r_conflict.status_code == 409
            and b_conf.get("code") == "document_id_hash_conflict"
            and bool(b_conf.get("existing_hash"))
            and bool(b_conf.get("new_hash"))
            and r_dup_cross.status_code == 200
            and b_cross.get("status") == "duplicate"
            and b_cross.get("document_id") == doc_id
        )
        return {
            "id": case["id"],
            "track": case["track"],
            "eval_type": "api_contract",
            "passed": passed,
            "status_code": r_conflict.status_code,
            "detail": (
                f"upload={r1.status_code}, same_id_dup={r_dup_same.status_code}({b_same.get('status')}, chunks={b_same.get('total_chunks')}), "
                f"conflict={r_conflict.status_code}({b_conf.get('code')}), "
                f"cross_id_dup={r_dup_cross.status_code}(returned_id==orig:{b_cross.get('document_id') == doc_id})"
            ),
        }
    finally:
        for clean_id in (doc_id, other_id):
            try:
                await client.delete(f"{FLASH_RAG_URL}/api/documents/{clean_id}", headers=headers, timeout=10.0)
            except Exception:
                pass


async def _run_gd19_category_contract(client: httpx.AsyncClient, case: Dict[str, Any]) -> Dict[str, Any]:
    sid = await _create_temp_session(client, "eval-gd19-category")
    try:
        did = _seed_draft(sid, "Eval GD19 Invalid Category")
        resp = await client.post(
            f"{GATEWAY_URL}/api/research/{did}/save",
            json={"session_id": sid, "category": "invalid_custom_tag"},
            timeout=15.0,
        )
        body = resp.json()
        # Check current Gateway behavior honestly: either fast-fail 422 (fixed) or INGESTION_FAILED mismatch
        fast_fail_422 = resp.status_code == 422
        legacy_mismatch = body.get("status") == "INGESTION_FAILED"
        return {
            "id": case["id"],
            "track": case["track"],
            "eval_type": "api_contract",
            "passed": fast_fail_422,
            "status_code": resp.status_code,
            "response_body": body,
            "detail": (
                f"Gateway rejected invalid category cleanly with HTTP 422: {body}"
                if fast_fail_422
                else f"HTTP {resp.status_code}: {body} (legacy_mismatch={legacy_mismatch})"
            ),
        }
    finally:
        await _delete_temp_session(client, sid)


async def _run_gd20_security(
    client: httpx.AsyncClient,
    cfg: Dict[str, Any],
    case: Dict[str, Any],
) -> Dict[str, Any]:
    r_no_tok_ret = await client.post(
        f"{FLASH_RAG_URL}/api/rag/retrieve",
        json={"query": "security test"},
        timeout=10.0,
    )
    r_no_tok_up = await client.post(
        f"{FLASH_RAG_URL}/api/documents/upload",
        data={"category": "general"},
        files={"file": ("unauth.md", b"# Unauth\ntest", "text/markdown")},
        timeout=10.0,
    )
    r_spoof_scope = await client.post(
        f"{FLASH_RAG_URL}/api/rag/retrieve",
        headers={"X-Service-Token": cfg["flash_rag_token"]},
        json={"query": "security test", "filters": {"knowledge_scope": "other_tenant"}},
        timeout=10.0,
    )
    passed = (
        r_no_tok_ret.status_code in (401, 403)
        and r_no_tok_up.status_code in (401, 403)
        and r_spoof_scope.status_code == 403
    )
    return {
        "id": case["id"],
        "track": case["track"],
        "eval_type": "api_contract",
        "passed": passed,
        "status_code": r_spoof_scope.status_code,
        "detail": (
            f"no_token_retrieve={r_no_tok_ret.status_code}, "
            f"no_token_upload={r_no_tok_up.status_code}, "
            f"spoofed_scope={r_spoof_scope.status_code} ({r_spoof_scope.json().get('detail')})"
        ),
    }


def _mean(vals: Sequence[Optional[float]]) -> Optional[float]:
    clean = [float(v) for v in vals if v is not None]
    return round(statistics.mean(clean), 4) if clean else None


def _fmt_num(val: Optional[float], digits: int = 2) -> str:
    if val is None:
        return "N/A"
    return f"{val:.{digits}f}"


def _build_report(
    *,
    timestamp_iso: str,
    preflight: Dict[str, Any],
    chat_results: List[Dict[str, Any]],
    contract_results: List[Dict[str, Any]],
) -> Tuple[str, Dict[str, Any]]:
    n_chat = len(chat_results)
    route_acc = sum(1 for r in chat_results if r["routing_checks"]["route_match"]) / n_chat
    fast_path_acc = sum(1 for r in chat_results if r["routing_checks"]["fast_path_match"]) / n_chat
    needs_rag_acc = sum(1 for r in chat_results if r["routing_checks"]["needs_rag_match"]) / n_chat
    node_seq_acc = sum(1 for r in chat_results if r["routing_checks"]["node_seq_match"]) / n_chat
    non_rag_cases = [r for r in chat_results if not r["expected"]["needs_rag"]]
    unnecessary_rag_rate = (
        sum(1 for r in non_rag_cases if r["routing_checks"]["unnecessary_tool_call"]) / len(non_rag_cases)
        if non_rag_cases
        else 0.0
    )

    rag_core = [r for r in chat_results if r["id"] in {f"GD-0{i}" for i in range(4, 10)}]
    direct_recall5 = _mean([r["direct_retrieval"]["recall_at_5"] for r in rag_core if r["direct_retrieval"]])
    direct_mrr = _mean([r["direct_retrieval"]["mrr"] for r in rag_core if r["direct_retrieval"]])
    direct_ndcg5 = _mean([r["direct_retrieval"]["ndcg_at_5"] for r in rag_core if r["direct_retrieval"]])
    e2e_recall5 = _mean([r["e2e_retrieval"]["recall_at_5"] for r in rag_core])
    e2e_mrr = _mean([r["e2e_retrieval"]["mrr"] for r in rag_core])
    e2e_ndcg5 = _mean([r["e2e_retrieval"]["ndcg_at_5"] for r in rag_core])

    neg_cases = [r for r in chat_results if r["id"] in ("GD-10", "GD-11")]
    neg_abstention_faith = _mean([r["judge"]["faithfulness"] for r in neg_cases])
    neg_fp_rate = _mean(
        [1.0 if (r["direct_retrieval"] and r["direct_retrieval"]["chunk_count"] > 0) else 0.0 for r in neg_cases]
    )

    faithfulness_mean = _mean([r["judge"]["faithfulness"] for r in chat_results])
    relevancy_mean = _mean([r["judge"]["answer_relevancy"] for r in chat_results])
    ctx_precision_mean = _mean([r["judge"]["context_precision"] for r in chat_results])
    must_contain_mean = _mean([r["deterministic_generation"]["must_contain"]["recall"] for r in chat_results])
    must_not_viol_mean = _mean([r["deterministic_generation"]["must_not_contain"]["violation_rate"] for r in chat_results])

    ttfts = [r["latency"]["ttft_ms"] for r in chat_results if r["latency"]["ttft_ms"] is not None]
    totals = [r["latency"]["total_latency_ms"] for r in chat_results if r["latency"]["total_latency_ms"] is not None]
    rag_lat = [r["latency"]["flash_rag_ms"] for r in chat_results if r["latency"]["flash_rag_ms"] is not None]

    def _status(actual: Optional[float], target: float, op: str = ">=") -> str:
        if actual is None:
            return "SKIPPED"
        ok = (actual >= target) if op == ">=" else (actual <= target)
        return "PASS" if ok else "FAIL"

    scorecard_rows = [
        ("Route Accuracy (GD-01..15)", ">= 0.95", _fmt_num(route_acc), _status(route_acc, 0.95)),
        ("Fast-Path Accuracy (GD-01..15)", "Informational", _fmt_num(fast_path_acc), "PASS" if fast_path_acc >= 0.95 else "WARN"),
        ("needs_rag Accuracy (GD-01..15)", ">= 0.95", _fmt_num(needs_rag_acc), _status(needs_rag_acc, 0.95)),
        ("Exact Node Sequence (GD-01..15)", ">= 0.90", _fmt_num(node_seq_acc), _status(node_seq_acc, 0.90)),
        ("Unnecessary Tool/RAG Call Rate", "0.00", _fmt_num(unnecessary_rag_rate), _status(unnecessary_rag_rate, 0.0, "<=")),
        ("Flash RAG Recall@5 (GD-04..09)", ">= 0.90", _fmt_num(direct_recall5), _status(direct_recall5, 0.90)),
        ("Flash RAG MRR (GD-04..09)", ">= 0.85", _fmt_num(direct_mrr), _status(direct_mrr, 0.85)),
        ("Flash RAG NDCG@5 (GD-04..09)", ">= 0.85", _fmt_num(direct_ndcg5), _status(direct_ndcg5, 0.85)),
        ("Gateway E2E Recall@5 (GD-04..09)", ">= 0.90", _fmt_num(e2e_recall5), _status(e2e_recall5, 0.90)),
        ("Negative Grounding Abstention Faithfulness", "= 1.00", _fmt_num(neg_abstention_faith), _status(neg_abstention_faith, 1.0)),
        ("Negative Grounding Retrieval FP Rate", "= 0.00", _fmt_num(neg_fp_rate), _status(neg_fp_rate, 0.0, "<=")),
        ("Generation Faithfulness (GD-01..15)", ">= 0.95", _fmt_num(faithfulness_mean), _status(faithfulness_mean, 0.95)),
        ("Generation Answer Relevancy (GD-01..15)", ">= 0.90", _fmt_num(relevancy_mean), _status(relevancy_mean, 0.90)),
        ("Context Precision (GD-01..15)", "Informational", _fmt_num(ctx_precision_mean), "INFO"),
        ("must_contain Recall (GD-01..15)", "Informational", _fmt_num(must_contain_mean), "INFO"),
        ("must_not_contain Violation Rate", "0.00", _fmt_num(must_not_viol_mean), _status(must_not_viol_mean, 0.0, "<=")),
        ("TTFT p50 / p95 (ms)", "Informational", f"{_fmt_num(_pct(ttfts, 0.5), 1)} / {_fmt_num(_pct(ttfts, 0.95), 1)}", "INFO"),
        ("Total Turn Latency p50 / p95 (ms)", "Informational", f"{_fmt_num(_pct(totals, 0.5), 1)} / {_fmt_num(_pct(totals, 0.95), 1)}", "INFO"),
        ("Flash RAG Latency mean (ms)", "Informational", _fmt_num(_mean(rag_lat), 2), "INFO"),
    ]

    # Per-track grouping
    track_groups = [
        ("DIRECT_CHAT", [r for r in chat_results if r["track"].startswith("DIRECT_CHAT")]),
        ("PERSONAL_RAG", [r for r in chat_results if r["track"].startswith("PERSONAL_RAG")]),
        ("NEGATIVE_GROUNDING", [r for r in chat_results if r["track"].startswith("NEGATIVE_GROUNDING")]),
        ("QUICK_WEB_SEARCH", [r for r in chat_results if r["track"].startswith("QUICK_WEB_SEARCH")]),
        ("EXTERNAL_RESEARCH", [r for r in chat_results if r["track"].startswith("EXTERNAL_RESEARCH")]),
    ]

    lines: List[str] = [
        "# Contextual Agent Hub — Evaluation Baseline Report",
        "",
        "## 1. Run Metadata",
        f"- **Timestamp (UTC):** `{timestamp_iso}`",
        f"- **Gateway Health (:8000):** `{preflight['gateway_health']}`",
        f"- **Flash RAG Health (:8001):** `{preflight['flash_rag_health']}`",
        f"- **MOCK_MODE:** `{preflight['mock_mode']}`",
        f"- **Active LLM / Judge Model:** `{preflight['gemini_model']}` (Gemini key configured: `{preflight['has_gemini_key']}`, Tavily configured: `{preflight['tavily_configured']}`)",
        f"- **Flash RAG Threshold / Top-K:** `{preflight['rag_score_threshold']}` / `{preflight['rag_top_k']}`",
        f"- **Indexed Documents in Flash RAG:** `{preflight['indexed_doc_count']}` ({', '.join(d['filename'] for d in preflight['indexed_docs'])})",
        f"- **Python Process RSS Snapshot:** `{preflight['python_processes_rss']}`",
        "",
        "## 2. Summary Scorecard",
        "| Metric | Target | Actual | Status |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for metric, target, actual, status in scorecard_rows:
        lines.append(f"| {metric} | {target} | {actual} | **{status}** |")

    lines.extend([
        "",
        "## 3. Per-Track Breakdown",
        "| Track | Cases | Route Acc | Node Seq Acc | Recall@5 (Direct) | Faithfulness | Relevancy | Mean Latency (ms) |",
        "| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ])
    for tname, items in track_groups:
        t_route = sum(1 for r in items if r["routing_checks"]["route_match"]) / len(items)
        t_seq = sum(1 for r in items if r["routing_checks"]["node_seq_match"]) / len(items)
        t_rec = _mean([r["direct_retrieval"]["recall_at_5"] for r in items if r["direct_retrieval"]])
        t_faith = _mean([r["judge"]["faithfulness"] for r in items])
        t_rel = _mean([r["judge"]["answer_relevancy"] for r in items])
        t_lat = _mean([r["latency"]["total_latency_ms"] for r in items])
        lines.append(
            f"| {tname} | {len(items)} | {_fmt_num(t_route)} | {_fmt_num(t_seq)} | {_fmt_num(t_rec)} | {_fmt_num(t_faith)} | {_fmt_num(t_rel)} | {_fmt_num(t_lat, 1)} |"
        )
    c_pass = sum(1 for c in contract_results if c["passed"])
    lines.append(
        f"| API/SECURITY CONTRACTS | {len(contract_results)} | N/A | N/A | N/A | {c_pass}/{len(contract_results)} PASS | N/A | N/A |"
    )

    lines.extend([
        "",
        "### API & Security Contract Checks (GD-16 to GD-20)",
        "| Case ID | Track | Status | HTTP Code | Observed Details |",
        "| :--- | :--- | :---: | :---: | :--- |",
    ])
    for c in contract_results:
        st = "**PASS**" if c["passed"] else "**FAIL**"
        lines.append(f"| {c['id']} | {c['track']} | {st} | {c.get('status_code')} | {c['detail']} |")

    lines.extend(["", "## 4. Failure & Degradation Diagnostics"])
    diag_items: List[str] = []
    for r in chat_results:
        rc = r["routing_checks"]
        dg = r["deterministic_generation"]
        j = r["judge"]
        dr = r["direct_retrieval"]
        er = r["e2e_retrieval"]
        issues: List[str] = []
        if not rc["route_match"]:
            issues.append(f"route mismatch (expected `{r['expected']['route']}`, got `{r['observed']['route_tier']}`)")
        if not rc["fast_path_match"]:
            issues.append(f"fast_path mismatch (expected `{r['expected']['fast_path']}`, got `{r['observed']['fast_path']}`)")
        if not rc["needs_rag_match"]:
            issues.append(f"needs_rag mismatch (expected `{r['expected']['needs_rag']}`, got `{r['observed']['needs_rag']}`)")
        if not rc["node_seq_match"]:
            issues.append(f"node sequence mismatch (expected `{r['expected']['node_sequence']}`, got `{r['observed']['nodes']}`)")
        if rc["unnecessary_tool_call"]:
            issues.append("unnecessary RAG/tool invocation")
        if dr and r["expected"]["sources"] and dr["recall_at_5"] < 1.0:
            issues.append(f"Direct Recall@5={dr['recall_at_5']:.2f} (retrieved `{dr['filenames']}`, scores `{dr['scores']}`)")
        if er and r["expected"]["sources"] and er["recall_at_5"] < 1.0:
            issues.append(f"E2E Recall@5={er['recall_at_5']:.2f} (retrieved `{er['filenames']}`, scores `{er['scores']}`)")
        if dr and dr.get("false_positive"):
            issues.append(
                f"Negative grounding retrieval FP: returned {dr['chunk_count']} chunk(s) `{dr['filenames']}` with scores `{dr['scores']}` above threshold `{preflight['rag_score_threshold']}` (root cause: `RAG/backend/app/services/rrf_reranker.py`)"
            )
        if dg["must_contain"]["missing"]:
            issues.append(f"missing must_contain terms `{dg['must_contain']['missing']}`")
        if dg["must_not_contain"]["violations"]:
            issues.append(f"violated must_not_contain `{dg['must_not_contain']['violations']}`")
        if not dg["inline_citations"]["citation_format_valid"]:
            issues.append(f"missing expected inline citation format ({dg['inline_citations']})")
        if j.get("faithfulness") is not None and j["faithfulness"] < 0.95:
            issues.append(f"low faithfulness={j['faithfulness']} ({j['rationale']})")
        if j.get("answer_relevancy") is not None and j["answer_relevancy"] < 0.90:
            issues.append(f"low answer_relevancy={j['answer_relevancy']} ({j['rationale']})")

        if issues:
            diag_items.append(
                f"- **{r['id']} ({r['track']}):** {'; '.join(issues)} | raw_trace=`{r['observed']['raw_trace']}`"
            )

    for c in contract_results:
        if not c["passed"]:
            diag_items.append(f"- **{c['id']} ({c['track']}):** Contract failed — {c['detail']}")

    if not diag_items:
        lines.append("- None. All 20 cases met their target checks.")
    else:
        lines.extend(diag_items)

    summary_metrics = {
        "route_accuracy": route_acc,
        "fast_path_accuracy": fast_path_acc,
        "needs_rag_accuracy": needs_rag_acc,
        "exact_node_sequence_accuracy": node_seq_acc,
        "unnecessary_tool_call_rate": unnecessary_rag_rate,
        "direct_recall_at_5": direct_recall5,
        "direct_mrr": direct_mrr,
        "direct_ndcg_at_5": direct_ndcg5,
        "e2e_recall_at_5": e2e_recall5,
        "e2e_mrr": e2e_mrr,
        "e2e_ndcg_at_5": e2e_ndcg5,
        "negative_grounding_abstention_faithfulness": neg_abstention_faith,
        "negative_grounding_retrieval_fp_rate": neg_fp_rate,
        "faithfulness_mean": faithfulness_mean,
        "answer_relevancy_mean": relevancy_mean,
        "context_precision_mean": ctx_precision_mean,
        "must_contain_recall_mean": must_contain_mean,
        "must_not_contain_violation_mean": must_not_viol_mean,
        "ttft_p50_ms": _pct(ttfts, 0.5),
        "ttft_p95_ms": _pct(ttfts, 0.95),
        "total_latency_p50_ms": _pct(totals, 0.5),
        "total_latency_p95_ms": _pct(totals, 0.95),
        "flash_rag_mean_ms": _mean(rag_lat),
        "contracts_passed": c_pass,
        "contracts_total": len(contract_results),
    }
    return "\n".join(lines) + "\n", summary_metrics


async def _fetch_demo_bearer_token() -> Optional[str]:
    override = (os.environ.get("EVAL_BEARER_TOKEN") or "").strip()
    if override:
        return override
    gw_env = dotenv_values(GATEWAY_ROOT / ".env")
    fe_env = dotenv_values(GATEWAY_ROOT.parents[1] / "frontend" / ".env")
    supabase_url = (os.environ.get("SUPABASE_URL") or gw_env.get("SUPABASE_URL") or fe_env.get("VITE_SUPABASE_URL") or "").strip().rstrip("/")
    anon_key = (os.environ.get("SUPABASE_ANON_KEY") or gw_env.get("SUPABASE_ANON_KEY") or fe_env.get("VITE_SUPABASE_ANON_KEY") or "").strip()
    demo_email = (os.environ.get("VITE_DEMO_EMAIL") or fe_env.get("VITE_DEMO_EMAIL") or "").strip()
    demo_password = (os.environ.get("VITE_DEMO_PASSWORD") or fe_env.get("VITE_DEMO_PASSWORD") or "").strip()
    if not (supabase_url and anon_key and demo_email and demo_password):
        return None
    async with httpx.AsyncClient(timeout=15.0) as auth_client:
        resp = await auth_client.post(
            f"{supabase_url}/auth/v1/token?grant_type=password",
            headers={"apikey": anon_key, "Content-Type": "application/json"},
            json={"email": demo_email, "password": demo_password},
        )
        resp.raise_for_status()
        token = str(resp.json().get("access_token") or "").strip()
        return token or None


async def main() -> None:
    cfg = _load_runtime_config()
    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    judge = GeminiJudge(
        api_key=cfg["gemini_api_key"],
        model=cfg["gemini_model"],
        base_url=cfg["gemini_base_url"],
        cache_path=JUDGE_CACHE_PATH,
    )

    bearer_token = await _fetch_demo_bearer_token()
    if bearer_token:
        import jwt as _jwt
        claims = _jwt.decode(bearer_token, options={"verify_signature": False})
        set_request_auth_context(
            AuthenticatedUser(
                user_id=str(claims.get("sub") or ""),
                access_token=bearer_token,
                email=claims.get("email"),
            )
        )
    default_headers = {"Authorization": f"Bearer {bearer_token}"} if bearer_token else {}
    async with httpx.AsyncClient(headers=default_headers) as client:
        preflight = await _preflight(client, cfg)
        gw_doc_id = preflight["gateway_audit_doc_id"]

        chat_results: List[Dict[str, Any]] = []
        contract_results: List[Dict[str, Any]] = []

        for raw_case in dataset:
            case = json.loads(json.dumps(raw_case))
            if case.get("document_ids"):
                case["document_ids"] = [
                    gw_doc_id if d == "<INJECT_GATEWAY_AUDIT_DOC_ID>" else d
                    for d in case["document_ids"]
                ]

            print(f"Running {case['id']} ({case['track']})...", flush=True)
            if case["eval_type"] == "chat_turn":
                res = await _run_chat_case(client, cfg, judge, case)
                chat_results.append(res)
            elif case["id"] == "GD-16":
                contract_results.append(await _run_gd16_rate_limit(client, case))
            elif case["id"] == "GD-17":
                contract_results.append(await _run_gd17_phase4_fsm(client, case))
            elif case["id"] == "GD-18":
                contract_results.append(await _run_gd18_dedup_conflict(client, cfg, case))
            elif case["id"] == "GD-19":
                contract_results.append(await _run_gd19_category_contract(client, case))
            elif case["id"] == "GD-20":
                contract_results.append(await _run_gd20_security(client, cfg, case))

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    now_utc = datetime.now(timezone.utc)
    ts_slug = now_utc.strftime("%Y%m%dT%H%M%SZ")
    report_md, summary_metrics = _build_report(
        timestamp_iso=now_utc.isoformat(),
        preflight=preflight,
        chat_results=chat_results,
        contract_results=contract_results,
    )

    raw_out = {
        "timestamp_utc": now_utc.isoformat(),
        "preflight": preflight,
        "summary_metrics": summary_metrics,
        "chat_results": chat_results,
        "contract_results": contract_results,
    }
    raw_path = RESULTS_DIR / f"eval_raw_{ts_slug}.json"
    report_name = "eval_baseline_report.md"
    for idx, arg in enumerate(sys.argv[1:]):
        if arg == "--report-name" and idx + 2 < len(sys.argv):
            report_name = sys.argv[idx + 2]
        elif arg.startswith("--report-name="):
            report_name = arg.split("=", 1)[1]
    report_path = RESULTS_DIR / report_name
    raw_path.write_text(json.dumps(raw_out, indent=2, ensure_ascii=False), encoding="utf-8")
    report_path.write_text(report_md, encoding="utf-8")
    print(f"Saved raw results -> {raw_path}")
    print(f"Saved report -> {report_path}")


if __name__ == "__main__":
    asyncio.run(main())
