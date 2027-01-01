import logging
import time
from typing import Any, Dict, List, Literal, Optional
import httpx
from pydantic import BaseModel, Field

from backend.config import settings

logger = logging.getLogger(__name__)


class FlashRAGResult(BaseModel):
    """Normalized result from Flash RAG POST /api/rag/retrieve."""
    ok: bool = True
    standalone_query: str = ""
    knowledge_scope: str = "personal"
    chunks: List[Dict[str, Any]] = Field(default_factory=list)
    citations: List[Dict[str, Any]] = Field(default_factory=list)
    timings_ms: Dict[str, float] = Field(default_factory=dict)
    unavailable: bool = False
    auth_error: bool = False
    status_code: Optional[int] = None
    error: Optional[str] = None


class FlashRAGWriteResult(BaseModel):
    """
    Classified outcome for remote Flash RAG document ingestion/update/delete calls:
    - 'saved': confirmed HTTP 200 with valid document_id
    - 'confirmed_failure': validation (400/413/422), auth (401/403), or pre-dispatch ConnectError
    - 'conflict': 409 document_id_hash_conflict
    - 'unknown': ALL HTTP 5xx, TimeoutException, ReadError, RemoteProtocolError, or malformed 200
    """
    outcome: Literal["saved", "confirmed_failure", "conflict", "unknown"]
    status: str = ""
    document_id: Optional[str] = None
    filename: str = ""
    file_hash: str = ""
    total_pages: int = 0
    total_chunks: int = 0
    version: int = 1
    is_duplicate: bool = False
    existing_hash: Optional[str] = None
    status_code: Optional[int] = None
    message: str = ""
    error: Optional[str] = None


class FlashRAGDocLookupResult(BaseModel):
    """Result from GET /api/documents/{document_id} used for reconciliation and knowledge proxy."""
    state: Literal["found", "not_found", "error"]
    status_code: Optional[int] = None
    document: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


