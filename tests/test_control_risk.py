import asyncio
import time
from unittest.mock import AsyncMock
from types import SimpleNamespace

import pytest
from brain_host import as_brain_host
from test_hosted_tasks import hosted
from test_control_choices import table, row
from freefall.commands import parse_line
from freefall.server.dispatch import WireGate


@pytest.mark.parametrize(
    "role,title,expected",
    [
        ("AXTab", "概览", "allow"),
        ("AXDisclosureTriangle", "详情", "allow"),
        ("AXButton", "发送", "confirm"),
        ("AXLink", "网站", "confirm"),
        ("AXButton", "详情", "confirm"),
    ],
)
def test_risk_budget_fail_closed(monkeypatch, role, title, expected):
    as_brain_host(monkeypatch, "macos")

    async def run():
        async with hosted(monkeypatch, mode="drive") as (s, _, messages):
            s.platform = None
            s.capabilities = set(s.capabilities) | {"ax.controls"}
            s.current = 3
            s.user_tasks.add(3)
            s.consent = True

            async def slow(*args, **kw):
                await asyncio.sleep(1.2)
                raise ValueError("fixture")

            decider = SimpleNamespace(name="structured:ark:fixture", decide=AsyncMock(side_effect=slow))
            gate = WireGate(s, decider)
            gate.control_table = table(row(1, title, role))
            cmd = parse_line("press #1", elements=gate.control_table)
            gate.control_command = cmd.raw
            t = time.monotonic()
            v = await gate.assess(cmd)
            assert time.monotonic() - t < 0.5
            assert v.action == expected
            if expected == "allow":
                assert decider.decide.await_count == 0
                assert not v.fast
            gate.control_command = "press #9"
            assert not gate.verified_control(cmd, ())
            assert not gate.verified_control(cmd, ("cmd",))

    asyncio.run(run())
