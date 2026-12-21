"""A native receipt describes dispatch, never the observed task outcome."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from freefall.providers.fake import FakeProvider
from test_typed_element_receipt import session


@pytest.mark.parametrize(
    "reply,expected",
    [
        (dict(ok=True, observed=dict(via="pid-events", value="private")), "receipt=ack via=pid-events"),
        (dict(ok=False, error="mode_unavailable", observed=dict(via="none")), "receipt=mode_unavailable via=none"),
        (dict(ok=False, error="private error", observed=dict(via="private")), "receipt=other via=unknown"),
        (None, "receipt=no_ack via=unknown"),
    ],
)
def test_receipts_are_redacted_and_never_retry_unknown_input(reply, expected):
    async def run():
        s = await session()
        try:
            s.request = AsyncMock(return_value=reply)
            brain = s.brain(model=FakeProvider(script=["double 20 14\n"]), planning=True)
            brain.cfg.max_turns = 1
            events = []
            brain.completion_trace = events.append
            result = await brain.run("private target")
            trace = "\n".join(events)
            assert expected in trace
            assert "private" not in trace and "20 14" not in trace
            assert s.request.await_count == 1
            assert result.status != "done"
            if reply and reply.get("error") == "mode_unavailable":
                assert "paused" in result.summary.lower() or "暂停" in result.summary
        finally:
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    "error,transition,expected",
    [
        ("press_unverified", "late", "done"),
        ("press_unverified", "before_ack", "done"),
        ("press_unverified", "none", "unverified"),
        ("press_unverified", "selection", "unverified"),
        ("press_unverified", "stale", "unverified"),
        ("press_unverified", "wrong", "unverified"),
        ("press_unverified", "takeover", "stopped"),
        ("mode_unavailable", "before_ack", "stopped"),
        (None, "late", "done"),
    ],
)
def test_uncertain_folder_receipt_stops_queue_and_checks_only_new_evidence(monkeypatch, error, transition, expected):
    from brain_host import as_brain_host
    from freefall.types import Frame
    from test_completion_feedback import listing

    as_brain_host(monkeypatch, "macos")

    async def run():
        s = await session()
        try:
            s.platform = "macos"
            first = s.ring.push(Frame(b"home", 1280, 831, s.clock.now()))
            s.elements.put(listing(first.seq, "Home", ["Archive"]))
            model = FakeProvider(script=['double 170 118\nclick 300 200\ndone "ok"\n', "double 170 118\n"])
            brain = s.brain(model=model, planning=True)
            brain.cfg.app_response_timeout_s = 0.05
            actions = []

            def update():
                if transition == "takeover":
                    brain.interrupt("user input")
                captured = 1.0 if transition == "stale" else 3.0
                f = s.ring.push(Frame(b"new", 1280, 831, s.clock.now(), meta={"captured": captured}))
                title = {"selection": "Home", "wrong": "Other"}.get(transition, "Archive")
                s.elements.put(listing(f.seq, title, ["Archive"] if title == "Home" else []))

            async def request(*args, cmds):
                actions.append(cmds[0]["line"])
                if transition in ("late", "takeover"):
                    asyncio.get_running_loop().call_soon(update)
                elif transition != "none":
                    update()
                return dict(ok=False, error=error, observed={"via": "ax-press"}, at=2.0) if error else None

            s.request = request
            result = await brain.run("双击Archive文件夹")
            assert result.status == expected
            assert len(model.calls) == 1
            assert actions == ["double 170 118"]
        finally:
            await s.close()

    asyncio.run(run())
