import asyncio
import logging
import time
from typing import Optional
from urllib.parse import urlsplit

import httpx

from backend.config import settings
from backend.services.search.base import (
    SearchResponse,
    SearchResultItem,
    canonicalize_url,
    sanitize_external_text,
)

logger = logging.getLogger(__name__)


class TavilySearchProvider:
    """
    Provider-independent Tavily REST client using persistent HTTPX connection pooling.
    Supports configurable result limits, timeouts, bounded retries, and usage logging.
    """

    name = "tavily"

    def __init__(self):
        self._client: Optional[httpx.AsyncClient] = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                base_url=settings.TAVILY_BASE_URL.rstrip("/"),
                timeout=httpx.Timeout(settings.SEARCH_TIMEOUT_SEC, connect=3.0),
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=30.0),
            )
        return self._client

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def search(
        self,
        query: str,
        max_results: int = 5,
        *,
        search_depth: str = "advanced",
        topic: Optional[str] = None,
        time_range: Optional[str] = None,
        days: Optional[int] = None,
    ) -> SearchResponse:
        t0 = time.perf_counter()
        api_key = settings.TAVILY_API_KEY.strip()
        if not api_key:
            logger.warning("Tavily search requested but TAVILY_API_KEY is missing.")
            return SearchResponse(
                ok=False,
                provider=self.name,
                query=query,
                error="External search provider API key is not configured (TAVILY_API_KEY).",
                error_code="missing_api_key",
                latency_ms=round((time.perf_counter() - t0) * 1000, 2),
            )

        bounded_max = max(1, min(int(max_results), settings.RESEARCH_MAX_RESULTS_PER_QUERY))
        depth = search_depth if search_depth in ("basic", "advanced") else "advanced"
        payload: dict = {
            "api_key": api_key,
            "query": query,
            "search_depth": depth,
            "max_results": bounded_max,
            "include_answer": False,
            "include_raw_content": False,
        }
        if topic in ("general", "news"):
            payload["topic"] = topic
        if time_range in ("day", "week", "month", "year"):
            payload["time_range"] = time_range
        if days is not None and (topic == "news" or payload.get("topic") == "news"):
            payload["days"] = max(1, min(int(days), 30))

        retries = max(0, int(settings.SEARCH_MAX_RETRIES))
        last_error: Optional[str] = None
        last_code: str = "search_failed"

        for attempt in range(retries + 1):
            try:
                client = self._get_client()
                resp = await client.post("/search", json=payload)
                if resp.status_code in (401, 403):
                    logger.error("Tavily authentication failed (HTTP %d).", resp.status_code)
                    return SearchResponse(
                        ok=False,
                        provider=self.name,
                        query=query,
                        error="External search authentication failed.",
                        error_code="auth_error",
                        latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                    )
                if resp.status_code == 429 or resp.status_code >= 500:
                    last_code = "rate_limited" if resp.status_code == 429 else "upstream_error"
                    last_error = f"Tavily returned HTTP {resp.status_code}."
                    if attempt < retries:
                        await asyncio.sleep(0.4 * (attempt + 1))
                        continue
                    break
                if resp.status_code >= 400:
                    return SearchResponse(
                        ok=False,
                        provider=self.name,
                        query=query,
                        error=f"External search rejected query (HTTP {resp.status_code}).",
                        error_code="bad_request",
                        latency_ms=round((time.perf_counter() - t0) * 1000, 2),
                    )

                data = resp.json()
                raw_results = data.get("results") or []
                items = []
                for entry in raw_results[:bounded_max]:
                    raw_url = str(entry.get("url") or "").strip()
                    if not raw_url:
                        continue
                    canon = canonicalize_url(raw_url)
                    domain = (urlsplit(canon).hostname or "").lower()
                    items.append(
                        SearchResultItem(
                            title=sanitize_external_text(str(entry.get("title") or domain), max_chars=240),
                            url=raw_url,
                            canonical_url=canon,
                            domain=domain,
                            snippet=sanitize_external_text(str(entry.get("content") or ""), max_chars=1500),
                            raw_content=(
                                sanitize_external_text(str(entry["raw_content"]), max_chars=4000)
                                if entry.get("raw_content")
                                else None
                            ),
                            published_date=str(entry["published_date"]) if entry.get("published_date") else None,
                            score=float(entry.get("score") or 0.0),
                            subquery=query,
                        )
                    )

                latency_ms = round((time.perf_counter() - t0) * 1000, 2)
                logger.info(
                    "Tavily search completed: query=%r results=%d latency_ms=%.1f",
                    query[:80],
                    len(items),
                    latency_ms,
                )
                return SearchResponse(
                    ok=True,
                    provider=self.name,
                    query=query,
                    results=items,
                    latency_ms=latency_ms,
                )
            except httpx.TimeoutException:
                last_code = "timeout"
                last_error = f"External search timed out after {settings.SEARCH_TIMEOUT_SEC}s."
                if attempt < retries:
                    await asyncio.sleep(0.3 * (attempt + 1))
                    continue
            except httpx.RequestError as exc:
                last_code = "network_error"
                last_error = f"External search connection error: {type(exc).__name__}"
                if attempt < retries:
                    await asyncio.sleep(0.3 * (attempt + 1))
                    continue
            except Exception as exc:
                last_code = "unexpected_error"
                last_error = f"External search failed: {type(exc).__name__}"
                break

        return SearchResponse(
            ok=False,
            provider=self.name,
            query=query,
            error=last_error or "External search failed.",
            error_code=last_code,
            latency_ms=round((time.perf_counter() - t0) * 1000, 2),
        )
