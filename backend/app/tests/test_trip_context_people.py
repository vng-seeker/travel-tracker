"""_build_trip_context : nomme aussi les personnes présentes sur les photos de
CE voyage via un visage (reco inter-voyages, choix Vincent 2026-12-22), pas
seulement celles dont ``Person.trip_id`` vaut ce voyage."""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Face, Person, Photo, Trip
from app.main import _build_trip_context


def _db(tmp_path):
    e = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(e)
    return Session(e)


def test_context_unions_trip_people_and_confirmed_faces(tmp_path):
    with _db(tmp_path) as db:
        a = Trip(name="A", country="X")
        b = Trip(name="B", country="Y")
        db.add_all([a, b])
        db.commit()
        linh = Person(name="Linh", trip_id=a.id, role="fille",
                      description="aime le thé")                  # vient du voyage A
        paul = Person(name="Paul", trip_id=b.id, role="ami")      # propre au voyage B
        zoe = Person(name="Zoe", trip_id=a.id)                    # A, absente de B
        db.add_all([linh, paul, zoe])
        db.commit()
        # photo de B avec un visage CONFIRMÉ comme Linh (du voyage A)
        ph = Photo(trip_id=b.id, filename="p.jpg", original_name="p.jpg")
        db.add(ph)
        db.commit()
        db.add(Face(photo_id=ph.id, person_id=linh.id, embedding=b"e", confirmed=True))
        db.commit()

        ctx = _build_trip_context(b, db)
        by_name = {p["name"]: p for p in (ctx.people or [])}
        assert set(by_name) == {"Paul", "Linh"}          # propre à B ∪ visage confirmé ; pas Zoe
        # Paul (propre au voyage) garde son rôle ; Linh (inter-voyages) nom seul
        assert by_name["Paul"]["role"] == "ami"
        assert by_name["Linh"]["role"] is None
        assert by_name["Linh"]["description"] is None


def test_context_excludes_unconfirmed_cross_trip_face(tmp_path):
    with _db(tmp_path) as db:
        a = Trip(name="A", country="X")
        b = Trip(name="B", country="Y")
        db.add_all([a, b])
        db.commit()
        linh = Person(name="Linh", trip_id=a.id, role="fille")
        db.add(linh)
        db.commit()
        ph = Photo(trip_id=b.id, filename="p.jpg", original_name="p.jpg")
        db.add(ph)
        db.commit()
        # auto-match NON confirmé → ne doit pas nommer Linh dans le voyage B
        db.add(Face(photo_id=ph.id, person_id=linh.id, embedding=b"e", confirmed=False))
        db.commit()

        ctx = _build_trip_context(b, db)
        assert ctx.people is None


def test_context_ignores_faces_without_person(tmp_path):
    with _db(tmp_path) as db:
        b = Trip(name="B", country="Y")
        db.add(b)
        db.commit()
        ph = Photo(trip_id=b.id, filename="q.jpg", original_name="q.jpg")
        db.add(ph)
        db.commit()
        db.add(Face(photo_id=ph.id, person_id=None, embedding=b"e"))  # visage non nommé
        db.commit()

        ctx = _build_trip_context(b, db)
        assert ctx.people is None  # aucune personne à nommer
