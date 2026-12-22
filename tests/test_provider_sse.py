import asyncio

import anyio
import httpx
import pytest

from freefall.providers import _http
from freefall.providers.base import Message, ProviderError
from freefall.providers.openai_compatible import OpenAICompatibleProvider


def collect(monkeypatch, body: str) -> list[str]:
    async def stream():
        transport = httpx.MockTransport(lambda _: httpx.Response(200, text=body))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda base_url: client)
            provider = OpenAICompatibleProvider("test", None, "https://example.invalid")
            return [s async for s in provider.stream([Message("user", "hello")])]

    return asyncio.run(stream())


def test_comments_alone_are_not_stream_data(monkeypatch):
    with pytest.raises(ProviderError, match="sent no stream events"):
        collect(monkeypatch, ": keepalive\n\n")


def test_stream_can_finish_without_text(monkeypatch):
    assert collect(monkeypatch, "data: [DONE]\n\n") == []
    assert collect(monkeypatch, ': keepalive\n\ndata: {"usage": {"prompt_tokens": 7}}\n\ndata: [DONE]\n\n') == []


def test_multiline_event_keeps_nested_data_and_ignores_comments(monkeypatch):
    body = (
        "event: message\r\n"
        'data: {"choices": [\r\n'
        ": keepalive\r\n"
        'data: {"delta": {"content": "hello"}}\r\n'
        "data:]}\r\n\r\n"
        "data: [DONE]\r\n\r\n"
        'data: {"choices": [{"delta": {"content": "ignored"}}]}\r\n\r\n'
    )
    assert collect(monkeypatch, body) == ["hello"]


def test_blank_line_discards_incomplete_event_and_eof_keeps_last_event(monkeypatch):
    body = 'data: {"choices":\n\ndata: {"choices":\ndata: [{"delta": {"content": "last"}, "finish_reason": "stop"}]}'
    assert collect(monkeypatch, body) == ["last"]


def test_single_line_events_without_blank_separators(monkeypatch):
    body = (
        'data: {"choices": [{"delta": {"content": "one"}}]}\n'
        'data: {"choices": [{"delta": {"content": "two"}}]}\n'
        "data: [DONE]\n"
    )
    assert collect(monkeypatch, body) == ["one", "two"]


def test_bad_line_does_not_hide_next_complete_object(monkeypatch):
    body = 'data: not-json\ndata: {"choices": [{"delta": {"content": "ok"}}]}\n\ndata: [DONE]\n\n'
    assert collect(monkeypatch, body) == ["ok"]


@pytest.mark.parametrize("ending", ["eof", "held", "reset", "extra", "split"])
def test_done_releases_a_buffered_end_without_waiting_for_another_event(monkeypatch, ending):
    class Reply(httpx.AsyncByteStream):
        resumed = closed = cleaned = False

        async def __aiter__(self):
            yield b'data: {"value":1}\n\n'
            if ending == "split":
                yield b"data: [DONE]\r"
                yield b"\n\r"
                yield b"\n"
            else:
                yield b"data: [DONE]\n\n"
            self.resumed = True
            if ending == "held":
                await asyncio.Future()
            if ending == "reset":
                # httpcore shields its cleanup after an early read error.
                with anyio.CancelScope(shield=True):
                    await asyncio.sleep(0)
                    self.cleaned = True
                raise httpx.ReadError("connection closed after completion")
            if ending == "extra":
                yield b'data: {"value":2}\n\n'

        async def aclose(self):
            self.closed = True

    async def run():
        body = Reply()
        transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=body))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            events = _http.sse_json("https://fixture.invalid/v1/chat/completions", headers={}, payload={})
            assert [event async for event in events] == [{"value": 1}]
        assert body.resumed and body.closed
        if ending == "reset":
            assert body.cleaned

    asyncio.run(asyncio.wait_for(run(), 2))


@pytest.mark.parametrize("held", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
def test_done_preserves_cancellation_and_close_errors(monkeypatch, held, cancel):
    async def run():
        closing, release, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class Reply(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"data: [DONE]\n\n"
                if held:
                    await asyncio.Future()

            async def aclose(self):
                closing.set()
                await release.wait()
                closed.set()
                raise httpx.CloseError("fixture close")

        transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Reply()))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            events = _http.sse_json("https://fixture.invalid/v1/chat/completions", headers={}, payload={})
            task = asyncio.create_task(anext(events, None))
            await closing.wait()
            if cancel:
                task.cancel("first")
                await asyncio.sleep(0)
                task.cancel("second")
            release.set()
            if cancel:
                with pytest.raises(asyncio.CancelledError, match="first"):
                    await task
            else:
                with pytest.raises(httpx.CloseError, match="fixture close"):
                    await task
            assert closed.is_set()

    asyncio.run(asyncio.wait_for(run(), 2))
