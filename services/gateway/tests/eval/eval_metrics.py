"""Pure evaluation metric calculators and cached Gemini LLM-as-Judge for Contextual Agent Hub."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx

DOC_CITATION_RE = re.compile(r"\[Doc:\s*([^,\]]+?)(?:,\s*Page:\s*\d+)?\]", re.IGNORECASE)
MD_LINK_RE = re.compile(r"\[[^\]]+\]\(https?://[^)]+\)", re.IGNORECASE)
CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

_STAGE_TO_RESEARCH_NODE = {
    "planning": "plan_research",
    "searching": "execute_external_search",
    "extracting": "extract_source_content",
    "evaluating": "evaluate_sources",
    "synthesizing": "synthesize_research_report",
    "preparing_report": "synthesize_research_report",
}


def extract_node_trajectory(events: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Reconstructs the executed LangGraph node trajectory, route metadata, fast_path flag,
    and needs_rag flag from raw Gateway SSE events.
    """
    nodes: List[str] = []
    raw_trace: List[str] = []
    fast_path = False
    route_tier: Optional[str] = None
    route_legacy: Optional[str] = None
    needs_rag: Optional[bool] = None
    in_quick_web = False

    def _push_node(name: str) -> None:
        if not nodes or nodes[-1] != name:
            if name not in nodes:
                nodes.append(name)

    for ev in events:
        ev_type = ev.get("type")
        if ev_type == "workflow_step":
            node = str(ev.get("node") or "")
            stage = str(ev.get("stage") or "")
            raw_trace.append(f"{node}:{stage}" if stage else node)

            if node == "normalize_input":
                _push_node("normalize_input")
                if stage == "fast_path":
                    fast_path = True
                    needs_rag = False
                    if ev.get("route_tier"):
                        route_tier = str(ev["route_tier"])
                    if ev.get("route"):
                        route_legacy = str(ev["route"])
            elif node == "classify_request":
                _push_node("intent_router")
                if ev.get("route_tier"):
                    route_tier = str(ev["route_tier"])
                if ev.get("route"):
                    route_legacy = str(ev["route"])
                if "needs_rag" in ev:
                    needs_rag = bool(ev["needs_rag"])
            elif node in ("load_session_context", "retrieve_personal_knowledge"):
                # quick_web_search_node calls load_session_context/retrieve_personal_knowledge internally
                if not in_quick_web:
                    _push_node("gather_context")
            elif node == "quick_web_search":
                in_quick_web = True
                _push_node("quick_web_search")
                if stage == "completed":
                    in_quick_web = False
            elif node == "synthesize_response":
                _push_node("adaptive_responder")

        elif ev_type == "research_progress":
            stage = str(ev.get("stage") or "")
            raw_trace.append(f"research_progress:{stage}")
            mapped = _STAGE_TO_RESEARCH_NODE.get(stage)
            if mapped:
                _push_node(mapped)

        elif ev_type == "report_ready":
            raw_trace.append("report_ready")
            _push_node("synthesize_research_report")

        elif ev_type == "done":
            if ev.get("route") and not route_legacy:
                route_legacy = str(ev["route"])

    if not route_tier and route_legacy:
        if route_legacy in ("DIRECT_CONVERSATION", "PERSONAL_RAG", "DIRECT_LLM", "RAG_PLUS_LLM"):
            route_tier = "DIRECT_CHAT"
        elif route_legacy in ("QUICK_WEB_SEARCH", "EXTERNAL_RESEARCH"):
            route_tier = route_legacy

    return {
        "nodes": nodes,
        "raw_trace": raw_trace,
        "fast_path": fast_path,
        "route_tier": route_tier,
        "route_legacy": route_legacy,
        "needs_rag": needs_rag,
    }


def _expected_doc_sources(expected_sources: Sequence[str]) -> List[str]:
    return [s for s in expected_sources if s and s != "tavily_web"]


def compute_recall_at_k(retrieved_filenames: Sequence[str], expected_sources: Sequence[str], k: int = 5) -> float:
    expected = {s.lower() for s in _expected_doc_sources(expected_sources)}
    if not expected:
        return 1.0
    top_k = {fn.lower() for fn in retrieved_filenames[:k] if fn}
    return len(expected.intersection(top_k)) / len(expected)


