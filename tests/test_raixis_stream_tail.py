"""The Raixis adapter accepts Responses events before the underlying HTTP stream ends."""

import asyncio

import httpx
import pytest

from freefall.config import RAIXIS_SEED, Config
from freefall.providers import _http, get_provider
from freefall.providers.base import Message, ProviderError


@pytest.mark.parametrize("mode", ["planner", "assessment", "transcript"])
@pytest.mark.parametrize("ending", ["ready", "done", "held", "extra", "invalid", "server-close", "multiplex"])
def test_read_only_an_already_available_validated_tail(monkeypatch, mode, ending):
    order = []

    class Reply(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"type":"response.output_text.delta","delta":"ok"}\n\n'
            yield b'data: {"type":"response.output_text.done","text":"ok"}\n\n'
            status = "failed" if ending == "invalid" else "completed"
            yield ('data: {"type":"response.completed","response":{"status":"' + status + '"}}\n\n').encode()
            order.append("read")
            if ending == "done":
                yield b"data: [DONE]\r\n\r\n"
            elif ending == "held":
                await asyncio.Future()
            elif ending == "extra":
                yield b'data: {"type":"response.output_text.delta","delta":"ignored"}\n\n'
            order.append("end")

        async def aclose(self):
            order.append("closed")

    async def run():
        headers = {"connection": "keep-alive, Close"} if ending == "server-close" else {}
        extensions = {"http_version": b"HTTP/2"} if ending == "multiplex" else {}
        transport = httpx.MockTransport(
            lambda _: httpx.Response(200, headers=headers, extensions=extensions, stream=Reply())
        )
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            provider = get_provider(RAIXIS_SEED, Config())
            if mode == "transcript":
                events = provider.responses([], 64, transcript=True)
            else:
                call = provider.stream_json if mode == "assessment" else provider.stream
                events = call([Message("user", "fixture")])
            try:
                async for chunk in events:
                    assert chunk == "ok"
                    order.append("output")
            finally:
                await events.aclose()

    monkeypatch.setenv("RAIXIS_ACCESS_TOKEN", "offline-placeholder")
    if ending == "invalid":
        with pytest.raises(ProviderError):
            asyncio.run(asyncio.wait_for(run(), 2))
        assert order == (["output", "closed"] if mode == "planner" else ["closed"])
    elif ending in ("server-close", "multiplex"):
        asyncio.run(asyncio.wait_for(run(), 2))
        assert order == ["output", "closed"]
    else:
        asyncio.run(asyncio.wait_for(run(), 2))
        assert order == (
            ["output", "read", "end", "closed"] if ending in ("ready", "done") else ["output", "read", "closed"]
        )


@pytest.mark.parametrize("verified", [False, True])
def test_stalled_close_cannot_hold_up_cancellation(monkeypatch, verified):
    async def run():
        closing, release, exited = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class Reply(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"type":"response.output_text.delta","delta":"ok"}\n\n'
                if verified:
                    yield b'data: {"type":"response.completed","response":{"status":"completed"}}\n\n'
                else:
                    yield b"data: [DONE]\n\n"

            async def aclose(self):
                closing.set()
                try:
                    await release.wait()
                finally:
                    exited.set()

        transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Reply()))
        async with httpx.AsyncClient(transport=transport) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            provider = get_provider(RAIXIS_SEED, Config())
            stream = provider.stream([Message("user", "fixture")])
            assert await anext(stream) == "ok"
            finish = asyncio.create_task(anext(stream, None))
            try:
                await asyncio.wait_for(closing.wait(), 2)
                finish.cancel("first")
                await asyncio.sleep(0)
                finish.cancel("second")
                done, _ = await asyncio.wait([finish], timeout=1)
                assert finish in done and exited.is_set()
                with pytest.raises(asyncio.CancelledError, match="first"):
                    await finish
            finally:
                release.set()
                await asyncio.gather(finish, return_exceptions=True)
                await stream.aclose()

    monkeypatch.setenv("RAIXIS_ACCESS_TOKEN", "offline-placeholder")
    asyncio.run(run())


