import base64
import dataclasses
import io
import json
import asyncio
import logging
import re
from pathlib import Path

import anthropic
import httpx
from PIL import Image

from ..config import settings

logger = logging.getLogger(__name__)

_client: anthropic.AsyncAnthropic | None = None
_http_client: httpx.AsyncClient | None = None

MAX_IMAGE_DIMENSION = 1024
MAX_RETRIES = 4
RETRY_BASE_DELAY = 2.0

OLLAMA_VISION_TIMEOUT = 300.0
OLLAMA_TEXT_TIMEOUT = 300.0
LLAMACPP_TEXT_TIMEOUT = 300.0


# ── Clients ───────────────────────────────────────────────

def _get_anthropic_client() -> anthropic.AsyncAnthropic:
    global _client
    if _client is None:
        _client = anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key)
    return _client


def _get_http_client() -> httpx.AsyncClient:
    """Shared httpx client for local providers (Ollama, llama.cpp)."""
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(timeout=httpx.Timeout(OLLAMA_TEXT_TIMEOUT))
    return _http_client


# ── Image utils ───────────────────────────────────────────

def _image_to_base64(file_path: str | Path) -> tuple[str, str]:
    path = Path(file_path)
    img = Image.open(path)
    if img.mode in ("RGBA", "P"):
        img = img.convert("RGB")

    w, h = img.size
    if w > MAX_IMAGE_DIMENSION or h > MAX_IMAGE_DIMENSION:
        ratio = min(MAX_IMAGE_DIMENSION / w, MAX_IMAGE_DIMENSION / h)
        img = img.resize((int(w * ratio), int(h * ratio)), Image.LANCZOS)
        logger.info("Resized %s from %dx%d to %dx%d", path.name, w, h, img.width, img.height)

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    data = base64.standard_b64encode(buf.getvalue()).decode("utf-8")
    return data, "image/jpeg"


# ── JSON parsing (tolerant) ──────────────────────────────

def _extract_json(raw: str) -> dict:
    """Parse JSON from LLM output, stripping thinking blocks, markdown fences, etc."""
    text = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1].rsplit("```", 1)[0].strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    match = re.search(r"\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group())
        except json.JSONDecodeError:
            pass

    raise json.JSONDecodeError("No valid JSON found", text, 0)


# ── Anthropic calls ──────────────────────────────────────

async def _call_anthropic_with_retry(create_fn, timeout: float = 45.0):
    for attempt in range(MAX_RETRIES + 1):
        try:
            return await asyncio.wait_for(create_fn(), timeout=timeout)
        except anthropic.RateLimitError as e:
            if attempt >= MAX_RETRIES:
                raise
            delay = RETRY_BASE_DELAY * (2 ** attempt)
            logger.warning("Rate limited (attempt %d/%d), retrying in %.1fs: %s", attempt + 1, MAX_RETRIES, delay, e)
            await asyncio.sleep(delay)


def _text_from_response(response) -> str:
    """Join the text blocks of an Anthropic response, tolerating a non-text or
    null-text first block (an overloaded API can return an empty content block,
    on which `.content[0].text.strip()` would crash with 'NoneType')."""
    parts = []
    for block in getattr(response, "content", None) or []:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts).strip()


async def _anthropic_vision(image_data: str, media_type: str, prompt: str, max_tokens: int = 1536, with_stop_reason: bool = False):
    client = _get_anthropic_client()
    response = await _call_anthropic_with_retry(
        lambda: client.messages.create(
            model=settings.claude_model,
            max_tokens=max_tokens,
            messages=[{
                "role": "user",
                "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": image_data}},
                    {"type": "text", "text": prompt},
                ],
            }],
        ),
        timeout=45.0,
    )
    text = _text_from_response(response)
    if with_stop_reason:
        return text, getattr(response, "stop_reason", None)
    return text


async def _anthropic_text(prompt: str, max_tokens: int = 2048) -> str:
    client = _get_anthropic_client()
    response = await _call_anthropic_with_retry(
        lambda: client.messages.create(
            model=settings.claude_model,
            max_tokens=max_tokens,
            messages=[{"role": "user", "content": prompt}],
        ),
        timeout=45.0,
    )
    return _text_from_response(response)


# ── Ollama calls (native /api/chat with think:false) ─────


def _extract_ollama_response(data: dict) -> str:
    """Extract text from Ollama native API response."""
    return (data.get("message", {}).get("content") or "").strip()


