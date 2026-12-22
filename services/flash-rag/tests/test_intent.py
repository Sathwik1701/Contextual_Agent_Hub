import asyncio
from app.models.intent import RouteDecision, IntentAnalysisOutput
from app.models.state import RAGWorkflowState
from app.rag.intent_node import analyze_intent_node, resolve_standalone_query


def test_fallback_when_api_key_empty():
    state = RAGWorkflowState(
        user_query="Can you summarize the safety regulations?",
        chat_history=[],
        selected_documents=["doc_123"]
    )
    # Without OPENAI_API_KEY set, it should gracefully fall back to default RAG_QUERY
    result = asyncio.run(analyze_intent_node(state))
    assert "intent" in result
    intent: IntentAnalysisOutput = result["intent"]
    assert intent.route in [RouteDecision.RAG_QUERY, RouteDecision.CONVERSATIONAL]
    assert "doc_123" in intent.retrieval_filters.document_ids


def test_resolve_standalone_query_ignores_greeting_turns():
    history = [
        {"role": "user", "content": "What are my LangGraph skills?"},
        {"role": "assistant", "content": "You have experience with LangGraph."},
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "Hello!"},
    ]
    resolved = resolve_standalone_query("tell me more about that", history)
    assert "What are my LangGraph skills?" in resolved
    assert "hello" not in resolved.lower()
