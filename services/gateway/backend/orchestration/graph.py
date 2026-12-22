import asyncio
import logging
import time
from typing import Any, AsyncGenerator, Dict, List, Literal, Optional

from langgraph.graph import END, START, StateGraph

from backend.auth import (
    AuthenticatedUser,
    reset_request_auth_context,
    set_request_auth_context,
)
from backend.db import session_repository
from backend.orchestration.nodes import (
    adaptive_responder_node,
    gather_context_node,
    intent_router_node,
    normalize_input_node,
    quick_web_search_node,
)
from backend.orchestration.research_nodes import (
    evaluate_sources_node,
    execute_external_search_node,
    extract_source_content_node,
    mark_research_draft_status,
    plan_research_node,
    synthesize_research_report_node,
)
from backend.orchestration.state import OrchestratorState

logger = logging.getLogger(__name__)


def _route_after_intent(state: OrchestratorState) -> str:
    if state.get("fast_path"):
        return "adaptive_responder"
    tier = state.get("route_tier")
    if tier == "EXTERNAL_RESEARCH" or state.get("route") == "EXTERNAL_RESEARCH":
        if state.get("needs_rag"):
            return "gather_context"
        return "plan_research"
    if tier == "QUICK_WEB_SEARCH" or state.get("route") == "QUICK_WEB_SEARCH":
        return "quick_web_search"
    return "gather_context"


def _route_after_gather_context(state: OrchestratorState) -> str:
    tier = state.get("route_tier")
    if tier == "EXTERNAL_RESEARCH" or state.get("route") == "EXTERNAL_RESEARCH":
        return "plan_research"
    return "adaptive_responder"


def build_orchestration_graph():
    """Compiles the 3-tier LangGraph StateGraph (DIRECT_CHAT, QUICK_WEB_SEARCH, EXTERNAL_RESEARCH)."""
    builder = StateGraph(OrchestratorState)
    builder.add_node("normalize_input", normalize_input_node)
    builder.add_node("intent_router", intent_router_node)
    builder.add_node("gather_context", gather_context_node)
    builder.add_node("quick_web_search", quick_web_search_node)
    builder.add_node("adaptive_responder", adaptive_responder_node)

    # Phase 3 Deep External Research pipeline (invoked strictly for EXTERNAL_RESEARCH)
    builder.add_node("plan_research", plan_research_node)
    builder.add_node("execute_external_search", execute_external_search_node)
    builder.add_node("extract_source_content", extract_source_content_node)
    builder.add_node("evaluate_sources", evaluate_sources_node)
    builder.add_node("synthesize_research_report", synthesize_research_report_node)

    builder.add_edge(START, "normalize_input")
    builder.add_edge("normalize_input", "intent_router")
    builder.add_conditional_edges(
        "intent_router",
        _route_after_intent,
        {
            "adaptive_responder": "adaptive_responder",
            "gather_context": "gather_context",
            "quick_web_search": "quick_web_search",
            "plan_research": "plan_research",
        },
    )
    builder.add_conditional_edges(
        "gather_context",
        _route_after_gather_context,
        {
            "plan_research": "plan_research",
            "adaptive_responder": "adaptive_responder",
        },
    )
    builder.add_edge("quick_web_search", "adaptive_responder")
    builder.add_edge("adaptive_responder", END)

    builder.add_edge("plan_research", "execute_external_search")
    builder.add_edge("execute_external_search", "extract_source_content")
    builder.add_edge("extract_source_content", "evaluate_sources")
    builder.add_edge("evaluate_sources", "synthesize_research_report")
    builder.add_edge("synthesize_research_report", END)

    return builder.compile()


compiled_orchestrator = build_orchestration_graph()


async def run_orchestrated_turn(
    session_id: str,
    user_query: str,
    channel: Literal["text", "voice"] = "text",
    chat_history: Optional[List[Dict[str, str]]] = None,
    document_ids: Optional[List[str]] = None,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> AsyncGenerator[Dict[str, Any], None]:
    """
    Executes one turn through the compiled LangGraph StateGraph,
    yielding normalized stream events ('workflow_step', 'research_progress', 'citations',
    'report_ready', 'token', 'final_state').
    """
    initial_state: OrchestratorState = {
        "session_id": session_id,
        "channel": channel,
        "user_query": user_query,
        "document_ids": document_ids or [],
    }
    if chat_history is not None:
        initial_state["chat_history"] = chat_history

    accumulated_state: Dict[str, Any] = dict(initial_state)
    auth_token_ctx = None
    if user_id or access_token:
        auth_token_ctx = set_request_auth_context(
            AuthenticatedUser(user_id=user_id or "", access_token=access_token or "")
        )

    t_turn = time.perf_counter()
    logger.info(
        "[TURN START] session=%s channel=%s scoped_docs=%d query_len=%d",
        session_id,
        channel,
        len(document_ids or []),
        len(user_query or ""),
    )

    try:
        async for mode, chunk in compiled_orchestrator.astream(
            initial_state,
            stream_mode=["updates", "custom"],
        ):
            if mode == "custom" and isinstance(chunk, dict):
                yield chunk
            elif mode == "updates" and isinstance(chunk, dict):
                for node_update in chunk.values():
                    if isinstance(node_update, dict):
                        accumulated_state.update(node_update)
    except asyncio.CancelledError:
        draft_id = accumulated_state.get("research_draft_id")
        logger.warning(
            "[TURN CANCELLED] session=%s draft_id=%s elapsed_ms=%.1f",
            session_id,
            draft_id,
            (time.perf_counter() - t_turn) * 1000,
        )
        if draft_id:
            await session_repository.run_repo(
                mark_research_draft_status,
                draft_id,
                status="CANCELLED",
                error_message="Research workflow cancelled by user.",
            )
        raise
    finally:
        if auth_token_ctx is not None:
            reset_request_auth_context(auth_token_ctx)

    total_ms = (time.perf_counter() - t_turn) * 1000
    logger.info(
        "[TURN END] session=%s route_tier=%s route=%s needs_rag=%s chunks=%d web_hits=%d draft_id=%s total_ms=%.1f",
        session_id,
        accumulated_state.get("route_tier"),
        accumulated_state.get("route"),
        bool(accumulated_state.get("needs_rag")),
        len(accumulated_state.get("retrieved_chunks") or []),
        len(accumulated_state.get("quick_search_results") or []),
        accumulated_state.get("research_draft_id"),
        total_ms,
    )
    yield {"type": "final_state", "state": accumulated_state}
