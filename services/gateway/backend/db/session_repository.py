import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import logging
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence
import uuid

from sqlalchemy import or_, update
from sqlalchemy.orm import Session as DBSession

from backend.auth import get_request_auth_context
from backend.config import settings
import backend.database as db_mod
from backend.db.supabase_client import (
    get_supabase_admin_client,
    get_supabase_client,
    supabase_db_active,
)
from backend.models import Message, ResearchDraft, Session as ChatSession

logger = logging.getLogger(__name__)

DEFAULT_SESSION_TITLES = ("New Chat", "New Session", "New Voice Session")
READ_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="supabase-read")


async def run_repo(fn, *args, **kwargs):
    """Offloads blocking Supabase PostgREST I/O from async FastAPI/LangGraph coroutines."""
    if supabase_db_active():
        return await asyncio.to_thread(fn, *args, **kwargs)
    return fn(*args, **kwargs)


def derive_session_title(user_text: str, max_len: int = 42) -> str:
    """Builds a compact single-line title from the first user message."""
    clean = " ".join((user_text or "").split()).strip()
    if not clean:
        return "New Chat"
    if len(clean) <= max_len:
        return clean
    clipped = clean[:max_len].rsplit(" ", 1)[0].strip()
    return f"{clipped or clean[:max_len]}..."


def _sqlite_owner_filter(column: Any, user_id: Optional[str]):
    return or_(column == user_id, column.is_(None))


def _sqlite_row_accessible(row_user_id: Optional[str], user_id: Optional[str]) -> bool:
    if not user_id or not row_user_id:
        return True
    return row_user_id == user_id


def _resolve_token(explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    ctx = get_request_auth_context()
    return ctx.access_token if ctx else None


def _resolve_user_id(explicit: Optional[str]) -> Optional[str]:
    if explicit:
        return explicit
    ctx = get_request_auth_context()
    return ctx.user_id if ctx else None

_DRAFT_DT_FIELDS = (
    "ingestion_started_at",
    "approved_at",
    "saved_at",
    "discarded_at",
    "created_at",
    "updated_at",
)


def _is_valid_uuid(value: Optional[str]) -> bool:
    if not value:
        return False
    try:
        uuid.UUID(str(value))
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_iso(value: Any) -> Any:
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).isoformat()
    return value


def _parse_dt(value: Any) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text)
    return None


