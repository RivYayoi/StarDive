"""`inspect` never aborts the turn (public #938).

Background, Calculator: turn 2 began with `inspect 250 120 88 60` then
`done "..."`. The screen had changed since the turn's frame (more than 1.5 s
earlier), so the stale-target check meant for clicks failed the inspect with
`stale_target`, the brain counted it as a rejected command, interrupted the
turn and dropped the `done`. The model then typed the calculation again and
the run ended at max_turns with a corrupted result.

`inspect` posts no input and crops its zoom from the turn's own frame, so a
changed screen cannot make it act on the wrong thing: it is not stale-checked,
and an `inspect` the client still fails is fed back to the model without
interrupting the turn (like a drawing the client could not show).
"""

import asyncio
from io import BytesIO
from unittest.mock import AsyncMock

from PIL import Image

from freefall.commands import parse_line
from freefall.providers.fake import FakeProvider
from freefall.server.dispatch import WireSink, stale
from freefall.types import Frame

from test_server import ack, client, send, until
from test_task_updates import session


def jpeg(color: str) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (400, 300), color).save(buf, "JPEG")
    return buf.getvalue()


def test_a_changed_screen_does_not_make_inspect_stale():
    old = Frame(jpeg("white"), 400, 300, 3.312, seq=5)
    new = Frame(jpeg("black"), 400, 300, 5.531, seq=6)
    now = 6.015  # the #938 timings: dispatched 2.7 s after the turn's frame
    # The same frames make a click stale: the setup is the #938 case.
    assert stale(parse_line("click 250 120"), old, new, now)
    assert not stale(parse_line("inspect 250 120 88 60"), old, new, now)


def test_a_changed_screen_does_not_make_copy_stale():
    old = Frame(jpeg("white"), 400, 300, 3.312, seq=5)
    new = Frame(jpeg("black"), 400, 300, 5.531, seq=6)
    cmd = parse_line("copy 250 120 88 60", width=400, height=300)
    assert not stale(cmd, old, new, 6.015)
    assert stale(cmd, old, None, 6.015)
    for meta in ({"display": 2}, {"scale": 2}, {"region": [1, 0, 400, 300]}):
        new.meta = meta
        assert stale(cmd, old, new, 6.015)


def test_a_copy_checks_the_display_again_after_the_label():
    async def run(switch):
        async with session() as s:
            old = s.ring.push(Frame(jpeg("white"), 400, 300, s.clock.now(), meta={"display": 1}))

            async def label(_):
                if switch:
                    s.ring.push(Frame(old.jpeg, 400, 300, s.clock.now(), meta={"display": 2}))
                else:
                    old.meta.update(scale=2, meta_received=True)

            s.label = label
            s.request = AsyncMock(return_value={"ok": True, "at": 1})
            s.cmd_id = "c_000000000001"
            cmd = parse_line("copy 250 120 88 60", width=400, height=300)
            result = await WireSink(s).execute(cmd, old)
            if switch:
                assert result.error == "stale_target"
                s.request.assert_not_awaited()
            else:
                assert result.error is None
                s.request.assert_awaited_once()

    asyncio.run(run(False))
    asyncio.run(run(True))


def test_a_failed_copy_stops_the_following_paste_and_done():
    async def run():
        async with session() as s:
            s.ring.push(Frame(jpeg("white"), 400, 300, s.clock.now()))
            s.request = AsyncMock(return_value={"ok": False, "error": "clipboard unavailable"})
            script = 'copy 250 120 88 60\npress cmd+v\ndone "copied"\n'
            brain = s.brain(model=FakeProvider(script=script))
            result = await brain.run("copy the board")
            assert result.status == "stopped"
            s.request.assert_awaited_once()
            assert s.request.await_args.kwargs["cmds"][0]["line"] == "copy 250 120 88 60"

    asyncio.run(run())


def test_a_failed_inspect_is_feedback_and_the_turn_goes_on(monkeypatch):
    planner = FakeProvider(script=['inspect 2 3 40 30\ndone "it shows 5,332,114"\n', 'done "second turn"'])
    monkeypatch.setattr("freefall.server.session.get_provider", lambda *_: planner)

    async def run():
        async with client() as (ws, s):
            await send(ws, "input.text.append", text="check the result")
            c = (await until(ws, "computer.commands"))["cmds"][0]
            assert c["line"].startswith("inspect")
            await ack(ws, c, False)  # the client fails it with stale_target
            c = (await until(ws, "computer.commands"))["cmds"][0]
            # The same turn's `done` runs; no new turn, no interrupt.
            assert c["line"] == 'done "it shows 5,332,114"', c
            await ack(ws, c)
            done = await until(ws, "task.updated", state="done")
            assert len(planner.calls) == 1, "a second turn was planned"
            return done

    asyncio.run(run())