def compute_mrr(retrieved_filenames: Sequence[str], expected_sources: Sequence[str]) -> float:
    expected = {s.lower() for s in _expected_doc_sources(expected_sources)}
    if not expected:
        return 1.0
    for rank, fn in enumerate(retrieved_filenames, start=1):
        if fn and fn.lower() in expected:
            return 1.0 / rank
    return 0.0


def compute_ndcg_at_k(retrieved_filenames: Sequence[str], expected_sources: Sequence[str], k: int = 5) -> float:
    expected = {s.lower() for s in _expected_doc_sources(expected_sources)}
    if not expected:
        return 1.0

    # Deduplicate to unique source filenames preserving first-hit rank so score stays in [0, 1]
    unique_ranked: List[str] = []
    seen = set()
    for fn in retrieved_filenames:
        low = (fn or "").lower()
        if low and low not in seen:
            seen.add(low)
            unique_ranked.append(low)

    dcg = 0.0
    for idx, fn in enumerate(unique_ranked[:k], start=1):
        if fn in expected:
            dcg += 1.0 / math.log2(idx + 1)

    ideal_hits = min(k, len(expected))
    idcg = sum(1.0 / math.log2(idx + 1) for idx in range(1, ideal_hits + 1))
    return (dcg / idcg) if idcg > 0 else 0.0


def check_must_contain(response_text: str, must_contain: Sequence[str]) -> Dict[str, Any]:
    if not must_contain:
        return {"recall": 1.0, "matched": [], "missing": []}
    lowered = (response_text or "").lower()
    matched: List[str] = []
    missing: List[str] = []
    for term in must_contain:
        if str(term).lower() in lowered:
            matched.append(term)
        else:
            missing.append(term)
    return {
        "recall": len(matched) / len(must_contain),
        "matched": matched,
        "missing": missing,
    }


def check_must_not_contain(response_text: str, must_not_contain: Sequence[str]) -> Dict[str, Any]:
    if not must_not_contain:
        return {"violation_rate": 0.0, "violations": []}
    lowered = (response_text or "").lower()
    violations = [term for term in must_not_contain if str(term).lower() in lowered]
    return {
        "violation_rate": len(violations) / len(must_not_contain),
        "violations": violations,
    }


def check_inline_citations(response_text: str, expected_sources: Sequence[str]) -> Dict[str, Any]:
    text = response_text or ""
    doc_cites = DOC_CITATION_RE.findall(text)
    md_links = MD_LINK_RE.findall(text)
    raw_urls = re.findall(r"https?://\S+", text)
    expects_doc = bool(_expected_doc_sources(expected_sources))
    expects_web = "tavily_web" in expected_sources

    valid = True
    if expects_doc and not doc_cites:
        valid = False
    if expects_web and not (md_links or raw_urls):
        valid = False

    return {
        "doc_citations": doc_cites,
        "web_markdown_links_count": len(md_links),
        "raw_urls_count": len(raw_urls),
        "expects_doc": expects_doc,
        "expects_web": expects_web,
        "citation_format_valid": valid,
    }


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


def _extract_gemini_text(data: Dict[str, Any]) -> str:
    candidates = data.get("candidates") or []
    if not candidates:
        return ""
    parts = (candidates[0].get("content") or {}).get("parts") or []
    chunks: List[str] = []
    for part in parts:
        if isinstance(part, dict) and not part.get("thought") and part.get("text"):
            chunks.append(str(part["text"]))
    return "".join(chunks)


