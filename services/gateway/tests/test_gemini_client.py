import asyncio
import logging
from pathlib import Path
import sys

import httpx
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from backend.config import settings as cf_settings
from backend.services.gemini_client import (
    GeminiClient,
    GeminiStreamError,
    build_gemini_payload,
    extract_text_from_response,
)


@pytest.fixture(autouse=True)
def _reset_gemini_cooldowns():
    GeminiClient.reset_cooldowns()
    yield
    GeminiClient.reset_cooldowns()


def test_build_gemini_payload_maps_roles_and_system():
    payload = build_gemini_payload(
        [
            {"role": "system", "content": "Be concise."},
            {"role": "user", "content": "Hi"},
            {"role": "assistant", "content": "Hello!"},
            {"role": "user", "content": "How are you?"},
        ],
        temperature=0.1,
        max_output_tokens=512,
        response_mime_type="application/json",
    )

    assert payload["systemInstruction"] == {"parts": [{"text": "Be concise."}]}
    assert [c["role"] for c in payload["contents"]] == ["user", "model", "user"]
    assert payload["generationConfig"] == {
        "temperature": 0.1,
        "maxOutputTokens": 512,
        "responseMimeType": "application/json",
    }


def test_extract_text_skips_thought_parts():
    resp = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": "internal chain", "thought": True},
                        {"text": "Hello "},
                        {"text": "world"},
                    ]
                }
            }
        ]
    }
    assert extract_text_from_response(resp) == "Hello world"


def test_candidate_models_default_deduplication(monkeypatch):
    monkeypatch.setattr(cf_settings, "GEMINI_MODEL", "gemini-3.8-flash")
    assert GeminiClient.candidate_models() == ["gemini-3.8-flash", "gemini-3.5-flash-lite"]

    monkeypatch.setattr(cf_settings, "GEMINI_MODEL", "gemini-4-hydrogen")
    assert GeminiClient.candidate_models() == [
        "gemini-4-hydrogen",
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
    ]


