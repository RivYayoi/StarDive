"""A failed Live stream must release its session without exposing the failure payload."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from test_live import local_session

from freefall.live.fake import FakeLiveBackend


@pytest.mark.parametrize("worker", ["events", "frames", "audio", "eof"])
def test_live_worker_exit_allows_restart(monkeypatch, worker):
    async def events(self):
        for event in ():
            yield event
        if worker == "events":
            raise OSError("private event payload")

    async def run():
        s, _ = local_session()
        s.emit = AsyncMock()
        try:
            with monkeypatch.context() as patch:
                if worker in ("events", "eof"):
                    patch.setattr(FakeLiveBackend, "events", events)
                else:
                    send = "send_frame" if worker == "frames" else "send_audio"
                    patch.setattr(FakeLiveBackend, send, AsyncMock(side_effect=OSError("private payload")))
                await s.live_start()
                old = s.live
                if worker == "audio":
                    old.feed_audio(bytes(2))
                index = {"events": 0, "eof": 0, "frames": 1, "audio": 2}[worker]
                await asyncio.wait_for(old.loops[index], 2)
            assert s.live is None and all(task.done() for task in old.loops)
            if worker != "eof":
                assert list(old.metrics.errors) == [f"{worker} worker: OSError"]
            await s.live_start()
            assert s.live is not None and s.live is not old
            states = [call.kwargs for call in s.emit.await_args_list if call.args == ("live.state",)]
            assert [state["on"] for state in states] == [True, False, True]
            assert states[1]["error"] == "live session closed"
        finally:
            await s.close()

    asyncio.run(run())
