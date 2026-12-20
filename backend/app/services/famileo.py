"""Gazette Famileo — cycle maths and ingest-token verification.

The gazette closes every `famileo_cycle_days` (28) days, on the Sunday 23:59
Europe/Paris anchored by `settings.famileo_reference_closing`. There is no
scheduler: the "current" edition is derived from today's date on demand.
"""
from __future__ import annotations

import hashlib
import io
import logging
import secrets
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pillow_heif
from PIL import Image
from sqlalchemy.orm import Session

from ..config import settings

if TYPE_CHECKING:
    from ..models import FamileoToken

pillow_heif.register_heif_opener()

logger = logging.getLogger(__name__)

# Only phone photos: JPEG and HEIC. (image/heif is the same container as heic.)
ALLOWED_CONTENT_TYPES = {"image/jpeg", "image/heic", "image/heif"}
ALLOWED_EXTENSIONS = {".jpg", ".jpeg", ".heic", ".heif"}

# Guard against decompression bombs: a tiny file can declare huge dimensions and
# blow up memory on decode. 120 MP covers the largest phone sensors (108/48 MP)
# with margin while rejecting the >gigapixel images a bomb uses. Enforced by the
# explicit size check in save_famileo_image (below). We deliberately do NOT raise
# Pillow's global Image.MAX_IMAGE_PIXELS, so its default ceiling keeps protecting
# the rest of the app (trip uploads).
MAX_PIXELS = 120_000_000


# ── Cycle maths ──────────────────────────────────────────────

def reference_closing() -> date | None:
    """Parse the configured anchor closing date, or None if unset/invalid."""
    raw = (settings.famileo_reference_closing or "").strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        logger.warning("FAMILEO_REFERENCE_CLOSING is not a valid ISO date: %r", raw)
        return None


def current_closing(today: date | None = None) -> date | None:
    """The closing date of the edition currently being filled: the smallest
    closing on or after `today`. None if the cycle is not configured."""
    ref = reference_closing()
    if ref is None:
        return None
    if today is None:
        today = date.today()
    cycle = settings.famileo_cycle_days
    # Number of whole cycles between ref and today (can be negative).
    delta = (today - ref).days
    n = -(-delta // cycle)  # ceil division → first closing >= today
    return ref + timedelta(days=n * cycle)


def period_bounds(closing: date) -> tuple[datetime, datetime]:
    """Half-open-ish window a closing covers, as naive local datetimes to compare
    against a photo's (naive, local) `taken_at`: start < taken_at <= end, where
    `end` is the closing Sunday 23:59:59 and `start` the previous closing's."""
    end = datetime(closing.year, closing.month, closing.day, 23, 59, 59)
    start = end - timedelta(days=settings.famileo_cycle_days)
    return start, end


def parse_taken_at(raw: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp from iOS into a NAIVE local datetime, matching
    how EXIF DateTimeOriginal is stored (phone-local, no tzinfo). A tz-aware input
    is converted to the configured famileo timezone, then made naive."""
    if not raw:
        return None
    s = raw.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        return None
    if dt.tzinfo is not None:
        try:
            from zoneinfo import ZoneInfo
            dt = dt.astimezone(ZoneInfo(settings.famileo_timezone))
        except Exception:
            pass
        dt = dt.replace(tzinfo=None)
    return dt


def closing_label(closing: date) -> str:
    """French display label, e.g. « clôture le dimanche 17 janvier 2027 »."""
    mois = ["", "janvier", "février", "mars", "avril", "mai", "juin", "juillet",
            "août", "septembre", "octobre", "novembre", "décembre"]
    return f"clôture le dimanche {closing.day} {mois[closing.month]} {closing.year}"


# ── Image storage (separate from trip galleries) ─────────────

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def allowed_upload(content_type: str | None, filename: str) -> bool:
    """Accept only JPEG/HEIC, checked on both the declared type and extension."""
    ext = Path(filename or "").suffix.lower()
    ct = (content_type or "").split(";")[0].strip().lower()
    return ext in ALLOWED_EXTENSIONS and (not ct or ct in ALLOWED_CONTENT_TYPES)


def save_famileo_image(file_bytes: bytes, original_name: str) -> dict:
    """Persist a gazette photo under the famileo dirs: original (HEIC→JPEG),
    a thumbnail and a web rendition. Returns filenames + decoded dimensions."""
    ext = Path(original_name).suffix.lower()
    out_ext = ".jpg" if ext in (".heic", ".heif") else ext
    stem = uuid.uuid4().hex
    filename = f"{stem}{out_ext}"

    img = Image.open(io.BytesIO(file_bytes))
    # Dimensions are known right after open(), before the pixels are decoded —
    # reject an oversized image here rather than after allocating for it.
    w, h = img.size
    if w * h > MAX_PIXELS:
        raise ValueError(f"image trop grande ({w}x{h} px, max {MAX_PIXELS})")
    img = img.convert("RGB")
    width, height = img.width, img.height

    orig_dest = Path(settings.famileo_storage_path) / filename
    img.save(orig_dest, "JPEG", quality=92)

    # Thumbnail
    thumb_name = f"thumb_{stem}.jpg"
    tw = settings.thumbnail_width
    ratio = tw / img.width
    thumb = img.resize((tw, max(1, int(img.height * ratio))), Image.LANCZOS)
    thumb.save(Path(settings.famileo_thumbnail_path) / thumb_name, "JPEG", quality=85)

    # Web rendition
    web_name = f"web_{stem}.jpg"
    web = img
    max_side = max(img.width, img.height)
    if max_side > settings.web_max_width:
        r = settings.web_max_width / max_side
        web = img.resize((int(img.width * r), int(img.height * r)), Image.LANCZOS)
    web.save(Path(settings.famileo_web_path) / web_name, "JPEG",
             quality=settings.web_quality, optimize=True)

    return {
        "filename": filename,
        "thumbnail_path": thumb_name,
        "web_path": web_name,
        "width": width,
        "height": height,
    }


# ── Ingest token verification ────────────────────────────────

def generate_token_plaintext() -> str:
    """A fresh opaque Bearer token (URL-safe, ~43 chars)."""
    return secrets.token_urlsafe(32)


def verify_ingest_token(db: Session, presented: str) -> "FamileoToken | None":
    """Return the matching non-revoked FamileoToken for a presented plaintext
    Bearer token, or None. Narrowed by stored prefix before the scrypt check so
    we hash at most one candidate per request. Touches `last_used_at` on success.
    """
    from ..auth import verify_password
    from ..models import FamileoToken

    if not presented:
        return None
    prefix = presented[:8]
    candidates = (
        db.query(FamileoToken)
        .filter(FamileoToken.revoked.is_(False), FamileoToken.prefix == prefix)
        .all()
    )
    for tok in candidates:
        if verify_password(presented, tok.token_hash):
            tok.last_used_at = datetime.utcnow()
            db.commit()
            return tok
    return None