async def _ollama_vision(image_data: str, prompt: str) -> str:
    client = _get_http_client()
    url = f"{settings.ollama_base_url}/api/chat"
    body = {
        "model": settings.ollama_model,
        "messages": [{
            "role": "user",
            "content": prompt,
            "images": [image_data],
        }],
        "think": False,
        "stream": False,
    }
    resp = await client.post(url, json=body, timeout=OLLAMA_VISION_TIMEOUT)
    resp.raise_for_status()
    return _extract_ollama_response(resp.json())


async def _ollama_text(prompt: str) -> str:
    client = _get_http_client()
    url = f"{settings.ollama_base_url}/api/chat"
    body = {
        "model": settings.ollama_model,
        "messages": [{"role": "user", "content": prompt}],
        "think": False,
        "stream": False,
    }
    resp = await client.post(url, json=body, timeout=OLLAMA_TEXT_TIMEOUT)
    resp.raise_for_status()
    return _extract_ollama_response(resp.json())


# ── llama.cpp calls (OpenAI-compatible /v1/chat/completions) ─


async def _llamacpp_text(prompt: str, max_tokens: int = 800) -> str:
    client = _get_http_client()
    url = f"{settings.llamacpp_base_url}/v1/chat/completions"
    body = {
        "model": settings.llamacpp_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.6,
        "top_p": 0.95,
        "max_tokens": max_tokens,
        "stream": False,
        # Qwen3 thinks by default and would burn the whole token budget on
        # reasoning_content, leaving content empty. Disable it for structured JSON output.
        "chat_template_kwargs": {"enable_thinking": False},
    }
    resp = await client.post(url, json=body, timeout=LLAMACPP_TEXT_TIMEOUT)
    resp.raise_for_status()
    data = resp.json()
    # _extract_json also strips any stray <think> blocks as a safety net.
    return (data["choices"][0]["message"].get("content") or "").strip()


# ── Text provider dispatch ───────────────────────────────


async def _generate_text(prompt: str, max_tokens: int = 800) -> str:
    """Route a text-only generation to the configured provider."""
    provider = settings.ai_provider
    if provider == "ollama":
        return await _ollama_text(prompt)
    if provider == "llamacpp":
        return await _llamacpp_text(prompt, max_tokens=max_tokens)
    return await _anthropic_text(prompt, max_tokens=max_tokens)


def _text_provider_needs_key() -> bool:
    """Only the cloud (Anthropic) text provider requires an API key."""
    return settings.ai_provider not in ("ollama", "llamacpp")


# ── Prompt builders ──────────────────────────────────────

@dataclasses.dataclass
class TripContext:
    country: str = "ce pays"
    travel_style: str | None = None
    ai_context: str | None = None
    language: str = "fr"
    people: list[dict] | None = None


def _build_trip_hint(ctx: TripContext) -> str:
    parts = []
    if ctx.travel_style:
        parts.append(f"Type de voyage : {ctx.travel_style}.")
    if ctx.ai_context:
        parts.append(f"Contexte : {ctx.ai_context}")
    if ctx.people:
        descs = []
        for p in ctx.people:
            s = p["name"]
            if p.get("role"):
                s += f" ({p['role']})"
            if p.get("description"):
                s += f" — {p['description']}"
            descs.append(s)
        parts.append("Voyageurs : " + " ; ".join(descs) + ".")
    return "\n" + "\n".join(parts) if parts else ""


def _lang_instruction(ctx: TripContext) -> str:
    if ctx.language == "fr":
        return "en français"
    if ctx.language == "en":
        return "in English"
    return f"in {ctx.language}"


def _build_photo_prompt(ctx: TripContext) -> str:
    lang = _lang_instruction(ctx)
    trip_hint = _build_trip_hint(ctx)

    return f"""Tu es un assistant de voyage expert. Analyse cette photo prise pendant un voyage en/au {ctx.country}.{trip_hint}

Réponds UNIQUEMENT avec un objet JSON valide (pas de texte autour), avec ces champs :
- "description": une description vivante et évocatrice de la photo en 2-3 phrases {lang}, comme un récit de voyage. Si tu reconnais des voyageurs, mentionne-les par leur prénom.
- "category": une catégorie parmi: paysage, nourriture, temple, rue, plage, marche, transport, nature, ville, portrait, monument, activite, hotel, autre
- "location_guess": si tu reconnais le lieu précis, sinon null

Exemple de réponse :
{{"description": "Le soleil se couche sur la baie, peignant les montagnes d'or et de pourpre. Les bateaux traditionnels glissent silencieusement sur les eaux émeraude.", "category": "paysage", "location_guess": "Baie d'Ha Long"}}"""


