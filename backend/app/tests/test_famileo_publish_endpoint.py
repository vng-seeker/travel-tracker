from datetime import date

import pytest
from fastapi.testclient import TestClient

from app import auth
from app.main import app
from app.services import famileo as famileo_svc
from app.services import famileo_publish as fp

PATH = "/api/famileo/editions/current/publish"


@pytest.fixture(autouse=True)
def _closing(monkeypatch):
    monkeypatch.setattr(famileo_svc, "current_closing", lambda: date(2026, 12, 20))


@pytest.fixture
def admin():
    app.dependency_overrides[auth.require_admin] = lambda: {"kind": "owner"}
    yield
    app.dependency_overrides.pop(auth.require_admin, None)


def test_publish_requires_admin():
    client = TestClient(app)
    resp = client.post(PATH)
    assert resp.status_code == 401


def test_publish_passes_limit(admin, monkeypatch):
    seen = {}

    def _pub(closing, limit=None):
        seen["limit"] = limit
        return {"published": 1, "skipped": 0, "failed": [], "quota_reached": False}

    monkeypatch.setattr(fp, "publish_edition", _pub)
    client = TestClient(app)
    resp = client.post(PATH + "?limit=1")
    assert resp.status_code == 200
    assert seen["limit"] == 1
    assert resp.json()["published"] == 1


def test_publish_auth_error_409(admin, monkeypatch):
    def _pub(closing, limit=None):
        raise fp.FamileoError("Session Famileo expirée ou invalide.")

    monkeypatch.setattr(fp, "publish_edition", _pub)
    client = TestClient(app)
    resp = client.post(PATH)
    assert resp.status_code == 409
    assert "Famileo" in resp.json()["detail"]
