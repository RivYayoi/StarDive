"""Offline caption recognition and local speech onset. No screen or mic access."""

import io
import struct

import pytest
from PIL import Image, ImageDraw

from freefall.audio.vad import EnergyVAD
from freefall.server import windows_caption
from freefall.types import Frame


def caption(dark=False, group=True, cross=True):
    bg, fg = ("black", "white") if dark else ("white", "black")
    image = Image.new("RGB", (320, 120), bg)
    draw = ImageDraw.Draw(image)
    if group:
        draw.line((195, 20, 205, 20), fill=fg)
        draw.rectangle((235, 15, 245, 25), outline=fg)
    if cross:
        draw.line((275, 15, 285, 25), fill=fg)
        draw.line((275, 25, 285, 15), fill=fg)
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=90)
    return Frame(buf.getvalue(), 320, 120, 1)


@pytest.mark.parametrize("dark", [False, True])
def test_caption_landmarks_require_neighbors_and_new_frame_evidence(dark):
    pytest.importorskip("numpy")
    frame = caption(dark)
    points = windows_caption.landmarks(frame)
    assert points == [(280, 20)]
    assert "(877, 171)" in windows_caption.hint(points, frame, "norm1000")
    assert not windows_caption.landmarks(caption(dark, group=False))
    review = windows_caption.review
    assert review(frame, frame, points[0]) == "still_visible"
    assert review(frame, caption(dark, cross=False), points[0]) == "unverified"
    cleared = caption(dark, group=False, cross=False)
    assert review(frame, cleared, points[0]) == "changed"
    cleared.meta["display"] = 2
    assert review(frame, cleared, points[0]) == "unverified"


@pytest.mark.parametrize("group, expected", [(True, "unverified"), (False, "changed")])
def test_caption_review_opens_the_new_capture_once(monkeypatch, group, expected):
    pytest.importorskip("numpy")
    before = caption()
    after = caption(group=group, cross=False)
    opened = []
    original = Image.open

    def record(stream):
        opened.append("after" if stream.getvalue() == after.jpeg else "before")
        return original(stream)

    monkeypatch.setattr(Image, "open", record)
    assert windows_caption.review(before, after, (280, 20)) == expected
    assert sorted(opened) == ["after", "before"]


def test_quiet_onset_guard_preserves_clear_short_speech_and_preroll():
    def feed(vad, *levels):
        pcm = [struct.pack("<h", level) * 960 for level in levels]
        return [ev.kind for block in pcm for ev in vad.feed(block, emit_speech=False)]

    vad = EnergyVAD(rate=24000, guard_quiet_onsets=True)
    assert feed(vad, 220, 220, 220, 220, 3000, 220, 220) == []
    assert feed(vad, 450, 390) == ["start"]
    assert len(vad.utterance()) == 9 * 960 * 2
    assert feed(EnergyVAD(rate=24000, guard_quiet_onsets=True), 2500, 2200, 1800) == ["start"]
    assert feed(EnergyVAD(rate=24000), 220, 220, 220) == ["start"]
