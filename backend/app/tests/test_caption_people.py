"""Task 5 — légendes gazette : injection des personnes CONFIRMÉES + encart famille."""

import asyncio

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.database import Base
from app.models import FamileoPhoto, Person, Face
from app.services import ai_analyzer as ai
from app import main


def test_prompt_includes_people_and_family_note(monkeypatch):
    captured = {}

    async def fake_vision(image_data, media_type, prompt, max_tokens=1536, with_stop_reason=False):
        captured["prompt"] = prompt
        return ("Une belle photo.", "end_turn")

    monkeypatch.setattr(ai, "_image_to_base64", lambda p: ("x", "image/jpeg"))
    monkeypatch.setattr(ai, "_anthropic_vision", fake_vision)
    monkeypatch.setattr(ai.settings, "anthropic_api_key", "test")

    out = asyncio.run(ai.generate_famileo_caption(
        "f.jpg",
        people=[{"name": "Linh", "role": "notre fille", "description": None}],
        family_note="Les chats Noctis et Luna.",
    ))
    assert out == "Une belle photo."
    assert "Linh" in captured["prompt"]
    assert "notre fille" in captured["prompt"]
    assert "Noctis" in captured["prompt"]


def test_family_note_is_context_only_not_a_presence_roster(monkeypatch):
    """L'encart famille (texte libre) ne doit pas autoriser le modèle à affirmer
    la présence d'une personne non confirmée : le profil est un contexte, la
    présence vient uniquement de la liste des personnes reconnues."""
    captured = {}

    async def fake_vision(image_data, media_type, prompt, max_tokens=1536, with_stop_reason=False):
        captured["prompt"] = prompt
        return ("ok", "end_turn")

    monkeypatch.setattr(ai, "_image_to_base64", lambda p: ("x", "image/jpeg"))
    monkeypatch.setattr(ai, "_anthropic_vision", fake_vision)
    monkeypatch.setattr(ai.settings, "anthropic_api_key", "test")

    asyncio.run(ai.generate_famileo_caption("f.jpg", family_note="Linh est notre fille."))
    assert "n'affirme la présence" in captured["prompt"]


def test_prompt_has_no_people_block_without_people(monkeypatch):
    captured = {}

    async def fake_vision(image_data, media_type, prompt, max_tokens=1536, with_stop_reason=False):
        captured["prompt"] = prompt
        return ("ok", "end_turn")

    monkeypatch.setattr(ai, "_image_to_base64", lambda p: ("x", "image/jpeg"))
    monkeypatch.setattr(ai, "_anthropic_vision", fake_vision)
    monkeypatch.setattr(ai.settings, "anthropic_api_key", "test")

    asyncio.run(ai.generate_famileo_caption("f.jpg"))
    # Sans personne reconnue, pas de ligne de listing (« … (reconnues) : … »).
    assert "(reconnues)" not in captured["prompt"]


def test_generate_caption_for_passes_confirmed_people_only(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/t.db")
    Base.metadata.create_all(engine)
    TestSession = sessionmaker(bind=engine)
    monkeypatch.setattr(main, "SessionLocal", TestSession)

    captured = {}

    async def fake_caption(file_path, date_str=None, city=None, context=None, people=None, family_note=None):
        captured["people"] = people
        captured["family_note"] = family_note
        return "Légende générée."

    monkeypatch.setattr(main, "generate_famileo_caption", fake_caption)

    with TestSession() as db:
        linh = Person(name="Linh", role="notre fille")
        bob = Person(name="Bob")
        db.add_all([linh, bob])
        db.commit()
        fp = FamileoPhoto(sha256="a" * 64, filename="x.jpg", original_name="x.jpg", web_path="x.jpg", city="Paris")
        db.add(fp)
        db.commit()
        db.add(Face(famileo_photo_id=fp.id, person_id=linh.id, confirmed=True, embedding=b"x"))
        db.add(Face(famileo_photo_id=fp.id, person_id=bob.id, confirmed=False, embedding=b"y"))
        db.commit()
        main.set_family_note(db, "Les chats.")
        fpid = fp.id

    asyncio.run(main._generate_caption_for(fpid, None))

    names = {p["name"] for p in (captured["people"] or [])}
    assert names == {"Linh"}  # Bob (non confirmé) exclu
    assert captured["family_note"] == "Les chats."
    with TestSession() as db:
        assert db.get(FamileoPhoto, fpid).caption == "Légende générée."
