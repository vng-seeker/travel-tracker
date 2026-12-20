"""Task 2 — détection + stockage + auto-match des visages sur les photos gazette."""

import numpy as np
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import FamileoPhoto, Person, Face
from app.services import famileo as fsvc
from app.services import face_detection as fd


def _fake_face(emb):
    return {
        "embedding": emb, "crop_path": "c.jpg",
        "bbox_x": 1.0, "bbox_y": 2.0, "bbox_w": 3.0, "bbox_h": 4.0,
        "confidence": 0.9,
    }


def test_detect_and_store_creates_gazette_faces(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    e1 = np.ones(8, dtype=np.float32).tobytes()
    e2 = np.arange(8, dtype=np.float32).tobytes()
    monkeypatch.setattr(fd, "detect_faces", lambda path: [_fake_face(e1), _fake_face(e2)])

    with Session(engine) as db:
        p = FamileoPhoto(sha256="a" * 64, filename="x.jpg", original_name="x.jpg")
        db.add(p)
        db.commit()

        n = fsvc.detect_and_store_famileo_faces(db, p, known_people=[])
        db.commit()
        assert n == 2
        faces = db.query(Face).filter(Face.famileo_photo_id == p.id).all()
        assert len(faces) == 2
        assert all(f.photo_id is None for f in faces)
        assert all(not f.confirmed for f in faces)
        assert all(f.embedding for f in faces)
        assert p.face_count == 2

        # idempotent : un 2e passage ne duplique rien
        n2 = fsvc.detect_and_store_famileo_faces(db, p, known_people=[])
        assert n2 == 2
        assert db.query(Face).filter(Face.famileo_photo_id == p.id).count() == 2


def test_auto_match_sets_person_but_unconfirmed(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    emb = np.ones(16, dtype=np.float32).tobytes()
    monkeypatch.setattr(fd, "detect_faces", lambda path: [_fake_face(emb)])

    with Session(engine) as db:
        person = Person(name="Linh")  # trip_id nullable depuis T1
        db.add(person)
        db.commit()
        known = [{"person_id": person.id, "embeddings": [emb]}]
        p = FamileoPhoto(sha256="b" * 64, filename="y.jpg", original_name="y.jpg")
        db.add(p)
        db.commit()

        fsvc.detect_and_store_famileo_faces(db, p, known_people=known)
        db.commit()
        f = db.query(Face).filter(Face.famileo_photo_id == p.id).one()
        assert f.person_id == person.id
        assert not f.confirmed
