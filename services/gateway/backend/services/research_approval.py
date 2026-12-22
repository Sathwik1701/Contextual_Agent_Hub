import hashlib
import json
import logging
import re
import uuid
from datetime import datetime, timedelta
from enum import Enum
from typing import Any, Dict, List, Literal, Optional

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session as DBSession

from backend.config import settings
from backend.db import session_repository
from backend.models import ResearchDraft, Session as ChatSession
from backend.orchestration.research_nodes import _format_report_markdown
from backend.orchestration.research_schemas import ResearchReport
from backend.services.flash_rag_client import FlashRAGClient

logger = logging.getLogger(__name__)


class KnowledgeCategory(str, Enum):
    """Mirrors Flash RAG DocumentCategory enum so Gateway fails fast on invalid categories."""

    PROFILE = "profile"
    RESUME = "resume"
    SKILLS = "skills"
    PROJECTS = "projects"
    INTERESTS = "interests"
    RESEARCH = "research"
    LEARNING_NOTES = "learning_notes"
    GENERAL = "general"


def normalize_knowledge_category(value: Any) -> Optional[KnowledgeCategory]:
    if value is None:
        return None
    if isinstance(value, KnowledgeCategory):
        return value
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if not cleaned:
            raise ValueError("Category cannot be empty.")
        return KnowledgeCategory(cleaned)
    raise ValueError("Invalid category value.")


BLOCKED_EDIT_STATUSES = frozenset({
    "INGESTING",
    "INGESTION_UNKNOWN",
    "INGESTION_CONFLICT",
    "SAVED",
    "DISCARDED",
    "FAILED",
    "CANCELLED",
})

BLOCKED_SAVE_STATUSES = frozenset({
    "INGESTING",
    "INGESTION_UNKNOWN",
    "INGESTION_CONFLICT",
    "DISCARDED",
    "FAILED",
    "CANCELLED",
})

SAVEABLE_STATUSES = (
    "GENERATED",
    "AWAITING_USER_REVIEW",
    "EDITED",
    "INGESTION_FAILED",
)

BLOCKED_DISCARD_STATUSES = frozenset({
    "SAVED",
    "INGESTING",
    "INGESTION_UNKNOWN",
    "INGESTION_CONFLICT",
})

RECONCILABLE_STATUSES = frozenset({
    "INGESTION_UNKNOWN",
    "INGESTION_CONFLICT",
    "INGESTING",
    "INGESTION_FAILED",
})


class ResearchDraftDetail(BaseModel):
    draft_id: str
    id: str
    session_id: str
    topic: str
    domain: str
    status: str
    category: str = "research"
    edited_title: Optional[str] = None
    edited_markdown: Optional[str] = None
    rendered_markdown: str = ""
    report: Optional[Dict[str, Any]] = None
    sources: List[Dict[str, Any]] = Field(default_factory=list)
    target_document_id: Optional[str] = None
    saved_document_id: Optional[str] = None
    saved_version: Optional[int] = None
    pending_snapshot_hash: Optional[str] = None
    pending_filename: Optional[str] = None
    pending_category: Optional[str] = None
    ingestion_error: Optional[str] = None
    ingestion_started_at: Optional[datetime] = None
    error_message: Optional[str] = None
    partial_failure: bool = False
    approved_at: Optional[datetime] = None
    saved_at: Optional[datetime] = None
    discarded_at: Optional[datetime] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class SaveDraftResult(BaseModel):
    http_status: int = 200
    status: str
    draft_id: str
    document_id: Optional[str] = None
    filename: str = ""
    file_hash: str = ""
    version: Optional[int] = None
    total_chunks: int = 0
    is_duplicate: bool = False
    message: str = ""
    error: Optional[str] = None
    draft: ResearchDraftDetail


