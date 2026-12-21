"""Annuaire global : fusion de doublons + liste globale avec provenance."""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Person, Face, FamileoPhoto, Photo, Trip
from app.main import merge_people, list_all_people


def _db(tmp_path):
    e = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(e)
    return Session(e)


def test_merge_reassigns_faces_fills_empty_fields_and_deletes_source(tmp_path):
    with _db(tmp_path) as db:
        target = Person(name="Linh", role="notre fille")
        source = Person(name="Linh (doublon)", description="aime le thé")
        db.add_all([target, source])
        db.commit()
        db.add(Face(person_id=target.id, embedding=b"a"))
        db.add(Face(person_id=source.id, embedding=b"b"))
        db.add(Face(person_id=source.id, embedding=b"c", confirmed=True))
        db.commit()
        tid, sid = target.id, source.id

        res = merge_people(db, tid, sid)

        assert res.id == tid
        assert db.query(Face).filter(Face.person_id == tid).count() == 3  # 1 + 2 réaffectés
        assert db.get(Person, sid) is None                               # source supprimée
        assert res.role == "notre fille"                                 # rôle cible conservé
        assert res.description == "aime le thé"                          # description vide comblée
        assert db.query(Face).filter(Face.person_id == tid, Face.confirmed.is_(True)).count() == 1


def test_merge_refuses_self(tmp_path):
    with _db(tmp_path) as db:
        p = Person(name="X")
        db.add(p)
        db.commit()
        with pytest.raises(ValueError):
            merge_people(db, p.id, p.id)


def test_merge_missing_raises_keyerror(tmp_path):
    with _db(tmp_path) as db:
        p = Person(name="X")
        db.add(p)
        db.commit()
        with pytest.raises(KeyError):
            merge_people(db, p.id, 9999)


def test_list_all_people_reports_trips_and_gazette(tmp_path):
    with _db(tmp_path) as db:
        trip = Trip(name="Vietnam", country="VN", language="fr", center_lat=0, center_lng=0, center_zoom=5)
        db.add(trip)
        db.commit()
        photo = Photo(trip_id=trip.id, filename="p.jpg", original_name="p.jpg", processing_status="done")
        db.add(photo)
        db.commit()
        linh = Person(name="Linh", trip_id=trip.id)
        db.add(linh)
        db.commit()
        db.add(Face(photo_id=photo.id, person_id=linh.id, embedding=b"a"))
        db.commit()
        # personne globale vue seulement dans la gazette
        fp = FamileoPhoto(sha256="a" * 64, filename="g.jpg", original_name="g.jpg")
        db.add(fp)
        db.commit()
        bob = Person(name="Bob")  # trip_id None
        db.add(bob)
        db.commit()
        db.add(Face(famileo_photo_id=fp.id, person_id=bob.id, embedding=b"b", confirmed=True))
        db.commit()

        rows = {r["name"]: r for r in list_all_people(db)}
        assert set(rows) == {"Linh", "Bob"}
        assert rows["Linh"]["trips"] == [{"id": trip.id, "name": "Vietnam"}]
        assert rows["Linh"]["gazette_count"] == 0
        assert rows["Bob"]["trips"] == []
        assert rows["Bob"]["gazette_count"] == 1
        assert rows["Bob"]["face_count"] == 1
