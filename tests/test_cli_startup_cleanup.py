"""CLI startup failures must unwind even if the caller keeps the traceback."""

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from freefall import cli, telemetry
from freefall.act import backend, focus, interrupt
from freefall.capture import capturer
from freefall.providers import _http
from test_voice_local import _fake_capture


@pytest.mark.parametrize(
    "failure, expected",
    [
        ("database", sqlite3.DatabaseError),
        ("coordinates", ValueError),
        ("monitor", RuntimeError),
        ("capture", RuntimeError),
        ("shutdown", RuntimeError),
    ],
)
def test_run_releases_each_acquired_resource(monkeypatch, tmp_path, failure, expected):
    _fake_capture(monkeypatch)
    monkeypatch.setattr(backend, "make_input_backend", lambda live: None)
    monkeypatch.setattr(focus, "make_front_app", lambda: None)
    logs, connections, calls = [], [], []
    connect = sqlite3.connect
    open_log = telemetry.Telemetry

    def db(*args, **kwargs):
        connections.append(connect(*args, **kwargs))
        return connections[-1]

    def log(*args, **kwargs):
        logs.append(open_log(*args, **kwargs))
        return logs[-1]

    class Monitor:
        error = "unavailable" if failure == "shutdown" else None

        def __init__(self, *args, **kwargs):
            calls.append("monitor")

        def start(self):
            if failure == "monitor":
                raise RuntimeError("monitor")
            return self

        def idle_for(self):
            return 0.0

        def stop(self):
            calls.append("stop monitor")

    def start(_):
        calls.append("capture")
        if failure == "capture":
            raise RuntimeError("capture")

    async def drain():
        if failure == "shutdown":
            raise RuntimeError("shutdown")

    monkeypatch.setattr(sqlite3, "connect", db)
    monkeypatch.setattr(telemetry, "Telemetry", log)
    monkeypatch.setattr(interrupt, "UserInputMonitor", Monitor)
    monkeypatch.setattr(capturer.Capturer, "start", start)
    monkeypatch.setattr(capturer.Capturer, "stop", lambda _: calls.append("stop capture"))
    monkeypatch.setattr(_http, "aclose_all", drain)
    args = cli.build_parser().parse_args(["run", "--text", "test"])
    args.live = failure == "shutdown"
    cfg = cli.Config(provider="fake:scripted", decider="fake", runs_dir=str(tmp_path), data_dir=str(tmp_path))
    if failure == "database":
        (tmp_path / "tasks.sqlite").write_bytes(b"invalid SQLite fixture" * 10)
    if failure == "coordinates":
        cfg.coordinate_space = "unsupported"
    try:
        with pytest.raises(expected) as caught:
            asyncio.run(cli._run_async(args, cfg))
        if expected is RuntimeError:
            assert str(caught.value) == failure
        assert calls.count("capture") == calls.count("stop capture") == int(failure == "capture")
        assert calls.count("monitor") == calls.count("stop monitor")
        assert len(logs) == len(connections) == 1
        assert logs[0]._fh is None
        with pytest.raises(sqlite3.ProgrammingError):
            connections[0].execute("SELECT 1")
    finally:
        for resource in [*connections, *logs]:
            resource.close()


def test_capture_thread_creation_error_survives_cleanup(monkeypatch):
    def unavailable(_):
        raise RuntimeError("cannot start thread")

    monkeypatch.setattr(capturer.threading.Thread, "start", unavailable)
    capture = capturer.Capturer(SimpleNamespace(), None, None)
    with pytest.raises(RuntimeError, match="cannot start thread"):
        try:
            capture.start()
        finally:
            capture.stop()
