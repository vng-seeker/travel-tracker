"""Task 4 — people par voyage = union(visages du voyage, trip_id d'origine) ;
l'assignation manuelle d'un visage le marque confirmé."""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Trip, Photo, Person, Face
from app.main import people_for_trip, assign_faces


def _trip(db, name):
    t = Trip(name=name, country=name)
    db.add(t)
    db.commit()
    return t


def test_people_for_trip_is_union(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        t1 = _trip(db, "T1")
        t2 = _trip(db, "T2")
        a = Person(name="A", trip_id=t1.id)   # origine t1, sans visage
        b = Person(name="B")                   # sans voyage, mais visage sur une photo t1
        c = Person(name="C", trip_id=t2.id)    # ailleurs, aucun lien avec t1
        db.add_all([a, b, c])
        db.commit()
        ph = Photo(trip_id=t1.id, filename="p1.jpg", original_name="p1.jpg")
        db.add(ph)
        db.commit()
        db.add(Face(photo_id=ph.id, person_id=b.id, embedding=b"x"))
        db.commit()

        names = {p.name for p in people_for_trip(db, t1.id)}
        assert names == {"A", "B"}  # C exclue, A conservée (sans visage)


def test_assign_faces_marks_confirmed(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        p = Person(name="P")
        db.add(p)
        db.commit()
        f = Face(embedding=b"x")  # visage non assigné (auto-match possible ailleurs)
        db.add(f)
        db.commit()

        n = assign_faces(db, p.id, [f.id])
        db.commit()
        db.refresh(f)
        assert n == 1
        assert f.person_id == p.id
        assert f.confirmed
