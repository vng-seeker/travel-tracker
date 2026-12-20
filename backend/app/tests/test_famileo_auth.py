import json

import httpx
import pytest

from app.config import settings
from app.services import famileo_publish as fp


def _client(handler):
    return httpx.Client(
        transport=httpx.MockTransport(handler),
        base_url=fp.FAMILEO_BASE,
    )


def test_build_headers_decodes_xsrf():
    with _client(lambda r: httpx.Response(200)) as c:
        c.cookies.set("XSRF-TOKEN", "a%2Bb", domain="www.famileo.com")
        headers = fp.build_headers(c)
        assert headers["X-XSRF-TOKEN"] == "a+b"
        assert headers["Accept"] == "application/json"
        assert headers["X-Requested-With"] == "XMLHttpRequest"


def test_get_pad_id_parses():
    def handler(request):
        assert request.url.path == "/api/user/pad"
        return httpx.Response(200, json={"pads": [{"pad_id": "777", "pad_name": "Famille"}]})

    with _client(handler) as c:
        assert fp.get_pad_id(c) == "777"


def test_get_pad_id_raises_on_401():
    with _client(lambda r: httpx.Response(401, json={"detail": "nope"})) as c:
        with pytest.raises(fp.FamileoError):
            fp.get_pad_id(c)


def _multi_pads():
    return httpx.Response(200, json={"pads": [
        {"pad_id": 95389, "family_code": "ypvht4", "pad_name": "BOUR"},
        {"pad_id": 713004, "family_code": "rwefpr", "pad_name": "Vervaeke"},
    ]})


def test_get_pad_id_selects_configured_family_code(monkeypatch):
    monkeypatch.setattr(settings, "famileo_family_code", "rwefpr")
    monkeypatch.setattr(settings, "famileo_pad_id", "")
    with _client(lambda r: _multi_pads()) as c:
        assert fp.get_pad_id(c) == "713004"


def test_get_pad_id_raises_when_configured_family_absent(monkeypatch):
    monkeypatch.setattr(settings, "famileo_family_code", "zzzzzz")
    monkeypatch.setattr(settings, "famileo_pad_id", "")
    with _client(lambda r: _multi_pads()) as c:
        with pytest.raises(fp.FamileoError):
            fp.get_pad_id(c)


def test_get_pad_id_defaults_to_first_without_config(monkeypatch):
    monkeypatch.setattr(settings, "famileo_family_code", "")
    monkeypatch.setattr(settings, "famileo_pad_id", "")
    with _client(lambda r: _multi_pads()) as c:
        assert fp.get_pad_id(c) == "95389"


def _pad_ok():
    return httpx.Response(200, json={"pads": [{"pad_id": "777"}]})


def test_authenticate_direct_login_sets_session(monkeypatch):
    monkeypatch.setattr(settings, "famileo_email", "u@example.com")
    monkeypatch.setattr(settings, "famileo_password", "secret")

    def handler(request):
        if request.url.path == "/login_check":
            return httpx.Response(302, headers={"set-cookie": "PHPSESSID=abc; path=/"})
        if request.url.path == "/api/user/pad":
            return _pad_ok()
        return httpx.Response(404)

    with _client(handler) as c:
        fp.authenticate(c)  # must not raise
        assert "PHPSESSID" in c.cookies


def test_authenticate_falls_back_when_login_unauthenticated(monkeypatch, tmp_path):
    # Direct login "succeeds" at the cookie level (anonymous PHPSESSID) but the
    # session is NOT authenticated: /api/user/pad is 401 until the fallback
    # session cookie (fromfile) is loaded. The fallback must still be used.
    monkeypatch.setattr(settings, "famileo_email", "u@example.com")
    monkeypatch.setattr(settings, "famileo_password", "secret")
    sess = tmp_path / "s.json"
    sess.write_text(json.dumps([
        {"name": "PHPSESSID", "value": "fromfile", "domain": "www.famileo.com", "path": "/"},
        {"name": "XSRF-TOKEN", "value": "tok", "domain": "www.famileo.com", "path": "/"},
    ]))
    monkeypatch.setattr(settings, "famileo_session_path", str(sess))

    def handler(request):
        if request.url.path == "/login_check":
            return httpx.Response(302, headers={"set-cookie": "PHPSESSID=anon; path=/"})
        if request.url.path == "/api/user/pad":
            if "fromfile" in request.headers.get("cookie", ""):
                return _pad_ok()
            return httpx.Response(401)
        return httpx.Response(404)

    with _client(handler) as c:
        fp.authenticate(c)
        assert c.cookies.get("PHPSESSID") == "fromfile"


def test_authenticate_falls_back_to_session_file(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "famileo_email", "")
    monkeypatch.setattr(settings, "famileo_password", "")
    sess = tmp_path / "s.json"
    sess.write_text(json.dumps([
        {"name": "PHPSESSID", "value": "fromfile", "domain": "www.famileo.com", "path": "/"},
        {"name": "XSRF-TOKEN", "value": "tok", "domain": "www.famileo.com", "path": "/"},
    ]))
    monkeypatch.setattr(settings, "famileo_session_path", str(sess))

    def handler(request):
        if request.url.path == "/api/user/pad":
            return _pad_ok()
        return httpx.Response(404)

    with _client(handler) as c:
        fp.authenticate(c)
        assert c.cookies.get("PHPSESSID") == "fromfile"


def test_authenticate_raises_when_no_session(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "famileo_email", "")
    monkeypatch.setattr(settings, "famileo_password", "")
    monkeypatch.setattr(settings, "famileo_session_path", str(tmp_path / "missing.json"))

    with _client(lambda r: httpx.Response(401)) as c:
        with pytest.raises(fp.FamileoError):
            fp.authenticate(c)
