"""Offline host recognition for instant open. No service or client is started."""

import pytest

from freefall import instant
from freefall.commands import Command, parse_line, quote
from freefall.open_links import instant_link
from freefall.safety.gate import SafetyGate
from brain_host import as_brain_host


@pytest.mark.parametrize(
    "request_text, address",
    [
        ("open Bücher.example.org", "https://xn--bcher-kva.example.org"),
        ("open faß.example.org/Title?x=1#top", "https://xn--fa-hia.example.org/Title?x=1#top"),
        ("open Cafe\u0301.example.org:8443.", "https://xn--caf-dma.example.org:8443"),
        ("打开示例.example.org", "https://xn--fsq092h.example.org"),
    ],
)
def test_only_the_host_is_converted(request_text, address, monkeypatch):
    as_brain_host(monkeypatch, "macos")
    lines = instant.plan(instant.match(request_text), 640, 400)
    assert lines == ["open " + quote(address)]
    cmd = parse_line(lines[0])
    assert isinstance(cmd, Command)
    assert SafetyGate(platform="macos").needs_risk_check(cmd)


@pytest.mark.parametrize(
    "name",
    [
        "预算.zip",
        "剪辑.mov",
        "项目.py",
        "项目.rs",
        "草图.ai",
        "Notes.app",
        "Bücher.app",
        "com.example.Bücher",
        "Bücher.local",
        "~/Bücher.example.org",
        "localhost",
        "127.0.0.1:8080",
        "[::1]:8080",
    ],
)
def test_files_apps_and_loopback_keep_their_previous_route(name):
    assert instant_link(name) is None


@pytest.mark.parametrize("suffix", [":", ":/notes", ":0", ":65536"])
def test_invalid_port_stays_visible_to_the_parser(suffix):
    with pytest.raises(instant.InstantError, match="open_invalid_url"):
        instant.plan(instant.match("open Bücher.example.org" + suffix), 640, 400)


def test_loopback_scheme_still_requires_an_explicit_url():
    with pytest.raises(instant.InstantError, match="open_scheme_refused"):
        instant.plan(instant.match("open localhost:3000"), 640, 400)
    assert instant_link("http://localhost:3000") == "http://localhost:3000"
