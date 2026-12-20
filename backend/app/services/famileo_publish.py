"""Autonomous publishing of the curated gazette to the family Famileo wall.

No browser: a plain httpx client authenticates (direct ``/login_check`` or a
user-provided session file as fallback) then, per photo, does a presigned S3
upload and a create-post call. The API flow mirrors the open-source
``O-Plums/famileo-helper`` reference; only the login is reCAPTCHA-gated.

All user-facing messages are French (project convention). Credentials come
from settings (``.env``) and are never logged.
"""

from __future__ import annotations

import json
import logging
from urllib.parse import unquote

import httpx

from ..config import settings

logger = logging.getLogger(__name__)

FAMILEO_BASE = settings.famileo_base_url

# Famileo error-code → French message (from the reference implementation).
_ERROR_MESSAGES = {
    103: "Quota Famileo atteint pour cette gazette (28 photos). Retire des photos sur Famileo ou attends le prochain envoi.",
    104: "Date de publication refusée par Famileo.",
    5110: "Quota « pleine page » Famileo atteint.",
}


class FamileoError(Exception):
    """A Famileo API/auth failure. ``code`` is Famileo's numeric code when known."""

    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


def build_headers(client: httpx.Client) -> dict[str, str]:
    """The headers every authenticated Famileo API call needs.

    ``X-XSRF-TOKEN`` is the url-decoded value of the ``XSRF-TOKEN`` cookie.
    """
    headers = {
        "Accept": "application/json",
        "X-Requested-With": "XMLHttpRequest",
    }
    xsrf = client.cookies.get("XSRF-TOKEN")
    if xsrf:
        headers["X-XSRF-TOKEN"] = unquote(xsrf)
    return headers


