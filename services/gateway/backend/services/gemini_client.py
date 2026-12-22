"""Async HTTPX client for the Google Gemini REST API."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence

import httpx

from backend.config import settings

logger = logging.getLogger(__name__)


class GeminiStreamError(RuntimeError):
    """Raised when a streamed Gemini response terminates abnormally or cuts off mid-stream."""

    def __init__(self, message: str, *, finish_reason: Optional[str] = None, emitted: bool = False):
        super().__init__(message)
        self.finish_reason = finish_reason
        self.emitted = emitted

_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def _strip_code_fences(text: str) -> str:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = _CODE_FENCE_RE.sub("", cleaned).strip()
    return cleaned


def _parse_json_lenient(raw_text: str) -> Any:
    """Parses Gemini JSON output, tolerating code fences, trailing commas, or unquoted JS object keys."""
    cleaned = _strip_code_fences(raw_text)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        candidate = cleaned[start : end + 1] if (start != -1 and end > start) else cleaned
        repaired = re.sub(r'([{\[,]\s*)([A-Za-z_][A-Za-z0-9_]*)\s*:', r'\1"\2":', candidate)
        repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
        return json.loads(repaired)


def build_gemini_payload(
    messages: Sequence[Dict[str, str]],
    *,
    temperature: float = 0.2,
    max_output_tokens: int = 1024,
    response_mime_type: Optional[str] = None,
    thinking_budget: Optional[int] = None,
    model_name: Optional[str] = None,
) -> Dict[str, Any]:
    """Converts chat-style messages into a Gemini generateContent request payload."""
    system_parts: List[Dict[str, str]] = []
    contents: List[Dict[str, Any]] = []

    for msg in messages:
        role = (msg.get("role") or "user").strip().lower()
        text = (msg.get("content") or "").strip()
        if not text:
            continue
        if role == "system":
            system_parts.append({"text": text})
            continue

        gemini_role = "model" if role == "assistant" else "user"
        if contents and contents[-1]["role"] == gemini_role:
            contents[-1]["parts"].append({"text": text})
        else:
            contents.append({"role": gemini_role, "parts": [{"text": text}]})

    if not contents:
        contents.append({"role": "user", "parts": [{"text": ""}]})

    gen_config: Dict[str, Any] = {
        "temperature": temperature,
        "maxOutputTokens": max_output_tokens,
    }
    if response_mime_type:
        gen_config["responseMimeType"] = response_mime_type
    is_lite = bool(model_name and "lite" in model_name.lower())
    if thinking_budget is not None and not is_lite:
        gen_config["thinkingConfig"] = {"thinkingBudget": int(thinking_budget)}

    payload: Dict[str, Any] = {
        "contents": contents,
        "generationConfig": gen_config,
    }
    if system_parts:
        payload["systemInstruction"] = {"parts": system_parts}
    return payload


def extract_text_from_response(data: Dict[str, Any]) -> str:
    """Extracts non-thought text chunks from a Gemini generateContent response."""
    candidates = data.get("candidates") or []
    if not candidates:
        return ""
    content = candidates[0].get("content") or {}
    parts = content.get("parts") or []
    chunks: List[str] = []
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("thought"):
            continue
        text = part.get("text")
        if text:
            chunks.append(str(text))
    return "".join(chunks)


class GeminiClient:
    """Pooled async client for Gemini generateContent and streamGenerateContent."""

    _client: Optional[httpx.AsyncClient] = None
    _model_cooldown_until: Dict[str, float] = {}
    COOLDOWN_SECONDS: float = 120.0

    @classmethod
    def reset_cooldowns(cls) -> None:
        """Clears all recorded model cooldown timestamps."""
        cls._model_cooldown_until.clear()

    @classmethod
    def _mark_model_cooldown(cls, model_name: str, reason: str) -> None:
        cls._model_cooldown_until[model_name] = time.monotonic() + cls.COOLDOWN_SECONDS
        logger.warning(
            "Marking Gemini model '%s' on %.0fs cooldown (%s).",
            model_name,
            cls.COOLDOWN_SECONDS,
            reason,
        )

    @classmethod
    def _select_active_models(cls, candidates: List[str]) -> List[str]:
        now = time.monotonic()
        active = [m for m in candidates if cls._model_cooldown_until.get(m, 0.0) <= now]
        if active:
            return active
        # All candidates are on cooldown; try anyway starting with the soonest-expiring cooldown.
        return sorted(candidates, key=lambda m: cls._model_cooldown_until.get(m, 0.0))

    @classmethod
    def _get_client(cls) -> httpx.AsyncClient:
        if cls._client is None or cls._client.is_closed:
            cls._client = httpx.AsyncClient(
                timeout=httpx.Timeout(settings.GEMINI_TIMEOUT, connect=5.0),
                limits=httpx.Limits(max_keepalive_connections=20, max_connections=50, keepalive_expiry=30.0),
            )
        return cls._client

    @classmethod
    async def close(cls) -> None:
        if cls._client is not None and not cls._client.is_closed:
            await cls._client.aclose()
            cls._client = None

    @classmethod
    def candidate_models(cls, extra_models: Optional[Sequence[str]] = None) -> List[str]:
        source_models = (
            list(extra_models)
            if extra_models
            else [settings.GEMINI_MODEL, "gemini-3.8-flash", "gemini-3.5-flash-lite"]
        )
        ordered: List[str] = []
        for model in source_models:
            name = (model or "").strip()
            if name and name not in ordered:
                ordered.append(name)
        return ordered or ["gemini-3.8-flash"]

    @classmethod
    async def generate_json(
        cls,
        *,
        messages: Sequence[Dict[str, str]],
        models: Optional[Sequence[str]] = None,
        temperature: float = 0.2,
        max_output_tokens: int = 1024,
        timeout: Optional[float] = None,
        thinking_budget: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        api_key = (settings.GEMINI_API_KEY or "").strip()
        if not api_key:
            logger.warning("Gemini generate_json skipped: GEMINI_API_KEY is empty.")
            return None

        base_url = settings.GEMINI_BASE_URL.rstrip("/")
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        client = cls._get_client()
        candidates = cls._select_active_models(cls.candidate_models(models))
        errors: List[str] = []

        for idx, model_name in enumerate(candidates):
            payload = build_gemini_payload(
                messages,
                temperature=temperature,
                max_output_tokens=max_output_tokens,
                response_mime_type="application/json",
                thinking_budget=thinking_budget,
                model_name=model_name,
            )
            post_kwargs: Dict[str, Any] = {"json": payload, "headers": headers}
            if timeout is not None:
                post_kwargs["timeout"] = timeout
            url = f"{base_url}/models/{model_name}:generateContent"
            is_last_candidate = idx == len(candidates) - 1
            max_attempts = 2 if is_last_candidate else 1
            for attempt in range(max_attempts):
                t_call = time.perf_counter()
                logger.info("Calling Gemini model: %s", model_name)
                try:
                    resp = await client.post(url, **post_kwargs)
                    call_ms = (time.perf_counter() - t_call) * 1000
                    if resp.status_code in (429, 503):
                        if is_last_candidate and attempt == 0:
                            logger.warning(
                                "Gemini JSON model '%s' returned HTTP %d; retrying once after brief backoff.",
                                model_name,
                                resp.status_code,
                            )
                            await asyncio.sleep(0.8)
                            continue
                        cls._mark_model_cooldown(model_name, f"HTTP {resp.status_code}")
                        errors.append(f"{model_name}: HTTP {resp.status_code}")
                        break
                    if resp.status_code >= 400:
                        err_detail = ""
                        try:
                            err_detail = str((resp.json().get("error") or {}).get("message") or "")[:200]
                        except Exception:
                            err_detail = (resp.text or "")[:200]
                        raise RuntimeError(f"HTTP {resp.status_code}: {err_detail}")

                    body = resp.json()
                    cand_list = body.get("candidates") or []
                    finish_reason = cand_list[0].get("finishReason") if cand_list else "NO_CANDIDATES"
                    raw_text = extract_text_from_response(body)
                    if not raw_text:
                        raise ValueError(f"Empty text in Gemini JSON response (finishReason={finish_reason}).")
                    if finish_reason == "MAX_TOKENS":
                        logger.warning(
                            "Gemini JSON model '%s' hit MAX_TOKENS (raw_len=%d); attempting JSON parse.",
                            model_name,
                            len(raw_text),
                        )
                    parsed = _parse_json_lenient(raw_text)
                    if isinstance(parsed, list) and len(parsed) == 1 and isinstance(parsed[0], dict):
                        parsed = parsed[0]
                    if not isinstance(parsed, dict):
                        raise TypeError(f"Expected JSON object from Gemini, got {type(parsed).__name__}")
                    logger.info(
                        "[GEMINI JSON] model=%s status=%d finish=%s elapsed_ms=%.1f",
                        model_name,
                        resp.status_code,
                        finish_reason,
                        call_ms,
                    )
                    return parsed
                except httpx.ReadTimeout as exc:
                    if is_last_candidate and attempt == 0:
                        logger.warning("Gemini JSON model '%s' timed out; retrying once.", model_name)
                        await asyncio.sleep(0.5)
                        continue
                    cls._mark_model_cooldown(model_name, "ReadTimeout")
                    msg = f"{model_name}: ReadTimeout"
                    errors.append(msg)
                    logger.warning("Gemini JSON model '%s' failed: %s", model_name, type(exc).__name__)
                    break
                except Exception as exc:
                    msg = f"{model_name}: {type(exc).__name__}: {exc}"
                    errors.append(msg)
                    logger.warning("Gemini JSON model '%s' failed: %s", model_name, msg)
                    break

        logger.error("Gemini generate_json exhausted all models %s: %s", candidates, " | ".join(errors))
        return None

    @classmethod
    async def stream_text(
        cls,
        *,
        messages: Sequence[Dict[str, str]],
        models: Optional[Sequence[str]] = None,
        temperature: float = 0.5,
        max_output_tokens: int = 2048,
    ) -> AsyncIterator[str]:
        api_key = (settings.GEMINI_API_KEY or "").strip()
        if not api_key:
            return

        base_url = settings.GEMINI_BASE_URL.rstrip("/")
        payload = build_gemini_payload(
            messages,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
        )
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        client = cls._get_client()
        stream_timeout = httpx.Timeout(connect=5.0, read=15.0, write=10.0, pool=5.0)

        for model_name in cls._select_active_models(cls.candidate_models(models)):
            url = f"{base_url}/models/{model_name}:streamGenerateContent?alt=sse"
            emitted = False
            saw_stop = False
            t_stream = time.perf_counter()
            logger.info("Calling Gemini model: %s", model_name)
            try:
                async with client.stream("POST", url, json=payload, headers=headers, timeout=stream_timeout) as resp:
                    if resp.status_code in (429, 503):
                        cls._mark_model_cooldown(model_name, f"HTTP {resp.status_code}")
                        continue
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line or not line.startswith("data:"):
                            continue
                        raw_json = line[5:].strip()
                        if not raw_json or raw_json == "[DONE]":
                            continue
                        try:
                            chunk_data = json.loads(raw_json)
                        except json.JSONDecodeError:
                            logger.warning(
                                "Gemini stream model '%s' emitted malformed SSE JSON frame (len=%d).",
                                model_name,
                                len(raw_json),
                            )
                            continue
                        token = extract_text_from_response(chunk_data)
                        if token:
                            emitted = True
                            yield token
                        candidates = chunk_data.get("candidates")
                        finish_reason = None
                        if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
                            finish_reason = candidates[0].get("finishReason")
                        if finish_reason == "STOP":
                            saw_stop = True
                        elif finish_reason and finish_reason not in ("STOP", "FINISH_REASON_UNSPECIFIED"):
                            logger.warning(
                                "Gemini stream model '%s' ended with abnormal finishReason=%s (emitted=%s)",
                                model_name,
                                finish_reason,
                                emitted,
                            )
                            raise GeminiStreamError(
                                f"Response generation ended early ({finish_reason}).",
                                finish_reason=finish_reason,
                                emitted=emitted,
                            )
                if not saw_stop:
                    logger.warning(
                        "Gemini stream model '%s' ended without finishReason=STOP (emitted=%s).",
                        model_name,
                        emitted,
                    )
                logger.info(
                    "[GEMINI STREAM] model=%s emitted=%s saw_stop=%s elapsed_ms=%.1f",
                    model_name,
                    emitted,
                    saw_stop,
                    (time.perf_counter() - t_stream) * 1000,
                )
                return
            except GeminiStreamError:
                raise
            except httpx.ReadTimeout as exc:
                logger.warning("Gemini stream model '%s' timed out: %s", model_name, exc)
                if emitted:
                    raise GeminiStreamError(
                        f"Response stream interrupted mid-generation: {exc}",
                        emitted=True,
                    ) from exc
                cls._mark_model_cooldown(model_name, "ReadTimeout")
            except Exception as exc:
                logger.warning("Gemini stream model '%s' failed: %s", model_name, exc)
                if emitted:
                    raise GeminiStreamError(
                        f"Response stream interrupted mid-generation: {exc}",
                        emitted=True,
                    ) from exc
