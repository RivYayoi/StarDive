"""Replan an overloaded stream once, only while no model output has arrived."""

import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from freefall.providers import _http
from freefall.providers.anthropic import AnthropicProvider
from freefall.providers.base import ProviderError, blip_delay
from freefall.providers.gemini import GeminiProvider
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from test_brain import _live

URL = "https://model.example.invalid"
CHAT_BUSY = {"error": {"code": 503, "message": "unavailable"}}
GEMINI_BUSY = {"error": {"code": 503, "status": "UNAVAILABLE"}}
ANTHROPIC_BUSY = {"type": "error", "error": {"type": "overloaded_error"}}


def run(monkeypatch, provider, messages, *, cancel=False):
    async def go():
        brain, _, backend, _ = _live("", max_turns=1, early_done_threshold=None)
        brain.provider = provider
        brain._blip_sleep = AsyncMock(side_effect=asyncio.CancelledError if cancel else None)
        calls = []

        def respond(request):
            calls.append(request)
            data = "".join(f"data: {json.dumps(message)}\n\n" for message in messages)
            return httpx.Response(200, text=data, headers={"content-type": "text/event-stream"})

        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond), trust_env=False) as client:
                monkeypatch.setattr(_http, "client", lambda _base: client)
                if cancel:
                    with pytest.raises(asyncio.CancelledError):
                        await brain.run("describe the page")
                else:
                    result = await brain.run("describe the page")
                    assert result.status == "error"
            assert not backend.posted
            return len(calls), [call.args[0] for call in brain._blip_sleep.await_args_list]
        finally:
            brain.tasks.close()

    return asyncio.run(go())


@pytest.mark.parametrize(
    "provider, event",
    [
        (AnthropicProvider, ANTHROPIC_BUSY),
        (GeminiProvider, GEMINI_BUSY),
        (OpenAICompatibleProvider, CHAT_BUSY),
    ],
)
def test_busy_before_output_retries_only_once(monkeypatch, provider, event):
    assert run(monkeypatch, provider("fixture", "test", URL), [event]) == (2, [1.0])


@pytest.mark.parametrize(
    "provider, events",
    [
        (GeminiProvider, [{"error": {"code": 400, "message": "Earlier HTTP 529 from gateway"}}]),
        (OpenAICompatibleProvider, [{"error": {"code": 429, "message": "Earlier HTTP 503 from gateway"}}]),
        (OpenAICompatibleProvider, [{"choices": [{"delta": {"content": "unfinished"}}]}, CHAT_BUSY]),
        (OpenAICompatibleProvider, [{"choices": [{"delta": {"tool_calls": [{"index": 0}]}}]}, CHAT_BUSY]),
        (GeminiProvider, [{"candidates": [{"content": {"parts": [{"text": "unfinished"}]}}]}, GEMINI_BUSY]),
        (AnthropicProvider, [{"type": "content_block_start", "content_block": {"type": "tool_use"}}, ANTHROPIC_BUSY]),
    ],
)
def test_no_retry_for_a_quoted_status_or_after_output(monkeypatch, provider, events):
    assert run(monkeypatch, provider("fixture", "test", URL), events) == (1, [])


def test_cancelling_the_wait_never_submits_another_request(monkeypatch):
    provider = OpenAICompatibleProvider("fixture", "test", URL)
    assert run(monkeypatch, provider, [CHAT_BUSY], cancel=True) == (1, [1.0])


def test_only_explicit_overload_statuses_are_retryable():
    assert blip_delay(ProviderError("overloaded", status=529, retry_after=2)) == 2
    assert blip_delay(ProviderError("earlier HTTP 529 from upstream")) is None
    for code in (400, 429, 501, "503", 503.0, True, None):
        failure = ProviderError.from_stream("fixture", code, received=False)
        assert failure.status is None
        assert blip_delay(failure) is None


def test_desktop_deepseek_observes_busy_codes_only_before_output(monkeypatch):
    monkeypatch.setenv("STARDIVE_DESKTOP_UI", "1")
    provider = OpenAICompatibleProvider("fixture", "test", URL, vendor="deepseek")
    assert run(monkeypatch, provider, [CHAT_BUSY]) == (2, [1.0])
    partial = {"choices": [{"delta": {"content": "unfinished"}}]}
    assert run(monkeypatch, provider, [partial, CHAT_BUSY]) == (1, [])
