"""Archives : lister les éditions passées + payload d'une édition donnée."""

from datetime import date, datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import FamileoPhoto, GazetteEdition, GazetteMoment
from app.main import list_editions, _famileo_edition_payload


def _db(tmp_path):
    e = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(e)
    return Session(e)


def _edition(db, closing, *, includes):
    """Create an edition with one moment and len(includes) photos; includes is a
    list of bools saying which are « à publier ». Returns the edition."""
    ed = GazetteEdition(closing_date=closing, status="validated", prepared_at=datetime(2026, 1, 1))
    db.add(ed)
    db.commit()
    m = GazetteMoment(edition_id=ed.id, position=0, city="Hanoi", started_at=datetime(2026, 1, 2))
    db.add(m)
    db.commit()
    for i, inc in enumerate(includes):
        db.add(FamileoPhoto(
            sha256=f"{closing.isoformat()}-{i}".ljust(64, "0")[:64],
            filename=f"{closing.isoformat()}-{i}.jpg", original_name="x.jpg",
            taken_at=datetime(2026, 1, 2, 10, i), city="Hanoi", web_path=f"{closing.isoformat()}-{i}.jpg",
            edition_id=ed.id, moment_id=m.id, is_candidate=True, include=inc,
            caption=f"légende {i}",
        ))
    db.commit()
    return ed


def test_list_editions_recent_first_with_counts(tmp_path):
    with _db(tmp_path) as db:
        _edition(db, date(2026, 1, 4), includes=[True, False])       # older, 1 included
        _edition(db, date(2026, 2, 1), includes=[True, True, False])  # newer, 2 included

        rows = list_editions(db)

        assert [r["closing_date"] for r in rows] == [date(2026, 2, 1), date(2026, 1, 4)]
        assert rows[0]["included_count"] == 2
        assert rows[0]["photo_count"] == 3
        assert rows[1]["included_count"] == 1
        assert rows[0]["closing_label"]  # non-empty human label
        # cover = first included photo of the edition
        feb_cover = db.query(FamileoPhoto).filter(
            FamileoPhoto.include.is_(True),
            FamileoPhoto.filename.like("2026-02-01%"),
        ).order_by(FamileoPhoto.taken_at).first()
        assert rows[0]["cover_photo_id"] == feb_cover.id


def test_list_editions_cover_none_when_nothing_included(tmp_path):
    with _db(tmp_path) as db:
        _edition(db, date(2026, 1, 4), includes=[False, False])
        rows = list_editions(db)
        assert rows[0]["included_count"] == 0
        assert rows[0]["cover_photo_id"] is None


def test_edition_payload_targets_requested_closing(tmp_path):
    with _db(tmp_path) as db:
        _edition(db, date(2026, 1, 4), includes=[True])
        _edition(db, date(2026, 2, 1), includes=[True, True])

        out = _famileo_edition_payload(db, date(2026, 1, 4))

        assert out.closing_date == date(2026, 1, 4)
        assert out.status == "validated"
        assert out.prepared is True
        assert out.included_count == 1
        assert len(out.moments) == 1
        assert len(out.moments[0].photos) == 1
