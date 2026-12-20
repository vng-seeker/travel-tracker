"""Task 3 — _get_known_embeddings devient global (plus de filtre trip_id),
unifiant par personne les embeddings de toutes les sources."""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.models import Person, Face
from app.main import _get_known_embeddings


def test_known_embeddings_are_global_and_unioned(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        # Person P : deux visages (sources différentes), embeddings b"a" et b"b".
        p = Person(name="P")  # trip_id nullable
        db.add(p)
        db.commit()
        db.add(Face(person_id=p.id, embedding=b"a"))
        db.add(Face(person_id=p.id, embedding=b"b"))
        # Person Q sans embedding -> absente du résultat.
        db.add(Person(name="Q"))
        db.commit()

        known = _get_known_embeddings(db)  # <-- plus d'argument trip_id

    entries = {e["person_id"]: e for e in known}
    assert set(entries) == {p.id}
    assert sorted(entries[p.id]["embeddings"]) == [b"a", b"b"]
