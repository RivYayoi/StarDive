import pytest

from freefall.audio.vad import EnergyVAD

SPEECH = b"\x00\x20" * 10


def test_partial_sample_cannot_shift_the_rest_of_the_utterance():
    vad = EnergyVAD(rate=1000, start_ms=10)
    vad.feed(SPEECH)
    with pytest.raises(ValueError, match="whole samples"):
        vad.feed(SPEECH + b"x")
    (end,) = vad.flush()
    assert end.pcm == SPEECH and end.t == 0.01


def test_limit_reached_by_preroll_needs_no_extra_callback():
    vad = EnergyVAD(rate=1000, start_ms=20, max_utterance_s=0.02)
    assert not vad.feed(SPEECH)
    start, end = vad.feed(SPEECH)
    assert (start.kind, end.kind) == ("start", "end")
    assert start.t == end.t == 0.02
    assert end.pcm == SPEECH * 2
    assert not vad.flush()
    assert not vad.feed(SPEECH)


@pytest.mark.parametrize("emit", [True, False])
def test_endpoint_payload_with_and_without_partial(emit):
    vad = EnergyVAD(rate=1000, start_ms=10, hangover_ms=10)
    vad.feed(SPEECH)
    events = vad.feed(bytes(20), emit_speech=emit)
    assert events[-1].pcm == SPEECH + bytes(20)
    if emit:
        assert events[0].pcm is events[-1].pcm
    else:
        assert [event.kind for event in events] == ["end"]


def test_partial_sample_before_start_leaves_the_pre_roll_and_clock_alone():
    vad = EnergyVAD(rate=1000, start_ms=20)
    assert not vad.feed(SPEECH)
    with pytest.raises(ValueError, match="whole samples"):
        vad.feed(b"x")
    (start,) = vad.feed(SPEECH)
    assert start.kind == "start" and start.t == 0.02
    assert vad.utterance() == SPEECH * 2


def test_pause_complete_reuses_the_final_speech_snapshot():
    vad = EnergyVAD(rate=1000, start_ms=10, hangover_ms=100)
    vad.feed(SPEECH)
    speech, end = vad.feed(bytes(2), pause_complete=True)
    assert (speech.kind, end.kind) == ("speech", "end")
    assert speech.pcm is end.pcm
    assert end.pcm == SPEECH + bytes(2)
    assert not vad.flush()


@pytest.mark.parametrize("before_ms", [70, 80])
def test_flushed_audio_cannot_open_and_end_the_next_utterance(before_ms):
    vad = EnergyVAD(rate=1000, start_ms=80, max_utterance_s=0.1)
    vad.feed(b"\x00\x20" * before_ms)
    vad.flush()
    # Together the old and new chunks reach the limit. The new one alone is too short to start.
    assert not vad.feed(b"\x00\x10" * (100 - before_ms))
    assert not vad.flush()
