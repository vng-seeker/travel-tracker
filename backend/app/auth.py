"""Authentication and access control.

Two kinds of session, both carried in one signed HttpOnly cookie:

- **owner**  : `{"admin": true}` — full read/write on everything.
- **visitor**: `{"shares": [share_id, ...]}` — read-only access to the trips
  whose share link they unlocked. The share ids are re-validated against the
  DB on every request, so revoking or expiring a link cuts access immediately,
  even for visitors who already unlocked it.

The cookie is signed (HMAC-SHA256) but **not** encrypted; it only ever holds
trip ids and a role flag, never secrets. Passwords (owner + per-share) are
verified server-side. No third-party crypto deps — stdlib only.
"""
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from pathlib import Path

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db

logger = logging.getLogger(__name__)

COOKIE_NAME = "mn_session"
_SCRYPT = dict(n=2 ** 14, r=8, p=1, dklen=32)


# ── base64url helpers (no padding) ──────────────────────────

def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


# ── secret key (persisted so sessions survive a restart) ────

def _load_secret_key() -> str:
    if settings.secret_key:
        return settings.secret_key
    key_path = Path(settings.photo_storage_path).parent / ".secret_key"
    try:
        if key_path.exists():
            return key_path.read_text().strip()
        key = secrets.token_urlsafe(48)
        key_path.write_text(key)
        key_path.chmod(0o600)
        logger.info("Generated a persistent session secret at %s", key_path)
        return key
    except OSError:
        # Last resort: ephemeral key (sessions reset on restart).
        logger.warning("Could not persist a secret key; using an ephemeral one.")
        return secrets.token_urlsafe(48)


_SECRET_KEY = _load_secret_key()


# ── signed token (payload.signature) ────────────────────────

def _sign(payload: dict) -> str:
    body = _b64e(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    sig = hmac.new(_SECRET_KEY.encode(), body.encode(), hashlib.sha256).digest()
    return f"{body}.{_b64e(sig)}"


def _unsign(token: str) -> dict | None:
    try:
        body, sig = token.split(".", 1)
        expected = hmac.new(_SECRET_KEY.encode(), body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(_b64d(sig), expected):
            return None
        payload = json.loads(_b64d(body))
        if payload.get("exp", 0) < time.time():
            return None
        return payload
    except Exception:
        return None


# ── password hashing (scrypt) for per-share passwords ───────

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"{_b64e(salt)}${_b64e(dk)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt_b64, dk_b64 = stored.split("$", 1)
        dk = hashlib.scrypt(password.encode(), salt=_b64d(salt_b64), **_SCRYPT)
        return hmac.compare_digest(dk, _b64d(dk_b64))
    except Exception:
        return False


def verify_admin_password(password: str) -> bool:
    """Constant-time check against the configured owner password."""
    if not settings.admin_password:
        return False
    return hmac.compare_digest(password.encode(), settings.admin_password.encode())


# ── session read / write ────────────────────────────────────

def get_session(request: Request) -> dict:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        return {}
    return _unsign(token) or {}


def _set_cookie(response: Response, payload: dict, max_age: int) -> None:
    payload = {**payload, "exp": int(time.time()) + max_age}
    response.set_cookie(
        COOKIE_NAME,
        _sign(payload),
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


def login_owner(response: Response) -> None:
    _set_cookie(response, {"admin": True}, settings.session_max_age)


def grant_share(request: Request, response: Response, share_id: int) -> None:
    """Add `share_id` to the visitor's set of unlocked links (merging with any
    existing visitor session). Owners keep their admin session untouched."""
    current = get_session(request)
    if current.get("admin"):
        return
    ids = set(current.get("shares", []))
    ids.add(share_id)
    _set_cookie(response, {"shares": sorted(ids)}, settings.share_session_max_age)


def clear_session(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


# ── access predicates / dependencies ────────────────────────

def is_admin(session: dict) -> bool:
    return bool(session.get("admin"))


def can_access_trip(db, session: dict, trip_id: int) -> bool:
    """Owner sees everything. A visitor sees a trip only if one of the share
    links they unlocked is still valid (not revoked, not expired) AND points to
    this trip — checked against the DB so revocation takes effect immediately."""
    if is_admin(session):
        return True
    share_ids = session.get("shares") or []
    if not share_ids:
        return False
    from .models import TripShare  # local import avoids any import-order issues
    shares = (
        db.query(TripShare)
        .filter(TripShare.id.in_(share_ids), TripShare.trip_id == trip_id)
        .all()
    )
    return any(s.is_valid() for s in shares)


def require_admin(request: Request) -> dict:
    """FastAPI dependency: 401 unless the owner is logged in."""
    session = get_session(request)
    if not is_admin(session):
        raise HTTPException(status_code=401, detail="Authentification requise")
    return session


def require_trip_access(trip_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    """FastAPI dependency for `/api/trips/{trip_id}/...` reads: allows the owner
    or a visitor who unlocked a still-valid share for this trip. `trip_id` is
    taken from the path parameter automatically."""
    session = get_session(request)
    if not can_access_trip(db, session, trip_id):
        raise HTTPException(status_code=401, detail="Accès non autorisé")
    return session
