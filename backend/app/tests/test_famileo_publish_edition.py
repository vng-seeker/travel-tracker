from datetime import date, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import database
from app.config import settings
from app.database import Base
from app.models import FamileoPhoto, GazetteEdition, GazetteMoment
from app.services import famileo_publish as fp

CLOSING = date(2026, 12, 20)


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine)
    monkeypatch.setattr(database, "SessionLocal", TestSession)

    web_dir = tmp_path / "web"
    web_dir.mkdir()
    monkeypatch.setattr(settings, "famileo_web_path", str(web_dir))
    monkeypatch.setattr(settings, "famileo_post_delay_seconds", 0)

    monkeypatch.setattr(fp, "authenticate", lambda client: None)
    monkeypatch.setattr(fp, "get_pad_id", lambda client: "777")
    monkeypatch.setattr(
        fp, "upload_image", lambda client, path: "img/" + path.rsplit("/", 1)[-1]
    )

    with TestSession() as db:
        ed = GazetteEdition(closing_date=CLOSING, status="exported")
        db.add(ed)
        db.flush()
        m = GazetteMoment(edition_id=ed.id, position=0)
        db.add(m)
        db.flush()
        for i in range(1, 4):
            wp = f"p{i}.jpg"
            (web_dir / wp).write_bytes(b"\xff\xd8\xffjpeg")
            db.add(FamileoPhoto(
                sha256=f"{i:064d}", filename=f"f{i}.jpg", original_name=f"o{i}.jpg",
                web_path=wp, caption=f"legende {i}", include=True,
                taken_at=datetime(2026, 12, 10, 9, i),
                edition_id=ed.id, moment_id=m.id,
            ))
        db.commit()
    return TestSession


def test_skips_already_published(seeded, monkeypatch):
    with seeded() as db:
        first = db.query(FamileoPhoto).order_by(FamileoPhoto.taken_at).first()
        first.famileo_post_id = "already"
        db.commit()
    calls = []
    monkeypatch.setattr(fp, "create_post",
                        lambda c, pad, **kw: calls.append(kw["text"]) or "9")
    res = fp.publish_edition(CLOSING)
    assert res["skipped"] == 1
    assert res["published"] == 2
    assert len(calls) == 2


def test_records_post_id_and_sets_published(seeded, monkeypatch):
    counter = {"n": 9000}

    def _post(c, pad, **kw):
        counter["n"] += 1
        return str(counter["n"])

    monkeypatch.setattr(fp, "create_post", _post)
    res = fp.publish_edition(CLOSING)
    assert res["published"] == 3
    assert res["skipped"] == 0
    with seeded() as db:
        ed = db.query(GazetteEdition).first()
        assert ed.status == "published"
        assert all(p.famileo_post_id for p in db.query(FamileoPhoto).all())


def test_single_failure_isolated(seeded, monkeypatch):
    def _post(c, pad, **kw):
        if kw["text"] == "legende 2":
            raise fp.FamileoError("boom")
        return "9"

    monkeypatch.setattr(fp, "create_post", _post)
    res = fp.publish_edition(CLOSING)
    assert res["published"] == 2
    assert len(res["failed"]) == 1
    assert res["quota_reached"] is False


def test_quota_stops_run(seeded, monkeypatch):
    def _post(c, pad, **kw):
        if kw["text"] == "legende 2":
            raise fp.FamileoError("quota", code=103)
        return "9"

    monkeypatch.setattr(fp, "create_post", _post)
    res = fp.publish_edition(CLOSING)
    assert res["published"] == 1
    assert res["quota_reached"] is True
    assert res["failed"] == []


def test_published_at_is_utc_z(seeded, monkeypatch):
    seen = {}

    def _post(c, pad, **kw):
        seen.setdefault("published_at", kw["published_at"])
        return "9"

    monkeypatch.setattr(fp, "create_post", _post)
    fp.publish_edition(CLOSING, limit=1)
    # First photo taken_at = 2026-12-10 09:01 Europe/Paris (UTC+1) -> 08:01:00Z.
    assert seen["published_at"].endswith("Z")
    assert seen["published_at"] == "2026-12-10T08:01:00Z"


def test_limit_posts_n(seeded, monkeypatch):
    calls = []
    monkeypatch.setattr(fp, "create_post",
                        lambda c, pad, **kw: calls.append(kw["text"]) or "9")
    res = fp.publish_edition(CLOSING, limit=1)
    assert res["published"] == 1
    assert len(calls) == 1
