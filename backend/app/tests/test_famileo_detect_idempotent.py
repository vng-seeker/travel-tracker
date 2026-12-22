"""detect_and_store_famileo_faces : une photo n'est scannée qu'une fois, même
sans visage. Avant, une photo sans visage (0 ligne Face) était re-scannée à
chaque appel (InsightFace relancé pour rien). ``faces_scanned`` coupe court."""

from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import FamileoPhoto
from app.services import famileo as famileo_svc
from app.services import face_detection


def _db(tmp_path):
    e = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(e)
    return Session(e)


def _photo(db, i=0):
    p = FamileoPhoto(
        sha256=str(i).ljust(64, "0")[:64], filename=f"{i}.jpg",
        original_name="x.jpg", taken_at=datetime(2026, 1, 1),
    )
    db.add(p)
    db.commit()
    return p


def test_faceless_photo_scanned_only_once(tmp_path, monkeypatch):
    with _db(tmp_path) as db:
        p = _photo(db)
        calls: list[str] = []
        monkeypatch.setattr(face_detection, "detect_faces",
                            lambda path: calls.append(path) or [])

        assert famileo_svc.detect_and_store_famileo_faces(db, p, known_people=[]) == 0
        db.commit()
        assert famileo_svc.detect_and_store_famileo_faces(db, p, known_people=[]) == 0

        assert len(calls) == 1          # le 2e appel ne relance pas la détection
        assert p.faces_scanned is True


def test_detection_failure_leaves_photo_rescannable(tmp_path, monkeypatch):
    """Un échec (transitoire) de détection ne doit PAS marquer la photo scannée :
    le backfill (dont c'est le rôle) doit pouvoir réessayer plus tard."""
    with _db(tmp_path) as db:
        p = _photo(db)

        def boom(path):
            raise RuntimeError("modèle InsightFace non chargé")

        monkeypatch.setattr(face_detection, "detect_faces", boom)
        assert famileo_svc.detect_and_store_famileo_faces(db, p, known_people=[]) == 0
        db.commit()
        assert p.faces_scanned is False          # ré-essayable

        # la détection remarche → le backfill récupère réellement les visages
        fake = {"embedding": b"e", "crop_path": "c.jpg", "bbox_x": 0,
                "bbox_y": 0, "bbox_w": 0, "bbox_h": 0, "confidence": 0.9}
        monkeypatch.setattr(face_detection, "detect_faces", lambda path: [fake])
        assert famileo_svc.detect_and_store_famileo_faces(db, p, known_people=[]) == 1
        assert p.faces_scanned is True


def test_photo_with_faces_scanned_only_once(tmp_path, monkeypatch):
    with _db(tmp_path) as db:
        p = _photo(db)
        calls: list[str] = []
        fake = {"embedding": b"e", "crop_path": "c.jpg", "bbox_x": 0,
                "bbox_y": 0, "bbox_w": 0, "bbox_h": 0, "confidence": 0.9}
        monkeypatch.setattr(face_detection, "detect_faces",
                            lambda path: calls.append(path) or [fake])

        assert famileo_svc.detect_and_store_famileo_faces(db, p, known_people=[]) == 1
        db.commit()
        assert famileo_svc.detect_and_store_famileo_faces(db, p, known_people=[]) == 1

        assert len(calls) == 1          # idempotent (comportement préservé)
