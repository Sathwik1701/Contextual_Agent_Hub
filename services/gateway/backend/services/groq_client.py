"""Async HTTPX client for optional high-speed Groq LPU secondary source evaluation."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, Optional

import httpx

from backend.config import settings

logger = logging.getLogger(__name__)

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _parse_json_obj(raw: str) -> Optional[Dict[str, Any]]:
    cleaned = (raw or "").strip()
    if cleaned.startswith("```"):
        cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
    return None


class GroqClient:
    """Pooled async client for Groq OpenAI-compatible Chat Completions."""

    _client: Optional[httpx.AsyncClient] = None

    @classmethod
    def is_configured(cls) -> bool:
        return bool((settings.GROQ_API_KEY or "").strip())

    @classmethod
    def _get_client(cls) -> httpx.AsyncClient:
        if cls._client is None or cls._client.is_closed:
            cls._client = httpx.AsyncClient(
                timeout=httpx.Timeout(settings.GROQ_TIMEOUT, connect=4.0),
                limits=httpx.Limits(max_keepalive_connections=10, max_connections=20, keepalive_expiry=30.0),
            )
        return cls._client

    @classmethod
    async def close(cls) -> None:
        if cls._client is not None and not cls._client.is_closed:
            await cls._client.aclose()
            cls._client = None

    @classmethod
    async def evaluate_snippet(
        cls,
        *,
        query: str,
        title: str,
        snippet: str,
        url: str,
    ) -> Optional[Dict[str, Any]]:
        """
        Scores and summarizes a single search snippet via Groq LPU inference.
        Returns None cleanly when GROQ_API_KEY is unset or the upstream call fails.
        """
        api_key = (settings.GROQ_API_KEY or "").strip()
        if not api_key or not (snippet or "").strip():
            return None

        base_url = (settings.GROQ_BASE_URL or "https://api.groq.com/openai/v1").rstrip("/")
        payload = {
            "model": settings.GROQ_EVAL_MODEL,
            "temperature": 0.0,
            "max_tokens": 256,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "Evaluate whether this web snippet directly helps answer the research query. "
                        'Respond ONLY with JSON: {"relevance_score": 0.0..1.0, "keep": true|false, '
                        '"summary": "1-2 concise factual sentences strictly from the snippet"}.'
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Query: {query}\nTitle: {title}\nURL: {url}\nSnippet:\n{snippet[:1200]}"
                    ),
                },
            ],
        }
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        try:
            client = cls._get_client()
            resp = await client.post(f"{base_url}/chat/completions", json=payload, headers=headers)
            if resp.status_code >= 400:
                logger.warning("Groq snippet evaluation returned HTTP %d for %s", resp.status_code, url)
                return None
            data = resp.json()
            content = ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
            parsed = _parse_json_obj(content)
            if not parsed:
                return None
            score = max(0.0, min(1.0, float(parsed.get("relevance_score", 0.5))))
            return {
                "relevance_score": round(score, 4),
                "keep": bool(parsed.get("keep", score >= 0.35)),
                "summary": str(parsed.get("summary") or "").strip(),
                "evaluator_model": settings.GROQ_EVAL_MODEL,
            }
        except Exception as exc:
            logger.warning("Groq snippet evaluation failed for %s: %s", url, exc)
            return None
