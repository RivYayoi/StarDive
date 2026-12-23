import asyncio
from io import BytesIO
from unittest.mock import AsyncMock

import pytest
from brain_host import as_brain_host
from PIL import Image
from test_hosted_tasks import hosted, request, result

from freefall.providers.fake import FakeProvider
from freefall.server.dispatch import SessionBrain, WireGate
from freefall.types import Frame


@pytest.mark.parametrize("scope", ["screen", "app"])
@pytest.mark.parametrize("mode", ["drive", "background", "guide", "dry-run"])
@pytest.mark.parametrize("source", ["voice", "typed"])
@pytest.mark.parametrize("reply", ["", "第二个", "changed", "model"])
def test_control_roundtrip(monkeypatch, scope, mode, source, reply):
    as_brain_host(monkeypatch, "macos")

    async def run():
        async with hosted(monkeypatch, mode=mode) as (s, peer, messages):
            s.platform = None
            s.capture_mode = scope
            s.target_app = "Fixture" if scope == "app" else None
            s.consent = True
            s.capabilities = set(s.capabilities) | {"ax.controls", "ax.query"}
            s.voice_context.restore("test-account", False)
            model = FakeProvider(script=['say "候选 #2"\npress #1\n'] * 3)
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *args: model)
            monkeypatch.setattr(s, "_require_key_async", AsyncMock())
            risk = AsyncMock(return_value=(0, 2, "fixture"))
            monkeypatch.setattr(WireGate, "risk", risk)
            monkeypatch.setattr(SessionBrain, "_early_done", AsyncMock(return_value=0.99))

            def push(t):
                f = BytesIO()
                Image.new("RGB", (800, 600), "white" if t == 1 else "red").save(f, "JPEG")
                s.ring.push(
                    Frame(f.getvalue(), 800, 600, s.clock.now(), meta={"captured": t, "client_ts": t, "display": 1})
                )

            push(1)
            actions = []
            queries = []

            async def desktop(key, kind, timeout, **data):
                if kind == "ax.query":
                    assert "controls_frame" in data
                    queries.append(key)
                    items = [
                        dict(
                            n=1,
                            id="a",
                            role="AXTab",
                            title="控制台" if reply == "model" else "概览",
                            x=90,
                            y=80,
                            w=100,
                            h=30,
                        )
                    ]
                    if reply:
                        items.append(dict(items[0], n=2, id="b", x=240))
                        if len(queries) > 1:
                            items[1].update(n=3, x=250, id="c" if reply == "changed" else "b")
                    return dict(controls_table="ui_fixture", frame=[800, 600], elements=items)
                cmd = data["cmds"][0]
                if not cmd["line"].startswith(("say ", "done ")):
                    actions.append(cmd)
                    push(3)
                return dict(ok=True, observed={"via": "ax-press"}, at=2.0)

            s.request = desktop
            if source == "voice":
                request(peer, "点击概览")
                assert (await result(peer))["ok"]
            else:
                await s.start("点击概览", user=True)
            await asyncio.wait_for(s.job, 6)
            if reply:
                assert not actions and s.asked
                original = next(iter(s.asked))
                if source == "voice":
                    request(peer, "对" if reply == "model" else "第二个", 2)
                    from test_hosted_tasks import until

                    await until(lambda: len(queries) == 2)
                else:
                    await s.start("对" if reply == "model" else "第二个", user=True)
                await asyncio.wait_for(s.job, 6)
                assert len(queries) == 2 and s.tasks.get(original).status == "done"
                if reply == "changed":
                    assert not actions and original in s.asked
                    return
            assert len(model.calls) == int(reply == "model")
            assert len(actions) == 1
            assert actions[0]["line"].startswith("point " if mode == "guide" else "press #3" if reply else "press #1")
            if mode in ("drive", "background"):
                assert risk.await_count == 0
                assert actions[0]["element"] == {"table": "ui_fixture", "n": 3 if reply else 1}

    asyncio.run(run())


@pytest.mark.parametrize("accepted", [True, False])
@pytest.mark.parametrize("model_offer", [True, False])
def test_single_button_proposal_asks_once_and_never_autoexecutes(monkeypatch, accepted, model_offer):
    as_brain_host(monkeypatch, "macos")

    async def run():
        async with hosted(monkeypatch, mode="drive") as (s, _, messages):
            s.capabilities = set(s.capabilities) | {"ax.query", "ax.controls", "ax.controls.confirm"}
            s.platform = None
            s.consent = True
            s.capture_mode = "screen"
            s.target_app = None
            model = FakeProvider(script=['say "候选 #1"\npress #1\n'])
            monkeypatch.setattr("freefall.server.session.get_provider", lambda *args: model)
            monkeypatch.setattr(s, "_require_key_async", AsyncMock())
            risk = AsyncMock(return_value=(0, 1, "test"))
            monkeypatch.setattr(WireGate, "risk", risk)
            monkeypatch.setattr(SessionBrain, "_early_done", AsyncMock(return_value=0.99))

            def push(at):
                buf = BytesIO()
                Image.new("RGB", (800, 600), "white" if at == 1 else "red").save(buf, "JPEG")
                s.ring.push(
                    Frame(buf.getvalue(), 800, 600, s.clock.now(), meta={"captured": at, "client_ts": at, "display": 1})
                )

            push(1)
            approvals = []
            actions = []

            async def desktop(key, kind, timeout, **data):
                if kind == "ax.query":
                    return dict(
                        controls_table="ui_f",
                        frame=[800, 600],
                        elements=[dict(n=1, id="a", role="AXButton", title="删除", x=90, y=80, w=100, h=30)],
                    )
                if kind == "confirm.request":
                    assert not actions
                    approvals.append(data["summary"])
                    return accepted
                cmd = data["cmds"][0]
                if cmd["line"].startswith("press "):
                    actions.append(cmd)
                    push(3)
                return dict(ok=True, observed={"via": "ax-press"}, at=2.0)

            s.request = desktop
            await s.start("点击垃圾桶" if model_offer else "点击删除项", user=True)
            await asyncio.wait_for(s.job, 5)
            assert len(approvals) == 1 and "删除" in approvals[0]
            assert len(actions) == int(accepted)
            assert not s.control_question
            assert risk.await_count == 0

    asyncio.run(run())
