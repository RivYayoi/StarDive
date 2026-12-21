"""The benchmark owns the process and its log until the first frame arrives."""

import asyncio
import io
import threading
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import bench_live
from freefall.bench_live import Bench
from freefall.config import Config


@pytest.fixture
def bench(tmp_path):
    bench = Bench(Config(), freefall=tmp_path / "client", fixture=tmp_path, out_dir=tmp_path)
    bench.hub = Mock(sessions=set())
    return bench


def test_failed_launch_closes_the_log(bench, tmp_path, monkeypatch):
    launch = AsyncMock(side_effect=FileNotFoundError("missing client"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)

    with pytest.raises(FileNotFoundError, match="missing client"):
        asyncio.run(bench.client_up(tmp_path / "client.log"))

    assert launch.call_args.kwargs["stdout"].closed


@pytest.fixture
def connected(bench, monkeypatch):
    proc = Mock(wait=AsyncMock())
    session = Mock()

    async def launch(*args, stdout, **kwargs):
        proc.log = stdout
        bench.hub.sessions.add(session)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    return proc, session


@pytest.mark.parametrize("error", [asyncio.CancelledError, RuntimeError])
def test_interrupted_first_frame_reaps_the_client(bench, connected, tmp_path, error):
    proc, session = connected
    session.ring.wait_first = AsyncMock(side_effect=error("interrupted"))
    with pytest.raises(error, match="interrupted"):
        asyncio.run(bench.client_up(tmp_path / "client.log"))

    proc.kill.assert_called_once_with()
    proc.wait.assert_awaited_once()
    assert proc.log.closed


def test_first_frame_hands_the_running_client_and_log_to_the_caller(bench, connected, tmp_path):
    proc, session = connected
    session.ring.wait_first = AsyncMock(return_value=True)
    child, active, log = asyncio.run(bench.client_up(tmp_path / "client.log"))
    with log:
        assert child is proc and active is session and log is proc.log and not log.closed
        proc.kill.assert_not_called()
        proc.wait.assert_not_awaited()


def test_client_log_io_stays_off_the_loop_on_startup_failure(bench, monkeypatch):
    owner = threading.get_ident()
    calls = []

    def record(action, result=None):
        calls.append((action, threading.get_ident() == owner))
        return result

    class Log(io.StringIO):
        def close(self):
            record("close")
            super().close()

    path, log = Mock(), Log()
    path.open.side_effect = lambda *a, **kw: record("open", log)

    def read(**kwargs):
        assert log.closed
        return record("read", "no capturable window")

    path.read_text.side_effect = read
    proc = Mock(returncode=1, wait=AsyncMock())
    monkeypatch.setattr(asyncio, "create_subprocess_exec", AsyncMock(return_value=proc))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())

    with pytest.raises(RuntimeError, match="not on screen"):
        asyncio.run(bench.client_up(path))
    assert calls == [("open", False), ("close", False), ("read", False)]
    proc.wait.assert_awaited_once()


@pytest.mark.parametrize("fail_close", [False, True])
def test_cancel_during_open_leaves_cleanup_with_the_worker(bench, monkeypatch, fail_close):
    release = threading.Event()
    launch = AsyncMock()
    monkeypatch.setattr(asyncio, "create_subprocess_exec", launch)
    log, path = Mock(), Mock()
    owner = threading.get_ident()
    closed_on, unhandled = [], []

    def close():
        closed_on.append(threading.get_ident())
        if fail_close:
            raise OSError("late close")

    async def scenario():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _, context: unhandled.append(context))
        entered = asyncio.Event()

        def blocked_open(*args, **kwargs):
            loop.call_soon_threadsafe(entered.set)
            assert threading.get_ident() != owner
            assert release.wait(5)
            return log

        path.open.side_effect = blocked_open
        log.close.side_effect = close
        task = asyncio.create_task(bench.client_up(path))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()

    asyncio.run(scenario())  # Waits for the default executor to finish.
    launch.assert_not_called()
    assert len(closed_on) == 1 and closed_on[0] != owner
    assert not unhandled


@pytest.mark.parametrize("error", [None, RuntimeError])
def test_run_closes_the_transferred_log_off_the_loop(bench, monkeypatch, error):
    log = Mock()
    closed_on = []
    log.close.side_effect = lambda: closed_on.append(threading.get_ident())
    proc = Mock(returncode=None, wait=AsyncMock())
    session = Mock(live=None, stop=AsyncMock(side_effect=error))
    monkeypatch.setattr(bench, "fixture_up", AsyncMock())
    monkeypatch.setattr(bench, "client_up", AsyncMock(return_value=(proc, session, log)))
    monkeypatch.setattr(bench_live, "assert_private", AsyncMock(side_effect=bench_live.GuardTripped("paused")))

    def run():
        return asyncio.run(
            bench.run_one("live", 1, b"", 24000, (0, 0), live_provider="fake", planner="fake", timeout_s=1)
        )

    if error:
        with pytest.raises(error):
            run()
    else:
        assert run().guard_tripped == "paused"
    assert len(closed_on) == 1 and closed_on[0] != threading.get_ident()


@pytest.mark.parametrize("cancel_at", [None, "first_frame", "process_wait"])
def test_log_close_error_does_not_override_cancellation(bench, connected, monkeypatch, tmp_path, cancel_at):
    proc, session = connected

    class Log(io.StringIO):
        def close(self):
            super().close()
            raise OSError("flush failed")

    log = Log()
    session.ring.wait_first = AsyncMock(
        return_value=True, side_effect=asyncio.CancelledError if cancel_at == "first_frame" else None
    )
    session.live = proc.returncode = None
    session.stop = AsyncMock()
    proc.wait.side_effect = asyncio.CancelledError if cancel_at == "process_wait" else None
    monkeypatch.setattr(bench, "fixture_up", AsyncMock())
    monkeypatch.setattr(bench_live, "assert_private", AsyncMock(side_effect=bench_live.GuardTripped("paused")))
    monkeypatch.setattr(type(tmp_path), "open", Mock(return_value=log))

    try:
        with pytest.raises(asyncio.CancelledError if cancel_at else OSError):
            asyncio.run(bench.run_one("live", 1, b"", 24000, (0, 0), live_provider="fake", planner="fake", timeout_s=1))
        assert log.closed
    finally:
        io.StringIO.close(log)  # Clean up even if the code under test skipped its close.
