import asyncio
import json
import logging
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_db
from backend.db import session_repository
from backend.orchestration.graph import run_orchestrated_turn
from backend.services.gemini_client import GeminiStreamError

logger = logging.getLogger(__name__)
router = APIRouter()


class ChatMessageRequest(BaseModel):
    session_id: str
    text: str = Field(min_length=1, max_length=16000)
    document_ids: List[str] = Field(default_factory=list)
    stream: bool = False


class ChatMessageResponse(BaseModel):
    session_id: str
    user_message_id: Optional[int] = None
    assistant_message_id: Optional[int] = None
    reply_text: str
    route: str
    citations: List[Dict[str, Any]] = Field(default_factory=list)
    active_documents: List[Dict[str, Any]] = Field(default_factory=list)
    workflow_steps: List[Dict[str, Any]] = Field(default_factory=list)
    rag_unavailable: bool = False
    rag_error: Optional[str] = None
    research_draft_id: Optional[str] = None
    research_partial_failure: bool = False
    research_report: Optional[Dict[str, Any]] = None
    timings_ms: Dict[str, float] = Field(default_factory=dict)


@router.post("/message")
async def send_chat_message(
    payload: ChatMessageRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """
    Unified text chat endpoint invoking the exact same LangGraph orchestration pipeline as voice.
    """
    session = await session_repository.run_repo(
        session_repository.get_session,
        payload.session_id,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
        db=db,
    )
    if not session:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session with ID '{payload.session_id}' not found.",
        )

    user_text = payload.text.strip()
    if not user_text:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Text cannot be empty.")

    user_msg = await session_repository.run_repo(
        session_repository.create_message,
        session_id=session.id,
        role="user",
        content=user_text,
        intent_used=None,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
        db=db,
    )
    derived_title = session_repository.derive_session_title(user_text)
    await session_repository.run_repo(
        session_repository.update_session_title_if_default,
        session.id,
        derived_title,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
        db=db,
    )

    if payload.stream:
        async def event_stream():
            final_state: Dict[str, Any] = {}
            try:
                async for ev in run_orchestrated_turn(
                    session_id=session.id,
                    user_query=user_text,
                    channel="text",
                    document_ids=payload.document_ids,
                    user_id=current_user.user_id,
                    access_token=current_user.access_token,
                ):
                    if ev.get("type") == "final_state":
                        final_state = ev.get("state") or {}
                    else:
                        yield f"data: {json.dumps(ev)}\n\n"

                reply = (final_state.get("response_text") or "").strip()
                route = final_state.get("route", "DIRECT_CONVERSATION")
                if reply:
                    await session_repository.run_repo(
                        session_repository.create_message,
                        session_id=session.id,
                        role="assistant",
                        content=reply,
                        intent_used=route,
                        user_id=current_user.user_id,
                        access_token=current_user.access_token,
                        db=None,
                    )
                yield f"data: {json.dumps({'type': 'done', 'route': route, 'citations': final_state.get('citations') or [], 'active_documents': final_state.get('active_documents') or [], 'rag_unavailable': bool(final_state.get('rag_unavailable')), 'rag_error': final_state.get('rag_error')})}\n\n"
            except asyncio.CancelledError:
                raise
            except GeminiStreamError as exc:
                logger.warning(
                    "Mid-stream Gemini interruption for session_id=%s (partial_chars=%d, retryable=%s): %s",
                    session.id,
                    exc.partial_chars,
                    exc.retryable,
                    exc,
                )
                yield f"data: {json.dumps({'type': 'error', 'message': str(exc), 'retryable': exc.retryable, 'partial_chars': exc.partial_chars})}\n\n"
            except Exception:
                logger.exception("Unexpected error during SSE chat stream for session_id=%s", session.id)
                yield f"data: {json.dumps({'type': 'error', 'message': 'An internal error occurred while generating the response.'})}\n\n"

        return StreamingResponse(
            event_stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
                "Connection": "keep-alive",
            },
        )

    workflow_steps: List[Dict[str, Any]] = []
    citations: List[Dict[str, Any]] = []
    final_state: Dict[str, Any] = {}

    async for ev in run_orchestrated_turn(
        session_id=session.id,
        user_query=user_text,
        channel="text",
        document_ids=payload.document_ids,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
    ):
        ev_type = ev.get("type")
        if ev_type == "workflow_step":
            workflow_steps.append(ev)
        elif ev_type == "citations":
            citations = ev.get("payload") or []
        elif ev_type == "final_state":
            final_state = ev.get("state") or {}

    reply_text = (final_state.get("response_text") or "").strip()
    route = final_state.get("route", "DIRECT_CONVERSATION")
    asst_msg = await session_repository.run_repo(
        session_repository.create_message,
        session_id=session.id,
        role="assistant",
        content=reply_text,
        intent_used=route,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
        db=db,
    )

    return ChatMessageResponse(
        session_id=session.id,
        user_message_id=user_msg.id,
        assistant_message_id=asst_msg.id,
        reply_text=reply_text,
        route=route,
        citations=final_state.get("citations") or citations,
        active_documents=final_state.get("active_documents") or [],
        workflow_steps=workflow_steps,
        rag_unavailable=bool(final_state.get("rag_unavailable")),
        rag_error=final_state.get("rag_error"),
        research_draft_id=final_state.get("research_draft_id"),
        research_partial_failure=bool(final_state.get("research_partial_failure")),
        research_report=final_state.get("research_report"),
        timings_ms=final_state.get("timings_ms") or {},
    )
