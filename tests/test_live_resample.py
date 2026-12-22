"""Changing the rate needs a whole sample. The same-rate path passes bytes through."""

import pytest

from freefall.live.base import resample_pcm16


@pytest.mark.parametrize(("src", "dst"), [(24_000, 16_000), (16_000, 24_000)])
def test_resampling_needs_a_complete_pcm16_sample(src, dst):
    assert resample_pcm16(b"", src, dst) == b""
    assert resample_pcm16(b"\x01", src, dst) == b""


@pytest.mark.parametrize(("src", "dst"), [(24_000, 16_000), (16_000, 24_000)])
def test_resampling_ignores_only_the_incomplete_tail(src, dst):
    pcm = b"\x00\x80\xff\x7f"
    complete = resample_pcm16(pcm, src, dst)
    assert complete and len(complete) % 2 == 0
    assert resample_pcm16(pcm + b"\x01", src, dst) == complete


@pytest.mark.parametrize("chunk", [b"\x01", b"\x01\x00\x02"])
def test_same_rate_passes_through_even_a_partial_sample(chunk):
    assert resample_pcm16(chunk, 24_000, 24_000) == chunk
