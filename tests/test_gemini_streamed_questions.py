"""Gemini questions and their choices stay together across parts and SSE events."""

import asyncio
import json

import httpx
import pytest
from test_brain import make
from test_gemini_providers import mock_http

from freefall.providers.gemini_computer_use import GeminiComputerUseProvider


def _cu_event(*parts, final=False):
    candidate = {"content": {"parts": parts}}
    if final:
        candidate["finishReason"] = "STOP"
    event = {"candidates": [candidate]}
    return f"data: {json.dumps(event)}\n\n".encode()


@pytest.mark.parametrize(
    "chunks",
    [
        ["Ready.\nWhich report?"],
        ["Ready.\nWhich re", "port?"],
        ["Ready.\n", "Which report?"],
        ["Rea", "", "dy.\r", "\n\nWhich re", None, "port?\n"],
        ["Ready.\n  \nWhich report?\n\n"],
    ],
)
def test_computer_use_speaks_the_whole_question_across_chunks(chunks):
    body = b"".join(_cu_event({"text": text}) for text in chunks) + _cu_event(final=True)

    async def read():
        provider = GeminiComputerUseProvider(api_key="fixture")
        return [chunk async for chunk in provider.stream([])]

    with mock_http(lambda _: httpx.Response(200, content=body)):
        assert asyncio.run(read()) == ['say "Ready. Which report?"\n']


def test_computer_use_flushes_speech_before_the_tool_and_keeps_text_after_it_separate():
    received = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _cu_event({"text": "Ready.\nLook"}, {"text": "ignored", "thought": True})
            assert received == []
            yield _cu_event(
                {"text": "ing up"},
                {"functionCall": {"name": "wait", "args": {"seconds": 0.25}}},
                {"text": "Found it."},
            )
            assert received == ['say "Ready. Looking up"\n', "wait 250\n"]
            yield _cu_event(final=True)

    async def read():
        provider = GeminiComputerUseProvider(api_key="fixture")
        async for chunk in provider.stream([]):
            received.append(chunk)

    with mock_http(lambda _: httpx.Response(200, stream=Stream())):
        asyncio.run(read())
    assert received == ['say "Ready. Looking up"\n', "wait 250\n", 'say "Found it."\n']


@pytest.mark.parametrize("in_one_event", [True, False])
def test_question_does_not_depend_on_where_the_provider_splits_the_text(in_one_event):
    text = "Ready.\nWhich report?"
    expected = ['say "Ready. Which report?"\n']

    async def read():
        provider = GeminiComputerUseProvider(api_key="fixture")
        return [chunk async for chunk in provider.stream([])]

    for i in range(len(text) + 1):
        left, right = {"text": text[:i]}, {"text": text[i:]}
        if in_one_event:
            body = _cu_event(left, right, final=True)
        else:
            body = _cu_event(left) + _cu_event(right, final=True)
        with mock_http(lambda _, body=body: httpx.Response(200, content=body)):
            assert asyncio.run(read()) == expected, (in_one_event, i)


@pytest.mark.parametrize(
    ("parts", "question"),
    [
        (["Which report should I open?\n- January\n- February"], "Which report should I open? - January - February"),
        (["Which one?\n1. Jan", "uary\n2. February\n"], "Which one? 1. January 2. February"),
    ],
)
def test_planner_presents_the_question_and_its_choices_once(parts, question):
    body = b"".join(_cu_event({"text": part}) for part in parts) + _cu_event(final=True)
    brain, _, backend, _ = make("")
    brain.provider = GeminiComputerUseProvider(api_key="fixture")
    try:
        with mock_http(lambda _: httpx.Response(200, content=body)):
            result = asyncio.run(brain.run("Open a report"))
    finally:
        brain.tasks.close()

    assert (result.status, result.summary, result.turns) == ("asked", question, 1)
    assert brain.said == [question]
    assert not backend.posted
