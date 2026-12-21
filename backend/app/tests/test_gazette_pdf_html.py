"""PDF souvenir : composition du HTML (rendu WeasyPrint testé en smoke à part)."""

from datetime import date, datetime
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import FamileoPhoto, GazetteEdition, GazetteMoment, GazetteSettings
from app.services.famileo_pdf import build_gazette_html

CLOSING = date(2026, 2, 1)


def _db(tmp_path):
    e = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(e)
    return Session(e)


def _edition_two_moments(db):
    ed = GazetteEdition(closing_date=CLOSING, status="validated", prepared_at=datetime(2026, 1, 1))
    db.add(ed)
    db.commit()
    m0 = GazetteMoment(edition_id=ed.id, position=0, city="Hanoi", started_at=datetime(2026, 1, 3))
    m1 = GazetteMoment(edition_id=ed.id, position=1, city="Taipei", started_at=datetime(2026, 1, 10))
    db.add_all([m0, m1])
    db.commit()

    def _photo(moment, i, *, include, caption):
        db.add(FamileoPhoto(
            sha256=f"{moment.city}-{i}".ljust(64, "0")[:64],
            filename=f"{moment.city}-{i}.jpg", original_name="x.jpg",
            taken_at=datetime(2026, 1, 3, 9, i), city=moment.city,
            web_path=f"{moment.city}-{i}.jpg", edition_id=ed.id, moment_id=moment.id,
            is_candidate=True, include=include, caption=caption,
        ))

    _photo(m0, 0, include=True, caption="Arrivée à Hanoi")
    _photo(m0, 1, include=False, caption="SECRET floue exclue")
    _photo(m1, 0, include=True, caption="Vue sur Taipei")
    db.commit()
    return ed


def test_html_cover_has_period_and_title_but_no_family_note(tmp_path):
    with _db(tmp_path) as db:
        db.add(GazetteSettings(id=1, family_note="Linh aime le thé"))
        _edition_two_moments(db)
        html = build_gazette_html(db, CLOSING, web_dir=Path("/srv/web"))
        assert "Gazette" in html
        assert "février 2026" in html.lower() or "fevrier" in html.lower() or "2026" in html
        # Le « mot de la famille » (profil interne) ne doit plus figurer.
        assert "Linh aime le thé" not in html
        assert "mot de la famille" not in html.lower()


def test_html_includes_only_included_photos_with_captions(tmp_path):
    with _db(tmp_path) as db:
        _edition_two_moments(db)
        html = build_gazette_html(db, CLOSING, web_dir=Path("/srv/web"))
        assert "Arrivée à Hanoi" in html
        assert "Vue sur Taipei" in html
        assert "SECRET floue exclue" not in html
        assert "Hanoi-1.jpg" not in html  # excluded photo's file never referenced


def test_html_groups_moments_in_position_order(tmp_path):
    with _db(tmp_path) as db:
        _edition_two_moments(db)
        html = build_gazette_html(db, CLOSING, web_dir=Path("/srv/web"))
        assert html.index("Hanoi") < html.index("Taipei")


def test_html_photo_src_is_file_uri_under_web_dir(tmp_path):
    with _db(tmp_path) as db:
        _edition_two_moments(db)
        html = build_gazette_html(db, CLOSING, web_dir=Path("/srv/web"))
        assert "file:///srv/web/Hanoi-0.jpg" in html


def test_photo_src_is_absolute_even_with_relative_web_dir(tmp_path):
    """Regression: famileo_web_path defaults to a RELATIVE path ('./data/...'),
    so every img src must still be an absolute file:// URI (3 slashes), never the
    broken 'file://data/...' form WeasyPrint reads as a host → empty images."""
    import re

    with _db(tmp_path) as db:
        _edition_two_moments(db)
        html = build_gazette_html(db, CLOSING, web_dir=Path("data/famileo/web"))
        srcs = re.findall(r'<img[^>]+src="([^"]+)"', html)
        assert srcs
        for s in srcs:
            assert s.startswith("file:///"), s
        assert "file://data/" not in html


def test_html_escapes_caption(tmp_path):
    with _db(tmp_path) as db:
        ed = GazetteEdition(closing_date=CLOSING, status="draft")
        db.add(ed)
        db.commit()
        m = GazetteMoment(edition_id=ed.id, position=0, city="Hanoi")
        db.add(m)
        db.commit()
        db.add(FamileoPhoto(
            sha256="x" * 64, filename="x.jpg", original_name="x.jpg",
            web_path="x.jpg", edition_id=ed.id, moment_id=m.id,
            include=True, caption="<script>alert(1)</script>",
        ))
        db.commit()
        html = build_gazette_html(db, CLOSING, web_dir=Path("/srv/web"))
        assert "<script>alert(1)</script>" not in html
        assert "&lt;script&gt;" in html


def test_html_empty_when_nothing_included(tmp_path):
    with _db(tmp_path) as db:
        ed = GazetteEdition(closing_date=CLOSING, status="draft")
        db.add(ed)
        db.commit()
        html = build_gazette_html(db, CLOSING, web_dir=Path("/srv/web"))
        assert html == ""