def _build_summary_prompt(day_date: str, descriptions: str, ctx: TripContext, places: str | None = None) -> str:
    lang = _lang_instruction(ctx)
    trip_hint = _build_trip_hint(ctx)
    places_line = f"\nLieux visités ce jour, d'après le GPS des photos : {places}." if places else ""

    return f"""Tu es un écrivain de voyage talentueux. À partir des descriptions de photos prises le {day_date} pendant un voyage en/au {ctx.country}, rédige un résumé de la journée.{trip_hint}{places_line}

Photos de la journée (le lieu GPS de chaque photo est indiqué entre crochets) :
{descriptions}

Consignes :
- Situe le récit grâce aux lieux indiqués ; n'invente JAMAIS de lieu qui ne figure pas ci-dessus.

Réponds UNIQUEMENT avec un objet JSON valide :
- "summary": un récit de voyage captivant de 3-5 phrases {lang}, racontant la journée comme dans un carnet de voyage. Mentionne les voyageurs par leur prénom quand c'est pertinent.
- "highlights": les 2-3 moments forts de la journée, séparés par des virgules"""


def _build_album_prompt(count: int, ctx: TripContext, photos_info: str, per_day_target: dict | None = None, instructions: str | None = None) -> str:
    lang = _lang_instruction(ctx)
    trip_hint = _build_trip_hint(ctx)

    instr_block = ""
    if instructions:
        instr_block = f"""

CONSIGNE DE L'UTILISATEUR — PRIORITÉ ABSOLUE, à respecter scrupuleusement :
« {instructions} »
Le champ "personnes:" de chaque photo indique qui y figure. Ne sélectionne que des photos conformes à cette consigne ; en cas de doute, écarte la photo."""

    target_block = ""
    if per_day_target:
        targets = ", ".join(f"{day}: {n}" for day, n in per_day_target.items())
        target_block = f"""

RÉPARTITION IMPOSÉE — l'album doit raconter TOUT le voyage, pas seulement le début.
Sélectionne précisément ce nombre de photos pour chaque jour (objectif par jour) :
{targets}
Choisis, pour chaque jour, les meilleures photos de ce jour-là. Si un jour n'apparaît pas ci-dessus, n'en prends aucune. Tu peux regrouper 1 ou 2 jours consécutifs uniquement s'ils se ressemblent vraiment beaucoup."""

    return f"""Tu es un directeur artistique spécialisé dans les albums de voyage. Tu dois sélectionner {count} photos pour créer un album mémorable d'un voyage en/au {ctx.country}, qui se présente comme un récit du voyage du début à la fin.{trip_hint}{instr_block}{target_block}

Critères de sélection (par ordre de priorité) :
1. Couverture de tout le voyage : respecter la répartition par jour ci-dessus, ne PAS te concentrer sur les premiers jours
2. Diversité : varier les catégories (paysage, nourriture, portrait, monument...) et les lieux
3. Impact visuel : privilégier les photos avec des descriptions évocatrices
4. Lieux iconiques : inclure les endroits emblématiques reconnus
5. Moments humains : inclure des photos avec les voyageurs pour personnaliser l'album

Voici les photos disponibles :
{photos_info}

Réponds UNIQUEMENT avec un objet JSON valide :
- "selected_ids": liste de {count} IDs de photos sélectionnées, STRICTEMENT dans l'ordre chronologique (du premier au dernier jour, sans retour en arrière)
- "album_title": un titre poétique pour l'album {lang} (ex: "Vietnam, entre terre et mer")
- "album_description": 2-3 phrases résumant l'esprit du voyage, {lang}"""


# ── Public API ───────────────────────────────────────────
# Vision (analyze_photo) always goes through Anthropic — local providers
# (Ollama, llama.cpp text server) have no vision. Text generation
# (summaries, album selection) follows settings.ai_provider.