def test_gemini_generate_json_header_fallback_fence_strip_and_logging(monkeypatch, caplog):
    seen_requests = []
    secret_key = "test-gemini-secret-key"
    secret_prompt = "sensitive user prompt text"

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append((str(request.url), dict(request.headers)))
        if "gemini-3.8-flash" in str(request.url):
            return httpx.Response(503, json={"error": {"message": "overloaded"}})
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"text": "```json\n{\"route\": \"DIRECT_CONVERSATION\", \"search_query\": \"hi\", \"categories\": []}\n```"}
                            ]
                        }
                    }
                ]
            },
        )

    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", secret_key)
    monkeypatch.setattr(cf_settings, "GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setattr(cf_settings, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

    async def _run():
        old_client = GeminiClient._client
        GeminiClient._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await GeminiClient.generate_json(
                messages=[{"role": "user", "content": secret_prompt}],
                models=["gemini-3.8-flash", "gemini-3.5-flash-lite"],
            )
        finally:
            await GeminiClient.close()
            GeminiClient._client = old_client

    with caplog.at_level(logging.INFO, logger="backend.services.gemini_client"):
        parsed = asyncio.run(_run())

    assert parsed == {"route": "DIRECT_CONVERSATION", "search_query": "hi", "categories": []}
    # Fail-fast: gemini-3.8-flash gets 1 attempt -> 503 -> immediate fallback to gemini-3.5-flash-lite
    assert len(seen_requests) == 2
    assert "key=" not in seen_requests[0][0]
    assert seen_requests[0][1].get("x-goog-api-key") == secret_key
    assert "gemini-3.5-flash-lite:generateContent" in seen_requests[-1][0]

    info_messages = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert "Calling Gemini model: gemini-3.8-flash" in info_messages
    assert "Calling Gemini model: gemini-3.5-flash-lite" in info_messages
    joined_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert secret_key not in joined_logs
    assert secret_prompt not in joined_logs


def test_gemini_stream_text_parses_sse_skips_thoughts_and_logs(monkeypatch, caplog):
    secret_key = "test-gemini-secret-key"
    secret_prompt = "private streaming prompt"
    sse_body = (
        'data: {"candidates":[{"content":{"parts":[{"text":"thinking...","thought":true}]}}]}\n\n'
        'data: {"candidates":[{"content":{"parts":[{"text":"Hello "}]}}]}\n\n'
        'data: {"candidates":[{"content":{"parts":[{"text":"from Gemini"}]}}]}\n\n'
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("x-goog-api-key") == secret_key
        assert "streamGenerateContent" in str(request.url)
        assert "gemini-3.8-flash:streamGenerateContent" in str(request.url)
        return httpx.Response(200, content=sse_body, headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", secret_key)
    monkeypatch.setattr(cf_settings, "GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setattr(cf_settings, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

    async def _run():
        old_client = GeminiClient._client
        GeminiClient._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        tokens = []
        try:
            async for tok in GeminiClient.stream_text(
                messages=[{"role": "user", "content": secret_prompt}],
                models=["gemini-3.8-flash", "gemini-3.5-flash-lite"],
            ):
                tokens.append(tok)
        finally:
            await GeminiClient.close()
            GeminiClient._client = old_client
        return tokens

    with caplog.at_level(logging.INFO, logger="backend.services.gemini_client"):
        tokens = asyncio.run(_run())

    assert tokens == ["Hello ", "from Gemini"]
    info_messages = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert "Calling Gemini model: gemini-3.8-flash" in info_messages
    joined_logs = "\n".join(r.getMessage() for r in caplog.records)
    assert secret_key not in joined_logs
    assert secret_prompt not in joined_logs


def test_gemini_generate_json_retries_transient_503_before_succeeding(monkeypatch):
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503, json={"error": {"message": "high demand"}})
        return httpx.Response(
            200,
            json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"ok": true}'}]}}]},
        )

    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(cf_settings, "GEMINI_MODEL", "gemini-4-hydrogen")
    monkeypatch.setattr(cf_settings, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

    async def _run():
        old_client = GeminiClient._client
        GeminiClient._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await GeminiClient.generate_json(
                messages=[{"role": "user", "content": "ping"}],
                models=["gemini-4-hydrogen"],
            )
        finally:
            await GeminiClient.close()
            GeminiClient._client = old_client

    assert asyncio.run(_run()) == {"ok": True}
    assert calls == 2


def test_gemini_stream_text_raises_on_abnormal_finish_reason(monkeypatch):
    sse_body = (
        'data: {"candidates":[{"content":{"parts":[{"text":"Partial "}]}}]}\n\n'
        'data: {"candidates":[{"finishReason":"MAX_TOKENS","content":{"parts":[{"text":"output"}]}}]}\n\n'
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse_body, headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(cf_settings, "GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setattr(cf_settings, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

    tokens = []

    async def _run():
        old_client = GeminiClient._client
        GeminiClient._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            async for tok in GeminiClient.stream_text(
                messages=[{"role": "user", "content": "long prompt"}],
                models=["gemini-3.8-flash"],
            ):
                tokens.append(tok)
        finally:
            await GeminiClient.close()
            GeminiClient._client = old_client

    with pytest.raises(GeminiStreamError) as exc_info:
        asyncio.run(_run())

    assert tokens == ["Partial ", "output"]
    assert exc_info.value.finish_reason == "MAX_TOKENS"
    assert exc_info.value.emitted is True


def test_gemini_stream_text_raises_on_midstream_disconnect_after_emitting(monkeypatch):
    class InterruptingStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"candidates":[{"content":{"parts":[{"text":"First chunk"}]}}]}\n\n'
            raise httpx.ReadError("Simulated socket drop")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, stream=InterruptingStream(), headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(cf_settings, "GEMINI_MODEL", "gemini-3.8-flash")
    monkeypatch.setattr(cf_settings, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

    tokens = []

    async def _run():
        old_client = GeminiClient._client
        GeminiClient._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            async for tok in GeminiClient.stream_text(
                messages=[{"role": "user", "content": "hello"}],
                models=["gemini-3.8-flash"],
            ):
                tokens.append(tok)
        finally:
            await GeminiClient.close()
            GeminiClient._client = old_client

    with pytest.raises(GeminiStreamError) as exc_info:
        asyncio.run(_run())

    assert tokens == ["First chunk"]
    assert exc_info.value.emitted is True


def test_gemini_stream_text_retries_fallback_on_truncated_no_stop(monkeypatch):
    called_models = []
    truncated_sse = (
        'data: {"candidates":[{"content":{"parts":[{"text":"Based on your documents, chunk size is **512-token chunks** [S"}]}}]}\n\n'
    ).encode("utf-8")
    complete_sse = (
        'data: {"candidates":[{"finishReason":"STOP","content":{"parts":[{"text":"Chunk size is 900 with 100 overlap [Doc: flashrag.pdf, Page: 2]."}]}}]}\n\n'
    ).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "gemini-3.5-flash-lite" in url:
            called_models.append("gemini-3.5-flash-lite")
            return httpx.Response(200, content=truncated_sse, headers={"content-type": "text/event-stream"})
        called_models.append("gemini-3.1-flash-lite")
        return httpx.Response(200, content=complete_sse, headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(cf_settings, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

    async def _run():
        old_client = GeminiClient._client
        GeminiClient._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        out = []
        try:
            async for tok in GeminiClient.stream_text(
                messages=[{"role": "user", "content": "chunk size?"}],
                models=["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
            ):
                out.append(tok)
        finally:
            await GeminiClient.close()
            GeminiClient._client = old_client
        return out

    tokens = asyncio.run(_run())
    assert called_models == ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    assert any("Chunk size is 900" in t for t in tokens)


def test_gemini_cooldown_skips_dead_model_and_falls_back_when_all_cooled(monkeypatch):
    import time

    called_models = []
    seen_timeouts = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_timeouts.append(request.extensions.get("timeout"))
        url = str(request.url)
        if "gemini-4-hydrogen" in url:
            called_models.append("gemini-4-hydrogen")
            raise httpx.ReadTimeout("Simulated slow model timeout")
        if "gemini-3.8-flash" in url:
            called_models.append("gemini-3.8-flash")
            return httpx.Response(
                200,
                json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"ok": 1}'}]}}]},
            )
        called_models.append("other")
        return httpx.Response(
            200,
            json={"candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": '{"ok": 2}'}]}}]},
        )

    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(cf_settings, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

    async def _run():
        old_client = GeminiClient._client
        GeminiClient._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            res1 = await GeminiClient.generate_json(
                messages=[{"role": "user", "content": "one"}],
                models=["gemini-4-hydrogen", "gemini-3.8-flash"],
                timeout=12.5,
            )
            res2 = await GeminiClient.generate_json(
                messages=[{"role": "user", "content": "two"}],
                models=["gemini-4-hydrogen", "gemini-3.8-flash"],
                timeout=12.5,
            )
            return res1, res2
        finally:
            await GeminiClient.close()
            GeminiClient._client = old_client

    r1, r2 = asyncio.run(_run())
    assert r1 == {"ok": 1}
    assert r2 == {"ok": 1}
    # First call tried gemini-4-hydrogen once (no retry) then fell back; second call skipped it entirely
    assert called_models == ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.8-flash"]
    assert seen_timeouts[0]["read"] == 12.5

    # When ALL models are on cooldown, select soonest-expiring cooldown first
    now = time.monotonic()
    GeminiClient._model_cooldown_until = {
        "gemini-4-hydrogen": now + 90.0,
        "gemini-3.8-flash": now + 15.0,
    }
    ordered = GeminiClient._select_active_models(["gemini-4-hydrogen", "gemini-3.8-flash"])
    assert ordered == ["gemini-3.8-flash", "gemini-4-hydrogen"]


def test_gemini_generate_json_skips_thinking_config_for_lite_models(monkeypatch):
    import json as _json

    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        model = str(request.url).split("/models/")[-1].split(":")[0]
        captured[model] = _json.loads(request.content.decode("utf-8"))
        if "lite" in model:
            return httpx.Response(503, json={"error": {"message": "busy"}})
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "{\"ok\": true}"}]}}]},
        )

    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(cf_settings, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

    async def _run():
        old_client = GeminiClient._client
        GeminiClient._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await GeminiClient.generate_json(
                messages=[{"role": "user", "content": "classify"}],
                models=["gemini-3.5-flash-lite", "gemini-3.8-flash"],
                thinking_budget=0,
            )
        finally:
            await GeminiClient.close()
            GeminiClient._client = old_client

    res = asyncio.run(_run())
    assert res == {"ok": True}
    assert "thinkingConfig" not in captured["gemini-3.5-flash-lite"]["generationConfig"]
    assert captured["gemini-3.8-flash"]["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}


def test_gemini_generate_json_default_omits_thinking_config_and_stream_warns_without_stop(monkeypatch, caplog):
    import json as _json

    captured_json_payloads = []

    def handler(request: httpx.Request) -> httpx.Response:
        if "streamGenerateContent" in str(request.url):
            sse_body = (
                'data: {"candidates":[{"content":{"parts":[{"text":"Partial chunk"}]}}]}\n\n'
                'data: {malformed-json\n\n'
            ).encode("utf-8")
            return httpx.Response(200, content=sse_body, headers={"content-type": "text/event-stream"})

        captured_json_payloads.append(_json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": '{"synthesized": true}'}]}}]},
        )

    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(cf_settings, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

    async def _run():
        old_client = GeminiClient._client
        GeminiClient._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        tokens = []
        try:
            res = await GeminiClient.generate_json(
                messages=[{"role": "user", "content": "synthesize"}],
                models=["gemini-4-hydrogen"],
            )
            async for tok in GeminiClient.stream_text(
                messages=[{"role": "user", "content": "stream"}],
                models=["gemini-3.5-flash-lite"],
            ):
                tokens.append(tok)
            return res, tokens
        finally:
            await GeminiClient.close()
            GeminiClient._client = old_client

    with caplog.at_level(logging.WARNING, logger="backend.services.gemini_client"):
        res, tokens = asyncio.run(_run())

    assert res == {"synthesized": True}
    assert "thinkingConfig" not in captured_json_payloads[0]["generationConfig"]
    assert tokens == ["Partial chunk"]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("malformed SSE JSON frame" in m for m in warnings)
    assert any("ended without finishReason=STOP" in m for m in warnings)


def test_gemini_generate_json_repairs_unquoted_keys_and_trailing_commas(monkeypatch):
    def handler(_request: httpx.Request) -> httpx.Response:
        malformed = '{\n  "route_tier": "EXTERNAL_RESEARCH",\n  needs_rag: false,\n  categories: [],\n}'
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": malformed}]}}]},
        )

    monkeypatch.setattr(cf_settings, "GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr(cf_settings, "GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")

    async def _run():
        old_client = GeminiClient._client
        GeminiClient._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        try:
            return await GeminiClient.generate_json(
                messages=[{"role": "user", "content": "classify"}],
                models=["gemini-3.5-flash-lite"],
            )
        finally:
            await GeminiClient.close()
            GeminiClient._client = old_client

    res = asyncio.run(_run())
    assert res == {"route_tier": "EXTERNAL_RESEARCH", "needs_rag": False, "categories": []}