def _safe_json_loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _slugify_filename(title: str, draft_id: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", (title or "research_report").strip().lower()).strip("_")
    if not slug:
        slug = "research_report"
    slug = slug[:48]
    short_id = re.sub(r"[^a-zA-Z0-9]", "", draft_id or "")[:8] or "draft"
    return f"{slug}_{short_id}.md"


def _collect_source_entries(
    sources: List[Dict[str, Any]],
    report_data: Optional[Dict[str, Any]],
) -> List[Dict[str, str]]:
    """Merges structured source records from sources_json and report.references preserving order and dates."""
    entries_by_url: Dict[str, Dict[str, str]] = {}
    ordered_urls: List[str] = []

    def _add(item: Any) -> None:
        if not isinstance(item, dict):
            return
        url = str(item.get("url") or "").strip()
        if not url:
            return
        title = str(item.get("title") or url).strip()
        retrieved_at = str(item.get("retrieved_at") or "").strip()
        published_date = str(item.get("published_date") or "").strip()
        source_type = str(item.get("source_type") or "").strip()
        if url not in entries_by_url:
            entries_by_url[url] = {
                "url": url,
                "title": title,
                "retrieved_at": retrieved_at,
                "published_date": published_date,
                "source_type": source_type,
            }
            ordered_urls.append(url)
        else:
            existing = entries_by_url[url]
            if (not existing["title"] or existing["title"] == url) and title:
                existing["title"] = title
            if not existing["retrieved_at"] and retrieved_at:
                existing["retrieved_at"] = retrieved_at
            if not existing["published_date"] and published_date:
                existing["published_date"] = published_date
            if not existing["source_type"] and source_type:
                existing["source_type"] = source_type

    for src in sources:
        _add(src)
    if isinstance(report_data, dict):
        for ref in report_data.get("references") or []:
            _add(ref)

    return [entries_by_url[u] for u in ordered_urls]


def _extract_source_urls(draft: ResearchDraft) -> List[str]:
    sources = _safe_json_loads(draft.sources_json, [])
    report_data = _safe_json_loads(draft.report_json, None)
    if not isinstance(sources, list):
        sources = []
    return [entry["url"] for entry in _collect_source_entries(sources, report_data)]


def _format_references_section(entries: List[Dict[str, str]]) -> str:
    if not entries:
        return ""
    lines = ["## References"]
    for idx, entry in enumerate(entries, start=1):
        meta_parts: List[str] = []
        if entry.get("published_date"):
            meta_parts.append(f"published: {entry['published_date']}")
        if entry.get("retrieved_at"):
            meta_parts.append(f"retrieved: {entry['retrieved_at']}")
        if entry.get("source_type"):
            meta_parts.append(f"type: {entry['source_type']}")
        suffix = f" ({', '.join(meta_parts)})" if meta_parts else ""
        lines.append(f"{idx}. [{entry['title']}]({entry['url']}){suffix}")
    return "\n".join(lines)


def _render_report_fallback(title: str, report_data: Dict[str, Any]) -> str:
    lines: List[str] = [f"# {title}", ""]
    summary = str(report_data.get("summary") or report_data.get("executive_summary") or "").strip()
    if summary:
        lines.extend(["## Summary", summary, ""])

    findings = report_data.get("key_findings") or []
    if findings:
        lines.append("## Key Findings")
        for item in findings:
            if isinstance(item, dict):
                claim = str(item.get("claim") or item.get("finding") or item.get("summary") or "").strip()
                conf = str(item.get("confidence") or "").strip()
                if claim:
                    lines.append(f"- {claim}" + (f" ({conf})" if conf else ""))
            elif str(item).strip():
                lines.append(f"- {str(item).strip()}")
        lines.append("")

    comparison = report_data.get("technology_comparison") or []
    if comparison:
        lines.append("## Technology Comparison")
        for row in comparison:
            if isinstance(row, dict):
                name = str(row.get("name") or row.get("option") or "Option").strip()
                strengths = str(row.get("strengths") or "").strip()
                limitations = str(row.get("limitations") or "").strip()
                best_for = str(row.get("best_for") or row.get("best_use_case") or row.get("summary") or "").strip()
                parts = [p for p in (
                    f"Strengths: {strengths}" if strengths else "",
                    f"Limitations: {limitations}" if limitations else "",
                    f"Best for: {best_for}" if best_for else "",
                ) if p]
                lines.append(f"- **{name}**: " + ("; ".join(parts) if parts else "See references."))
        lines.append("")

    conflicts = report_data.get("conflicting_findings") or []
    if conflicts:
        lines.append("## Conflicting Findings")
        for c in conflicts:
            if isinstance(c, dict):
                topic = str(c.get("topic") or "Disagreement").strip()
                positions = [str(p).strip() for p in (c.get("positions") or []) if str(p).strip()]
                if positions:
                    lines.append(f"- **{topic}**: " + " vs. ".join(positions))
                else:
                    lines.append(f"- **{topic}**: {c.get('view_a', '')} vs {c.get('view_b', '')}")
            elif str(c).strip():
                lines.append(f"- {str(c).strip()}")
        lines.append("")

    warnings = report_data.get("warnings") or []
    if warnings:
        lines.append("## Warnings")
        for w in warnings:
            if str(w).strip():
                lines.append(f"- {str(w).strip()}")
        lines.append("")

    return "\n".join(lines).strip()


def build_draft_markdown(
    draft: ResearchDraft,
    title_override: Optional[str] = None,
    category_override: Optional[str] = None,
    edited_markdown_override: Optional[str] = None,
) -> str:
    """
    Constructs clean Markdown for ingestion into Flash RAG, preserving title, metadata,
    optional user edits, and authoritative source URLs + timestamps from research artifacts.
    """
    report_data = _safe_json_loads(draft.report_json, None)
    sources = _safe_json_loads(draft.sources_json, [])
    if not isinstance(sources, list):
        sources = []

    title = (
        title_override
        or draft.edited_title
        or (report_data.get("topic") if isinstance(report_data, dict) else None)
        or draft.topic
        or "Research Report"
    ).strip()
    category = (category_override or draft.category or "research").strip() or "research"
    domain = (draft.domain or "general_interest").strip()
    generated_at = (
        draft.created_at.isoformat() if isinstance(draft.created_at, datetime) else datetime.utcnow().isoformat()
    )

    source_entries = _collect_source_entries(sources, report_data if isinstance(report_data, dict) else None)
    refs_block = _format_references_section(source_entries)

    body_source = edited_markdown_override if edited_markdown_override is not None else draft.edited_markdown
    if body_source and body_source.strip():
        body = body_source.strip()
        if not body.startswith("# "):
            body = f"# {title}\n\n{body}"
        if "Category:" not in body[:400]:
            first_nl = body.find("\n")
            meta_line = f"> Category: {category} | Domain: {domain} | Generated: {generated_at}"
            if first_nl != -1:
                body = f"{body[:first_nl]}\n\n{meta_line}\n{body[first_nl + 1:].lstrip()}"
            else:
                body = f"{body}\n\n{meta_line}"

        # Preserve any reference URLs or dates that are missing after user edits
        missing_entries = [e for e in source_entries if e["url"] not in body]
        if missing_entries:
            body = f"{body.rstrip()}\n\n{_format_references_section(missing_entries)}"
        else:
            missing_date_entries = [
                e
                for e in source_entries
                if e["url"] in body
                and (
                    (e.get("published_date") and e["published_date"] not in body)
                    or (e.get("retrieved_at") and e["retrieved_at"] not in body)
                )
            ]
            if missing_date_entries:
                meta_lines = ["## Source Dates"]
                for entry in missing_date_entries:
                    dates = [d for d in (
                        f"published: {entry['published_date']}" if entry.get("published_date") else "",
                        f"retrieved: {entry['retrieved_at']}" if entry.get("retrieved_at") else "",
                    ) if d]
                    meta_lines.append(f"- {entry['url']} ({', '.join(dates)})")
                body = f"{body.rstrip()}\n\n" + "\n".join(meta_lines)
        return body.strip() + "\n"

    rendered = ""
    if isinstance(report_data, dict):
        try:
            report_obj = ResearchReport(**report_data)
            rendered = _format_report_markdown(report_obj) or ""
        except Exception:
            rendered = _render_report_fallback(title, report_data)

    if not rendered.strip():
        rendered = f"# {title}\n\nResearch summary pending."

    if not rendered.lstrip().startswith("# "):
        rendered = f"# {title}\n\n{rendered}"
    elif title_override or draft.edited_title:
        # Replace leading H1 with user-edited title
        lines = rendered.splitlines()
        if lines and lines[0].startswith("# "):
            lines[0] = f"# {title}"
            rendered = "\n".join(lines)

    meta_line = f"> Category: {category} | Domain: {domain} | Generated: {generated_at}"
    if "Category:" not in rendered[:400]:
        first_nl = rendered.find("\n")
        if first_nl != -1:
            rendered = f"{rendered[:first_nl]}\n\n{meta_line}\n{rendered[first_nl + 1:].lstrip()}"
        else:
            rendered = f"{rendered}\n\n{meta_line}"

    missing_entries = [e for e in source_entries if e["url"] not in rendered]
    if missing_entries:
        rendered = f"{rendered.rstrip()}\n\n{_format_references_section(missing_entries)}"
    elif refs_block and "## References" not in rendered:
        rendered = f"{rendered.rstrip()}\n\n{refs_block}"

    return rendered.strip() + "\n"


def serialize_draft(draft: ResearchDraft) -> ResearchDraftDetail:
    report_data = _safe_json_loads(draft.report_json, None)
    sources = _safe_json_loads(draft.sources_json, [])
    if not isinstance(sources, list):
        sources = []

    rendered = draft.pending_snapshot_markdown or build_draft_markdown(draft)
    return ResearchDraftDetail(
        draft_id=draft.id,
        id=draft.id,
        session_id=draft.session_id,
        topic=draft.topic,
        domain=draft.domain,
        status=draft.status,
        category=draft.category or "research",
        edited_title=draft.edited_title,
        edited_markdown=draft.edited_markdown,
        rendered_markdown=rendered,
        report=report_data if isinstance(report_data, dict) else None,
        sources=sources,
        target_document_id=draft.target_document_id,
        saved_document_id=draft.saved_document_id,
        saved_version=draft.saved_version,
        pending_snapshot_hash=draft.pending_snapshot_hash,
        pending_filename=draft.pending_filename,
        pending_category=draft.pending_category,
        ingestion_error=draft.ingestion_error,
        ingestion_started_at=draft.ingestion_started_at,
        error_message=draft.error_message,
        partial_failure=bool(draft.partial_failure),
        approved_at=draft.approved_at,
        saved_at=draft.saved_at,
        discarded_at=draft.discarded_at,
        created_at=draft.created_at,
        updated_at=draft.updated_at,
    )


def _verify_session_exists(
    db: Optional[DBSession],
    session_id: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> Any:
    session_obj = session_repository.get_session(
        session_id,
        user_id=user_id,
        access_token=access_token,
        db=db,
    )
    if not session_obj:
        raise HTTPException(status_code=404, detail="Session not found")
    return session_obj


def _verify_session_and_draft(
    db: Optional[DBSession],
    draft_id: str,
    session_id: Optional[str] = None,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    use_admin: bool = False,
) -> Any:
    if session_id is not None and not use_admin:
        _verify_session_exists(db, session_id, user_id=user_id, access_token=access_token)

    draft = session_repository.get_research_draft_row(
        db,
        draft_id,
        user_id=user_id,
        access_token=access_token,
        use_admin=use_admin,
    )
    if not draft:
        raise HTTPException(status_code=404, detail="Research draft not found")

    if session_id is not None and draft.session_id != session_id:
        raise HTTPException(status_code=403, detail="Research draft does not belong to this session")
    return draft


def list_session_drafts(
    db: Optional[DBSession],
    session_id: str,
    include_discarded: bool = False,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> List[ResearchDraftDetail]:
    if session_repository.supabase_db_active():
        session_fut = session_repository.READ_POOL.submit(
            _verify_session_exists,
            db,
            session_id,
            user_id=user_id,
            access_token=access_token,
        )
        drafts_fut = session_repository.READ_POOL.submit(
            session_repository.list_session_drafts_rows,
            db,
            session_id,
            include_discarded=include_discarded,
            user_id=user_id,
            access_token=access_token,
        )
        session_fut.result()
        drafts = drafts_fut.result()
        return [serialize_draft(d) for d in drafts]

    _verify_session_exists(db, session_id, user_id=user_id, access_token=access_token)
    drafts = session_repository.list_session_drafts_rows(
        db,
        session_id,
        include_discarded=include_discarded,
        user_id=user_id,
        access_token=access_token,
    )
    return [serialize_draft(d) for d in drafts]


def get_draft_detail(
    db: Optional[DBSession],
    draft_id: str,
    session_id: Optional[str] = None,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> ResearchDraftDetail:
    draft = _verify_session_and_draft(
        db,
        draft_id,
        session_id=session_id,
        user_id=user_id,
        access_token=access_token,
    )
    return serialize_draft(draft)


def edit_draft(
    db: Optional[DBSession],
    draft_id: str,
    session_id: str,
    edited_markdown: Optional[str] = None,
    edited_title: Optional[str] = None,
    category: Optional[str] = None,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> ResearchDraftDetail:
    draft = _verify_session_and_draft(
        db,
        draft_id,
        session_id=session_id,
        user_id=user_id,
        access_token=access_token,
    )

    if draft.status in BLOCKED_EDIT_STATUSES:
        raise HTTPException(
            status_code=409,
            detail=f"Draft cannot be edited while in status '{draft.status}'.",
        )

    updates: Dict[str, Any] = {
        "status": "EDITED",
        "pending_snapshot_markdown": None,
        "pending_snapshot_hash": None,
        "pending_filename": None,
        "pending_category": None,
        "ingestion_error": None,
        "updated_at": datetime.utcnow(),
    }

    if edited_markdown is not None:
        if not edited_markdown.strip():
            raise HTTPException(status_code=422, detail="Edited markdown cannot be empty.")
        updates["edited_markdown"] = edited_markdown.strip()

    if edited_title is not None:
        clean_title = edited_title.strip()
        if not clean_title:
            raise HTTPException(status_code=422, detail="Edited title cannot be empty.")
        updates["edited_title"] = clean_title[:255]

    if category is not None:
        try:
            normalized_cat = normalize_knowledge_category(category)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        assert normalized_cat is not None
        updates["category"] = normalized_cat.value

    updated = session_repository.update_research_draft(
        draft_id,
        updates,
        user_id=user_id,
        access_token=access_token,
        db=db,
    )
    return serialize_draft(updated or draft)


async def save_draft(
    db: Optional[DBSession],
    draft_id: str,
    session_id: str,
    category: Optional[str] = None,
    edited_title: Optional[str] = None,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> SaveDraftResult:
    draft = await session_repository.run_repo(
        _verify_session_and_draft,
        db,
        draft_id,
        session_id=session_id,
        user_id=user_id,
        access_token=access_token,
    )

    if draft.status == "SAVED":
        detail = serialize_draft(draft)
        return SaveDraftResult(
            http_status=200,
            status="SAVED",
            draft_id=draft.id,
            document_id=draft.saved_document_id or draft.target_document_id,
            filename=draft.pending_filename or _slugify_filename(draft.edited_title or draft.topic, draft.id),
            file_hash=draft.pending_snapshot_hash or "",
            version=draft.saved_version or 1,
            is_duplicate=True,
            message="Draft was already saved to your personal knowledge base.",
            draft=detail,
        )

    if draft.status in BLOCKED_SAVE_STATUSES:
        detail_msg = f"Draft cannot be saved while in status '{draft.status}'."
        if draft.status == "INGESTION_UNKNOWN":
            detail_msg = "Previous ingestion outcome is unknown; call /reconcile before retrying or discarding."
        elif draft.status == "INGESTION_CONFLICT":
            detail_msg = "Document ID hash conflict detected; reconcile or inspect the conflicting knowledge document."
        elif draft.status == "INGESTING":
            detail_msg = "Draft ingestion is already in progress."
        raise HTTPException(status_code=409, detail=detail_msg)

    target_doc_id = draft.target_document_id or str(uuid.uuid5(uuid.NAMESPACE_URL, f"research_draft:{draft.id}"))
    source_urls = _extract_source_urls(draft)

    # Reuse the exact frozen snapshot when retrying an INGESTION_FAILED draft
    if draft.status == "INGESTION_FAILED" and draft.pending_snapshot_markdown and draft.pending_snapshot_hash:
        snapshot_md = draft.pending_snapshot_markdown
        snapshot_hash = draft.pending_snapshot_hash
        filename = draft.pending_filename or _slugify_filename(draft.edited_title or draft.topic, draft.id)
        resolved_category = draft.pending_category or draft.category or "research"
    else:
        raw_cat = category if category is not None else (draft.category or KnowledgeCategory.RESEARCH.value)
        try:
            normalized_cat = normalize_knowledge_category(raw_cat)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        resolved_category = normalized_cat.value if normalized_cat else KnowledgeCategory.RESEARCH.value
        resolved_title = (edited_title or draft.edited_title or draft.topic or "Research Report").strip()
        snapshot_md = build_draft_markdown(
            draft,
            title_override=resolved_title,
            category_override=resolved_category,
        )
        snapshot_hash = hashlib.sha256(snapshot_md.encode("utf-8")).hexdigest()
        filename = _slugify_filename(resolved_title, draft.id)

    now = datetime.utcnow()
    locked_draft = await session_repository.run_repo(
        session_repository.update_research_draft,
        draft.id,
        {
            "status": "INGESTING",
            "target_document_id": target_doc_id,
            "pending_snapshot_markdown": snapshot_md,
            "pending_snapshot_hash": snapshot_hash,
            "pending_filename": filename,
            "pending_category": resolved_category,
            "category": resolved_category,
            "ingestion_error": None,
            "ingestion_started_at": now,
            "approved_at": draft.approved_at or now,
            "updated_at": now,
        },
        expected_statuses=SAVEABLE_STATUSES,
        session_id=session_id,
        access_token=access_token,
        db=db,
    )
    if locked_draft is None:
        raise HTTPException(
            status_code=409,
            detail="Draft state changed concurrently; reload and inspect status before retrying.",
        )

    write_res = await FlashRAGClient.upload_markdown_document(
        filename=filename,
        content_bytes=snapshot_md.encode("utf-8"),
        category=resolved_category,
        document_id=target_doc_id,
        source_urls=source_urls,
        content_type="text/markdown",
    )

    if write_res.outcome == "saved":
        saved_doc_id = write_res.document_id or target_doc_id
        saved_version = write_res.version or 1
        saved_hash = write_res.file_hash or snapshot_hash
        draft = await session_repository.run_repo(
            session_repository.update_research_draft,
            draft_id,
            {
                "status": "SAVED",
                "saved_document_id": saved_doc_id,
                "saved_version": saved_version,
                "pending_snapshot_hash": saved_hash,
                "saved_at": datetime.utcnow(),
                "ingestion_error": None,
                "updated_at": datetime.utcnow(),
            },
            access_token=access_token,
            db=db,
        ) or locked_draft
        return SaveDraftResult(
            http_status=200,
            status="SAVED",
            draft_id=draft.id,
            document_id=draft.saved_document_id,
            filename=write_res.filename or filename,
            file_hash=draft.pending_snapshot_hash or snapshot_hash,
            version=draft.saved_version,
            total_chunks=write_res.total_chunks,
            is_duplicate=write_res.is_duplicate,
            message=write_res.message or "Research draft saved to your personal knowledge base.",
            draft=serialize_draft(draft),
        )

    if write_res.outcome == "conflict":
        err_msg = write_res.error or "Document ID hash conflict in Flash RAG."
        draft = await session_repository.run_repo(
            session_repository.update_research_draft,
            draft_id,
            {
                "status": "INGESTION_CONFLICT",
                "ingestion_error": err_msg,
                "updated_at": datetime.utcnow(),
            },
            access_token=access_token,
            db=db,
        ) or locked_draft
        return SaveDraftResult(
            http_status=409,
            status="INGESTION_CONFLICT",
            draft_id=draft.id,
            document_id=target_doc_id,
            filename=filename,
            file_hash=snapshot_hash,
            error=err_msg,
            message="Conflicting document already exists in Flash RAG under this deterministic document ID.",
            draft=serialize_draft(draft),
        )

    if write_res.outcome == "unknown":
        err_msg = write_res.error or "Ambiguous ingestion outcome; reconciliation required."
        draft = await session_repository.run_repo(
            session_repository.update_research_draft,
            draft_id,
            {
                "status": "INGESTION_UNKNOWN",
                "ingestion_error": err_msg,
                "updated_at": datetime.utcnow(),
            },
            access_token=access_token,
            db=db,
        ) or locked_draft
        http_code = 502 if (write_res.status_code and write_res.status_code >= 500) else 504
        return SaveDraftResult(
            http_status=http_code,
            status="INGESTION_UNKNOWN",
            draft_id=draft.id,
            document_id=target_doc_id,
            filename=filename,
            file_hash=snapshot_hash,
            error=err_msg,
            message="Ingestion outcome could not be confirmed. Run reconciliation before retrying or discarding.",
            draft=serialize_draft(draft),
        )

    # confirmed_failure (400, 413, 422, 401, 403, pre-dispatch ConnectError)
    err_msg = write_res.error or "Knowledge service rejected the ingestion request."
    draft = await session_repository.run_repo(
        session_repository.update_research_draft,
        draft_id,
        {
            "status": "INGESTION_FAILED",
            "ingestion_error": err_msg,
            "updated_at": datetime.utcnow(),
        },
        access_token=access_token,
        db=db,
    ) or locked_draft
    http_code = write_res.status_code if write_res.status_code in (400, 401, 403, 413, 422) else 502
    return SaveDraftResult(
        http_status=http_code,
        status="INGESTION_FAILED",
        draft_id=draft.id,
        document_id=target_doc_id,
        filename=filename,
        file_hash=snapshot_hash,
        error=err_msg,
        message="Knowledge base ingestion failed cleanly without partial commit. You may retry or discard.",
        draft=serialize_draft(draft),
    )


async def reconcile_draft(
    db: Optional[DBSession],
    draft_id: str,
    session_id: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
    use_admin: bool = False,
) -> SaveDraftResult:
    draft = await session_repository.run_repo(
        _verify_session_and_draft,
        db,
        draft_id,
        session_id=session_id,
        user_id=user_id,
        access_token=access_token,
        use_admin=use_admin,
    )

    if draft.status == "SAVED":
        return SaveDraftResult(
            http_status=200,
            status="SAVED",
            draft_id=draft.id,
            document_id=draft.saved_document_id or draft.target_document_id,
            filename=draft.pending_filename or "",
            file_hash=draft.pending_snapshot_hash or "",
            version=draft.saved_version or 1,
            is_duplicate=True,
            message="Draft is already reconciled as SAVED.",
            draft=serialize_draft(draft),
        )

    if draft.status not in RECONCILABLE_STATUSES or not draft.target_document_id:
        raise HTTPException(
            status_code=409,
            detail=f"Draft in status '{draft.status}' does not have a pending ingestion to reconcile.",
        )

    lookup = await FlashRAGClient.get_document(draft.target_document_id)

    if lookup.state == "error":
        err_msg = lookup.error or "Flash RAG unavailable during reconciliation."
        draft = await session_repository.run_repo(
            session_repository.update_research_draft,
            draft_id,
            {
                "status": "INGESTION_UNKNOWN",
                "ingestion_error": err_msg,
                "updated_at": datetime.utcnow(),
            },
            access_token=access_token,
            db=db,
            use_admin=use_admin,
        ) or draft
        return SaveDraftResult(
            http_status=503,
            status="INGESTION_UNKNOWN",
            draft_id=draft.id,
            document_id=draft.target_document_id,
            filename=draft.pending_filename or "",
            file_hash=draft.pending_snapshot_hash or "",
            error=err_msg,
            message="Could not reach Flash RAG to reconcile draft state.",
            draft=serialize_draft(draft),
        )

    matched_by_hash = False
    if lookup.state == "not_found" and draft.pending_snapshot_hash:
        # Flash RAG deduplicates by content hash across document IDs; check hash before declaring absent
        hash_lookup = await FlashRAGClient.find_document_by_hash(draft.pending_snapshot_hash)
        if hash_lookup.state == "error":
            err_msg = hash_lookup.error or "Flash RAG unavailable during content-hash reconciliation."
            draft = await session_repository.run_repo(
                session_repository.update_research_draft,
                draft_id,
                {
                    "status": "INGESTION_UNKNOWN",
                    "ingestion_error": err_msg,
                    "updated_at": datetime.utcnow(),
                },
                access_token=access_token,
                db=db,
                use_admin=use_admin,
            ) or draft
            return SaveDraftResult(
                http_status=503,
                status="INGESTION_UNKNOWN",
                draft_id=draft.id,
                document_id=draft.target_document_id,
                filename=draft.pending_filename or "",
                file_hash=draft.pending_snapshot_hash or "",
                error=err_msg,
                message="Could not verify content hash in Flash RAG; keeping INGESTION_UNKNOWN.",
                draft=serialize_draft(draft),
            )
        if hash_lookup.state == "found":
            lookup = hash_lookup
            matched_by_hash = True

    if lookup.state == "not_found":
        err_msg = (
            "Reconciliation confirmed document was not committed to Flash RAG "
            "(absent by both target document ID and content hash)."
        )
        draft = await session_repository.run_repo(
            session_repository.update_research_draft,
            draft_id,
            {
                "status": "INGESTION_FAILED",
                "ingestion_error": err_msg,
                "updated_at": datetime.utcnow(),
            },
            access_token=access_token,
            db=db,
            use_admin=use_admin,
        ) or draft
        return SaveDraftResult(
            http_status=200,
            status="INGESTION_FAILED",
            draft_id=draft.id,
            document_id=draft.target_document_id,
            filename=draft.pending_filename or "",
            file_hash=draft.pending_snapshot_hash or "",
            error=err_msg,
            message="Reconciliation confirmed no document was written. You can safely retry save or discard.",
            draft=serialize_draft(draft),
        )

    remote_doc = lookup.document or {}
    remote_hash = str(remote_doc.get("file_hash") or "")
    expected_hash = str(draft.pending_snapshot_hash or "")

    if expected_hash and remote_hash == expected_hash:
        saved_doc_id = str(remote_doc.get("document_id") or draft.target_document_id)
        saved_version = int(remote_doc.get("version") or 1)
        draft = await session_repository.run_repo(
            session_repository.update_research_draft,
            draft_id,
            {
                "status": "SAVED",
                "saved_document_id": saved_doc_id,
                "saved_version": saved_version,
                "saved_at": draft.saved_at or datetime.utcnow(),
                "ingestion_error": None,
                "updated_at": datetime.utcnow(),
            },
            access_token=access_token,
            db=db,
            use_admin=use_admin,
        ) or draft
        return SaveDraftResult(
            http_status=200,
            status="SAVED",
            draft_id=draft.id,
            document_id=draft.saved_document_id,
            filename=str(remote_doc.get("filename") or draft.pending_filename or ""),
            file_hash=remote_hash,
            version=draft.saved_version,
            total_chunks=int(remote_doc.get("total_chunks") or 0),
            is_duplicate=True,
            message=(
                "Reconciliation matched an existing Flash RAG document with identical content hash."
                if matched_by_hash
                else "Reconciliation confirmed the frozen snapshot was committed to Flash RAG."
            ),
            draft=serialize_draft(draft),
        )

    err_msg = (
        f"Flash RAG document {draft.target_document_id} exists with hash '{remote_hash[:12]}' "
        f"which differs from frozen snapshot hash '{expected_hash[:12]}'."
    )
    draft = await session_repository.run_repo(
        session_repository.update_research_draft,
        draft_id,
        {
            "status": "INGESTION_CONFLICT",
            "ingestion_error": err_msg,
            "updated_at": datetime.utcnow(),
        },
        access_token=access_token,
        db=db,
        use_admin=use_admin,
    ) or draft
    return SaveDraftResult(
        http_status=409,
        status="INGESTION_CONFLICT",
        draft_id=draft.id,
        document_id=draft.target_document_id,
        filename=str(remote_doc.get("filename") or draft.pending_filename or ""),
        file_hash=remote_hash,
        error=err_msg,
        message="Conflicting document exists under this ID with different content; automatic overwrite blocked.",
        draft=serialize_draft(draft),
    )


def discard_draft(
    db: Optional[DBSession],
    draft_id: str,
    session_id: str,
    *,
    user_id: Optional[str] = None,
    access_token: Optional[str] = None,
) -> ResearchDraftDetail:
    draft = _verify_session_and_draft(
        db,
        draft_id,
        session_id=session_id,
        user_id=user_id,
        access_token=access_token,
    )

    if draft.status == "DISCARDED":
        return serialize_draft(draft)

    if draft.status in BLOCKED_DISCARD_STATUSES:
        detail = f"Draft cannot be discarded while in status '{draft.status}'."
        if draft.status == "INGESTION_UNKNOWN":
            detail = "Previous ingestion outcome is unknown; reconcile before discarding."
        raise HTTPException(status_code=409, detail=detail)

    now = datetime.utcnow()
    updated = session_repository.update_research_draft(
        draft_id,
        {
            "status": "DISCARDED",
            "discarded_at": now,
            "updated_at": now,
        },
        user_id=user_id,
        access_token=access_token,
        db=db,
    )
    return serialize_draft(updated or draft)


async def recover_stale_ingesting_drafts(
    db: Optional[DBSession],
    stale_after_seconds: Optional[int] = None,
) -> List[SaveDraftResult]:
    """
    Startup/watchdog recovery for drafts left stranded in INGESTING after a gateway crash.
    1. Identifies stale INGESTING records (never transitions directly to INGESTION_FAILED).
    2. Transitions them to INGESTION_UNKNOWN while preserving frozen snapshot metadata.
    3. Reconciles each recovered record against Flash RAG (SAVED / INGESTION_FAILED / INGESTION_UNKNOWN).
    """
    stale_sec = settings.INGESTING_RECOVERY_STALE_SECONDS if stale_after_seconds is None else stale_after_seconds
    now = datetime.utcnow()
    cutoff = (now - timedelta(seconds=stale_sec)) if stale_sec > 0 else None

    stale_rows = await session_repository.run_repo(
        session_repository.recover_stale_ingesting_rows_to_unknown,
        db,
        cutoff_dt=cutoff,
        now_dt=now,
        message="Recovered stale INGESTING draft after gateway restart; reconciling against Flash RAG.",
    )
    if not stale_rows:
        return []

    use_admin = session_repository.supabase_db_active()
    results: List[SaveDraftResult] = []
    for draft_id, session_id, has_target_doc in stale_rows:
        if not has_target_doc:
            # No remote ID was ever prepared; retain INGESTION_UNKNOWN safely for manual inspection
            continue
        try:
            if use_admin:
                res = await reconcile_draft(db, draft_id=draft_id, session_id=session_id, use_admin=True)
            else:
                res = await reconcile_draft(db, draft_id=draft_id, session_id=session_id)
            results.append(res)
        except Exception as exc:
            logger.warning("Startup reconciliation failed unexpectedly for draft %s: %s", draft_id, exc)
            if db is not None:
                db.rollback()
    return results
