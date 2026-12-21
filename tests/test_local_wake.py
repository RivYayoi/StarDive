import struct

from freefall.live.local_wake import WakeBuffer


def packet(level):
    return struct.pack("<h", level) * 480


def test_idle_is_bounded_and_preserves_soft_first_syllable():
    gate = WakeBuffer()
    for _ in range(3000):
        assert gate.feed(packet(1)) is None
    assert gate.feed(packet(30)) is None
    assert gate.feed(packet(40)) is None
    assert gate.feed(packet(1100)) is None
    assert gate.feed(packet(1800)) is None
    result = gate.feed(packet(2400))
    assert len(result) == 25 * 960
    assert result.endswith(b"".join(packet(n) for n in (30, 40, 1100, 1800, 2400)))


def test_impulse_is_not_a_request_and_reset_forgets_audio():
    gate = WakeBuffer()
    for n in [0, 8000, 0, 0, 0, 0, 40]:
        assert gate.feed(packet(n)) is None
    gate.reset()
    for n in [500, 1000]:
        assert gate.feed(packet(n)) is None
    assert gate.feed(packet(1500)) == packet(500) + packet(1000) + packet(1500)


def test_trim_only_digital_silence_before_pre_roll():
    gate = WakeBuffer()
    for n in [0] * 30 + [1, 0, 0, 600, 900]:
        assert gate.feed(packet(n)) is None
    lead = gate.feed(packet(1500))
    assert lead == b"".join(packet(n) for n in (0, 0, 0, 1, 0, 0, 600, 900, 1500))


def test_short_capture_queue_does_not_pin_cloud_connection():
    from types import SimpleNamespace
    from freefall.live.seed_agent import SeedRealtimeAgent

    agent = SimpleNamespace(
        _last_activity=-100,
        _pending_bytes=1920,
        s=SimpleNamespace(turn_busy=lambda: False, clock=SimpleNamespace(now=lambda: 100)),
        _tool_tasks={},
        playing_until=0,
        backend=SimpleNamespace(reply_pending=False),
        audio_q=SimpleNamespace(empty=lambda: False),
    )
    assert SeedRealtimeAgent._can_sleep(agent)
    agent.backend.reply_pending = True
    assert not SeedRealtimeAgent._can_sleep(agent)
    agent.backend.reply_pending = False
    agent._tool_tasks["call"] = True
    assert not SeedRealtimeAgent._can_sleep(agent)


def test_context_fallback_is_scoped_and_never_replays_to_warm_provider():
    from freefall.live.local_wake import VoiceContext

    ctx = VoiceContext()
    assert ctx.restore("account-a", False) == ""
    ctx.remember("user", "蓝色风筝")
    ctx.remember("assistant", "好的")
    assert not ctx.restore("account-a", True)
    assert "蓝色风筝" in ctx.restore("account-a", False)
    assert not ctx.restore("account-b", False)
    assert not ctx.restore("account-a", False)


def test_steady_background_cannot_hold_open_the_cloud_stream():
    gate = WakeBuffer()
    for _ in range(100):
        active = gate.audible(packet(1000))
    assert not active
    assert gate.audible(packet(8000))
