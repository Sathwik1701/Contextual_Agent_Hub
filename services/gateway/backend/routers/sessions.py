from datetime import datetime, timezone
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, field_serializer
from sqlalchemy.orm import Session

from backend.auth import AuthenticatedUser, get_current_user
from backend.database import get_db
from backend.db import session_repository

router = APIRouter()


class SessionCreate(BaseModel):
    title: Optional[str] = "New Chat"


def _serialize_utc_dt(dt: datetime) -> str:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class SessionResponse(BaseModel):
    id: str
    title: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("created_at")
    def serialize_created_at(self, dt: datetime) -> str:
        return _serialize_utc_dt(dt)


class MessageResponse(BaseModel):
    id: int
    session_id: str
    role: str
    content: str
    intent_used: Optional[str] = None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @field_serializer("created_at")
    def serialize_created_at(self, dt: datetime) -> str:
        return _serialize_utc_dt(dt)


@router.post("", response_model=SessionResponse, status_code=status.HTTP_201_CREATED)
def create_session(
    payload: Optional[SessionCreate] = None,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create a new chat session and return it."""
    title = (payload.title if payload and payload.title else "New Chat").strip() or "New Chat"
    return session_repository.create_session(
        title,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
        db=db,
    )


@router.get("", response_model=List[SessionResponse])
def list_sessions(
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """List all chat sessions ordered by newest first."""
    return session_repository.list_sessions(
        user_id=current_user.user_id,
        access_token=current_user.access_token,
        db=db,
    )


@router.get("/{session_id}/messages", response_model=List[MessageResponse])
def get_session_messages(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return full ordered message history for that session."""
    messages = session_repository.list_session_messages(
        session_id,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
        db=db,
    )
    if messages is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session with ID '{session_id}' not found.",
        )
    return messages


@router.delete("/{session_id}", status_code=status.HTTP_200_OK)
def delete_session(
    session_id: str,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete a session and its associated messages."""
    deleted = session_repository.delete_session(
        session_id,
        user_id=current_user.user_id,
        access_token=current_user.access_token,
        db=db,
    )
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Session with ID '{session_id}' not found.",
        )
    return {
        "status": "success",
        "message": "Session and its messages deleted successfully.",
        "id": session_id,
    }
