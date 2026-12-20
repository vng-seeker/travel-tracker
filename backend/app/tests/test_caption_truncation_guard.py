"""Task 7 — si la réponse vision est coupée (stop_reason=max_tokens), régénérer
une fois pour ne jamais publier une légende tronquée."""

import asyncio

from app.services import ai_analyzer as ai


def test_regenerates_once_on_truncation(monkeypatch):
    calls = {"n": 0}

    async def fake_vision(image_data, media_type, prompt, max_tokens=1536, with_stop_reason=False):
        calls["n"] += 1
        if calls["n"] == 1:
            return ("Texte coupé en plein mot et", "max_tokens")
        return ("Un texte complet.", "end_turn")

    monkeypatch.setattr(ai, "_image_to_base64", lambda p: ("x", "image/jpeg"))
    monkeypatch.setattr(ai, "_anthropic_vision", fake_vision)
    monkeypatch.setattr(ai.settings, "anthropic_api_key", "test")

    out = asyncio.run(ai.generate_famileo_caption("f.jpg"))
    assert out == "Un texte complet."
    assert calls["n"] == 2


def test_no_regeneration_when_complete(monkeypatch):
    calls = {"n": 0}

    async def fake_vision(image_data, media_type, prompt, max_tokens=1536, with_stop_reason=False):
        calls["n"] += 1
        return ("Déjà complet.", "end_turn")

    monkeypatch.setattr(ai, "_image_to_base64", lambda p: ("x", "image/jpeg"))
    monkeypatch.setattr(ai, "_anthropic_vision", fake_vision)
    monkeypatch.setattr(ai.settings, "anthropic_api_key", "test")

    out = asyncio.run(ai.generate_famileo_caption("f.jpg"))
    assert out == "Déjà complet."
    assert calls["n"] == 1
