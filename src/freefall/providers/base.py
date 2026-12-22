"""Provider contract shared by every model adapter.

A provider streams plain text. The brain parses complete command lines out of
that text while the model is still writing, so adapters must yield text
deltas as soon as they arrive and never buffer the whole reply.

Adapter conventions (all providers, including the OpenAI ones):

- Module exposes `create(model: str, config) -> Provider`. `config` is an
  `freefall.config.Config`; use `config.api_key(vendor)` and
  `config.base_url(vendor)` instead of reading env vars directly.
- Set `self.timing` (a `StreamTiming`) at the start of every `stream()` call so
  the brain can split transport time from inference time. Optional: the brain
  falls back to first-token time if it is missing.
- Use httpx directly. No vendor SDKs.
- Never log or raise with the API key in the message.
- An adapter that can see the same text twice (a retried turn, a reconnect
  that resends, a tool call delivered again) yields `Delta`s: text with its
  position in the reply and the attempt it belongs to. The brain then runs
  each line once (`brain/stream_guard.py`). Plain `str` deltas are taken as
  they come.
"""

from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass, field
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import AsyncIterator, Protocol, Sequence, runtime_checkable

from ..types import Frame, Message, ToolSpec

__all__ = [
    "Frame",
    "Message",
    "ToolSpec",
    "Provider",
    "StreamTiming",
    "ProviderError",
    "Delta",
    "coordinate_frame",
    "label_views",
]


def coordinate_frame(images: Sequence[Frame]) -> Frame:
    """The newest input screen supplies dimensions, even with read-only images after it."""
    return next((f for f in reversed(images) if f.meta.get("ordinal") == 1), images[-1])


def label_views(images: Sequence[Frame], parts: list[dict], **text_fields) -> list[dict]:
    """Put the approved screen number next to its image, never in its pixels.

    Attachment order alone cannot identify a sparse subset of a large desktop.
    Only numeric positions from the negotiated display list can reach captions.
    """
    if len(images) < 2 or not any("ordinal" in f.meta for f in images):
        return parts
    target = coordinate_frame(images)
    result = []
    for frame, part in zip(images, parts, strict=True):
        n = frame.meta.get("ordinal")
        if type(n) is int and 1 <= n <= 64:
            role = "input" if frame is target and n == 1 else "history" if n == 1 else "read-only"
            result.append(dict(text=f"Screen {n} ({role})", **text_fields))
        elif "overview" in frame.meta:
            result.append(dict(text="Numbered overview (read-only)", **text_fields))
        result.append(part)
    return result


class Delta(str):
    """A text delta that says where it belongs: `offset` is its position in
    the reply's text for this `attempt`. A provider that starts the reply over
    (a retried turn, a reconnect that resends) counts `attempt` up and starts
    again at offset 0. The text is the str itself."""

    offset: int
    attempt: int

    def __new__(cls, text: str, offset: int, attempt: int = 0) -> Delta:
        d = super().__new__(cls, text)
        d.offset = offset
        d.attempt = attempt
        return d


class ProviderError(RuntimeError):
    """Raised for HTTP or protocol errors. The message is scrubbed of
    configured keys and token shapes (`freefall.redact`) as a backstop;
    adapters should still never put a key in it."""

    def __init__(
        self,
        *args: object,
        status: int | None = None,
        retry_after: float | None = None,
        vendor: str | None = None,
    ) -> None:
        from ..redact import redact

        super().__init__(*(redact(a) if isinstance(a, str) else a for a in args))
        # The HTTP status of the reply that failed, and its Retry-After in
        # seconds, when there was one (blip_delay and next_step read them).
        self.status = status
        self.retry_after = retry_after
        self.vendor = vendor
        # None for ordinary HTTP or legacy adapter errors. In-band error
        # messages may quote an unrelated HTTP status.
        self.stream_output: bool | None = None

    @classmethod
    def from_stream(cls, message: str, code: object, *, received: bool) -> ProviderError:
        error = cls(message, status=None if received else stream_status(code))
        error.stream_output = received
        return error


class UpstreamAuthError(ProviderError):
    """The gateway's own provider login failed, not the desktop user's session."""


# A model blip: the server was busy or failed, or the connection did. Planning
# the same turn once more usually works (fix for "a single network error ends
# the task"). Anything else (a refused key, a bad request, a missing model) is
# not retried.
BLIP_STATUS = frozenset({429, 500, 502, 503, 504})
BLIP_WAIT_S = 1.0
BLIP_MAX_WAIT_S = 5.0
_HTTP_STATUS = re.compile(r"\bHTTP (\d{3})\b")


def stream_status(code: object) -> int | None:
    """Only explicitly numbered busy server errors, never a rate limit inside HTTP 200."""
    return code if type(code) is int and code >= 500 and (code in BLIP_STATUS or code == 529) else None


def parse_retry_after(value: str | None) -> float | None:
    """Retry-After in seconds, accepting a delay or an HTTP date."""
    raw = (value or "").strip()
    try:
        s = float(raw)
    except ValueError:
        try:
            date = parsedate_to_datetime(raw)
            # Obsolete asctime HTTP dates have no explicit zone, but mean UTC.
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0.0, date.timestamp() - time.time())
        except (ValueError, OverflowError, OSError):
            return None
    return s if s >= 0 and math.isfinite(s) else None


def _chain(exc: BaseException):
    seen: set[int] = set()
    e: BaseException | None = exc
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        yield e
        e = e.__cause__ or e.__context__


