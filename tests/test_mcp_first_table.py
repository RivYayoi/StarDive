"""An app can send its first JPEG before its first accessibility table."""

import asyncio
import json

import pytest

from freefall.config import Config
from freefall.server.session import HEADER, Session
from test_protocol_spec import FakeWS, jpeg


@pytest.mark.parametrize("reply", ["matching", "newer", "resized", "held", "stopped", "empty"])
def test_observe_waits_for_the_first_advertised_private_table(monkeypatch, reply):
    async def run():
        s = Session(Config(provider="fake"), ws=FakeWS())
        await s.create(dict(platform="windows", capture="app", target_app="FixtureApp", capabilities=["ax.elements"]))
        s.media(HEADER.pack(1, 0, 7) + jpeg())
        wait = s.elements.wait_for

        async def deliver():
            if reply == "held":
                s.note_frames_held("fixture paused")
            if reply == "stopped":
                await s.stop(False)
                s.media(HEADER.pack(1, 1, 8) + jpeg(color="blue"))
                await s.fresh()  # Another reader has already accepted the next image.
            seq = 8 if reply == "newer" else 7
            if seq == 8:
                s.media(HEADER.pack(1, 1, seq) + jpeg(color="blue"))
            width = 96 if reply == "resized" else 128
            row = dict(n=2, role="AXButton", title="Test", x=10, y=10, w=8, h=6)
            table = dict(table="one", frame_seq=seq, frame=[width, 96], elements=[] if reply == "empty" else [row])
            await s.receive(json.dumps(dict(type="ax.elements", data=table)))

        async def waiting(*args, **kwargs):
            nonlocal delivery
            delivery = asyncio.create_task(deliver())
            return await wait(*args, **kwargs)

        delivery = None
        monkeypatch.setattr(s.elements, "wait_for", waiting)
        try:
            if reply in ("held", "stopped"):
                with pytest.raises(ValueError, match="held" if reply == "held" else "capture changed"):
                    await s.call("observe")
            else:
                snapshot = await s.call("observe")
                assert snapshot["seq"] == 7
                assert snapshot["elements"] == (['#2 button "Test" @14,13'] if reply == "matching" else [])
            assert delivery is not None and delivery.done()
        finally:
            if delivery is not None:
                await delivery
            await s.close()

    asyncio.run(run())


@pytest.mark.parametrize("advertised", [False, True])
def test_missing_first_table_does_not_delay_every_observation(monkeypatch, advertised):
    async def run():
        s = Session(Config(provider="fake"), ws=FakeWS())
        await s.create(dict(target_app="FixtureApp", capabilities=["ax.elements"] if advertised else []))
        s.media(HEADER.pack(1, 0, 7) + jpeg())
        waits = []
        wait = s.elements.wait_for

        async def expire(*args, **kwargs):
            waits.append(kwargs.get("wait_first", False))
            return await wait(*args, timeout=0, **kwargs)

        monkeypatch.setattr(s.elements, "wait_for", expire)
        try:
            for _ in range(2):
                assert (await s.call("observe"))["elements"] == []
            assert waits == [advertised, False]
        finally:
            await s.close()

    asyncio.run(run())
