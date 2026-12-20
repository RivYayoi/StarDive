"""A model that needs an API key says so up front, as the `missing_key` error."""

import asyncio

import pytest
from test_firstrun import _session

from freefall.config import Config
from freefall.server.dispatch import MissingKey


def test_missing_key_is_raised_before_any_work(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    async def run():
        async with _session(Config(provider="openai:gpt-4o", decider="local"), "dry-run") as (_, s):
            with pytest.raises(MissingKey) as e:
                await s.call("run_task", text="write a long poem about my cat")
            assert "OPENAI_API_KEY" in str(e.value)
            assert s.job is None

    asyncio.run(run())


def test_a_keyless_provider_is_not_blocked(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    async def run():
        async with _session(Config(provider="fake:demo", decider="local"), "dry-run") as (_, s):
            s.require_key("fake:demo")  # no key needed: must not raise

    asyncio.run(run())


def test_msi_planner_hint_only_for_an_owned_local_static_key(monkeypatch):
    from types import SimpleNamespace

    from freefall.server.session import Session

    monkeypatch.delenv("FIXTURE_PLANNER", raising=False)
    cfg = Config(provider="openrouter:fixture", key_envs={"openrouter": ["FIXTURE_PLANNER"]})
    state = SimpleNamespace(
        platform="windows",
        owner=True,
        desktop=None,
        ws=SimpleNamespace(remote_address=("127.0.0.1", 1234)),
        capabilities={"planner.key"},
        cfg=cfg,
    )
    state.require_key = lambda spec: Session.require_key(state, spec)
    assert "planner_key_error" in Session._local_planner_hint(state)
    for name, value in (
        ("owner", False),
        ("desktop", True),
        ("platform", "linux"),
        ("ws", SimpleNamespace(remote_address=("192.0.2.4", 1234))),
        ("capabilities", set()),
    ):
        with monkeypatch.context() as scoped:
            scoped.setattr(state, name, value)
            assert not Session._local_planner_hint(state)
    monkeypatch.setenv("FIXTURE_PLANNER", "configured")
    assert not Session._local_planner_hint(state)
    for vendor in ("fake", "chatgpt", "raixis", "ollama"):
        cfg.provider = f"{vendor}:fixture"
        state.require_key = lambda spec: pytest.fail("do not probe a login or a keyless provider")
        assert not Session._local_planner_hint(state)
