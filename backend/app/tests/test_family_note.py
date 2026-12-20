"""Task 6 — stockage singleton de l'encart « profil famille »."""

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import Base
from app.main import get_family_note, set_family_note


def test_family_note_get_default_then_set(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        assert get_family_note(db) in (None, "")
        set_family_note(db, "Les chats Noctis (noir) et Luna (tigré).")
        assert get_family_note(db) == "Les chats Noctis (noir) et Luna (tigré)."
        # idempotent / mise à jour (toujours un seul singleton)
        set_family_note(db, "Mis à jour.")
        assert get_family_note(db) == "Mis à jour."
