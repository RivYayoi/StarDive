"""Push-to-talk fallback belongs to the completed recording, even if another press has started."""

import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from freefall.audio.local_speech import LocalSpeechError
from freefall.audio.stt import AudioTooLong, MissingSTTKey, SpeechOff
from freefall.config import Config
from freefall.server.session import HEADER, Session

SPEECH = b"\x00\x10\x00\xf0" * 80
FIRST = "first.press-1_:"
NEXT = "n" * 128


@asynccontextmanager
async def connected(enabled=True):
    events = []

    async def send(raw):
        message = json.loads(raw)
        events.append((message["type"], message["data"]))

    s = Session(
        Config(provider="fake", decider="local", app_notes=False, stt_early="off"), ws=SimpleNamespace(send=send)
    )
    s.transcribe = AsyncMock(side_effect=OSError("speech unavailable"))
    s.start = AsyncMock()
    try:
        await s.create({"capabilities": ["audio.fallback_id"] if enabled else []})
        yield s, events
    finally:
        await s.close()


async def end(s, key=None, **data):
    event = {"type": "input.audio.end", "data": data}
    if key is not None:
        event["id"] = key
    await s.receive(json.dumps(event))


def record(s, seq=1):
    s.media(HEADER.pack(2, 0.1, seq) + SPEECH)


@pytest.mark.parametrize("enabled", [False, True])
def test_only_negotiated_audio_fallback_names_the_recording(enabled, capsys):
    async def run():
        async with connected(enabled) as (s, events):
            created = next(data for kind, data in events if kind == "session.created")
            assert created.get("speech_fallback_id") is (True if enabled else None)
            failures = [OSError(), MissingSTTKey("raixis:fixture"), SpeechOff(), LocalSpeechError("not ready")]
            for seq, failure in enumerate(failures, 1):
                key = f"{FIRST}{seq}"
                s.transcribe = AsyncMock(side_effect=failure)
                record(s, seq)
                await end(s, key)
                await s.transcription
                kind, error = events[-1]
                assert kind == "error" and error["code"] == "audio" and error["speech_fallback"] is True
                assert error.get("audio_end_id") == (key if enabled else None)
                assert FIRST not in s.last_error
            s.start.assert_not_awaited()

    asyncio.run(run())
    assert FIRST not in capsys.readouterr().err


@pytest.mark.parametrize("second", ["recording", "busy", "discard", "stop"])
def test_late_failure_cannot_claim_a_new_press(second):
    async def run():
        async with connected() as (s, events):
            started, release = asyncio.Event(), asyncio.Event()

            async def delayed(pcm):
                started.set()
                await release.wait()
                raise OSError("speech unavailable")

            s.transcribe = delayed
            record(s)
            await end(s, FIRST)
            first = s.transcription
            async with asyncio.timeout(3):
                await started.wait()
                record(s, 2)
                if second == "stop":
                    await s.stop(False)
                    assert first.cancelled()
                else:
                    if second != "recording":
                        await end(s, NEXT, discard=second == "discard")
                        if second == "busy":
                            assert events[-1][1]["code"] == "audio_busy"
                    release.set()
                    await first
            errors = [e for kind, e in events if kind == "error"]
            expected = [] if second == "stop" else [FIRST]
            assert [e["audio_end_id"] for e in errors if e.get("speech_fallback")] == expected
            s.transcribe = AsyncMock(side_effect=OSError("speech unavailable"))
            if second != "recording":
                record(s, 3)
            retry = NEXT if second == "recording" else "z"
            await end(s, retry)
            await s.transcription
            assert events[-1][1]["audio_end_id"] == retry
            s.transcribe.assert_awaited_once_with(SPEECH)

    asyncio.run(run())


def test_invalid_end_ids_never_request_untagged_fallback_or_block_recognition():
    async def run():
        async with connected() as (s, events):
            for key in (None, "", False, 1, [], {}, "é", "x\n", "a b", "x" * 129):
                record(s)
                await end(s, key)
                await s.transcription
                error = events[-1][1]
                assert error["code"] == "audio"
                assert "speech_fallback" not in error and "audio_end_id" not in error
                s.transcribe = AsyncMock(return_value="help me")
                record(s)
                await end(s, key)
                await s.transcription
                s.start.assert_awaited_once_with("help me", user=True)
                s.start.reset_mock()
                s.transcribe = AsyncMock(side_effect=OSError("speech unavailable"))

    asyncio.run(run())


def test_a_recording_id_does_not_make_other_errors_retryable():
    async def run():
        async with connected() as (s, events):
            await end(s, FIRST)
            assert events[-1][1]["code"] == "audio_empty"
            record(s)
            await end(s, NEXT, discard=True)
            assert not s.audio and s.transcription is None
            s.media(HEADER.pack(2, 0.2, 2) + bytes(len(SPEECH)))
            await end(s, "silence")
            await s.transcription
            s.transcribe.assert_not_awaited()
            s.transcribe = AsyncMock(side_effect=AudioTooLong("fixture", 121, 120))
            record(s, 3)
            await end(s, "limit")
            await s.transcription
            s.transcribe = AsyncMock(return_value="help me")
            s.start = AsyncMock(side_effect=LocalSpeechError("task failed"))
            record(s, 4)
            await end(s, "recognized")
            await s.transcription
            s.start.assert_awaited_once()
            assert all("audio_end_id" not in e and "speech_fallback" not in e for _, e in events)

    asyncio.run(run())


@pytest.mark.parametrize("enabled", [False, True])
def test_escape_acknowledges_only_that_local_stop_before_the_next_recording(enabled):
    async def run():
        async with connected(enabled) as (s, events):
            stop = {
                "type": "computer.input.nack",
                "id": FIRST,
                "data": {"scope": "escape", "cmd_ids": [], "released": []},
            }
            await s.receive(json.dumps(stop))
            assert events[-1][1] == ({"label": "Paused", "nack_id": FIRST} if enabled else {"label": "Paused"})
            record(s)
            # A second stop can discard the start of the new press without changing the label.
            await s.stop()
            assert not s.audio
            assert events[-1] == ("computer.label.updated", {"label": "Paused"})
            paused = [e for _, e in events if e.get("label") == "Paused"]
            assert len(paused) == (2 if enabled else 1)
            record(s, 2)
            await end(s, NEXT)
            await s.transcription
            assert events[-1][1].get("audio_end_id") == (NEXT if enabled else None)

    asyncio.run(run())


def test_only_a_valid_local_escape_can_name_its_pause():
    async def run():
        async with connected() as (s, events):
            for scope, key in [("user-input", NEXT), ("escape", "x\n"), ("escape", ["x"]), ("escape", "x" * 129)]:
                before = len(events)
                data = {"scope": scope, "cmd_ids": [], "released": []}
                await s.receive(json.dumps({"type": "computer.input.nack", "id": key, "data": data}))
                assert len(events) > before
                assert events[-1] == ("computer.label.updated", {"label": "Paused"})

    asyncio.run(run())