def _login_direct(client: httpx.Client) -> bool:
    """Try the credentialed login. True iff a session cookie was obtained."""
    if not settings.famileo_email or not settings.famileo_password:
        return False
    try:
        # No need to follow the redirect: the session cookie is set on the
        # 302 response itself, and we only care whether we got one.
        client.post(
            "/login_check",
            data={
                "_username": settings.famileo_email,
                "_password": settings.famileo_password,
            },
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:
        logger.warning("Famileo direct login failed: %s", exc)
        return False
    return "PHPSESSID" in client.cookies


def _load_session(client: httpx.Client) -> bool:
    """Load a fallback session file (list of cookie dicts). True iff it yielded
    a usable session cookie."""
    path = settings.famileo_session_path
    try:
        with open(path, encoding="utf-8") as fh:
            cookies = json.load(fh)
    except (OSError, ValueError):
        return False
    if not isinstance(cookies, list):
        return False
    for ck in cookies:
        try:
            client.cookies.set(
                ck["name"], ck["value"],
                domain=ck.get("domain", "www.famileo.com"),
                path=ck.get("path", "/"),
            )
        except (KeyError, TypeError):
            continue
    return "PHPSESSID" in client.cookies


def _has_valid_session(client: httpx.Client) -> bool:
    """Probe the session for real: a cookie alone is not proof of auth (Symfony
    hands out an anonymous PHPSESSID even on a refused login)."""
    try:
        get_pad_id(client)
        return True
    except FamileoError:
        return False


def authenticate(client: httpx.Client) -> None:
    """Ensure ``client`` carries a *valid* Famileo session: direct login first,
    then a fallback session file — each verified with a real API probe so an
    anonymous/unauthenticated cookie does not shadow the fallback. Raises
    FamileoError if neither yields a working session."""
    if _login_direct(client) and _has_valid_session(client):
        return
    if _load_session(client) and _has_valid_session(client):
        return
    raise FamileoError(
        "Connexion à Famileo impossible : le login direct a été refusé "
        "(reCAPTCHA ?) et aucune session de secours n'est disponible. "
        "Fournis une session Famileo pour publier."
    )


_PRESIGN_TYPE = "post.image"


def _mime_for(path: str) -> str:
    low = path.lower()
    if low.endswith(".png"):
        return "image/png"
    if low.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def upload_image(client: httpx.Client, image_path: str) -> str:
    """Presign + upload one image to Famileo storage. Returns the image key to
    attach to a post. Raises FamileoError on a malformed presign or failed upload."""
    import os

    filename = os.path.basename(image_path)
    mime = _mime_for(image_path)
    with open(image_path, "rb") as fh:
        data = fh.read()

    presign = client.post(
        "/api/v1/presigned_urls",
        headers={**build_headers(client), "Content-Type": "application/json"},
        json={"type": _PRESIGN_TYPE},
    )
    if presign.status_code >= 400:
        raise FamileoError(f"Pré-signature Famileo refusée ({presign.status_code}).")
    try:
        signed = presign.json()
    except ValueError as exc:
        raise FamileoError("Réponse de pré-signature Famileo illisible (session expirée ?).") from exc
    form = signed.get("form") if isinstance(signed, dict) else None
    action = (form or {}).get("attributes", {}).get("action")
    inputs = (form or {}).get("inputs")
    if not action or not isinstance(inputs, dict):
        raise FamileoError("Réponse de pré-signature Famileo incomplète.")

    fields = {**inputs, "Content-Type": mime, "X-Amz-Meta-Filename": filename}
    upload = client.post(
        action,
        data=fields,
        files={"file": (filename, data, mime)},
        timeout=120.0,
    )
    if upload.status_code >= 400:
        raise FamileoError(f"Upload de l'image vers Famileo échoué ({upload.status_code}).")

    key = inputs.get("key")
    if not key:
        raise FamileoError("Famileo n'a pas renvoyé de clé d'image.")
    return str(key)


def _famileo_timestamp(dt) -> str:
    """Format a photo datetime as UTC ISO-8601 with a ``Z`` suffix, matching the
    reference client's ``toISOString()``. A naive datetime is read as local
    (``settings.famileo_timezone``) before converting to UTC, so a late-evening
    photo keeps its day."""
    from datetime import timezone

    if dt.tzinfo is None:
        try:
            from zoneinfo import ZoneInfo

            dt = dt.replace(tzinfo=ZoneInfo(settings.famileo_timezone))
        except Exception:
            dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ordered_include_photos(db, edition):
    """Include-photos of an edition, in the same order as the ZIP export:
    moment position, then chronological within a moment."""
    from ..models import FamileoPhoto, GazetteMoment

    moments = (
        db.query(GazetteMoment)
        .filter(GazetteMoment.edition_id == edition.id)
        .order_by(GazetteMoment.position)
        .all()
    )
    from datetime import datetime as _dt

    ordered = []
    for m in moments:
        photos = (
            db.query(FamileoPhoto)
            .filter(FamileoPhoto.moment_id == m.id, FamileoPhoto.include.is_(True))
            .all()
        )
        photos.sort(key=lambda p: (p.taken_at or p.created_at or _dt.min))
        ordered.extend(photos)
    return ordered


def publish_edition(closing, limit: int | None = None) -> dict:
    """Publish the edition's to-publish photos to Famileo, idempotently.

    Returns ``{published, skipped, failed:[{id,error}], quota_reached}``. Photos
    already carrying a ``famileo_post_id`` are skipped; a per-photo failure is
    isolated; a quota error (code 103) stops the run. Auth failures raise
    FamileoError. Synchronous — call via run_in_threadpool."""
    import time
    from datetime import datetime
    from pathlib import Path

    from ..database import SessionLocal
    from ..models import GazetteEdition

    result = {"published": 0, "skipped": 0, "failed": [], "quota_reached": False}
    web_dir = Path(settings.famileo_web_path)

    with SessionLocal() as db:
        edition = (
            db.query(GazetteEdition)
            .filter(GazetteEdition.closing_date == closing)
            .first()
        )
        if edition is None:
            raise FamileoError("Aucune édition de gazette pour cette clôture.")

        ordered = _ordered_include_photos(db, edition)
        todo = [p for p in ordered if not p.famileo_post_id]
        result["skipped"] = len(ordered) - len(todo)
        if limit is not None:
            todo = todo[:limit]

        if todo:
            with httpx.Client(
                base_url=FAMILEO_BASE, timeout=120.0, follow_redirects=True
            ) as client:
                authenticate(client)
                pad_id = get_pad_id(client)
                for i, p in enumerate(todo):
                    src = web_dir / p.web_path if p.web_path else None
                    if not src or not src.is_file():
                        result["failed"].append(
                            {"id": p.id, "error": "Rendu web introuvable."}
                        )
                        continue
                    when = _famileo_timestamp(p.taken_at or p.created_at or datetime.utcnow())
                    try:
                        key = upload_image(client, str(src))
                        wall_id = create_post(
                            client, pad_id,
                            text=(p.caption or ""),
                            image_key=key,
                            published_at=when,
                        )
                    except FamileoError as exc:
                        if exc.code == 103:
                            result["quota_reached"] = True
                            break
                        result["failed"].append({"id": p.id, "error": str(exc)})
                        continue
                    p.famileo_post_id = str(wall_id)
                    p.famileo_published_at = datetime.utcnow()
                    db.commit()
                    result["published"] += 1
                    if i < len(todo) - 1 and settings.famileo_post_delay_seconds:
                        time.sleep(settings.famileo_post_delay_seconds)

        if ordered and all(p.famileo_post_id for p in ordered):
            edition.status = "published"
            db.commit()

    return result


def create_post(
    client: httpx.Client,
    pad_id: str,
    *,
    text: str,
    image_key: str,
    published_at: str,
) -> str:
    """Create one Famileo post (one photo + caption + date). Returns the wall
    post id. Raises FamileoError (with ``code`` set) on a Famileo error such as
    quota reached (103)."""
    fields = [
        ("text", (None, text)),
        ("image", (None, image_key)),
        ("published_at", (None, published_at)),
        ("is_private", (None, "false")),
        ("is_mosaic_excluded", (None, "false")),
        ("is_full_page", (None, "false")),
    ]
    try:
        resp = client.post(
            f"/api/families/{pad_id}/posts",
            params={"return_validation_errors": "1"},
            headers=build_headers(client),
            files=fields,
        )
    except httpx.HTTPError as exc:
        raise FamileoError(f"Famileo injoignable : {exc}") from exc

    body = None
    try:
        body = resp.json()
    except ValueError:
        body = None

    if isinstance(body, dict) and body.get("familyPost"):
        wall_id = body["familyPost"].get("wall_post_id")
        if wall_id is not None:
            return str(wall_id)

    if isinstance(body, dict) and body.get("code") is not None:
        code = body["code"]
        message = _ERROR_MESSAGES.get(code) or f"Famileo a refusé la publication (code {code})."
        raise FamileoError(message, code=code)

    if resp.status_code >= 400:
        raise FamileoError(f"Publication Famileo échouée ({resp.status_code}).")

    raise FamileoError("Réponse Famileo inattendue (post).")


def get_pad_id(client: httpx.Client) -> str:
    """The family's pad id. Raises FamileoError if the session is invalid or no
    pad is found."""
    try:
        resp = client.get(
            "/api/user/pad",
            params={"include_subscription_when_no_manager": "true"},
            headers=build_headers(client),
        )
    except httpx.HTTPError as exc:
        raise FamileoError(f"Famileo injoignable : {exc}") from exc
    if resp.status_code in (401, 403) or resp.is_redirect:
        raise FamileoError("Session Famileo expirée ou invalide.")
    try:
        payload = resp.json()
    except ValueError as exc:
        raise FamileoError("Réponse Famileo inattendue (pad).") from exc
    pads = payload.get("pads") if isinstance(payload, dict) else payload
    if not pads:
        raise FamileoError("Aucun pad Famileo trouvé pour cette session.")

    # When the account belongs to several families, never guess: pick the
    # configured one and fail loudly if it's absent (so we never post to the
    # wrong family).
    want_code = (settings.famileo_family_code or "").strip()
    want_id = (settings.famileo_pad_id or "").strip()
    if want_code:
        match = next((p for p in pads if str(p.get("family_code")) == want_code), None)
        if match is None:
            raise FamileoError(
                f"Famille Famileo « {want_code} » introuvable pour ce compte."
            )
        return str(match["pad_id"])
    if want_id:
        match = next((p for p in pads if str(p.get("pad_id")) == want_id), None)
        if match is None:
            raise FamileoError(f"Pad Famileo {want_id} introuvable pour ce compte.")
        return str(match["pad_id"])
    return str(pads[0]["pad_id"])
