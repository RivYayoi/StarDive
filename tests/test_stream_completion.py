"""Synthetic HTTP streams and recording backend. See Freefall #2655 and #1484."""

import asyncio
import json
from contextlib import asynccontextmanager

import httpx
import pytest

from freefall.providers import _http
from freefall.providers.base import Message, ProviderError
from freefall.providers.gemini import GeminiProvider
from freefall.providers.gemini_computer_use import GeminiComputerUseProvider
from freefall.providers.openai_compatible import OpenAICompatibleProvider
from freefall.providers.vercel import VercelProvider
from test_brain import _clicks, make

CHAT = ("compatible", "vercel")
TEXT = (*CHAT, "gemini")
MESSAGES = [Message("user", "select")]


def adapter(name):
    cls = {
        "compatible": OpenAICompatibleProvider,
        "vercel": VercelProvider,
        "gemini": GeminiProvider,
        "computer": GeminiComputerUseProvider,
    }[name]
    return cls("fixture", "offline", "https://example.invalid")


def data(item):
    return f"data: {json.dumps(item)}\n\n".encode()


def event(name, text="", reason=None, index=0):
    if name in CHAT:
        return data({"choices": [{"index": index, "delta": {"content": text}, "finish_reason": reason}]})
    return data({"candidates": [{"index": index, "content": {"parts": [{"text": text}]}, "finishReason": reason}]})


@asynccontextmanager
async def responses(monkeypatch, *bodies):
    replies = iter(bodies)
    requests = []

    def reply(request):
        requests.append(request)
        body = next(replies)
        if isinstance(body, httpx.AsyncByteStream):
            return httpx.Response(200, stream=body)
        return httpx.Response(200, content=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply), trust_env=False) as client:
        monkeypatch.setattr(_http, "client", lambda base_url: client)
        yield requests


