"""Connected MCP queries must finish even when the brain stops responding."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import mcp


def connect(monkeypatch, windows=False):
    reader = asyncio.StreamReader()
    writer = Mock(drain=AsyncMock())
    monkeypatch.setattr(mcp, "socket_path", lambda port: "unused")
    monkeypatch.setattr(mcp, "sys", SimpleNamespace(platform="win32" if windows else "darwin"))
    if windows:
        monkeypatch.setattr(mcp.Bridge, "_open_windows", AsyncMock(return_value=(reader, writer, "test")))
    else:
        monkeypatch.setattr(asyncio, "open_unix_connection", AsyncMock(return_value=(reader, writer)), raising=False)
    return reader, writer


@pytest.mark.parametrize("windows", [False, True])
@pytest.mark.parametrize("op", ["observe", "tasks", "task_status", "status"])
@pytest.mark.parametrize("stall", ["drain", "read"])
def test_stalled_query_never_replays_locally(monkeypatch, windows, op, stall):
    async def run():
        reader, writer = connect(monkeypatch, windows)
        if stall == "drain":
            writer.drain.side_effect = asyncio.Event().wait
            reader.feed_data(b'{"value": []}\n')
        # Expire at the first suspension, independent of the speed of the machine.
        monkeypatch.setattr(mcp, "QUERY_TIMEOUT_S", 0)
        bridge = mcp.Bridge()
        bridge.local = AsyncMock(job=None, _capture_active=Mock(return_value=False))
        args = {"id": 1} if op == "task_status" else {}
        async with asyncio.timeout(2):
            with pytest.raises(ValueError, match="Brain control query timed out"):
                await bridge.call(op, **args)
        writer.write.assert_called_once()
        expected = {"op": op, **args}
        if windows:
            expected["token"] = "test"
        assert json.loads(writer.write.call_args.args[0]) == expected
        writer.close.assert_called_once()
        bridge.local.call.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("op", ["tasks", "act", "run_task", "set_mode", "stop", "decide"])
def test_reply_after_yield_and_no_query_deadline_for_other_calls(monkeypatch, op):
    async def run():
        reader, writer = connect(monkeypatch)
        if op != "tasks":
            monkeypatch.setattr(mcp, "QUERY_TIMEOUT_S", 0)
        asyncio.get_running_loop().call_soon(reader.feed_data, b'{"value": []}\n')
        assert await mcp.Bridge().call(op) == []
        writer.close.assert_called_once()

    asyncio.run(run())


def test_transport_timeout_is_not_the_query_deadline(monkeypatch):
    async def run():
        _, writer = connect(monkeypatch)
        writer.drain.side_effect = TimeoutError("transport")
        with pytest.raises(TimeoutError, match="transport"):
            await mcp.Bridge().call("tasks")
        writer.close.assert_called_once()

    asyncio.run(run())


def test_cancelling_a_query_closes_the_writer_and_preserves_cancellation(monkeypatch):
    async def run():
        _, writer = connect(monkeypatch)
        sent = asyncio.Event()
        writer.drain.side_effect = sent.set
        async with asyncio.timeout(2):
            task = asyncio.create_task(mcp.Bridge().call("tasks"))
            await sent.wait()
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        writer.close.assert_called_once()

    asyncio.run(run())


@pytest.mark.parametrize("phase", ["send", "read"])
def test_task_wait_limits_a_connected_status_query(monkeypatch, phase):
    from mcp.shared.memory import create_connected_server_and_client_session

    async def run():
        reader, writer = connect(monkeypatch)
        # At the end of the final poll window, a suspended exchange cannot
        # start another ten-second wait. No elapsed-time assertion is needed.
        monkeypatch.setattr(mcp, "WAIT_MAX_S", 0)
        monkeypatch.setattr(mcp, "WAIT_POLL_S", 0)
        monkeypatch.setenv("FREEFALL_PORT", "8765")
        raw = b'{"session":"one","value":{"task_id":1,"state":"active","outcome":null}}\n'

        async def drain():
            if phase == "send":
                ready = asyncio.Event()
                asyncio.get_running_loop().call_soon(ready.set)
                await ready.wait()
            else:
                asyncio.get_running_loop().call_soon(reader.feed_data, raw)

        if phase == "send":
            reader.feed_data(raw)
        writer.drain.side_effect = drain
        bridge = mcp.Bridge()
        async with asyncio.timeout(5), create_connected_server_and_client_session(mcp.build(bridge)) as client:
            result = await client.call_tool("freefall_wait_task", {"id": 1, "timeout_s": 1})
            assert result.isError
            assert "Brain control query timed out" in result.content[0].text
        assert bridge.local is None
        writer.write.assert_called_once()
        assert json.loads(writer.write.call_args.args[0]) == {"op": "task_status", "id": 1}
        writer.close.assert_called_once()

    asyncio.run(run())
