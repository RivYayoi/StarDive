import base64
import asyncio
from types import SimpleNamespace

from freefall.server import windows_ui


def test_windows_tools_use_upstream_view_lifetime(monkeypatch):
    from test_seed_control import desktop
    from freefall.live.seed_agent import MAX_AGE_S

    async def run():
        async with desktop(monkeypatch, "drive", capabilities={"seed.direct"}) as d:
            a = d.s.live
            events = []
            d.s.desktop = SimpleNamespace(send=lambda event, **data: events.append(data))
            d.s.platform = "windows"
            a._views[-1].frame.t -= MAX_AGE_S + 1
            for tool in ("inspect",):
                d.call(tool, tool)
                assert (await d.result(tool))["error"] == "stale_view"
            assert not d.commands
            await d.picture(2, "blue")
            d.call("fresh", "inspect")
            assert (await d.result("fresh"))["ok"]
            assert [e["status"] for e in events if e.get("kind") == "view"] == ["stale", "ready"]
            assert not d.commands
            d.s.desktop = None

    asyncio.run(run())


def test_windows_new_observation_never_rebases_old_click(monkeypatch):
    from test_seed_control import desktop
    from freefall.live.seed_agent import MAX_AGE_S

    async def run():
        async with desktop(monkeypatch, "drive", capabilities={"seed.direct"}) as d:
            a = d.s.live
            d.s.platform = "windows"
            d.s.desktop = SimpleNamespace(send=lambda *args, **kw: None)
            a._views[-1].frame.t -= MAX_AGE_S + 1
            await d.picture(2, "blue")
            d.call("expired", "cua_run_code", view=1, code="cua.click(60,250);")
            assert (await d.result("expired"))["error"] == "stale_view"
            assert not d.commands
            d.s.desktop = None

    asyncio.run(run())


def test_windows_audio_pipe_is_bound_to_current_owner(monkeypatch):
    chunks = []
    session = SimpleNamespace(_closed=False, owner=True, live=SimpleNamespace(feed_audio=chunks.append))
    monkeypatch.setattr(windows_ui, "_session", session)
    sample = {"pcm": base64.b64encode(bytes(2048)).decode()}
    monkeypatch.delenv("STARDIVE_LIVE", raising=False)
    windows_ui._receive(sample)
    monkeypatch.setenv("STARDIVE_LIVE", "1")
    session.owner = False
    windows_ui._receive(sample)
    session.owner = True
    windows_ui._receive({"pcm": "!" * 2732})
    windows_ui._receive({"pcm": base64.b64encode(bytes(2049)).decode()})
    windows_ui._receive(sample)
    session._closed = True
    windows_ui._receive(sample)
    assert chunks == [bytes(2048)]


def test_unrelated_receipts_do_not_grant_pending_confirmations(monkeypatch):
    import asyncio

    async def run():
        session = object()
        monkeypatch.setattr(windows_ui, "_session", session)

        def answer(event, id):
            windows_ui._receive({"id": id, "outcome": "verified", "ok": False})

        monkeypatch.setattr(windows_ui, "send", answer)
        assert await windows_ui.ask_ui(session, "other", 1) is False

    asyncio.run(run())