class FlashRAGClient:
    """Persistent async HTTPX client for Flash RAG retrieval and document management."""
    _client: Optional[httpx.AsyncClient] = None

    @classmethod
    def get_http_client(cls) -> httpx.AsyncClient:
        if cls._client is None or cls._client.is_closed:
            cls._client = httpx.AsyncClient(
                base_url=settings.FLASH_RAG_BASE_URL.rstrip("/"),
                timeout=httpx.Timeout(settings.FLASH_RAG_TIMEOUT, connect=10.0),
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=25, keepalive_expiry=30.0),
            )
        return cls._client

    @classmethod
    async def close(cls) -> None:
        if cls._client is not None and not cls._client.is_closed:
            await cls._client.aclose()
            cls._client = None

    @classmethod
    def _auth_headers(cls) -> Optional[Dict[str, str]]:
        token = settings.FLASH_RAG_API_KEY.strip()
        if not token:
            return None
        return {"X-Service-Token": token}

    @classmethod
    async def retrieve_personal_knowledge(
        cls,
        query: str,
        chat_history: Optional[List[Dict[str, str]]] = None,
        categories: Optional[List[str]] = None,
        document_ids: Optional[List[str]] = None,
        top_k_candidates: Optional[int] = None,
        top_n: Optional[int] = None,
        score_threshold: Optional[float] = None,
    ) -> FlashRAGResult:
        """Calls Flash RAG POST /api/rag/retrieve with X-Service-Token authentication."""
        headers = cls._auth_headers()
        if headers is None:
            logger.warning("FLASH_RAG_API_KEY is not configured; cannot authenticate with Flash RAG.")
            return FlashRAGResult(
                ok=False,
                standalone_query=query,
                auth_error=True,
                unavailable=True,
                status_code=401,
                error="Personal knowledge service authentication is not configured.",
            )

        window = max(1, int(settings.CHAT_HISTORY_WINDOW))
        trimmed_history = list(chat_history or [])[-window:]

        payload = {
            "query": query,
            "chat_history": trimmed_history,
            "filters": {
                "document_ids": document_ids or [],
                "categories": categories or [],
                "content_type": "any",
            },
            "top_k_candidates": top_k_candidates or settings.FLASH_RAG_TOP_K,
            "top_n": top_n or settings.FLASH_RAG_TOP_N,
            "score_threshold": score_threshold if score_threshold is not None else settings.FLASH_RAG_SCORE_THRESHOLD,
            "resolve_coreferences": True,
        }

        try:
            t_req = time.perf_counter()
            client = cls.get_http_client()
            resp = await client.post("/api/rag/retrieve", json=payload, headers=headers)
            req_ms = (time.perf_counter() - t_req) * 1000

            if resp.status_code in (401, 403):
                logger.error("Flash RAG authentication failed (HTTP %d).", resp.status_code)
                return FlashRAGResult(
                    ok=False,
                    standalone_query=query,
                    auth_error=True,
                    unavailable=True,
                    status_code=resp.status_code,
                    error=f"Personal knowledge service authentication failed (HTTP {resp.status_code}).",
                )

            if resp.status_code >= 400:
                logger.error("Flash RAG returned HTTP %d.", resp.status_code)
                return FlashRAGResult(
                    ok=False,
                    standalone_query=query,
                    unavailable=True,
                    status_code=resp.status_code,
                    error=f"Personal knowledge service returned HTTP {resp.status_code}.",
                )

            data = resp.json()
            raw_chunks = data.get("chunks") or []
            raw_citations = data.get("citations") or []
            logger.info(
                "[FLASH RAG CLIENT] retrieve status=%d chunks=%d scoped_docs=%d elapsed_ms=%.1f",
                resp.status_code,
                len(raw_chunks),
                len(document_ids or []),
                req_ms,
            )
            if raw_chunks and not raw_citations:
                raw_citations = [
                    {
                        "citation_id": idx + 1,
                        "chunk_id": ch.get("chunk_id"),
                        "document_id": ch.get("document_id"),
                        "filename": ch.get("filename", "document"),
                        "page_number": ch.get("page_number", 1),
                        "section_header": ch.get("section_header"),
                        "preview_text": (ch.get("text") or "")[:180],
                        "relevance_score": ch.get("relevance_score", 0.0),
                    }
                    for idx, ch in enumerate(raw_chunks)
                ]
            return FlashRAGResult(
                ok=True,
                standalone_query=data.get("standalone_query", query),
                knowledge_scope=data.get("knowledge_scope", "personal"),
                chunks=raw_chunks,
                citations=raw_citations,
                timings_ms=data.get("timings_ms", {}),
                status_code=resp.status_code,
            )

        except httpx.TimeoutException:
            logger.warning("Flash RAG request timed out after %.1fs.", settings.FLASH_RAG_TIMEOUT)
            return FlashRAGResult(
                ok=False,
                standalone_query=query,
                unavailable=True,
                error="Personal knowledge service timed out.",
            )
        except httpx.RequestError as req_err:
            logger.warning("Flash RAG service unreachable: %s", req_err)
            return FlashRAGResult(
                ok=False,
                standalone_query=query,
                unavailable=True,
                error="Personal knowledge service is currently unreachable.",
            )
        except Exception as exc:
            logger.error("Unexpected Flash RAG client error: %s", exc, exc_info=True)
            return FlashRAGResult(
                ok=False,
                standalone_query=query,
                unavailable=True,
                error=f"Personal knowledge retrieval failed: {type(exc).__name__}",
            )

    @classmethod
    def _classify_write_response(cls, resp: httpx.Response, fallback_filename: str) -> FlashRAGWriteResult:
        code = resp.status_code
        if code == 200:
            try:
                data = resp.json()
                doc_id = data.get("document_id")
                if not doc_id or not isinstance(doc_id, str):
                    return FlashRAGWriteResult(
                        outcome="unknown",
                        status_code=200,
                        error="Flash RAG returned HTTP 200 without a valid document_id.",
                    )
                return FlashRAGWriteResult(
                    outcome="saved",
                    status=str(data.get("status", "success")),
                    document_id=doc_id,
                    filename=str(data.get("filename") or fallback_filename),
                    file_hash=str(data.get("file_hash") or ""),
                    total_pages=int(data.get("total_pages") or 0),
                    total_chunks=int(data.get("total_chunks") or 0),
                    version=int(data.get("version") or 1),
                    is_duplicate=bool(data.get("is_duplicate", False)),
                    status_code=200,
                    message=str(data.get("message") or "Saved to personal knowledge base."),
                )
            except Exception:
                return FlashRAGWriteResult(
                    outcome="unknown",
                    status_code=200,
                    error="Flash RAG returned malformed JSON on HTTP 200.",
                )

        # Extract safe error detail
        detail_msg = ""
        conflict_code = ""
        existing_hash = None
        try:
            err_body = resp.json()
            if isinstance(err_body, dict):
                conflict_code = str(err_body.get("code") or "")
                existing_hash = err_body.get("existing_hash")
                detail_msg = str(err_body.get("detail") or err_body.get("message") or "")
        except Exception:
            detail_msg = ""

        if code == 409:
            if conflict_code == "document_id_hash_conflict" or "different content hash" in detail_msg.lower():
                return FlashRAGWriteResult(
                    outcome="conflict",
                    status_code=409,
                    existing_hash=existing_hash,
                    error=detail_msg or "Document ID already exists with a different content hash.",
                )
            return FlashRAGWriteResult(
                outcome="confirmed_failure",
                status_code=409,
                error=detail_msg or "Conflict rejected by knowledge service.",
            )

        if code in (400, 413, 422):
            return FlashRAGWriteResult(
                outcome="confirmed_failure",
                status_code=code,
                error=detail_msg or f"Document validation rejected (HTTP {code}).",
            )

        if code in (401, 403):
            return FlashRAGWriteResult(
                outcome="confirmed_failure",
                status_code=code,
                error=f"Knowledge service authentication failed (HTTP {code}).",
            )

        if code >= 500:
            # Conservative rule: server may have committed Qdrant write before returning 5xx
            return FlashRAGWriteResult(
                outcome="unknown",
                status_code=code,
                error=f"Ambiguous knowledge service error (HTTP {code}); reconciliation required.",
            )

        return FlashRAGWriteResult(
            outcome="confirmed_failure",
            status_code=code,
            error=detail_msg or f"Knowledge service rejected upload (HTTP {code}).",
        )

    @classmethod
    async def upload_markdown_document(
        cls,
        filename: str,
        content_bytes: bytes,
        category: str = "research",
        document_id: Optional[str] = None,
        source_urls: Optional[List[str]] = None,
        content_type: str = "text/markdown",
    ) -> FlashRAGWriteResult:
        headers = cls._auth_headers()
        if headers is None:
            return FlashRAGWriteResult(
                outcome="confirmed_failure",
                status_code=401,
                error="Knowledge service authentication is not configured.",
            )

        data: Dict[str, str] = {"category": category}
        if document_id:
            data["document_id"] = document_id
        if source_urls:
            import json as _json
            data["source_urls"] = _json.dumps(source_urls)

        files = {"file": (filename, content_bytes, content_type)}

        try:
            t_up = time.perf_counter()
            client = cls.get_http_client()
            resp = await client.post(
                "/api/documents/upload",
                headers=headers,
                data=data,
                files=files,
                timeout=httpx.Timeout(90.0, connect=10.0),
            )
            result = cls._classify_write_response(resp, fallback_filename=filename)
            logger.info(
                "[FLASH RAG CLIENT] upload outcome=%s status=%d chunks=%d elapsed_ms=%.1f",
                result.outcome,
                resp.status_code,
                result.total_chunks,
                (time.perf_counter() - t_up) * 1000,
            )
            return result
        except httpx.ConnectError:
            # Pre-dispatch connection failure: request never reached Flash RAG
            return FlashRAGWriteResult(
                outcome="confirmed_failure",
                error="Could not connect to Flash RAG service before request dispatch.",
            )
        except (httpx.TimeoutException, httpx.ReadError, httpx.RemoteProtocolError) as amb_err:
            return FlashRAGWriteResult(
                outcome="unknown",
                error=f"Ambiguous ingestion outcome ({type(amb_err).__name__}); reconciliation required.",
            )
        except httpx.RequestError as req_err:
            return FlashRAGWriteResult(
                outcome="unknown",
                error=f"Ambiguous transport error ({type(req_err).__name__}); reconciliation required.",
            )

    @classmethod
    async def get_document(cls, document_id: str) -> FlashRAGDocLookupResult:
        headers = cls._auth_headers()
        if headers is None:
            return FlashRAGDocLookupResult(
                state="error",
                status_code=401,
                error="Knowledge service authentication is not configured.",
            )
        try:
            client = cls.get_http_client()
            resp = await client.get(f"/api/documents/{document_id}", headers=headers)
            if resp.status_code == 200:
                return FlashRAGDocLookupResult(state="found", status_code=200, document=resp.json())
            if resp.status_code == 404:
                return FlashRAGDocLookupResult(state="not_found", status_code=404)
            return FlashRAGDocLookupResult(
                state="error",
                status_code=resp.status_code,
                error=f"Flash RAG returned HTTP {resp.status_code} during lookup.",
            )
        except Exception as exc:
            return FlashRAGDocLookupResult(
                state="error",
                error=f"Flash RAG lookup failed ({type(exc).__name__}).",
            )

    @classmethod
    async def find_document_by_hash(cls, file_hash: str) -> FlashRAGDocLookupResult:
        """
        Looks up an active Flash RAG document by SHA-256 content hash to handle
        content-based deduplication when the stored document_id differs from target_document_id.
        """
        if not file_hash:
            return FlashRAGDocLookupResult(state="not_found", status_code=404)
        headers = cls._auth_headers()
        if headers is None:
            return FlashRAGDocLookupResult(
                state="error",
                status_code=401,
                error="Knowledge service authentication is not configured.",
            )
        try:
            client = cls.get_http_client()
            resp = await client.get("/api/documents", params={"file_hash": file_hash}, headers=headers)
            if resp.status_code != 200:
                return FlashRAGDocLookupResult(
                    state="error",
                    status_code=resp.status_code,
                    error=f"Flash RAG returned HTTP {resp.status_code} during hash lookup.",
                )
            docs = resp.json()
            if not isinstance(docs, list):
                return FlashRAGDocLookupResult(
                    state="error",
                    status_code=200,
                    error="Flash RAG returned malformed document list during hash lookup.",
                )
            matches = [d for d in docs if isinstance(d, dict) and d.get("file_hash") == file_hash and d.get("document_id")]
            if not matches:
                return FlashRAGDocLookupResult(state="not_found", status_code=404)

            matched_doc_id = str(matches[0]["document_id"])
            verified = await cls.get_document(matched_doc_id)
            if verified.state == "found":
                remote_doc = verified.document or {}
                if str(remote_doc.get("file_hash") or "") == file_hash:
                    return verified
                return FlashRAGDocLookupResult(state="not_found", status_code=404)
            return verified
        except Exception as exc:
            return FlashRAGDocLookupResult(
                state="error",
                error=f"Flash RAG hash lookup failed ({type(exc).__name__}).",
            )

    @classmethod
    async def list_documents(cls, category: Optional[str] = None) -> tuple[bool, List[Dict[str, Any]], Optional[str]]:
        headers = cls._auth_headers()
        if headers is None:
            return False, [], "Knowledge service authentication is not configured."
        try:
            client = cls.get_http_client()
            params = {"category": category} if category else None
            resp = await client.get("/api/documents", params=params, headers=headers)
            if resp.status_code == 200:
                return True, resp.json(), None
            return False, [], f"Flash RAG returned HTTP {resp.status_code}."
        except Exception as exc:
            return False, [], f"Flash RAG unavailable ({type(exc).__name__})."

    @classmethod
    async def update_document(
        cls,
        document_id: str,
        content: str,
        filename: Optional[str] = None,
        category: Optional[str] = None,
        source_urls: Optional[List[str]] = None,
    ) -> FlashRAGWriteResult:
        headers = cls._auth_headers()
        if headers is None:
            return FlashRAGWriteResult(
                outcome="confirmed_failure",
                status_code=401,
                error="Knowledge service authentication is not configured.",
            )
        payload: Dict[str, Any] = {"content": content}
        if filename is not None:
            payload["filename"] = filename
        if category is not None:
            payload["category"] = category
        if source_urls is not None:
            payload["source_urls"] = source_urls

        try:
            client = cls.get_http_client()
            resp = await client.put(
                f"/api/documents/{document_id}",
                headers=headers,
                json=payload,
                timeout=httpx.Timeout(90.0, connect=10.0),
            )
            return cls._classify_write_response(resp, fallback_filename=filename or f"{document_id}.md")
        except httpx.ConnectError:
            return FlashRAGWriteResult(outcome="confirmed_failure", error="Could not connect to Flash RAG service.")
        except httpx.RequestError as exc:
            return FlashRAGWriteResult(outcome="unknown", error=f"Ambiguous update error ({type(exc).__name__}).")

    @classmethod
    async def delete_document(cls, document_id: str) -> tuple[bool, int, Optional[str]]:
        headers = cls._auth_headers()
        if headers is None:
            return False, 401, "Knowledge service authentication is not configured."
        try:
            client = cls.get_http_client()
            resp = await client.delete(f"/api/documents/{document_id}", headers=headers)
            if resp.status_code == 200:
                return True, 200, None
            return False, resp.status_code, f"Flash RAG returned HTTP {resp.status_code}."
        except Exception as exc:
            return False, 503, f"Flash RAG delete failed ({type(exc).__name__})."