def _serialize_updates_for_supabase(updates: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k, v in updates.items():
        if k == "partial_failure":
            out[k] = 1 if v else 0
        else:
            out[k] = _to_iso(v)
    return out


def _row_to_session(row: Dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        id=str(row["id"]),
        user_id=str(row.get("user_id") or ""),
        title=str(row.get("title") or "New Chat"),
        created_at=_parse_dt(row.get("created_at")) or _utc_now(),
    )


def _row_to_message(row: Dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(
        id=int(row["id"]),
        session_id=str(row["session_id"]),
        user_id=str(row.get("user_id") or ""),
        role=str(row["role"]),
        content=str(row["content"]),
        intent_used=row.get("intent_used"),
        created_at=_parse_dt(row.get("created_at")) or _utc_now(),
    )


def _row_to_draft(row: Dict[str, Any]) -> SimpleNamespace:
    data: Dict[str, Any] = {
        "id": str(row["id"]),
        "session_id": str(row["session_id"]),
        "user_id": str(row.get("user_id") or ""),
        "topic": str(row.get("topic") or ""),
        "query_hash": str(row.get("query_hash") or ""),
        "domain": str(row.get("domain") or "general_interest"),
        "status": str(row.get("status") or "GENERATED"),
        "report_json": row.get("report_json"),
        "sources_json": row.get("sources_json"),
        "error_message": row.get("error_message"),
        "partial_failure": int(row.get("partial_failure") or 0),
        "edited_markdown": row.get("edited_markdown"),
        "edited_title": row.get("edited_title"),
        "category": str(row.get("category") or "research"),
        "target_document_id": row.get("target_document_id"),
        "pending_snapshot_markdown": row.get("pending_snapshot_markdown"),
        "pending_snapshot_hash": row.get("pending_snapshot_hash"),
        "pending_filename": row.get("pending_filename"),
        "pending_category": row.get("pending_category"),
        "saved_document_id": row.get("saved_document_id"),
        "saved_version": row.get("saved_version"),
        "ingestion_error": row.get("ingestion_error"),
    }
    for dt_field in _DRAFT_DT_FIELDS:
        data[dt_field] = _parse_dt(row.get(dt_field))
    return SimpleNamespace(**data)


# ---------------------------------------------------------------------------
# Sessions & Messages
# ---------------------------------------------------------------------------

def create_session(
    title: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    db: Optional[DBSession] = None,
) -> Any:
    clean_title = (title or "New Chat").strip() or "New Chat"
    uid = _resolve_user_id(user_id)
    tok = _resolve_token(access_token)
    if supabase_db_active():
        client = get_supabase_client(tok)
        payload: Dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "title": clean_title,
        }
        if uid:
            payload["user_id"] = uid
        res = client.table("sessions").insert(payload).execute()
        rows = res.data or []
        if not rows:
            raise RuntimeError("Supabase failed to create session.")
        return _row_to_session(rows[0])

    assert db is not None
    new_session = ChatSession(
        id=str(uuid.uuid4()),
        user_id=uid,
        title=clean_title,
        created_at=datetime.utcnow(),
    )
    db.add(new_session)
    db.commit()
    db.refresh(new_session)
    return new_session


def list_sessions(
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    db: Optional[DBSession] = None,
) -> List[Any]:
    uid = _resolve_user_id(user_id)
    tok = _resolve_token(access_token)
    if supabase_db_active():
        client = get_supabase_client(tok)
        query = client.table("sessions").select("id, user_id, title, created_at")
        if uid:
            query = query.eq("user_id", uid)
        res = query.order("created_at", desc=True).execute()
        return [_row_to_session(r) for r in (res.data or [])]

    assert db is not None
    query = db.query(ChatSession)
    if uid:
        query = query.filter(_sqlite_owner_filter(ChatSession.user_id, uid))
    return query.order_by(ChatSession.created_at.desc()).all()


def get_session(
    session_id: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    db: Optional[DBSession] = None,
) -> Optional[Any]:
    uid = _resolve_user_id(user_id)
    tok = _resolve_token(access_token)
    if supabase_db_active():
        if not _is_valid_uuid(session_id):
            return None
        client = get_supabase_client(tok)
        query = (
            client.table("sessions")
            .select("id, user_id, title, created_at")
            .eq("id", session_id)
        )
        if uid:
            query = query.eq("user_id", uid)
        res = query.limit(1).execute()
        rows = res.data or []
        return _row_to_session(rows[0]) if rows else None

    assert db is not None
    session = db.query(ChatSession).filter(ChatSession.id == session_id).first()
    if session and not _sqlite_row_accessible(session.user_id, uid):
        return None
    return session


def update_session_title_if_default(
    session_id: str,
    new_title: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    db: Optional[DBSession] = None,
) -> Optional[str]:
    clean_new = (new_title or "").strip()
    if not clean_new:
        return None
    uid = _resolve_user_id(user_id)
    tok = _resolve_token(access_token)
    if supabase_db_active():
        if not _is_valid_uuid(session_id):
            return None
        client = get_supabase_client(tok)
        query = (
            client.table("sessions")
            .update({"title": clean_new[:255]})
            .eq("id", session_id)
            .in_("title", list(DEFAULT_SESSION_TITLES))
        )
        if uid:
            query = query.eq("user_id", uid)
        res = query.execute()
        rows = res.data or []
        return str(rows[0]["title"]) if rows else None

    assert db is not None
    session = db.query(ChatSession).filter(ChatSession.id == session_id).first()
    if (
        session
        and _sqlite_row_accessible(session.user_id, uid)
        and session.title in DEFAULT_SESSION_TITLES
    ):
        session.title = clean_new[:255]
        db.commit()
        return session.title
    return None


def delete_session(
    session_id: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    db: Optional[DBSession] = None,
) -> bool:
    uid = _resolve_user_id(user_id)
    tok = _resolve_token(access_token)
    if supabase_db_active():
        if not _is_valid_uuid(session_id):
            return False
        client = get_supabase_client(tok)
        query = client.table("sessions").delete().eq("id", session_id)
        if uid:
            query = query.eq("user_id", uid)
        res = query.execute()
        return bool(res.data)

    assert db is not None
    session = db.query(ChatSession).filter(ChatSession.id == session_id).first()
    if not session or not _sqlite_row_accessible(session.user_id, uid):
        return False
    db.delete(session)
    db.commit()
    return True


def list_session_messages(
    session_id: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    db: Optional[DBSession] = None,
) -> Optional[List[Any]]:
    uid = _resolve_user_id(user_id)
    tok = _resolve_token(access_token)
    if supabase_db_active():
        if not _is_valid_uuid(session_id):
            return None

        def _fetch_messages() -> List[Any]:
            client = get_supabase_client(tok)
            query = (
                client.table("messages")
                .select("id, session_id, user_id, role, content, intent_used, created_at")
                .eq("session_id", session_id)
            )
            if uid:
                query = query.eq("user_id", uid)
            res = (
                query
                .order("created_at", desc=False)
                .order("id", desc=False)
                .execute()
            )
            return [_row_to_message(r) for r in (res.data or [])]

        session_fut = READ_POOL.submit(
            get_session, session_id, user_id=uid, access_token=tok, db=db
        )
        msgs_fut = READ_POOL.submit(_fetch_messages)
        if not session_fut.result():
            return None
        return msgs_fut.result()

    session = get_session(session_id, user_id=uid, access_token=tok, db=db)
    if not session:
        return None

    assert db is not None
    query = db.query(Message).filter(Message.session_id == session_id)
    if uid:
        query = query.filter(_sqlite_owner_filter(Message.user_id, uid))
    return query.order_by(Message.created_at.asc()).all()


def create_message(
    session_id: str,
    role: str,
    content: str,
    *,
    intent_used: Optional[str] = None,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    db: Optional[DBSession] = None,
) -> Any:
    tok = _resolve_token(access_token)
    uid = _resolve_user_id(user_id)
    if supabase_db_active():
        client = get_supabase_client(tok)
        payload: Dict[str, Any] = {
            "session_id": session_id,
            "role": role,
            "content": content,
            "intent_used": intent_used,
        }
        if uid:
            payload["user_id"] = uid
        res = client.table("messages").insert(payload).execute()
        rows = res.data or []
        if not rows:
            raise RuntimeError("Supabase failed to persist message.")
        return _row_to_message(rows[0])

    own_db = db is None
    session_db = db_mod.SessionLocal() if own_db else db
    try:
        assert session_db is not None
        msg = Message(
            session_id=session_id,
            user_id=uid,
            role=role,
            content=content,
            intent_used=intent_used,
            created_at=datetime.utcnow(),
        )
        session_db.add(msg)
        session_db.commit()
        session_db.refresh(msg)
        return msg
    finally:
        if own_db and session_db is not None:
            session_db.close()


def load_recent_history(
    session_id: str,
    limit: Optional[int] = None,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> List[Dict[str, str]]:
    window = max(1, int(limit if limit is not None else settings.CHAT_HISTORY_WINDOW))
    tok = _resolve_token(access_token)
    uid = _resolve_user_id(user_id)
    if supabase_db_active():
        if not _is_valid_uuid(session_id):
            return []
        client = get_supabase_client(tok)
        query = (
            client.table("messages")
            .select("role, content, created_at, id")
            .eq("session_id", session_id)
        )
        if uid:
            query = query.eq("user_id", uid)
        res = (
            query
            .order("created_at", desc=True)
            .order("id", desc=True)
            .limit(window)
            .execute()
        )
        rows = list(res.data or [])
        rows.reverse()
        return [{"role": str(r["role"]), "content": str(r["content"])} for r in rows]

    with db_mod.SessionLocal() as db:
        query = db.query(Message).filter(Message.session_id == session_id)
        if uid:
            query = query.filter(_sqlite_owner_filter(Message.user_id, uid))
        recent_messages = (
            query
            .order_by(Message.created_at.desc())
            .limit(window)
            .all()
        )
        recent_messages.reverse()
        return [{"role": msg.role, "content": msg.content} for msg in recent_messages]


# ---------------------------------------------------------------------------
# Research Drafts (Phase 3 & Phase 4)
# ---------------------------------------------------------------------------

def count_recent_non_cancelled_drafts(
    session_id: str,
    cutoff_dt: datetime,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> int:
    tok = _resolve_token(access_token)
    uid = _resolve_user_id(user_id)
    if supabase_db_active():
        if not _is_valid_uuid(session_id):
            return 0
        client = get_supabase_client(tok)
        query = (
            client.table("research_drafts")
            .select("id", count="exact")
            .eq("session_id", session_id)
            .gte("created_at", _to_iso(cutoff_dt))
            .neq("status", "CANCELLED")
        )
        if uid:
            query = query.eq("user_id", uid)
        res = query.execute()
        if res.count is not None:
            return int(res.count)
        return len(res.data or [])

    with db_mod.SessionLocal() as db:
        query = db.query(ResearchDraft).filter(
            ResearchDraft.session_id == session_id,
            ResearchDraft.created_at >= cutoff_dt,
            ResearchDraft.status != "CANCELLED",
        )
        if uid:
            query = query.filter(_sqlite_owner_filter(ResearchDraft.user_id, uid))
        return query.count()


def find_latest_review_draft(
    session_id: str,
    query_hash: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> Optional[Any]:
    tok = _resolve_token(access_token)
    uid = _resolve_user_id(user_id)
    if supabase_db_active():
        if not _is_valid_uuid(session_id):
            return None
        client = get_supabase_client(tok)
        query = (
            client.table("research_drafts")
            .select("*")
            .eq("session_id", session_id)
            .eq("query_hash", query_hash)
            .eq("status", "AWAITING_USER_REVIEW")
        )
        if uid:
            query = query.eq("user_id", uid)
        res = query.order("updated_at", desc=True).limit(1).execute()
        rows = res.data or []
        return _row_to_draft(rows[0]) if rows else None

    with db_mod.SessionLocal() as db:
        query = db.query(ResearchDraft).filter(
            ResearchDraft.session_id == session_id,
            ResearchDraft.query_hash == query_hash,
            ResearchDraft.status == "AWAITING_USER_REVIEW",
        )
        if uid:
            query = query.filter(_sqlite_owner_filter(ResearchDraft.user_id, uid))
        return query.order_by(ResearchDraft.updated_at.desc()).first()


def create_research_draft(
    session_id: str,
    topic: str,
    query_hash: str,
    domain: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> Any:
    tok = _resolve_token(access_token)
    uid = _resolve_user_id(user_id)
    if supabase_db_active():
        client = get_supabase_client(tok)
        payload: Dict[str, Any] = {
            "id": str(uuid.uuid4()),
            "session_id": session_id,
            "topic": topic[:500],
            "query_hash": query_hash,
            "domain": domain,
            "status": "GENERATED",
        }
        if uid:
            payload["user_id"] = uid
        res = client.table("research_drafts").insert(payload).execute()
        rows = res.data or []
        if not rows:
            raise RuntimeError("Supabase failed to create research draft.")
        return _row_to_draft(rows[0])

    with db_mod.SessionLocal() as db:
        draft = ResearchDraft(
            id=str(uuid.uuid4()),
            session_id=session_id,
            user_id=uid,
            topic=topic[:500],
            query_hash=query_hash,
            domain=domain,
            status="GENERATED",
            created_at=datetime.utcnow(),
            updated_at=datetime.utcnow(),
        )
        db.add(draft)
        db.commit()
        db.refresh(draft)
        return draft


def list_session_drafts_rows(
    db: Optional[DBSession],
    session_id: str,
    include_discarded: bool = False,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> List[Any]:
    tok = _resolve_token(access_token)
    uid = _resolve_user_id(user_id)
    if supabase_db_active():
        if not _is_valid_uuid(session_id):
            return []
        client = get_supabase_client(tok)
        query = (
            client.table("research_drafts")
            .select("*")
            .eq("session_id", session_id)
        )
        if uid:
            query = query.eq("user_id", uid)
        if not include_discarded:
            query = query.neq("status", "DISCARDED")
        res = query.order("created_at", desc=True).execute()
        return [_row_to_draft(r) for r in (res.data or [])]

    assert db is not None
    query = db.query(ResearchDraft).filter(ResearchDraft.session_id == session_id)
    if uid:
        query = query.filter(_sqlite_owner_filter(ResearchDraft.user_id, uid))
    if not include_discarded:
        query = query.filter(ResearchDraft.status != "DISCARDED")
    return query.order_by(ResearchDraft.created_at.desc()).all()


def get_research_draft_row(
    db: Optional[DBSession],
    draft_id: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    use_admin: bool = False,
) -> Optional[Any]:
    tok = _resolve_token(access_token)
    uid = None if use_admin else _resolve_user_id(user_id)
    if supabase_db_active():
        if not _is_valid_uuid(draft_id):
            return None
        client = get_supabase_admin_client() if use_admin else get_supabase_client(tok)
        if client is None:
            return None
        query = client.table("research_drafts").select("*").eq("id", draft_id)
        if uid:
            query = query.eq("user_id", uid)
        res = query.limit(1).execute()
        rows = res.data or []
        return _row_to_draft(rows[0]) if rows else None

    assert db is not None
    draft = db.query(ResearchDraft).filter(ResearchDraft.id == draft_id).first()
    if draft and not use_admin and not _sqlite_row_accessible(draft.user_id, uid):
        return None
    return draft


def update_research_draft(
    draft_id: str,
    updates: Dict[str, Any],
    *,
    expected_statuses: Optional[Sequence[str]] = None,
    session_id: Optional[str] = None,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    db: Optional[DBSession] = None,
    use_admin: bool = False,
) -> Optional[Any]:
    tok = _resolve_token(access_token)
    uid = None if use_admin else _resolve_user_id(user_id)
    if supabase_db_active():
        if not _is_valid_uuid(draft_id):
            return None
        client = get_supabase_admin_client() if use_admin else get_supabase_client(tok)
        if client is None:
            return None
        payload = _serialize_updates_for_supabase(updates)
        if "updated_at" not in payload:
            payload["updated_at"] = _to_iso(_utc_now())
        query = client.table("research_drafts").update(payload).eq("id", draft_id)
        if uid:
            query = query.eq("user_id", uid)
        if session_id is not None:
            query = query.eq("session_id", session_id)
        if expected_statuses is not None:
            query = query.in_("status", list(expected_statuses))
        res = query.execute()
        rows = res.data or []
        return _row_to_draft(rows[0]) if rows else None

    own_db = db is None
    session_db = db_mod.SessionLocal() if own_db else db
    try:
        assert session_db is not None
        if expected_statuses is not None:
            stmt = update(ResearchDraft).where(ResearchDraft.id == draft_id)
            if uid:
                stmt = stmt.where(_sqlite_owner_filter(ResearchDraft.user_id, uid))
            if session_id is not None:
                stmt = stmt.where(ResearchDraft.session_id == session_id)
            stmt = stmt.where(ResearchDraft.status.in_(list(expected_statuses)))
            values = dict(updates)
            values.setdefault("updated_at", datetime.utcnow())
            res = session_db.execute(stmt.values(**values))
            if res.rowcount != 1:
                session_db.rollback()
                return None
            session_db.commit()
            return session_db.query(ResearchDraft).filter(ResearchDraft.id == draft_id).first()

        draft = session_db.query(ResearchDraft).filter(ResearchDraft.id == draft_id).first()
        if not draft or (not use_admin and not _sqlite_row_accessible(draft.user_id, uid)):
            return None
        for key, value in updates.items():
            setattr(draft, key, value)
        if "updated_at" not in updates:
            draft.updated_at = datetime.utcnow()
        session_db.commit()
        session_db.refresh(draft)
        return draft
    finally:
        if own_db and session_db is not None:
            session_db.close()


def reset_drafts_for_deleted_document(
    db: Optional[DBSession],
    document_id: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> None:
    tok = _resolve_token(access_token)
    uid = _resolve_user_id(user_id)
    if supabase_db_active():
        client = get_supabase_client(tok)
        query = (
            client.table("research_drafts")
            .select("id, edited_markdown, edited_title")
            .eq("saved_document_id", document_id)
        )
        if uid:
            query = query.eq("user_id", uid)
        res = query.execute()
        rows = res.data or []
        if not rows:
            return
        now_iso = _to_iso(_utc_now())
        for row in rows:
            next_status = "EDITED" if (row.get("edited_markdown") or row.get("edited_title")) else "AWAITING_USER_REVIEW"
            upd = (
                client.table("research_drafts")
                .update({
                    "saved_document_id": None,
                    "saved_version": None,
                    "saved_at": None,
                    "pending_snapshot_markdown": None,
                    "pending_snapshot_hash": None,
                    "pending_filename": None,
                    "pending_category": None,
                    "target_document_id": None,
                    "ingestion_error": None,
                    "status": next_status,
                    "updated_at": now_iso,
                })
                .eq("id", row["id"])
            )
            if uid:
                upd = upd.eq("user_id", uid)
            upd.execute()
        return

    assert db is not None
    query = db.query(ResearchDraft).filter(ResearchDraft.saved_document_id == document_id)
    if uid:
        query = query.filter(_sqlite_owner_filter(ResearchDraft.user_id, uid))
    linked_drafts = query.all()
    if linked_drafts:
        now = datetime.utcnow()
        for draft in linked_drafts:
            draft.saved_document_id = None
            draft.saved_version = None
            draft.saved_at = None
            draft.pending_snapshot_markdown = None
            draft.pending_snapshot_hash = None
            draft.pending_filename = None
            draft.pending_category = None
            draft.target_document_id = None
            draft.ingestion_error = None
            draft.status = "EDITED" if (draft.edited_markdown or draft.edited_title) else "AWAITING_USER_REVIEW"
            draft.updated_at = now
        db.commit()


def recover_stale_ingesting_rows_to_unknown(
    db: Optional[DBSession],
    *,
    cutoff_dt: Optional[datetime],
    now_dt: datetime,
    message: str,
) -> List[tuple[str, str, bool]]:
    """
    Finds stale INGESTING drafts, atomically transitions them to INGESTION_UNKNOWN,
    and returns [(draft_id, session_id, has_target_doc), ...].
    """
    if supabase_db_active():
        admin_client = get_supabase_admin_client()
        if admin_client is None:
            logger.info(
                "Skipping cross-user startup INGESTING recovery: SUPABASE_SERVICE_ROLE_KEY not configured."
            )
            return []
        res = (
            admin_client.table("research_drafts")
            .select("id, session_id, ingestion_started_at, target_document_id")
            .eq("status", "INGESTING")
            .execute()
        )
        candidates = []
        for row in (res.data or []):
            started_at = _parse_dt(row.get("ingestion_started_at"))
            if cutoff_dt is None or started_at is None or started_at.replace(tzinfo=None) <= cutoff_dt.replace(tzinfo=None):
                candidates.append(row)
        if not candidates:
            return []

        stale_ids = [r["id"] for r in candidates]
        (
            admin_client.table("research_drafts")
            .update({
                "status": "INGESTION_UNKNOWN",
                "ingestion_error": message,
                "updated_at": _to_iso(now_dt),
            })
            .in_("id", stale_ids)
            .eq("status", "INGESTING")
            .execute()
        )
        return [
            (str(r["id"]), str(r["session_id"]), bool(r.get("target_document_id")))
            for r in candidates
        ]

    assert db is not None
    filters = [ResearchDraft.status == "INGESTING"]
    if cutoff_dt is not None:
        filters.append(
            or_(
                ResearchDraft.ingestion_started_at.is_(None),
                ResearchDraft.ingestion_started_at <= cutoff_dt,
            )
        )

    stale_rows = (
        db.query(ResearchDraft.id, ResearchDraft.session_id)
        .filter(*filters)
        .all()
    )
    if not stale_rows:
        return []

    stale_ids = [row[0] for row in stale_rows]
    db.execute(
        update(ResearchDraft)
        .where(
            ResearchDraft.id.in_(stale_ids),
            ResearchDraft.status == "INGESTING",
        )
        .values(
            status="INGESTION_UNKNOWN",
            ingestion_error=message,
            updated_at=now_dt,
        )
    )
    db.commit()

    out: List[tuple[str, str, bool]] = []
    for draft_id, session_id in stale_rows:
        draft_obj = db.query(ResearchDraft).filter(ResearchDraft.id == draft_id).first()
        if draft_obj and draft_obj.status == "INGESTION_UNKNOWN":
            out.append((str(draft_id), str(session_id), bool(draft_obj.target_document_id)))
    return out
