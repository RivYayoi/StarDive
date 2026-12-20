"""An MCP `decide` sends the newest frames to the decider's model, so the menu
bar must not read idle meanwhile (#108 review note): the session shows
Thinking for the call and goes back to Listening, and a running task keeps
its own label."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall.config import Config
from freefall.server.session import Session
from freefall.types import Frame

QUESTION = {"name": "q", "kind": "predicate", "instructions": "Is a dialog open?"}


def session(cfg):
    """A local session with a fake capture and one frame: no real screen
    capture, so the result does not depend on the screen or on test order."""
    s = Session(cfg)
    s.capture = SimpleNamespace(stop=Mock())
    s.ring.push(Frame(b"\xff\xd8jpeg", 64, 40, s.clock.now()))
    return s


def labels(session):
    return [c.kwargs["label"] for c in session.emit.await_args_list if c.args == ("computer.label.updated",)]


def test_decide_shows_thinking_then_listening():
    async def run():
        s = session(Config(decider="fake"))
        s.emit = AsyncMock()
        try:
            answers = await s.call("decide", questions=[QUESTION])
            assert answers and answers[0]["name"] == "q"
            assert labels(s) == ["Thinking", "Listening"] and s.status == "Listening"
        finally:
            await s.close()

    asyncio.run(run())


def test_decide_during_a_task_keeps_the_task_label():
    async def run():
        s = session(Config(decider="fake"))
        s.emit = AsyncMock()
        s.status = "Working"
        try:
            await s.call("decide", questions=[QUESTION])
            assert labels(s) == [] and s.status == "Working"
        finally:
            await s.close()

    asyncio.run(run())


def test_a_failed_decide_still_goes_back_to_listening():
    async def run():
        s = session(Config(decider="fake"))
        s.emit = AsyncMock()
        try:
            try:
                await s.call("decide", questions=[{"name": "q"}])  # malformed: no kind
            except TypeError:
                pass
            assert s.status == "Listening"
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("other", ["question", "task", "live"])
@pytest.mark.parametrize("cancel", [False, True])
def test_finishing_a_question_only_clears_its_own_thinking(monkeypatch, other, cancel):
    async def run():
        s = session(Config(decider="fake"))
        s.emit = AsyncMock()
        pending = asyncio.Queue()

        async def decide(*args, **kwargs):
            answer = asyncio.get_running_loop().create_future()
            pending.put_nowait(answer)
            return await answer

        monkeypatch.setattr("freefall.server.session.get_decider", lambda *_: SimpleNamespace(decide=decide))
        try:
            first = asyncio.create_task(s.call("decide", questions=[QUESTION]))
            answer = await pending.get()
            if other == "question":
                second = asyncio.create_task(s.call("decide", questions=[QUESTION]))
                later = await pending.get()
            elif other == "task":
                s.job = asyncio.create_task(asyncio.Event().wait())
            else:
                s.acting = True  # A Live turn does not publish a Thinking label of its own.
            if cancel:
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
            else:
                answer.set_result([])
                await first
            assert s.status == ("Listening" if other == "live" else "Thinking")
            if other == "question":
                later.set_result([])
                await second
                assert labels(s) == ["Thinking", "Listening"]
        finally:
            s.acting = False
            await s.close()

    asyncio.run(asyncio.wait_for(run(), timeout=5))
