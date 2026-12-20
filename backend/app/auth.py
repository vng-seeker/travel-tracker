"""Authentication and access control.

Two kinds of session, both carried in one signed HttpOnly cookie:

- **admin**  : `{"admin": true, "user": "<username>"}` — one of the users in
  the `users` table; full read/write on everything.
- **visitor**: `{"shares": [share_id, ...]}` — read-only access to the trips
  whose share link they unlocked. The share ids are re-validated against the
  DB on every request, so revoking or expiring a link cuts access immediately,
  even for visitors who already unlocked it.

The cookie is signed (HMAC-SHA256) but **not** encrypted; it only ever holds
trip ids, the username, and a role flag — never secrets. Passwords are stored
hashed (scrypt) in the `users` table. No third-party crypto deps — stdlib only.
"""
import base64
import hashlib
import hmac
import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db, SessionLocal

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


def verify_user_credentials(db: Session, username: str, password: str):
    """Look up the user and verify the password. Returns the User row on
    success, None otherwise. Constant-time on the hash comparison (scrypt)."""
    from .models import User
    if not username or not password:
        return None
    user = db.query(User).filter(User.username == username).first()
    if not user:
        return None
    if not verify_password(password, user.password_hash):
        return None
    return user


def seed_initial_admin(db: Session) -> None:
    """Create the `admin` user from ADMIN_PASSWORD on first boot (idempotent).

    Once the user table has at least one row, the env var is ignored — admins
    are managed through the UI. The legacy ADMIN_PASSWORD stays useful only
    as a bootstrap secret.
    """
    from .models import User
    if not settings.admin_password:
        return
    existing = db.query(User).filter(User.username == "admin").first()
    if existing:
        return
    user = User(username="admin", password_hash=hash_password(settings.admin_password))
    db.add(user)
    db.commit()
    logger.info("Seeded initial admin user from ADMIN_PASSWORD")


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


def login_owner(response: Response, username: str, session_version: int) -> None:
    """Issue an owner cookie bound to the user and their current session version.
    require_admin re-checks both against the DB, so a password reset or a delete
    invalidates the cookie immediately."""
    payload: dict = {"admin": True, "user": username, "sv": session_version}
    _set_cookie(response, payload, settings.session_max_age)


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


@dataclass
class FolderAccess:
    """What a session may do within one trip, resolved against live share rows.

    `read_all`/`download_all` cover the whole event (incl. *unfiled* photos);
    `read_folders`/`download_folders` are the specific folders unlocked by
    folder-scoped shares. Download rights are tracked per-folder because a
    visitor may hold one link granting download on folder A and another granting
    read-only on folder B."""
    is_owner: bool = False
    read_all: bool = False
    download_all: bool = False
    read_folders: set[int] = field(default_factory=set)
    download_folders: set[int] = field(default_factory=set)

    def any_read(self) -> bool:
        return self.is_owner or self.read_all or bool(self.read_folders)

    def can_read_folder(self, folder_id: int) -> bool:
        return self.is_owner or self.read_all or folder_id in self.read_folders

    def can_download_folder(self, folder_id: int) -> bool:
        return self.is_owner or self.download_all or folder_id in self.download_folders

    def can_read_photo(self, folder_id: int | None) -> bool:
        # An unfiled photo (folder_id is None) is only visible to whole-event grants.
        if self.is_owner or self.read_all:
            return True
        return folder_id is not None and folder_id in self.read_folders

    def can_download_photo(self, folder_id: int | None) -> bool:
        if self.is_owner or self.download_all:
            return True
        return folder_id is not None and folder_id in self.download_folders


def folder_access(db, session: dict, trip_id: int) -> FolderAccess:
    """Resolve the session's read/download rights on a trip, per folder.

    Share ids in the cookie are re-validated against the DB on every call, so a
    revoked/expired link cuts access immediately. A `scope_all` share unlocks the
    whole event; otherwise only the folders in `share_folders`."""
    if is_admin(session):
        return FolderAccess(is_owner=True, read_all=True, download_all=True)
    fa = FolderAccess()
    share_ids = session.get("shares") or []
    if not share_ids:
        return fa
    from .models import TripShare  # local import avoids any import-order issues
    shares = (
        db.query(TripShare)
        .filter(TripShare.id.in_(share_ids), TripShare.trip_id == trip_id)
        .all()
    )
    from .services.folders import descendant_ids  # local import avoids import cycle
    for s in shares:
        if not s.is_valid():
            continue
        if s.scope_all:
            fa.read_all = True
            if s.can_download:
                fa.download_all = True
        else:
            # A folder-scoped share grants its folders AND all their sub-folders.
            fids = descendant_ids(db, trip_id, {f.id for f in s.folders})
            fa.read_folders |= fids
            if s.can_download:
                fa.download_folders |= fids
    return fa


def can_access_trip(db, session: dict, trip_id: int) -> bool:
    """True if the session has any read access to the trip (owner, whole-event
    share, or a folder-scoped share). Fine-grained per-folder filtering is done
    by callers via `folder_access`."""
    return folder_access(db, session, trip_id).any_read()


def require_admin(request: Request) -> dict:
    """FastAPI dependency: 401 unless a valid owner is logged in.

    Beyond the signed-cookie check, the session is re-validated against the DB:
    the named user must still exist and the cookie's `sv` must match the user's
    current `session_version`. This makes deletion and password reset revoke
    existing cookies immediately (they otherwise live until `exp`). A short-lived
    session is opened and closed here, not held for the request's duration."""
    session = get_session(request)
    if not is_admin(session):
        raise HTTPException(status_code=401, detail="Authentification requise")
    username = session.get("user")
    if not username:
        # Legacy cookie with no bound user — force a fresh login.
        raise HTTPException(status_code=401, detail="Authentification requise")
    from .models import User
    db = SessionLocal()
    try:
        user = db.query(User).filter(User.username == username).first()
        if user is None or session.get("sv") != user.session_version:
            raise HTTPException(status_code=401, detail="Authentification requise")
    finally:
        db.close()
    return session


def require_trip_access(trip_id: int, request: Request, db: Session = Depends(get_db)) -> dict:
    """FastAPI dependency for `/api/trips/{trip_id}/...` reads: allows the owner
    or a visitor who unlocked a still-valid share for this trip. `trip_id` is
    taken from the path parameter automatically."""
    session = get_session(request)
    if not can_access_trip(db, session, trip_id):
        raise HTTPException(status_code=401, detail="Accès non autorisé")
    return session
