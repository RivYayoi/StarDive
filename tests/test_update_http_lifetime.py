"""Keep references alive so a garbage collection cannot mask an unclosed update response."""

import hashlib
import http.client
from io import BytesIO
from types import SimpleNamespace

import pytest

from freefall import update


def responses(monkeypatch, packets):
    replies = []
    wire = iter(packets)

    class Client(http.client.HTTPConnection):
        def connect(self):
            stream = BytesIO(next(wire))
            self.sock = SimpleNamespace(makefile=lambda _: stream, sendall=lambda _: None, close=lambda: None)

        def getresponse(self):
            reply = super().getresponse()
            replies.append(reply)
            return reply

    monkeypatch.setattr(http.client, "HTTPConnection", Client)
    return replies


@pytest.mark.parametrize("protocol", [b"HTTP/1.0", b"HTTP/1.1"])
@pytest.mark.parametrize("status", [b"404 Missing", b"302 Found", b"200 OK"])
def test_fetch_releases_unread_response(monkeypatch, protocol, status):
    headers = b"Connection: close\r\n" if protocol == b"HTTP/1.1" else b""
    if status.startswith(b"302"):
        headers += b"Location: /next\r\n"
    wire = protocol + b" " + status + b"\r\n" + headers + b"Content-Length: 70000\r\n\r\n" + b"x" * 70000
    replies = responses(monkeypatch, [wire, b"HTTP/1.0 200 OK\r\nContent-Length: 2\r\n\r\nok"])
    feed = update.Feed.loopback("http://127.0.0.1:1")
    if status.startswith(b"302"):
        assert update.fetch(feed, feed.releases_api, 10) == b"ok"
    else:
        with pytest.raises(update.UpdateError, match="HTTP 404" if status.startswith(b"404") else "larger"):
            update.fetch(feed, feed.releases_api, 10)
    assert replies[0].will_close
    assert all(reply.isclosed() for reply in replies)


@pytest.mark.parametrize("status", [b"416 Range", b"206 Partial", b"200 OK"])
def test_download_releases_rejected_response(monkeypatch, tmp_path, status):
    feed = update.Feed.loopback("http://127.0.0.1:1")
    asset = update.Asset("macos-arm64", "sample.dmg", hashlib.sha256(b"data").hexdigest(), 4)
    manifest = update.Manifest("0.2.0", "v0.2.0", "", "", {asset.platform: asset})
    found = update.Found(manifest, asset, "")
    update._part_path(tmp_path, asset).write_bytes(b"da")
    replies = responses(
        monkeypatch,
        [
            b"HTTP/1.0 " + status + b"\r\nContent-Length: 5\r\n\r\nlarge",
            b"HTTP/1.0 200 OK\r\nContent-Length: 4\r\n\r\ndata",
        ],
    )
    if status.startswith(b"200"):
        with pytest.raises(update.UpdateError, match="larger"):
            update._download_from_feed(feed, found, "0.1.0", tmp_path, 1, None)
        assert len(replies) == 1
    else:
        update._download_from_feed(feed, found, "0.1.0", tmp_path, 1, None)
        assert (tmp_path / asset.name).read_bytes() == b"data"
        assert len(replies) == 2
    assert all(reply.isclosed() for reply in replies)