@pytest.mark.parametrize("rotate", [False, True])
@pytest.mark.parametrize("stage", ["reading", "consumed", "closing", "sse-closing", "sse-consumed", "sse-tail"])
def test_interrupted_close_retires_only_its_own_pool(monkeypatch, rotate, stage):
    async def run():
        opening, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        settings = {}
        clients = []
        original = httpx.AsyncClient

        class Waiting(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"unused"
                if stage == "sse-tail":
                    await asyncio.Future()
                if stage == "reading":
                    closing.set()
                    await release.wait()

            async def aclose(self):
                if stage in ("closing", "sse-closing"):
                    closing.set()
                    await release.wait()

        async def reply(request):
            if request.url.path == "/old":
                return httpx.Response(200, stream=Waiting())
            if request.url.path == "/peer":
                opening.set()
                await release.wait()
            return httpx.Response(200)

        def make_client(**kwargs):
            clients.append(original(transport=httpx.MockTransport(reply), **kwargs))
            return clients[-1]

        monkeypatch.setattr(_http, "_clients", {})
        monkeypatch.setattr(_http, "getproxies", lambda: settings)
        monkeypatch.setattr(httpx, "AsyncClient", make_client)
        url = "https://fixture.invalid"
        client = _http.client(url)

        async def first():
            async with client.stream("GET", url + "/old") as response:
                if stage == "sse-tail":
                    await _http._finish_buffered_reply(response, _http._sse_lines(response), response=True)
                elif stage in ("sse-closing", "sse-consumed"):
                    assert [line async for line in _http._sse_lines(response)] == ["unused"]
                elif stage != "closing":
                    await response.aread()
                if stage in ("consumed", "sse-consumed", "sse-tail"):
                    closing.set()
                    await release.wait()

        old = asyncio.create_task(first())
        await closing.wait()
        if rotate:
            settings["no"] = "fixture.invalid"
        peer = asyncio.create_task(client.get(url + "/peer"))
        try:
            await opening.wait()
            old.cancel("first")
            with pytest.raises(asyncio.CancelledError, match="first"):
                await old
            assert not clients[-1].is_closed
            assert (await client.get(url + "/next")).status_code == 200
            assert len(clients) == (2 if rotate or stage in ("closing", "sse-closing") else 1)
        finally:
            release.set()
            await asyncio.gather(old, peer, return_exceptions=True)
            await _http.aclose_all()
        assert peer.result().status_code == 200
        assert all(c.is_closed for c in clients)

    asyncio.run(asyncio.wait_for(run(), 3))


@pytest.mark.parametrize("status", [401, 402, 403])
@pytest.mark.parametrize("close_error", [False, True])
def test_raixis_refusal_does_not_wait_for_error_details(monkeypatch, status, close_error):
    events = []

    class Refusal(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"error":'
            await asyncio.sleep(0)
            events.append("waited")

        async def aclose(self):
            events.append("closed")
            if close_error:
                raise httpx.ReadError("close failed")

    async def run():
        transport = httpx.MockTransport(
            lambda _: httpx.Response(status, headers={"Retry-After": "5"}, stream=Refusal())
        )
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            provider = get_provider(RAIXIS_SEED, Config())
            with pytest.raises(ProviderError) as exc:
                await anext(provider.stream([Message("user", "fixture")]))
            assert exc.value.status == status
            if status == 403:
                assert exc.value.retry_after == 5

    monkeypatch.setenv("RAIXIS_ACCESS_TOKEN", "offline-placeholder")
    asyncio.run(run())
    assert events == ["closed"]


@pytest.mark.parametrize("count,size,reads,eof", [(2, 1, 2, True), (100, 1, 4, False), (6, 32768, 2, False)])
def test_raixis_refusal_drains_only_small_ready_bodies(monkeypatch, count, size, reads, eof):
    events = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            for _ in range(count):
                events.append("read")
                yield b"x" * size
            events.append("eof")  # EOF is needed to reuse the connection.

        async def aclose(self):
            events.append("closed")

    async def run():
        transport = httpx.MockTransport(lambda _: httpx.Response(402, stream=Body()))
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            monkeypatch.setattr(_http, "client", lambda _: client)
            with pytest.raises(ProviderError) as exc:
                await anext(get_provider(RAIXIS_SEED).stream([Message("user", "fixture")]))
            assert exc.value.status == 402

    monkeypatch.setenv("RAIXIS_ACCESS_TOKEN", "offline-placeholder")
    asyncio.run(run())
    assert events == ["read"] * reads + (["eof"] if eof else []) + ["closed"]
