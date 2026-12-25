from typing import Any, Dict, List, Literal, Optional, TypedDict


class OrchestratorState(TypedDict, total=False):
    session_id: str
    channel: Literal["text", "voice"]
    user_query: str
    normalized_query: str
    fast_path: bool
    chat_history: List[Dict[str, str]]
    route_tier: Literal["DIRECT_CHAT", "QUICK_WEB_SEARCH", "EXTERNAL_RESEARCH"]
    route: Literal["DIRECT_CONVERSATION", "PERSONAL_RAG", "QUICK_WEB_SEARCH", "EXTERNAL_RESEARCH"]
    needs_rag: bool
    is_time_sensitive: bool
    response_style: Literal["concise", "comparison", "deep_research", "conversational"]
    tavily_topic: Literal["general", "news"]
    time_range: Optional[Literal["day", "week", "month", "year"]]
    search_query: str
    categories: List[str]
    document_ids: List[str]
    retrieved_chunks: List[Dict[str, Any]]
    citations: List[Dict[str, Any]]
    active_documents: List[Dict[str, Any]]
    quick_search_results: List[Dict[str, Any]]
    quick_search_error: Optional[str]
    rag_error: Optional[str]
    rag_unavailable: bool
    rag_auth_error: bool
    partial_source_warning: Optional[str]
    router_min_logprob: Optional[float]
    router_mean_logprob: Optional[float]
    router_model_used: Optional[str]
    needs_clarification: bool
    clarification_prompt: Optional[str]

    # Phase 3: External Research fields
    research_domain: Literal["technical", "comparison", "career", "general_interest"]
    research_plan: Optional[Dict[str, Any]]
    raw_search_results: List[Dict[str, Any]]
    extracted_pages: Dict[str, Dict[str, Any]]
    evaluated_sources: List[Dict[str, Any]]
    research_report: Optional[Dict[str, Any]]
    research_draft_id: Optional[str]
    research_partial_failure: bool
    research_failed: bool
    research_rate_limited: bool
    research_error: Optional[str]
    research_warnings: List[str]

    response_text: str
    spoken_text: str
    timings_ms: Dict[str, float]
