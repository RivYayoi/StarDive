"""The retired catalog points to whoami. Redirects must preserve account and model status."""

import io
import json
from contextlib import redirect_stderr, redirect_stdout

import pytest

from freefall import cli, raixis_auth


@pytest.mark.parametrize("encoding, expected", [("cp1252", r"\u6a21\u578b"), ("utf-8", "模型")])
def test_redirected_whoami_text_and_json(monkeypatch, encoding, expected):
    account = {"display_name": "测试", "default_model": "模型"}
    monkeypatch.setattr(raixis_auth, "fetch_account", lambda: account)
    buf = io.BytesIO()
    with io.TextIOWrapper(buf, encoding=encoding, write_through=True) as stream, redirect_stdout(stream):
        assert cli.main(["whoami"]) == 0
        assert f"Default model: {expected}" in buf.getvalue().decode(encoding)
        buf.seek(0)
        buf.truncate()
        assert cli.main(["whoami", "--json"]) == 0
        assert json.loads(buf.getvalue().decode(encoding)) == {**account, "ok": True, "authenticated": True}


def test_redirected_whoami_failure_stays_a_sign_in_error(monkeypatch):
    def unavailable():
        raise raixis_auth.RaixisAuthError("未登录")

    monkeypatch.setattr(raixis_auth, "fetch_account", unavailable)
    buf = io.BytesIO()
    with io.TextIOWrapper(buf, encoding="cp1252", write_through=True) as stream, redirect_stderr(stream):
        assert cli.main(["whoami"]) == 3
        assert r"error: \u672a\u767b\u5f55" in buf.getvalue().decode("cp1252")
