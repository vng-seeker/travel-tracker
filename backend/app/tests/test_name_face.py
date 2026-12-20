"""Task 8 (backend support) — nommer/confirmer un visage de gazette en une étape."""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import FamileoPhoto, Person, Face
from app.main import name_face


def test_name_face_creates_person_and_confirms(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        fp = FamileoPhoto(sha256="a" * 64, filename="x.jpg", original_name="x.jpg")
        db.add(fp)
        db.commit()
        face = Face(famileo_photo_id=fp.id, embedding=b"x")
        db.add(face)
        db.commit()

        person = name_face(db, face.id, "Linh")
        db.refresh(face)
        assert person.name == "Linh"
        assert face.person_id == person.id
        assert face.confirmed


def test_name_face_reuses_existing_person_case_insensitive(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        existing = Person(name="Linh")
        db.add(existing)
        db.commit()
        fp = FamileoPhoto(sha256="b" * 64, filename="y.jpg", original_name="y.jpg")
        db.add(fp)
        db.commit()
        face = Face(famileo_photo_id=fp.id, embedding=b"y")
        db.add(face)
        db.commit()

        person = name_face(db, face.id, "linh")  # casse différente
        assert person.id == existing.id
        assert db.query(Person).count() == 1