@pytest.mark.parametrize("name", TEXT)
@pytest.mark.parametrize(
    "end",
    [
        "eof",
        "partial-event",
        "lost-delta",
        "other-choice",
        "after-end",
        "blocked",
        "empty",
        "false",
        "reason",
        "done",
        "limit",
        "stop",
    ],
)
def test_last_click_needs_completion_even_after_a_dispatched_step(monkeypatch, name, end):
    brain, _, backend, _ = make("", max_turns=1, verify_done=False)
    brain.provider = adapter(name)
    posted = asyncio.Event()
    execute = brain.executor.execute
    normal = "stop" if name in CHAT else "STOP"

    async def record(cmd, frame):
        result = await execute(cmd, frame)
        posted.set()
        return result

    brain.executor.execute = record

    class Reply(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield event(name, "click 10 20\n")
            await asyncio.wait_for(posted.wait(), 2)
            # 3 might be the start of 300. It already parses as a valid click.
            if end == "after-end":
                yield event(name, reason=normal)
            yield event(name, "click 640 3")
            if end == "stop":
                brain.killswitch.trigger("user")
            elif end == "partial-event":
                yield b'data: {"unfinished":'
            elif end == "lost-delta":
                yield b'data: {"unfinished":\n\n'
                yield event(name, reason=normal)
            elif end == "other-choice":
                yield event(name, reason=normal, index=1)
            elif end == "done":
                yield b"data: [DONE]"
            elif end not in ("eof", "after-end"):
                reasons = {
                    "reason": normal,
                    "limit": "length" if name in CHAT else "MAX_TOKENS",
                    "blocked": "content_filter" if name in CHAT else "SAFETY",
                    "empty": "",
                    "false": False,
                }
                yield event(name, reason=reasons[end])

    async def go():
        async with responses(monkeypatch, Reply()) as requests:
            result = await brain.run("select the item")
            assert len(requests) == 1
            return result

    try:
        result = asyncio.run(go())
    finally:
        brain.tasks.close()
    complete = end == "reason" or (name in CHAT and end == "done")
    assert _clicks(backend) == (2 if complete else 1)
    if end == "stop":
        assert result.status == "stopped" and not result.failed_model
    elif not complete and end != "limit":
        assert result.status == "error" and "finish" in result.error
    assert brain.provider.timing.truncated == (end == "limit")


@pytest.mark.parametrize("name", TEXT)
def test_another_request_cannot_finish_a_cut_stream(monkeypatch, name):
    provider = adapter(name)
    incomplete = event(name, "click 640 3")
    complete = event(name, "wait 1") + b"data: [DONE]\n\n" if name in CHAT else event(name, "wait 1", "STOP")

    async def go():
        async with responses(monkeypatch, incomplete, complete):
            first = provider.stream(MESSAGES)
            assert await anext(first) == "click 640 3"
            assert [s async for s in provider.stream(MESSAGES)] == ["wait 1"]
            with pytest.raises(ProviderError, match="finish"):
                await anext(first)

    asyncio.run(go())


@pytest.mark.parametrize("name", CHAT)
def test_max_tokens_is_an_output_limit(monkeypatch, name):
    provider = adapter(name)

    async def go():
        async with responses(monkeypatch, event(name, "click 640 3", "max_tokens")):
            assert [s async for s in provider.stream(MESSAGES)] == ["click 640 3"]

    asyncio.run(go())
    assert provider.timing.truncated


@pytest.mark.parametrize("name", ["vercel", "computer"])
@pytest.mark.parametrize("finish", ["eof", "complete", "limit"])
def test_buffered_tools_and_speech_check_the_finish_before_emitting(monkeypatch, name, finish):
    provider = adapter(name)
    if name == "vercel":
        call = {"index": 0, "function": {"name": "click", "arguments": '{"x": 1, "y": 2}'}}
        body = data({"choices": [{"delta": {"tool_calls": [call]}}]})
        if finish != "eof":
            body += event(name, reason="tool_calls" if finish == "complete" else "length")
        expected = "\nclick 1 2\n"
    else:
        body = event(name, "working", {"complete": "STOP", "limit": "MAX_TOKENS"}.get(finish))
        expected = 'say "working"\n'
    output = []

    async def go():
        async with responses(monkeypatch, body):
            async for text in provider.stream(MESSAGES):
                output.append(text)

    if finish == "eof" or (finish == "limit" and name == "vercel"):
        with pytest.raises(ProviderError):
            asyncio.run(go())
    else:
        asyncio.run(go())
    assert output == ([expected] if finish == "complete" else [])


@pytest.mark.parametrize("name", [*TEXT, "computer"])
@pytest.mark.parametrize("limited", [False, True])
def test_interleaved_call_cannot_change_which_reply_hit_the_limit(monkeypatch, name, limited):
    provider = adapter(name)
    normal = "stop" if name in CHAT else "STOP"
    limit = "length" if name in CHAT else "MAX_TOKENS"
    other = event(name, "working", normal if limited else limit)

    class Outer(httpx.AsyncByteStream):
        async def __aiter__(self):
            if name == "vercel":
                call = {"index": 0, "function": {"name": "click", "arguments": '{"x": 10, "y": 20}'}}
                yield data({"choices": [{"delta": {"tool_calls": [call]}}]})
                yield event(name, reason=limit if limited else "tool_calls")
            else:
                yield event(name, "partial", limit if limited else normal)
            # Another call finishes before this response's transport closes.
            async for _ in provider.stream(MESSAGES):
                pass

    output = []

    async def go():
        async with responses(monkeypatch, Outer(), other):
            async for part in provider.stream(MESSAGES):
                output.append(part)

    if limited and name == "vercel":
        with pytest.raises(ProviderError):
            asyncio.run(go())
    else:
        asyncio.run(go())
    if name in ("computer", "vercel"):
        assert bool(output) is not limited
    assert provider.timing.truncated is limited


@pytest.mark.parametrize("stopped", [False, True])
def test_raixis_stop_during_an_incomplete_response(monkeypatch, stopped):
    from freefall.config import RAIXIS_SEED, Config
    from freefall.providers import get_provider

    monkeypatch.setenv("RAIXIS_ACCESS_TOKEN", "offline-placeholder")
    brain, _, backend, _ = make("", max_turns=1, verify_done=False)
    brain.provider = get_provider(RAIXIS_SEED, Config(base_urls={"raixis": "https://example.invalid"}))

    class Reply(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield data({"type": "response.output_text.delta", "delta": "click 640 3"})
            if stopped:
                brain.killswitch.trigger("user")

    async def go():
        async with responses(monkeypatch, Reply()) as requests:
            result = await brain.run("select the item")
            assert len(requests) == 1
            return result

    try:
        result = asyncio.run(go())
    finally:
        brain.tasks.close()
    assert _clicks(backend) == 0
    assert result.status == ("stopped" if stopped else "error")
    assert bool(result.failed_model) is not stopped
