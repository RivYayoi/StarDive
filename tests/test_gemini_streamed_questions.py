"""A text part can cross a spoken line boundary, independently of an SSE event."""

import asyncio
import json

import httpx
import pytest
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
def test_computer_use_speaks_complete_lines_across_chunks(chunks):
    body = b"".join(_cu_event({"text": text}) for text in chunks) + _cu_event(final=True)

    async def read():
        provider = GeminiComputerUseProvider(api_key="fixture")
        return [chunk async for chunk in provider.stream([])]

    with mock_http(lambda _: httpx.Response(200, content=body)):
        assert asyncio.run(read()) == ['say "Ready."\n', 'say "Which report?"\n']


def test_computer_use_emits_a_complete_line_immediately_and_flushes_before_tools():
    received = []

    class Stream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield _cu_event({"text": "Ready.\nLook"}, {"text": "ignored", "thought": True})
            assert received == ['say "Ready."\n']
            yield _cu_event(
                {"text": "ing up"},
                {"functionCall": {"name": "wait", "args": {"seconds": 0.25}}},
                {"text": "Found it."},
                final=True,
            )

    async def read():
        provider = GeminiComputerUseProvider(api_key="fixture")
        async for chunk in provider.stream([]):
            received.append(chunk)

    with mock_http(lambda _: httpx.Response(200, stream=Stream())):
        asyncio.run(read())
    assert received == ['say "Ready."\n', 'say "Looking up"\n', "wait 250\n", 'say "Found it."\n']


@pytest.mark.parametrize("in_one_event", [True, False])
def test_question_does_not_depend_on_where_the_provider_splits_the_text(in_one_event):
    text = "Ready.\nWhich report?"
    expected = ['say "Ready."\n', 'say "Which report?"\n']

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