async def analyze_photo(
    file_path: str | Path,
    ctx: TripContext | None = None,
) -> dict:
    if ctx is None:
        ctx = TripContext()
    fallback = {"description": "", "category": "autre", "location_guess": None}

    if not settings.anthropic_api_key:
        fallback["description"] = "Analyse vision non disponible (clé Anthropic manquante)"
        return fallback

    image_data, media_type = _image_to_base64(file_path)
    prompt = _build_photo_prompt(ctx)

    try:
        raw = await _anthropic_vision(image_data, media_type, prompt)
        return _extract_json(raw)

    except (asyncio.TimeoutError, httpx.TimeoutException):
        logger.warning("Photo analysis timed out for %s", file_path)
        fallback["description"] = "Analyse expirée"
        return fallback
    except json.JSONDecodeError:
        logger.warning("Failed to parse response for %s: %s", file_path, raw[:200] if "raw" in dir() else "?")
        fallback["description"] = raw if "raw" in dir() else "Erreur d'analyse"
        return fallback
    except anthropic.APIError as e:
        logger.error("Anthropic API error: %s", e)
        fallback["description"] = "Erreur API Anthropic"
        return fallback
    except Exception as e:
        logger.error("Unexpected analysis error: %s", e)
        fallback["description"] = "Erreur d'analyse"
        return fallback


async def generate_famileo_caption(
    file_path: str | Path,
    date_str: str | None = None,
    city: str | None = None,
    context: str | None = None,
    people: list[dict] | None = None,
    family_note: str | None = None,
) -> str:
    """A warm 2-3 sentence French caption for a family gazette (grandparents).

    Receives the photo, its date, the CITY (never GPS), the owner's optional
    free-text context, the CONFIRMED people present (``[{name, role,
    description}]``) and a lasting family note. Invents nothing: names only the
    people it is given; descriptive otherwise. Vision always goes through
    Anthropic (settings.claude_model = Sonnet). Returns "" on any failure.
    """
    if not settings.anthropic_api_key:
        return ""

    lines = [
        "Tu rédiges la légende d'une photo pour la gazette familiale papier,",
        "lue surtout par les grands-parents.",
    ]
    if date_str:
        lines.append(f"Date de la photo : {date_str}.")
    if city:
        lines.append(f"Lieu : {city}.")
    if context:
        lines.append(f"Contexte fourni par la famille : {context}")
    if family_note:
        lines.append(f"Profil de la famille (contexte durable) : {family_note}")
    if people:
        who = ", ".join(
            p["name"] + (f" ({p['role']})" if p.get("role") else "")
            for p in people if p.get("name")
        )
        if who:
            lines.append(f"Personnes présentes sur la photo (reconnues) : {who}.")
    lines += [
        "",
        "Consignes :",
        "- 2 à 3 phrases, en français, ton chaleureux et simple.",
        "- Tu PEUX nommer les personnes de la liste « Personnes présentes » ci-dessus.",
        "- Le profil de la famille est un CONTEXTE durable (prénoms, animaux, habitudes) : sers-t'en pour comprendre la scène, mais n'affirme la présence d'une personne que si elle figure dans « Personnes présentes ». N'invente AUCUN autre prénom, lieu ni événement. Dans le doute, reste purement descriptif.",
        "- Pas de guillemets, pas de préambule ni de titre : écris seulement la légende.",
    ]
    prompt = "\n".join(lines)

    try:
        image_data, media_type = _image_to_base64(file_path)
        # Claude 5 (Sonnet 5.5) reasons internally first: the budget must cover the
        # thinking AND the caption, or the whole allowance is spent thinking and the
        # text comes back empty. 300 was too small; give it real headroom.
        raw, stop_reason = await _anthropic_vision(image_data, media_type, prompt, max_tokens=1536, with_stop_reason=True)
        if stop_reason == "max_tokens":
            # Caption got cut off — never publish a truncated legend. Retry once
            # with a larger budget (cf. the 2026-12-20 truncation incident).
            logger.warning("Famileo caption truncated (max_tokens) for %s, retrying larger", file_path)
            raw2, stop2 = await _anthropic_vision(image_data, media_type, prompt, max_tokens=3072, with_stop_reason=True)
            if stop2 != "max_tokens" or len(raw2) > len(raw):
                raw = raw2
        return re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip().strip('"').strip()
    except (asyncio.TimeoutError, httpx.TimeoutException):
        logger.warning("Famileo caption timed out for %s", file_path)
        return ""
    except anthropic.APIError as e:
        logger.error("Famileo caption API error: %s", e)
        return ""
    except Exception as e:
        logger.error("Famileo caption unexpected error: %s", e)
        return ""


