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
