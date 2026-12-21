"""Visages + légendes par édition (y compris une édition passée) :
helpers testables sans la couche HTTP ni InsightFace.

* ``_caption_targets`` — quelles photos re-légender (respecte ``force`` et
  reste scopé à l'édition visée).
* ``_edition_faces_list`` — les visages d'une édition, avec identité proposée.
* ``backfill_edition_faces`` — relance la détection+matching sur les photos
  d'une édition (délègue à ``famileo_svc.detect_and_store_famileo_faces``,
  ici monkeypatché pour éviter InsightFace).
"""

from datetime import date, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Face, FamileoPhoto, GazetteEdition, GazetteMoment, Person
from app.main import (
    _caption_targets,
    _edition_faces_list,
    _edition_payload_after_writes,
    backfill_edition_faces,
)
from app.services import famileo as famileo_svc

CLOSING = date(2026, 2, 1)
OTHER = date(2026, 1, 4)


def _db(tmp_path):
    e = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(e)
    return Session(e)


def _edition(db, closing, *, captions):
    """Edition with one moment and len(captions) candidate photos; each caption
    string (or "") seeds that photo's caption. Returns the edition."""
    ed = GazetteEdition(closing_date=closing, status="validated", prepared_at=datetime(2026, 1, 1))
    db.add(ed)
    db.commit()
    m = GazetteMoment(edition_id=ed.id, position=0, city="Hanoi",
                      started_at=datetime(2026, 1, 2), context="anniv")
    db.add(m)
    db.commit()
    for i, cap in enumerate(captions):
        db.add(FamileoPhoto(
            sha256=f"{closing.isoformat()}-{i}".ljust(64, "0")[:64],
            filename=f"{closing.isoformat()}-{i}.jpg", original_name="x.jpg",
            taken_at=datetime(2026, 1, 2, 10, i), city="Hanoi",
            web_path=f"{closing.isoformat()}-{i}.jpg",
            edition_id=ed.id, moment_id=m.id, is_candidate=True, include=True,
            caption=cap,
        ))
    db.commit()
    return ed


# ── _caption_targets ─────────────────────────────────────────

def test_caption_targets_without_force_only_empty(tmp_path):
    with _db(tmp_path) as db:
        _edition(db, CLOSING, captions=["déjà", "", ""])
        ed = db.query(GazetteEdition).filter(GazetteEdition.closing_date == CLOSING).first()
        targets = _caption_targets(db, ed, force=False)
        assert len(targets) == 2  # the two empty-caption photos
        # moment context travels with each target
        assert all(ctx == "anniv" for _, ctx in targets)


def test_caption_targets_force_takes_all(tmp_path):
    with _db(tmp_path) as db:
        _edition(db, CLOSING, captions=["déjà", "", ""])
        ed = db.query(GazetteEdition).filter(GazetteEdition.closing_date == CLOSING).first()
        assert len(_caption_targets(db, ed, force=True)) == 3


def test_caption_targets_scoped_to_edition(tmp_path):
    with _db(tmp_path) as db:
        _edition(db, OTHER, captions=["", ""])   # another edition, empty captions
        ed = _edition(db, CLOSING, captions=["x"])
        # force=True on CLOSING must not pull OTHER's photos
        assert len(_caption_targets(db, ed, force=True)) == 1


# ── _edition_faces_list ──────────────────────────────────────

def test_edition_faces_list_reports_proposed_identity(tmp_path):
    with _db(tmp_path) as db:
        ed = _edition(db, CLOSING, captions=[""])
        photo = db.query(FamileoPhoto).filter(FamileoPhoto.edition_id == ed.id).first()
        per = Person(name="Linh", role="fille")
        db.add(per)
        db.commit()
        db.add(Face(famileo_photo_id=photo.id, person_id=per.id, confirmed=False,
                    crop_path="crop.jpg"))
        db.commit()

        rows = _edition_faces_list(db, ed)
        assert len(rows) == 1
        assert rows[0]["person_name"] == "Linh"
        assert rows[0]["role"] == "fille"
        assert rows[0]["confirmed"] is False
        assert rows[0]["famileo_photo_id"] == photo.id


# ── _edition_payload_after_writes (régression : légendes fraîches) ──

def test_payload_after_writes_expires_cross_session_captions(tmp_path):
    """Régression : le endpoint charge les photos candidates dans `db` (via
    _caption_targets), puis _generate_caption_for écrit les nouvelles légendes
    dans des sessions séparées. ``_edition_payload_after_writes`` doit expirer le
    cache d'identité de `db`, sinon le payload (et toute référence déjà chargée)
    reste périmé. On tient une référence chargée : sans expire elle garderait
    « ancienne » ; après expire elle recharge « nouvelle »."""
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    db = Session(engine)
    try:
        ed = _edition(db, CLOSING, captions=["ancienne"])
        # le endpoint fait d'abord ceci → charge la photo dans l'identity map de db
        _caption_targets(db, ed, force=True)
        held = db.query(FamileoPhoto).filter(FamileoPhoto.edition_id == ed.id).first()
        assert held is not None and held.caption == "ancienne"

        # une session séparée réécrit la légende (comme _generate_caption_for)
        other = Session(engine)
        p = other.query(FamileoPhoto).filter(FamileoPhoto.edition_id == ed.id).first()
        p.caption = "nouvelle (avec prénom)"
        other.commit()
        other.close()

        out = _edition_payload_after_writes(db, CLOSING)

        # la référence déjà chargée doit refléter l'écriture (cache expiré)
        assert held.caption == "nouvelle (avec prénom)"
        caps = [ph.caption for m in out.moments for ph in m.photos]
        assert "nouvelle (avec prénom)" in caps
    finally:
        db.close()


# ── backfill_edition_faces ───────────────────────────────────

def test_backfill_runs_detection_on_each_edition_photo(tmp_path, monkeypatch):
    with _db(tmp_path) as db:
        ed = _edition(db, CLOSING, captions=["", ""])
        _edition(db, OTHER, captions=[""])  # must NOT be touched

        seen: list[int] = []

        def fake_detect(_db, photo, known_people=None):
            seen.append(photo.id)
            _db.add(Face(famileo_photo_id=photo.id, person_id=None, confirmed=False))
            return 1

        monkeypatch.setattr(famileo_svc, "detect_and_store_famileo_faces", fake_detect)

        n = backfill_edition_faces(db, ed)

        edition_photo_ids = {
            p.id for p in db.query(FamileoPhoto).filter(FamileoPhoto.edition_id == ed.id).all()
        }
        assert n == 2
        assert set(seen) == edition_photo_ids  # only this edition's photos
        assert db.query(Face).filter(Face.famileo_photo_id.in_(edition_photo_ids)).count() == 2