def _request_refusal(exc: BaseException) -> ProviderError | None:
    """Identify the current HTTP refusal, looking through adapter wrappers."""
    for e in _chain(exc):
        if isinstance(e, ProviderError):
            if e.status is not None:
                return e if e.status in (401, 403) else None
            if e.stream_output is not None:
                break  # An in-stream error is not an HTTP refusal.
            # Older adapters supplied only this prefix. A quoted status in
            # a parser error does not describe the current request.
            if m := re.match(r"HTTP ([0-9]{3}) from \S+(?:: |$)", str(e)):
                return e if m[1] in ("401", "403") else None
        elif _network(e):
            break
    return None


def _status(e: BaseException) -> int | None:
    status = getattr(e, "status", None) if isinstance(e, ProviderError) else None
    if status is None and isinstance(e, ProviderError) and e.stream_output is None:
        m = _HTTP_STATUS.search(str(e))  # adapters that raise "HTTP 503 from host: ..."
        status = int(m.group(1)) if m else None
    return status


def _busy(e: BaseException) -> bool:
    # 529 is also used for overload. Require a real status for this new case.
    return _status(e) in BLIP_STATUS or (isinstance(e, ProviderError) and e.status == 529)


def _network(e: BaseException) -> bool:
    # Timeouts (connect, read, write, pool), a refused or failed connection,
    # and a stream the server dropped part way. Imported here: the safety
    # gate imports this module, and the parity fixture generators import the
    # gate with the standard library only.
    import httpx

    return isinstance(e, (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError))


def blip_delay(exc: BaseException) -> float | None:
    """Seconds to wait before planning the turn once more, or None when the
    failure is not a blip. Retry-After is honoured up to BLIP_MAX_WAIT_S."""
    refusal = _request_refusal(exc)
    for e in _chain(exc):
        if e is refusal or isinstance(e, UpstreamAuthError):
            return None  # An earlier network failure does not undo a refusal.
        if _busy(e):
            wait = getattr(e, "retry_after", None)
            return min(BLIP_MAX_WAIT_S, wait) if wait is not None else BLIP_WAIT_S
        if _network(e):
            return BLIP_WAIT_S
    return None


def next_step(exc: BaseException) -> str | None:
    """What the user can do about a failed model call, in one sentence."""
    for e in _chain(exc):
        if isinstance(e, UpstreamAuthError):
            return None
        status = _status(e)
        if status in (401, 403):
            if (
                getattr(e, "vendor", None) == "raixis"
                or "stardive login" in str(e)
                or "seeddive login" in str(e)
                or "锐识" in str(e)
            ):
                return None
            return "Re-enter the key in Settings > Models (or check the key variable for the command line)."
        if status == 402:
            return None
        if status == 429:
            return "Wait a minute or pick another model."
        if _busy(e):
            return "Try again in a minute or pick another model."
        if _network(e):
            if _local_refusal(exc):
                return (
                    "Start your local model server (for Ollama: open the Ollama app or run `ollama serve`), "
                    "then try again."
                )
            return "Check your connection or proxy, then try again."
    return None


def _local_refusal(exc: BaseException) -> bool:
    import httpx

    from ..config import _is_loopback

    local = False
    for e in _chain(exc):
        if isinstance(e, httpx.ConnectError):
            try:
                if local or not _is_loopback(e.request.url.host):
                    return False
            except RuntimeError:  # No request to identify the server.
                return False
            if e.__cause__ is None:
                return str(e) in ("All connection attempts failed", "Connection refused", "refused")
            local = True
        elif isinstance(e, httpx.RequestError) or _status(e) is not None:
            return False
        # Follow only explicit causes, not a previous request in __context__.
        # AnyIO can group several failed addresses for one server.
        if e.__cause__ is None:
            reasons = e.exceptions if isinstance(e, BaseExceptionGroup) else (e,)
            return local and all(isinstance(reason, ConnectionRefusedError) for reason in reasons)
    return False


def unreadable_reply(exc: BaseException) -> bool:
    """The model server ended the stream because it could not parse the
    model's own reply (public #1060): Ollama runs its Qwen tool-call parser
    over every reply, even with no tools sent, and a line that looks like
    `<tool_call>` XML ends the stream with an error event such as "XML syntax
    error on line 3: unexpected EOF" ("qwen tool call parsing failed" in its
    log). The request itself was fine, so planning the turn once more can
    work. Any other provider error is not this."""
    if not isinstance(exc, ProviderError) or exc.stream_output:
        return False
    if _request_refusal(exc) is not None:
        return False  # The request was refused, even if the message quotes a parser error.
    text = str(exc).lower()
    return "xml syntax error" in text or "tool call parsing failed" in text


@dataclass
class StreamTiming:
    """Marks for one streamed request, on SessionClock's clock (time.perf_counter seconds)."""

    request_start: float = field(default_factory=time.perf_counter)
    headers_at: float | None = None  # response headers received (transport done)
    first_token_at: float | None = None  # first non-empty text delta
    done_at: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    # The reply stopped at the output token limit (max_tokens): its last
    # line may be cut in the middle, so the loop does not run it.
    truncated: bool = False

    def mark_headers(self) -> None:
        if self.headers_at is None:
            self.headers_at = time.perf_counter()

    def mark_token(self) -> None:
        if self.first_token_at is None:
            self.first_token_at = time.perf_counter()

    def mark_done(self) -> None:
        self.done_at = time.perf_counter()


@runtime_checkable
class Provider(Protocol):
    name: str  # "openai:gpt-6.1-terra"
    supports_images: bool
    supports_audio_in: bool

    def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[ToolSpec] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        """Yield text deltas. Implemented as `async def ... yield`."""
        ...
