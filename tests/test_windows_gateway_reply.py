"""Windows live gateway tests use fake frame receipts, no microphone, user input or remote services."""

import asyncio
import base64
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

from freefall.live.seed_realtime import SeedRealtimeBackend
from freefall.server.dispatch import _refresh_windows_mapping


def test_voice_output_is_text_only_and_waits_for_audio_end():
    async def run():
        b = SeedRealtimeBackend(api_key="placeholder")
        b.connect = AsyncMock()
        b._send = AsyncMock()
        b.close = AsyncMock()
        pcm = bytes([0, 1, 2, 3])
        b._receive = AsyncMock(
            side_effect=[
                {"type": "response.created"},
                {"type": "response.output_audio.delta", "delta": base64.b64encode(pcm).decode()},
                {"type": "response.output_audio.done"},
            ]
        )
        assert await b.render_reply("计算器已清零。") == pcm
        assert [c.args[0] for c in b._send.await_args_list] == [
            {"type": "input_audio_mute.commit"},
            {"type": "speech_text_buffer.commit", "text": "计算器已清零。"},
        ]
        b.close.assert_awaited_once()

    asyncio.run(run())


def test_expired_mapping_requires_a_complete_identical_image():
    original = NS(seq=1, jpeg=b"same", width=600, height=400, meta={"display": 1})
    latest = NS(seq=30, jpeg=b"same", width=600, height=400, meta={"display": 1}, t=5)
    s = NS(
        mapping_floor=15,
        ring=NS(newest=lambda: latest),
        desktop=Mock(),
        clock=NS(now=lambda: 5.2),
        frame_hold=lambda f: None,
    )
    item = {"seq": 1, "frame_seq": 1}
    assert _refresh_windows_mapping(s, original, item)
    assert item == {"seq": 30, "frame_seq": 30}
    for diff in ({"jpeg": b"changed"}, {"meta": {"display": 2}}, {"t": 0}, {"seq": 13}, {"width": 300}):
        s.ring.newest = lambda diff=diff: NS(**{**vars(latest), **diff})
        item = {"seq": 1, "frame_seq": 1}
        assert not _refresh_windows_mapping(s, original, item)
        assert item["frame_seq"] == 1
