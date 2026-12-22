from typing import Any, List, Optional
from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator
from sqlalchemy.orm import Session as DBSession

from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_db
from backend.services.research_approval import (
    KnowledgeCategory,
    ResearchDraftDetail,
    discard_draft,
    edit_draft,
    get_draft_detail,
    list_session_drafts,
    reconcile_draft,
    save_draft,
)

router = APIRouter()


def _normalize_category_field(value: Any) -> Any:
    if value is None or isinstance(value, KnowledgeCategory):
        return value
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("Category cannot be empty.")
        return cleaned
    return value


class SessionScopedRequest(BaseModel):
    session_id: str


class EditDraftRequest(BaseModel):
    session_id: str
    edited_markdown: Optional[str] = None
    edited_title: Optional[str] = None
    category: Optional[KnowledgeCategory] = None

    @field_validator("category", mode="before")
    @classmethod
    def validate_category(cls, value: Any) -> Any:
        return _normalize_category_field(value)


class SaveDraftRequest(BaseModel):
    session_id: str
    category: Optional[KnowledgeCategory] = None
    edited_title: Optional[str] = None

    @field_validator("category", mode="before")
    @classmethod
    def validate_category(cls, value: Any) -> Any:
        return _normalize_category_field(value)


@router.get("/session/{session_id}", response_model=List[ResearchDraftDetail])
def get_session_drafts(
    session_id: str,
    include_discarded: bool = Query(False, description="Include DISCARDED drafts when true"),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """Returns research drafts associated with a conversation session (excluding DISCARDED by default)."""
    return list_session_drafts(
        db,
        session_id,
        include_discarded=include_discarded,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
    )


@router.get("/{draft_id}", response_model=ResearchDraftDetail)
def get_research_draft(
    draft_id: str,
    session_id: Optional[str] = Query(None, description="Optional session ownership verification"),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """Returns a single research draft with rendered Markdown and ingestion state."""
    return get_draft_detail(
        db,
        draft_id,
        session_id=session_id,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
    )


@router.put("/{draft_id}/edit", response_model=ResearchDraftDetail)
def edit_research_draft(
    draft_id: str,
    payload: EditDraftRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """Updates draft title, category, or Markdown before approval/ingestion."""
    return edit_draft(
        db=db,
        draft_id=draft_id,
        session_id=payload.session_id,
        edited_markdown=payload.edited_markdown,
        edited_title=payload.edited_title,
        category=payload.category.value if payload.category is not None else None,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
    )


@router.post("/{draft_id}/save")
async def save_research_draft(
    draft_id: str,
    payload: SaveDraftRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """
    Approves and freezes a research draft snapshot, then ingests it into Flash RAG.
    Maps ambiguous network/5xx outcomes to INGESTION_UNKNOWN and conflicts to INGESTION_CONFLICT.
    """
    result = await save_draft(
        db=db,
        draft_id=draft_id,
        session_id=payload.session_id,
        category=payload.category.value if payload.category is not None else None,
        edited_title=payload.edited_title,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
    )
    return JSONResponse(status_code=result.http_status, content=jsonable_encoder(result))


@router.post("/{draft_id}/reconcile")
async def reconcile_research_draft(
    draft_id: str,
    payload: SessionScopedRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """Reconciles an INGESTION_UNKNOWN draft by inspecting Flash RAG document state."""
    result = await reconcile_draft(
        db=db,
        draft_id=draft_id,
        session_id=payload.session_id,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
    )
    return JSONResponse(status_code=result.http_status, content=jsonable_encoder(result))


@router.post("/{draft_id}/discard", response_model=ResearchDraftDetail)
def discard_research_draft(
    draft_id: str,
    payload: SessionScopedRequest,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: DBSession = Depends(get_db),
):
    """Marks a research draft DISCARDED without writing anything to Flash RAG."""
    return discard_draft(
        db=db,
        draft_id=draft_id,
        session_id=payload.session_id,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
    )