async def generate_day_summary(
    day_date: str,
    descriptions: list[str],
    ctx: TripContext | None = None,
    locations: list[str | None] | None = None,
) -> dict:
    if ctx is None:
        ctx = TripContext()
    fallback = {"summary": "", "highlights": ""}

    if _text_provider_needs_key() and not settings.anthropic_api_key:
        fallback["summary"] = "Résumé IA non disponible (clé API manquante)"
        return fallback

    # Prefix each description with its GPS-derived location so the model can
    # anchor the narrative geographically instead of guessing.
    places = None
    if locations:
        lines = []
        for i, d in enumerate(descriptions):
            loc = locations[i] if i < len(locations) else None
            lines.append(f"{i+1}. [{loc}] {d}" if loc else f"{i+1}. {d}")
        numbered = "\n".join(lines)
        distinct = list(dict.fromkeys(loc for loc in locations if loc))
        places = ", ".join(distinct) if distinct else None
    else:
        numbered = "\n".join(f"{i+1}. {d}" for i, d in enumerate(descriptions))
    prompt = _build_summary_prompt(day_date, numbered, ctx, places=places)

    try:
        raw = await _generate_text(prompt, max_tokens=2048)
        return _extract_json(raw)

    except (asyncio.TimeoutError, httpx.TimeoutException):
        logger.warning("Day summary generation timed out")
        return {"summary": "Génération du résumé expirée — réessayez", "highlights": ""}
    except json.JSONDecodeError:
        logger.warning("Failed to parse day summary: %s", raw[:200] if "raw" in dir() else "?")
        return {"summary": raw if "raw" in dir() else "Erreur", "highlights": ""}
    except (anthropic.APIError, httpx.HTTPStatusError) as e:
        logger.error("API error for summary: %s", e)
        return {"summary": "Erreur API", "highlights": ""}
    except Exception as e:
        logger.error("Unexpected summary error [%s]: %s", type(e).__name__, repr(e))
        return {"summary": "Erreur", "highlights": ""}


async def generate_album_selection(
    count: int,
    photos_info: list[dict],
    ctx: TripContext | None = None,
    per_day_target: dict | None = None,
    instructions: str | None = None,
) -> dict:
    if ctx is None:
        ctx = TripContext()
    fallback_ids = [p["id"] for p in photos_info[:count]]
    fallback = {
        "selected_ids": fallback_ids,
        "album_title": f"Album — {ctx.country}",
        "album_description": "",
    }

    if _text_provider_needs_key() and not settings.anthropic_api_key:
        fallback["album_description"] = "Sélection IA non disponible (clé API manquante)."
        return fallback

    lines = []
    for p in photos_info:
        parts = [f"ID:{p['id']}"]
        if p.get("taken_at"):
            parts.append(f"date:{p['taken_at']}")
        if p.get("category"):
            parts.append(f"catégorie:{p['category']}")
        if p.get("location_name"):
            parts.append(f"lieu:{p['location_name']}")
        if p.get("people"):
            parts.append(f"personnes:{', '.join(p['people'])}")
        if p.get("ai_description"):
            parts.append(f"description:{p['ai_description'][:110]}")
        lines.append(" | ".join(parts))

    photos_text = "\n".join(lines)
    prompt = _build_album_prompt(count, ctx, photos_text, per_day_target, instructions)

    try:
        raw = await _generate_text(prompt, max_tokens=2048)
        result = _extract_json(raw)
        valid_ids = {p["id"] for p in photos_info}
        result["selected_ids"] = [i for i in result.get("selected_ids", []) if i in valid_ids]
        return result

    except (asyncio.TimeoutError, httpx.TimeoutException):
        logger.warning("Album generation timed out")
        fallback["album_description"] = "Génération expirée — sélection par défaut."
        return fallback
    except json.JSONDecodeError:
        logger.warning("Failed to parse album response: %s", raw[:200] if "raw" in dir() else "?")
        fallback["album_description"] = "Erreur d'analyse — sélection par défaut."
        return fallback
    except (anthropic.APIError, httpx.HTTPStatusError) as e:
        logger.error("API error for album: %s", e)
        fallback["album_description"] = "Erreur API — sélection par défaut."
        return fallback
    except Exception as e:
        logger.error("Unexpected album error: %s", e)
        fallback["album_description"] = "Erreur — sélection par défaut."
        return fallback
