"""Validate WAV and resampling rates before chunking or converting audio."""

import asyncio
import struct

import pytest

from freefall.audio.sources import read_wav, resample, wav_chunks


def wav_bytes(rate: int) -> bytes:
    # wave.Wave_write rejects zero, so assemble the 16-bit mono header directly.
    data = b"\x00\x01" * 100
    fmt = struct.pack("<HHIIHH", 1, 1, rate, rate * 2, 2, 16)
    body = b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(data)) + data
    return b"RIFF" + struct.pack("<I", len(body)) + body


def test_a_wav_that_declares_zero_hz_is_refused_by_name(tmp_path):
    path = tmp_path / "zero-rate.wav"
    path.write_bytes(wav_bytes(0))
    with pytest.raises(ValueError, match="sample rate must be positive"):
        read_wav(path)


def test_a_zero_rate_wav_does_not_reach_the_chunk_step(tmp_path):
    path = tmp_path / "zero-rate.wav"
    path.write_bytes(wav_bytes(0))

    async def go():
        return [chunk async for chunk in wav_chunks(path, realtime=False)]

    with pytest.raises(ValueError, match="sample rate must be positive"):
        asyncio.run(go())


def test_a_normal_wav_still_reads_and_chunks(tmp_path):
    path = tmp_path / "ok.wav"
    path.write_bytes(wav_bytes(24000))

    async def go():
        return [chunk async for chunk in wav_chunks(path, realtime=False)]

    pcm, rate = read_wav(path)
    assert rate == 24000
    assert pcm == b"\x00\x01" * 100
    assert asyncio.run(go()) == [(pcm, 24000)]


@pytest.mark.parametrize(("src", "dst"), [(0, 16_000), (16_000, 0), (0, 0), (-1, 16_000), (16_000, -1)])
def test_resample_rejects_nonpositive_rates(src, dst):
    with pytest.raises(ValueError, match="sample rates must be positive"):
        resample(b"\x00\x01", src, dst)
