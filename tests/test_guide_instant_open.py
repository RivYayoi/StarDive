"""A control table cannot make Guide execute an instant open."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from freefall.config import Config
from freefall.server.session import Session
from freefall.types import Frame


@pytest.mark.parametrize("spoken", [False, True])
@pytest.mark.parametrize("text", ["open Fixture", "切换到Fixture", "open https://example.org/guide"])
def test_guide_refuses_private_open_without_waiting_for_controls(spoken, text):
    async def run():
        s = Session(Config(provider="fake", decider="fake", app_notes=False), ws=AsyncMock())
        s.emit = AsyncMock()
        try:
            await s.create(dict(mode="guide", modes=["guide"], capture="app", target_app="Fixture"))
            s.elements.receive(dict(table="t1", frame_seq=1, frame=[128, 96], elements=[]))
            s.ring.push(Frame(b"fixture", 128, 96, s.clock.now()), seq=2)
            store = s.elements
            store.wait_for = AsyncMock(return_value=store.latest)
            route = s.start_instant
            lookups_at_routing = []

            def start_instant(*args, **kwargs):
                lookups_at_routing.append(store.wait_for.await_count)
                return route(*args, **kwargs)

            s.start_instant = start_instant
            await s.receive(json.dumps(dict(type="input.text.append", data=dict(text=text, spoken=spoken))))
            async with asyncio.timeout(3):
                await s.job
            events = s.emit.await_args_list
            assert not any(e.args[0] in {"computer.commands", "confirm.request"} for e in events)
            errors = [e.kwargs for e in events if e.args[0] == "error"]
            assert len(errors) == 1 and errors[0]["code"] == "instant"
            assert "Guide mode never acts" in errors[0]["message"]
            assert s.stopped and not s.acted and s.elements is store
            # A plain name can also be a folder. Only routing may check the list.
            # Once the instant path is selected, the refusal must never wait again.
            assert lookups_at_routing == [store.wait_for.await_count]
            if text == "open Fixture":
                assert store.wait_for.await_count <= 1
            else:
                store.wait_for.assert_not_awaited()
        finally:
            await s.close()

    asyncio.run(run())
