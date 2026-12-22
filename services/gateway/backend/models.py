import uuid
from datetime import datetime
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship

from backend.database import Base


class Session(Base):
    __tablename__ = "sessions"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()), index=True)
    user_id = Column(String(36), nullable=True, index=True)
    title = Column(String(255), default="New Chat", nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    messages = relationship(
        "Message",
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="Message.created_at",
    )
    research_drafts = relationship(
        "ResearchDraft",
        cascade="all, delete-orphan",
    )


class Message(Base):
    __tablename__ = "messages"

    id = Column(Integer, primary_key=True, index=True, autoincrement=True)
    session_id = Column(String(36), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), nullable=True, index=True)
    role = Column(String(20), nullable=False)  # "user" | "assistant"
    content = Column(Text, nullable=False)
    intent_used = Column(String(50), nullable=True)  # "DIRECT_LLM" | "RAG_PLUS_LLM"
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    session = relationship("Session", back_populates="messages")


class ResearchDraft(Base):
    __tablename__ = "research_drafts"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()), index=True)
    session_id = Column(String(36), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(String(36), nullable=True, index=True)
    topic = Column(String(500), nullable=False)
    query_hash = Column(String(64), nullable=False, index=True)
    domain = Column(String(50), default="general_interest", nullable=False)
    # GENERATED | AWAITING_USER_REVIEW | EDITED | INGESTING | SAVED | INGESTION_FAILED | INGESTION_UNKNOWN | INGESTION_CONFLICT | DISCARDED | FAILED | CANCELLED
    status = Column(String(32), default="GENERATED", nullable=False, index=True)
    report_json = Column(Text, nullable=True)
    sources_json = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    partial_failure = Column(Integer, default=0, nullable=False)

    # Phase 4: Human-controlled approval, frozen ingestion snapshots & reconciliation
    edited_markdown = Column(Text, nullable=True)
    edited_title = Column(String(255), nullable=True)
    category = Column(String(50), default="research", nullable=False)
    target_document_id = Column(String(36), nullable=True)
    pending_snapshot_markdown = Column(Text, nullable=True)
    pending_snapshot_hash = Column(String(64), nullable=True)
    pending_filename = Column(String(255), nullable=True)
    pending_category = Column(String(50), nullable=True)
    saved_document_id = Column(String(36), nullable=True)
    saved_version = Column(Integer, nullable=True)
    ingestion_error = Column(Text, nullable=True)
    ingestion_started_at = Column(DateTime, nullable=True)
    approved_at = Column(DateTime, nullable=True)
    saved_at = Column(DateTime, nullable=True)
    discarded_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