class GeminiJudge:
    """LLM-as-Judge backed by Gemini REST API with SHA-256 disk caching."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-3.8-flash",
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        cache_path: Path,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.model = model or "gemini-3.8-flash"
        self.base_url = base_url.rstrip("/")
        self.cache_path = cache_path
        self._cache: Dict[str, Dict[str, Any]] = self._load_cache()

    def _load_cache(self) -> Dict[str, Dict[str, Any]]:
        if self.cache_path.exists():
            try:
                data = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception:
                pass
        return {}

    def _save_cache(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(json.dumps(self._cache, indent=2, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def _cache_key(model: str, query: str, context: str, response: str, ground_truth: str) -> str:
        payload = f"{model}\n---\n{query}\n---\n{context}\n---\n{response}\n---\n{ground_truth}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    async def score_case(
        self,
        client: httpx.AsyncClient,
        *,
        case_id: str,
        track: str,
        query: str,
        context_text: str,
        response_text: str,
        ground_truth_answer: str,
    ) -> Dict[str, Any]:
        if not self.api_key:
            return {
                "faithfulness": None,
                "answer_relevancy": None,
                "context_precision": None,
                "rationale": "Skipped: GEMINI_API_KEY not configured.",
                "cached": False,
                "error": "missing_api_key",
            }

        key = self._cache_key(self.model, query, context_text, response_text, ground_truth_answer)
        if key in self._cache:
            cached = dict(self._cache[key])
            cached["cached"] = True
            return cached

        system_prompt = (
            "You are a strict RAG & AI Agent evaluator. Score the assistant response on 3 metrics from 0.0 to 1.0:\n"
            "1. faithfulness (0.0-1.0): Are factual claims grounded strictly in Retrieved Context (or live clock/explicit abstention)? "
            "For negative-grounding abstention cases, explicit honest abstention without inventing facts scores 1.0; hallucinating ungrounded details scores 0.0.\n"
            "2. answer_relevancy (0.0-1.0): How directly and accurately does the response answer the user query relative to expected behavior?\n"
            "3. context_precision (0.0-1.0): How relevant and non-noisy is the Retrieved Context for answering the query? "
            "If no retrieval was needed and none was used, score 1.0. If irrelevant chunks were retrieved on an out-of-scope/empty query, penalize proportionally.\n"
            "Return ONLY a JSON object with keys: faithfulness (float), answer_relevancy (float), context_precision (float), rationale (single concise sentence)."
        )
        user_prompt = (
            f"Case ID: {case_id} | Track: {track}\n"
            f"User Query: {query}\n\n"
            f"Expected Behavior / Ground Truth: {ground_truth_answer}\n\n"
            f"Retrieved Context:\n{context_text or '(none)'}\n\n"
            f"Assistant Response:\n{response_text or '(empty)'}"
        )

        body_payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 2048,
                "responseMimeType": "application/json",
            },
        }
        headers = {"x-goog-api-key": self.api_key, "Content-Type": "application/json"}
        candidates = []
        for m in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-4-hydrogen", self.model):
            if m and m not in candidates:
                candidates.append(m)

        last_err = "unknown"
        async with httpx.AsyncClient(timeout=60.0) as judge_client:
            for model_name in candidates:
                url = f"{self.base_url}/models/{model_name}:generateContent"
                for attempt in range(2):
                    try:
                        resp = await judge_client.post(url, json=body_payload, headers=headers, timeout=60.0)
                        if resp.status_code in (429, 503):
                            last_err = f"Judge HTTP {resp.status_code} ({model_name})"
                            await asyncio.sleep(1.2 * (attempt + 1))
                            continue
                        if resp.status_code >= 400:
                            last_err = f"Judge HTTP {resp.status_code} ({model_name}): {resp.text[:160]}"
                            break
                        raw_text = _extract_gemini_text(resp.json())
                        parsed = json.loads(_strip_code_fences(raw_text))
                        result = {
                            "faithfulness": round(min(1.0, max(0.0, float(parsed["faithfulness"]))), 4),
                            "answer_relevancy": round(min(1.0, max(0.0, float(parsed["answer_relevancy"]))), 4),
                            "context_precision": round(min(1.0, max(0.0, float(parsed["context_precision"]))), 4),
                            "rationale": str(parsed.get("rationale") or "").strip(),
                            "judge_model": model_name,
                            "cached": False,
                        }
                        self._cache[key] = {k: v for k, v in result.items() if k != "cached"}
                        self._save_cache()
                        return result
                    except Exception as exc:
                        last_err = f"{model_name} {type(exc).__name__}: {exc}"
                        await asyncio.sleep(0.8)

        return {
            "faithfulness": None,
            "answer_relevancy": None,
            "context_precision": None,
            "rationale": f"Judge error: {last_err}",
            "cached": False,
            "error": last_err,
        }
