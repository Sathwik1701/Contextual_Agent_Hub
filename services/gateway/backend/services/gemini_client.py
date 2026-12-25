"""Async HTTPX client for the Google Gemini REST API."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import logging
import random
import re
import time
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence, Tuple

import httpx

from backend.config import settings

logger = logging.getLogger(__name__)


class GeminiStreamError(RuntimeError):
    """Raised when a streamed Gemini response terminates abnormally or cuts off mid-stream."""

    def __init__(
        self,
        message: str,
        *,
        finish_reason: Optional[str] = None,
        emitted: bool = False,
        retryable: bool = False,
        partial_chars: int = 0,
    ):
        super().__init__(message)
        self.finish_reason = finish_reason
        self.emitted = emitted
        self.retryable = retryable
        self.partial_chars = partial_chars


@dataclass
class StructuredResult:
    """Typed wrapper returned by GeminiClient.generate_json_with_logprobs."""

    data: Dict[str, Any]
    min_logprob: Optional[float] = None
    mean_logprob: Optional[float] = None
    top_alternatives: List[Dict[str, Any]] = field(default_factory=list)
    model_used: str = ""
    finish_reason: Optional[str] = None


_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_ENUM_FOCUS_SUBSTRINGS = ("DIRECT", "QUICK", "EXTERNAL", "CHAT", "WEB", "RESEARCH", "true", "false")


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


def extract_logprob_metrics(
    candidate: Dict[str, Any],
) -> Tuple[Optional[float], Optional[float], List[Dict[str, Any]]]:
    """
    Extracts min_logprob, mean_logprob, and top_alternatives from Gemini's logprobsResult.
    Prioritizes emitted enum/boolean tokens (`route`, `route_tier`, `needs_rag`) when present.
    """
    lp_result = candidate.get("logprobsResult") or {}
    chosen = lp_result.get("chosenCandidates") or []
    top_lists = lp_result.get("topCandidates") or []
    if not isinstance(chosen, list) or not chosen:
        return None, None, []

    all_probs: List[float] = []
    enum_probs: List[float] = []
    alternatives: List[Dict[str, Any]] = []

    for idx, tok in enumerate(chosen):
        if not isinstance(tok, dict):
            continue
        lp = tok.get("logProbability")
        token_text = str(tok.get("token") or "")
        if lp is None:
            continue
        try:
            lp_val = float(lp)
        except (TypeError, ValueError):
            continue
        all_probs.append(lp_val)

        is_enum_tok = any(marker in token_text for marker in _ENUM_FOCUS_SUBSTRINGS)
        if is_enum_tok:
            enum_probs.append(lp_val)
            if idx < len(top_lists) and isinstance(top_lists[idx], dict):
                cands = top_lists[idx].get("candidates") or []
                alt_entries = [
                    {
                        "token": str(c.get("token") or ""),
                        "logprob": round(float(c["logProbability"]), 4),
                    }
                    for c in cands[:5]
                    if isinstance(c, dict) and c.get("logProbability") is not None
                ]
                if alt_entries:
                    alternatives.append({"chosen": token_text, "candidates": alt_entries})

    target_probs = enum_probs if enum_probs else all_probs
    if not target_probs:
        return None, None, alternatives
    min_lp = round(min(target_probs), 4)
    mean_lp = round(sum(target_probs) / len(target_probs), 4)
    return min_lp, mean_lp, alternatives


def build_gemini_payload(
    messages: Sequence[Dict[str, str]],
    *,
    temperature: float = 0.2,
    max_output_tokens: int = 1024,
    response_mime_type: Optional[str] = None,
    thinking_budget: Optional[int] = None,
    model_name: Optional[str] = None,
    response_logprobs: bool = False,
    logprobs: Optional[int] = None,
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
    if response_logprobs:
        gen_config["responseLogprobs"] = True
        gen_config["logprobs"] = int(logprobs if logprobs is not None else 5)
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


def _looks_truncated(text: str) -> bool:
    """Detects incomplete SSE output (unclosed citation/markdown or empty stream) when finishReason!=STOP."""
    stripped = (text or "").strip()
    if not stripped:
        return True
    if stripped.rfind("[") > stripped.rfind("]"):
        return True
    if stripped.count("**") % 2 == 1:
        return True
    if stripped.count("`") % 2 == 1:
        return True
    if stripped.endswith(("[", "**", "*", "`", "\\", "|", ":", ",")):
        return True
    return False


def _compute_backoff_delay(attempt: int, retry_after_header: Optional[str] = None) -> float:
    """Computes bounded exponential backoff with jitter, honoring Retry-After on HTTP 429."""
    if retry_after_header:
        try:
            ra = float(retry_after_header.strip())
            if ra > 0:
                return min(ra, 5.0)
        except ValueError:
            pass
    base = 0.5 if attempt == 0 else 1.2
    return base + random.uniform(0.05, 0.25)


class GeminiClient:
    """Pooled async client for Gemini generateContent and streamGenerateContent."""

    _client: Optional[httpx.AsyncClient] = None
    _model_cooldown_until: Dict[str, float] = {}
    _model_failure_timestamps: Dict[str, List[float]] = {}
    _models_without_logprobs: set = set()
    COOLDOWN_SECONDS: float = 60.0
    FAILURE_WINDOW_SECONDS: float = 60.0
    FAILURE_THRESHOLD: int = 3

    @classmethod
    def reset_cooldowns(cls) -> None:
        """Clears all recorded model cooldown and circuit-breaker timestamps."""
        cls._model_cooldown_until.clear()
        cls._model_failure_timestamps.clear()

    @classmethod
    def _record_model_success(cls, model_name: str) -> None:
        cls._model_failure_timestamps.pop(model_name, None)

    @classmethod
    def _record_model_failure(cls, model_name: str, reason: str, *, force_open: bool = False) -> None:
        now = time.monotonic()
        cutoff = now - cls.FAILURE_WINDOW_SECONDS
        recent = [ts for ts in cls._model_failure_timestamps.get(model_name, []) if ts >= cutoff]
        recent.append(now)
        cls._model_failure_timestamps[model_name] = recent
        if force_open or len(recent) >= cls.FAILURE_THRESHOLD:
            cls._mark_model_cooldown(model_name, reason)

    @classmethod
    def _mark_model_cooldown(cls, model_name: str, reason: str) -> None:
        cls._model_cooldown_until[model_name] = time.monotonic() + cls.COOLDOWN_SECONDS
        cls._model_failure_timestamps.pop(model_name, None)
        logger.warning(
            "Circuit breaker OPEN for Gemini model '%s' (%.0fs cooldown, reason=%s).",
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
        return ordered or ["gemini-3.5-flash-lite"]

    @classmethod
    async def generate_json_with_logprobs(
        cls,
        *,
        messages: Sequence[Dict[str, str]],
        models: Optional[Sequence[str]] = None,
        temperature: float = 0.0,
        max_output_tokens: int = 1024,
        timeout: Optional[float] = None,
        thinking_budget: Optional[int] = None,
        response_logprobs: bool = True,
        logprobs: int = 5,
    ) -> Optional[StructuredResult]:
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
            use_logprobs = response_logprobs and (model_name not in cls._models_without_logprobs)
            url = f"{base_url}/models/{model_name}:generateContent"
            is_last_candidate = idx == len(candidates) - 1
            max_attempts = 2 if is_last_candidate else 1
            attempt = 0
            retried_without_logprobs = False

            while attempt < max_attempts:
                payload = build_gemini_payload(
                    messages,
                    temperature=temperature,
                    max_output_tokens=max_output_tokens,
                    response_mime_type="application/json",
                    thinking_budget=thinking_budget,
                    model_name=model_name,
                    response_logprobs=use_logprobs,
                    logprobs=logprobs if use_logprobs else None,
                )
                post_kwargs: Dict[str, Any] = {"json": payload, "headers": headers}
                if timeout is not None:
                    post_kwargs["timeout"] = timeout

                t_call = time.perf_counter()
                logger.info("Calling Gemini model: %s", model_name)
                try:
                    resp = await client.post(url, **post_kwargs)
                    call_ms = (time.perf_counter() - t_call) * 1000
                    if resp.status_code in (429, 503):
                        cls._record_model_failure(model_name, f"HTTP {resp.status_code}")
                        if is_last_candidate and attempt < max_attempts - 1:
                            delay = _compute_backoff_delay(
                                attempt,
                                resp.headers.get("Retry-After") if resp.status_code == 429 else None,
                            )
                            logger.warning(
                                "Gemini JSON model '%s' returned HTTP %d; retrying in %.2fs.",
                                model_name,
                                resp.status_code,
                                delay,
                            )
                            await asyncio.sleep(delay)
                            attempt += 1
                            continue
                        errors.append(f"{model_name}: HTTP {resp.status_code}")
                        break
                    if resp.status_code == 400 and use_logprobs and not retried_without_logprobs:
                        # Remember models that reject responseLogprobs so future calls skip the extra round-trip.
                        cls._models_without_logprobs.add(model_name)
                        logger.warning(
                            "Gemini model '%s' returned HTTP 400 with responseLogprobs; caching fallback without logprobs.",
                            model_name,
                        )
                        use_logprobs = False
                        retried_without_logprobs = True
                        continue
                    if resp.status_code >= 400:
                        err_detail = ""
                        try:
                            err_detail = str((resp.json().get("error") or {}).get("message") or "")[:200]
                        except Exception:
                            err_detail = (resp.text or "")[:200]
                        raise RuntimeError(f"HTTP {resp.status_code}: {err_detail}")

                    body = resp.json()
                    cand_list = body.get("candidates") or []
                    first_cand = cand_list[0] if cand_list and isinstance(cand_list[0], dict) else {}
                    finish_reason = first_cand.get("finishReason") if first_cand else "NO_CANDIDATES"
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

                    min_lp, mean_lp, top_alts = extract_logprob_metrics(first_cand) if use_logprobs else (None, None, [])
                    cls._record_model_success(model_name)
                    logger.info(
                        "[GEMINI JSON] model=%s status=%d finish=%s min_lp=%s mean_lp=%s elapsed_ms=%.1f",
                        model_name,
                        resp.status_code,
                        finish_reason,
                        min_lp,
                        mean_lp,
                        call_ms,
                    )
                    return StructuredResult(
                        data=parsed,
                        min_logprob=min_lp,
                        mean_logprob=mean_lp,
                        top_alternatives=top_alts,
                        model_used=model_name,
                        finish_reason=finish_reason,
                    )
                except (httpx.ReadTimeout, httpx.ConnectTimeout) as exc:
                    cls._record_model_failure(model_name, type(exc).__name__, force_open=not is_last_candidate)
                    if is_last_candidate and attempt < max_attempts - 1:
                        delay = _compute_backoff_delay(attempt)
                        logger.warning("Gemini JSON model '%s' timed out; retrying in %.2fs.", model_name, delay)
                        await asyncio.sleep(delay)
                        attempt += 1
                        continue
                    msg = f"{model_name}: {type(exc).__name__}"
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
        res = await cls.generate_json_with_logprobs(
            messages=messages,
            models=models,
            temperature=temperature,
            max_output_tokens=max_output_tokens,
            timeout=timeout,
            thinking_budget=thinking_budget,
            response_logprobs=False,
            logprobs=5,
        )
        return res.data if res is not None else None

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
        candidates = cls._select_active_models(cls.candidate_models(models))

        for idx, model_name in enumerate(candidates):
            url = f"{base_url}/models/{model_name}:streamGenerateContent?alt=sse"
            emitted = False
            partial_chars = 0
            emitted_parts: List[str] = []
            saw_stop = False
            is_last_candidate = idx == len(candidates) - 1
            t_stream = time.perf_counter()
            logger.info("Calling Gemini model: %s", model_name)
            try:
                async with client.stream("POST", url, json=payload, headers=headers, timeout=stream_timeout) as resp:
                    if resp.status_code in (429, 503):
                        cls._record_model_failure(
                            model_name,
                            f"HTTP {resp.status_code}",
                            force_open=not is_last_candidate,
                        )
                        if not is_last_candidate:
                            continue
                        delay = _compute_backoff_delay(
                            0,
                            resp.headers.get("Retry-After") if resp.status_code == 429 else None,
                        )
                        await asyncio.sleep(delay)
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
                            partial_chars += len(token)
                            emitted_parts.append(token)
                            yield token
                        cands = chunk_data.get("candidates")
                        finish_reason = None
                        if isinstance(cands, list) and cands and isinstance(cands[0], dict):
                            finish_reason = cands[0].get("finishReason")
                        if finish_reason == "STOP":
                            saw_stop = True
                        elif finish_reason and finish_reason not in ("STOP", "FINISH_REASON_UNSPECIFIED"):
                            logger.warning(
                                "Gemini stream model '%s' ended with abnormal finishReason=%s (emitted=%s, partial_chars=%d)",
                                model_name,
                                finish_reason,
                                emitted,
                                partial_chars,
                            )
                            raise GeminiStreamError(
                                f"Response generation ended early ({finish_reason}).",
                                finish_reason=finish_reason,
                                emitted=emitted,
                                retryable=not emitted,
                                partial_chars=partial_chars,
                            )
                if not saw_stop:
                    emitted_text = "".join(emitted_parts)
                    if _looks_truncated(emitted_text):
                        logger.warning(
                            "Gemini stream model '%s' ended without finishReason=STOP and appears truncated (partial_chars=%d); %s.",
                            model_name,
                            partial_chars,
                            "falling back to next model" if not is_last_candidate else "raising GeminiStreamError",
                        )
                        if not is_last_candidate:
                            continue
                        raise GeminiStreamError(
                            "Response stream ended incomplete without STOP finish reason.",
                            emitted=emitted,
                            retryable=True,
                            partial_chars=partial_chars,
                        )
                    logger.warning(
                        "Gemini stream model '%s' ended without finishReason=STOP (emitted=%s, partial_chars=%d).",
                        model_name,
                        emitted,
                        partial_chars,
                    )
                cls._record_model_success(model_name)
                logger.info(
                    "[GEMINI STREAM] model=%s emitted=%s saw_stop=%s partial_chars=%d elapsed_ms=%.1f",
                    model_name,
                    emitted,
                    saw_stop,
                    partial_chars,
                    (time.perf_counter() - t_stream) * 1000,
                )
                return
            except GeminiStreamError:
                raise
            except (httpx.ReadTimeout, httpx.ConnectTimeout) as exc:
                logger.warning(
                    "Gemini stream model '%s' timed out (emitted=%s, partial_chars=%d): %s",
                    model_name,
                    emitted,
                    partial_chars,
                    exc,
                )
                cls._record_model_failure(model_name, type(exc).__name__, force_open=not emitted)
                if emitted:
                    raise GeminiStreamError(
                        f"Response stream interrupted mid-generation: {exc}",
                        emitted=True,
                        retryable=True,
                        partial_chars=partial_chars,
                    ) from exc
            except Exception as exc:
                logger.warning(
                    "Gemini stream model '%s' failed (emitted=%s, partial_chars=%d): %s",
                    model_name,
                    emitted,
                    partial_chars,
                    exc,
                )
                if emitted:
                    raise GeminiStreamError(
                        f"Response stream interrupted mid-generation: {exc}",
                        emitted=True,
                        retryable=True,
                        partial_chars=partial_chars,
                    ) from exc
