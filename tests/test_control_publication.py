"""Local temporary files and a synthetic Windows control listener."""

import asyncio
import os
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from freefall import server
from freefall.config import Config


@pytest.fixture
def listener(monkeypatch):
    stub = Mock(sockets=[Mock(getsockname=lambda: ("127.0.0.1", 12345))], wait_closed=AsyncMock())
    monkeypatch.setattr(asyncio, "start_server", AsyncMock(return_value=stub))
    return stub


def test_windows_control_disk_operations_do_not_block_the_loop(listener, monkeypatch, tmp_path):
    owner = threading.get_ident()
    path = tmp_path / "control.json"
    events = []
    replace, unlink = os.replace, Path.unlink

    def publish(src, dst):
        events.append(("write", threading.get_ident() == owner))
        replace(src, dst)

    def remove(self, **kwargs):
        events.append(("remove", threading.get_ident() == owner))
        unlink(self, **kwargs)

    monkeypatch.setattr(os, "replace", publish)
    monkeypatch.setattr(Path, "unlink", remove)

    async def run():
        async with await server._start_windows_control(Mock(), path):
            assert path.exists()

    asyncio.run(run())
    assert events == [("write", False), ("remove", False)]
    listener.close.assert_called_once_with()
    listener.wait_closed.assert_awaited_once_with()


@pytest.mark.parametrize("fail", [False, True, "unlink"])
def test_cancelled_control_publish_does_not_leave_an_endpoint(listener, monkeypatch, tmp_path, fail):
    replace = os.replace
    owner = threading.get_ident()
    path = tmp_path / "control.json"
    if fail is True:
        path.write_text("previous")
    release = threading.Event()

    async def run():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()

        def publish(src, dst):
            assert threading.get_ident() != owner
            loop.call_soon_threadsafe(started.set)
            assert release.wait(3)
            if fail is True:
                raise OSError("publish failed")
            replace(src, dst)

        monkeypatch.setattr(os, "replace", publish)
        if fail == "unlink":
            monkeypatch.setattr(Path, "unlink", Mock(side_effect=PermissionError("late cleanup")))
        task = asyncio.create_task(server._start_windows_control(Mock(), path))
        ready = asyncio.create_task(started.wait())
        try:
            async with asyncio.timeout(3):
                await asyncio.wait([task, ready], return_when=asyncio.FIRST_COMPLETED)
                task.cancel("first")
                loop.call_soon(release.set)
                with pytest.raises(asyncio.CancelledError, match="first"):
                    await task
        finally:
            release.set()
            task.cancel()
            ready.cancel()
            await asyncio.gather(task, ready, return_exceptions=True)

    asyncio.run(run())
    listener.close.assert_called_once_with()
    listener.wait_closed.assert_awaited_once_with()
    if fail is True:
        assert path.read_text() == "previous"
    else:
        assert path.exists() == (fail == "unlink")
    assert not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("startup", [False, True])
def test_locked_control_file_still_releases_the_listener(listener, monkeypatch, tmp_path, startup):
    path = tmp_path / "control.json"
    if startup:
        monkeypatch.setattr(os, "replace", Mock(side_effect=OSError("publish failed")))
    monkeypatch.setattr(Path, "unlink", Mock(side_effect=PermissionError("locked")))

    async def run():
        async with await server._start_windows_control(Mock(), path):
            pass

    with pytest.raises(PermissionError, match="locked"):
        asyncio.run(run())
    listener.close.assert_called_once_with()
    listener.wait_closed.assert_awaited_once_with()


def test_an_old_control_listener_does_not_remove_a_replacement(listener, tmp_path):
    path = tmp_path / "control.json"

    async def run():
        async with await server._start_windows_control(Mock(), path):
            replacement = tmp_path / "next"
            replacement.write_text("replacement")
            replacement.replace(path)

    asyncio.run(run())
    assert path.read_text() == "replacement"
    listener.close.assert_called_once_with()
    listener.wait_closed.assert_awaited_once_with()


def test_failed_submission_closes_the_control_listener(listener, monkeypatch, tmp_path):
    async def run():
        loop = asyncio.get_running_loop()
        with monkeypatch.context() as m:
            m.setattr(loop, "run_in_executor", Mock(side_effect=RuntimeError("executor closed")))
            with pytest.raises(RuntimeError, match="executor closed"):
                await server._start_windows_control(Mock(), tmp_path / "control.json")

    asyncio.run(run())
    listener.close.assert_called_once_with()
    listener.wait_closed.assert_awaited_once_with()


def test_late_unlink_failure_is_observed_after_cancellation(listener, monkeypatch, tmp_path):
    import gc

    path = tmp_path / "control.json"
    release = threading.Event()
    reports = []

    async def run():
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _, context: reports.append(context["message"]))
        started = asyncio.Event()
        control = await server._start_windows_control(Mock(), path)

        def locked(*args, **kwargs):
            loop.call_soon_threadsafe(started.set)
            assert release.wait(3)
            raise PermissionError("locked")

        monkeypatch.setattr(Path, "unlink", locked)
        task = asyncio.create_task(control.__aexit__(None, None, None))
        try:
            async with asyncio.timeout(3):
                await started.wait()
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
        finally:
            release.set()

    asyncio.run(run())  # Wait for the worker even if the caller was cancelled.
    gc.collect()
    listener.close.assert_called_once_with()
    listener.wait_closed.assert_awaited_once_with()
    assert not reports


