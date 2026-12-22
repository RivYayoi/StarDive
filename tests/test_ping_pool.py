"""Each CLI ping owns its asyncio.run loop, including the HTTP client used by Raixis."""

import asyncio

import httpx
import pytest

from freefall import cli, raixis_auth
from freefall.config import RAIXIS_SEED, Config
from freefall.providers import _http


@pytest.mark.parametrize("outcome", ["ok", "unavailable", "cancel"])
@pytest.mark.parametrize("close_error", [None, httpx.CloseError, OSError])
def test_ping_closes_its_raixis_client_before_the_loop_exits(monkeypatch, outcome, close_error):
    reading = asyncio.Event()
    closed = []

    class Body(httpx.AsyncByteStream):
        async def __aiter__(self):
            reading.set()
            if outcome == "cancel":
                await asyncio.Event().wait()
            yield b'data: {"type":"response.output_text.delta","delta":"ok"}\n\n'
            yield b'data: {"type":"response.output_text.done","text":"ok"}\n\n'
            yield b'data: {"type":"response.completed","response":{"status":"completed"}}\n\n'

        async def aclose(self):
            closed.append(("body", asyncio.get_running_loop()))

    class Client(httpx.AsyncClient):
        def __init__(self, **kwargs):
            status = 503 if outcome == "unavailable" else 200
            transport = httpx.MockTransport(lambda request: httpx.Response(status, stream=Body()))
            super().__init__(transport=transport, **kwargs)

        async def aclose(self):
            await super().aclose()
            closed.append(("client", asyncio.get_running_loop()))
            if close_error:
                raise close_error("disconnected")

    monkeypatch.setattr(_http, "_clients", {})
    monkeypatch.setattr(_http, "getproxies", lambda: {})
    monkeypatch.setattr(httpx, "AsyncClient", Client)
    monkeypatch.delenv("RAIXIS_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(raixis_auth, "get_access_token", lambda: "synthetic-token")

    async def run():
        loop = asyncio.get_running_loop()
        task = asyncio.create_task(cli._ping(RAIXIS_SEED, Config()))
        if outcome == "cancel":
            async with asyncio.timeout(5):
                await reading.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        else:
            ok, message = await task
            assert ok == (outcome == "ok")
            assert ("first token" if ok else "FAIL") in message
        assert closed == [("body", loop), ("client", loop)]

    asyncio.run(run())