@pytest.mark.parametrize("when", ["publishing", "published", "replaced", "failed"])
def test_active_endpoint_does_not_block_or_survive_shutdown(monkeypatch, tmp_path, when):
    target = tmp_path / "active-control.json"
    owner = threading.get_ident()
    release = threading.Event()
    published, entered, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()
    work, shutdown = [], []
    hub = Mock(cancel_control=AsyncMock(side_effect=lambda: shutdown.append("drain")))
    monkeypatch.setattr(server, "Hub", lambda *a, **kw: hub)
    replace, unlink = os.replace, Path.unlink
    listener = MagicMock()

    async def close(*exc):
        shutdown.append("close")
        closed.set()

    listener.__aexit__.side_effect = close
    monkeypatch.setattr(server, "sys", Mock(platform="win32", exception=sys.exception))
    monkeypatch.setattr(server, "socket_path", lambda port: tmp_path / "control.json")
    monkeypatch.setattr(server, "active_control_path", lambda: target)
    monkeypatch.setattr(server, "_start_windows_control", AsyncMock(return_value=listener))
    monkeypatch.setattr(server, "take_owner_token", lambda: None)

    @asynccontextmanager
    async def listen(*args, **kwargs):
        yield Mock(sockets=[Mock(getsockname=lambda: ("127.0.0.1", 49152))])

    monkeypatch.setattr(server, "listen", listen)

    async def run():
        loop = asyncio.get_running_loop()

        def write(src, dest):
            work.append(("write", threading.get_ident() == owner))
            loop.call_soon_threadsafe(entered.set)
            if when == "failed":
                raise RuntimeError("publish failed")
            if when == "publishing" and threading.get_ident() != owner:
                assert release.wait(3)
            replace(src, dest)
            loop.call_soon_threadsafe(published.set)

        def remove(self, **kwargs):
            if self == target:
                work.append(("remove", threading.get_ident() == owner))
            unlink(self, **kwargs)

        monkeypatch.setattr(os, "replace", write)
        monkeypatch.setattr(Path, "unlink", remove)
        task = asyncio.create_task(server.serve("127.0.0.1", 0, Config()))
        try:
            async with asyncio.timeout(3):
                if when == "failed":
                    with pytest.raises(RuntimeError, match="publish failed"):
                        await task
                    return
                await (entered if when == "publishing" else published).wait()
                if when == "replaced":
                    target.write_text('{"pid": -1, "port": 0}', encoding="utf-8")
                task.cancel("first")
                if when == "publishing":
                    # A stopped listener must not wait for the publisher to release the file.
                    await closed.wait()
                    task.cancel("again")
                    release.set()
                with pytest.raises(asyncio.CancelledError, match="first"):
                    await task
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    assert shutdown == ["drain", "close"]
    assert not list(tmp_path.glob("*.tmp"))
    if when == "failed":
        assert not target.exists() and work == [("write", False)]
    elif when == "replaced":
        assert target.read_text() == '{"pid": -1, "port": 0}'
        assert work == [("write", False)]
    else:
        assert not target.exists()
        assert work == [("write", False), ("remove", False)]


@pytest.mark.parametrize("step", ["publish", "retire", "cancelled", "repeated", "missing", "unknown"])
def test_control_keeps_unreadable_or_unidentified_files(listener, monkeypatch, tmp_path, step):
    path = tmp_path / "control.json"
    if step == "publish":
        path.write_text("existing")
    previous = Path.lstat
    started, release = asyncio.Event(), threading.Event()

    async def run():
        loop = asyncio.get_running_loop()

        def read(self):
            if self == path or (step == "publish" and self.suffix == ".tmp"):
                if step == "missing":
                    raise FileNotFoundError
                if step == "unknown":
                    values = list(previous(self))
                    values[1] = 0
                    return os.stat_result(values)
                if step == "repeated":
                    loop.call_soon_threadsafe(started.set)
                    assert release.wait(3)
                raise PermissionError("cannot identify file")
            info = previous(self)
            if step == "unknown" and self.suffix == ".tmp":
                values = list(info)
                values[1] = 0
                return os.stat_result(values)
            return info

        monkeypatch.setattr(Path, "lstat", read)
        first = asyncio.CancelledError("first")

        async def visit():
            async with await server._start_windows_control(Mock(), path):
                if step in ("cancelled", "repeated"):
                    raise first

        task = asyncio.create_task(visit())
        try:
            async with asyncio.timeout(3):
                if step == "repeated":
                    await started.wait()
                    task.cancel("second")
                    loop.call_soon(release.set)
                if step in ("cancelled", "repeated"):
                    with pytest.raises(asyncio.CancelledError) as exc:
                        await task
                    assert exc.value is first
                elif step in ("publish", "retire"):
                    with pytest.raises(PermissionError, match="identify"):
                        await task
                else:
                    await task
        finally:
            release.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    assert path.exists()
    if step == "publish":
        assert path.read_text() == "existing"
    listener.close.assert_called_once_with()
    listener.wait_closed.assert_awaited_once_with()
