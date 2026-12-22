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


# HEIF/HEIC "ftyp" brands (the HEIC container is just HEIF with an image brand).
_HEIF_BRANDS = {
    b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis",
    b"hevm", b"hevs", b"mif1", b"msf1", b"heif",
}


def sniff_image(data: bytes) -> str | None:
    """Identify the real image type from its magic bytes, independent of the
    filename or declared content-type (both unreliable when the sender is an
    iOS Shortcut — a photo's 'Name' can lack an extension). Returns 'jpeg',
    'heic' or None."""
    if len(data) < 12:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return "jpeg"
    if data[4:8] == b"ftyp" and data[8:12] in _HEIF_BRANDS:
        return "heic"
    return None


def save_famileo_image(file_bytes: bytes, original_name: str) -> dict:
    """Persist a gazette photo under the famileo dirs: original (HEIC→JPEG),
    a thumbnail and a web rendition. Returns filenames + decoded dimensions."""
    ext = Path(original_name).suffix.lower()
    # HEIC is re-encoded to JPEG; any unknown/missing extension (an iOS photo
    # 'Name' without a suffix) also falls back to .jpg so the stored file is served.
    out_ext = ext if ext in (".jpg", ".jpeg") else ".jpg"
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


def global_known_people(db: Session) -> list[dict]:
    """All identities with their face embeddings, from every source (trip +
    gazette). Shape expected by ``find_matching_person``:
    ``[{"person_id": int, "embeddings": [bytes, ...]}]``. The single source of
    truth for who the matcher may recognise, app-wide."""
    from ..models import Person, Face

    result = []
    for person in db.query(Person).all():
        embeddings = [
            f.embedding
            for f in db.query(Face).filter(Face.person_id == person.id).all()
            if f.embedding
        ]
        if embeddings:
            result.append({"person_id": person.id, "embeddings": embeddings})
    return result


def detect_and_store_famileo_faces(db: Session, photo, known_people=None) -> int:
    """Detect faces on a gazette photo, store them (``famileo_photo_id``) with
    their embeddings, and auto-match against ``known_people`` (``confirmed=False``
    — a name only reaches a caption once the owner confirms it). Idempotent:
    no-op if the photo was already scanned (``faces_scanned``), even when that
    scan found no face. Crash-proof: returns 0 on any error. Returns the number
    of faces stored. ``known_people`` defaults to the global identity set."""
    from ..models import Face
    from .face_detection import detect_faces, find_matching_person

    existing = db.query(Face).filter(Face.famileo_photo_id == photo.id).count()
    if photo.faces_scanned or existing:
        return existing

    src = Path(settings.famileo_storage_path) / photo.filename
    try:
        detected = detect_faces(str(src))
    except Exception:
        # A transient failure (model load, I/O) must NOT mark the photo scanned,
        # or the backfill — whose whole job is recovery — could never retry it.
        logger.warning("Face detection failed for gazette photo %s", photo.id, exc_info=True)
        return 0

    if known_people is None:
        known_people = global_known_people(db)

    for fd in detected:
        pid = find_matching_person(fd["embedding"], known_people) if known_people else None
        db.add(Face(
            famileo_photo_id=photo.id,
            person_id=pid,
            confirmed=False,
            embedding=fd["embedding"],
            crop_path=fd.get("crop_path"),
            bbox_x=fd.get("bbox_x", 0),
            bbox_y=fd.get("bbox_y", 0),
            bbox_w=fd.get("bbox_w", 0),
            bbox_h=fd.get("bbox_h", 0),
            confidence=fd.get("confidence", 0),
        ))
    photo.face_count = len(detected)
    photo.faces_scanned = True
    db.flush()
    return len(detected)


def prepare_edition(closing: date) -> int:
    """Build (or rebuild) the draft for the edition closing on `closing`.

    Synchronous and CPU-heavy (image signals + face counting) — call it via
    run_in_threadpool. Uses its own DB session. Idempotent: re-running clears the
    edition's previous assignment and moments, but preserves any caption the
    owner already edited on a photo that stays selected. Returns the edition id.
    """
    from pathlib import Path
    from ..database import SessionLocal
    from ..models import FamileoPhoto, GazetteEdition, GazetteMoment
    from . import famileo_select as sel

    start, end = period_bounds(closing)
    with SessionLocal() as db:
        edition = db.query(GazetteEdition).filter(GazetteEdition.closing_date == closing).first()
        if edition is None:
            edition = GazetteEdition(closing_date=closing, status="draft")
            db.add(edition)
            db.commit()
            db.refresh(edition)

        in_period = [
            p for p in db.query(FamileoPhoto).all()
            if (p.taken_at or p.created_at) and start < (p.taken_at or p.created_at) <= end
        ]

        # Compute any missing per-photo signals once, then persist them.
        for p in in_period:
            if p.phash is None:
                src = Path(settings.famileo_storage_path) / p.filename
                sig = sel.compute_signals(src)
                p.phash = sig["phash"]
                p.blur_score = sig["blur_score"]
                p.is_screenshot = sig["is_screenshot"]
                if sig["width"]:
                    p.width = sig["width"]
                if sig["height"]:
                    p.height = sig["height"]
                p.processing_status = "done"
        db.commit()

        # Face recognition on the gazette photos (identities shared with trips):
        # stores faces + embeddings, sets face_count (used by selection below),
        # and auto-matches against known people (unconfirmed). Idempotent.
        known = global_known_people(db)
        for p in in_period:
            detect_and_store_famileo_faces(db, p, known_people=known)
        db.commit()

        cands = [
            sel.Cand(
                id=p.id, taken_at=(p.taken_at or p.created_at), city=p.city,
                phash=p.phash, blur_score=p.blur_score, is_screenshot=bool(p.is_screenshot),
                face_count=p.face_count or 0, width=p.width or 0, height=p.height or 0,
            )
            for p in in_period
        ]
        chosen = sel.select(cands)

        # Idempotent rebuild: detach the edition's current photos, drop its moments.
        db.query(FamileoPhoto).filter(FamileoPhoto.edition_id == edition.id).update(
            {"edition_id": None, "moment_id": None, "is_candidate": False}
        )
        db.query(GazetteMoment).filter(GazetteMoment.edition_id == edition.id).delete()
        db.commit()

        by_id = {p.id: p for p in in_period}
        for pos, moment_cands in enumerate(chosen):
            first = moment_cands[0]
            moment = GazetteMoment(
                edition_id=edition.id, position=pos,
                started_at=first.taken_at, city=first.city,
            )
            db.add(moment)
            db.flush()
            for c in moment_cands:
                p = by_id[c.id]
                p.edition_id = edition.id
                p.moment_id = moment.id
                p.is_candidate = True
                p.include = True  # "à publier" defaults on for an auto-selected photo
        edition.status = "draft"
        edition.prepared_at = datetime.utcnow()
        db.commit()
        return edition.id


def included_photos_ordered(db: Session, edition) -> list:
    """An edition's « à publier » photos, in moment-position then chronological
    order — the canonical order for export, publish and the souvenir PDF."""
    from ..models import FamileoPhoto, GazetteMoment

    moments = (
        db.query(GazetteMoment)
        .filter(GazetteMoment.edition_id == edition.id)
        .order_by(GazetteMoment.position)
        .all()
    )
    ordered: list = []
    for m in moments:
        photos = (
            db.query(FamileoPhoto)
            .filter(FamileoPhoto.moment_id == m.id, FamileoPhoto.include.is_(True))
            .all()
        )
        photos.sort(key=lambda p: (p.taken_at or p.created_at or datetime.min))
        ordered.extend(photos)
    return ordered


def build_export(closing: date) -> tuple[str, str] | None:
    """Zip the edition's to-publish photos (web renditions) + a legendes.txt, in
    moment then chronological order. Returns (zip_path, download_name) or None if
    there is nothing to export. Synchronous — call via run_in_threadpool."""
    import zipfile
    from pathlib import Path
    from ..database import SessionLocal
    from ..models import FamileoPhoto, GazetteEdition, GazetteMoment

    with SessionLocal() as db:
        edition = db.query(GazetteEdition).filter(GazetteEdition.closing_date == closing).first()
        if edition is None:
            return None
        moments = (
            db.query(GazetteMoment)
            .filter(GazetteMoment.edition_id == edition.id)
            .order_by(GazetteMoment.position)
            .all()
        )
        ordered: list[FamileoPhoto] = []
        for m in moments:
            photos = (
                db.query(FamileoPhoto)
                .filter(FamileoPhoto.moment_id == m.id, FamileoPhoto.include.is_(True))
                .all()
            )
            photos.sort(key=lambda p: (p.taken_at or p.created_at or datetime.min))
            ordered.extend(photos)
        if not ordered:
            return None

        stamp = closing.isoformat()
        zip_name = f"gazette-{stamp}.zip"
        zip_path = Path(settings.famileo_export_path) / zip_name
        legendes = [f"# Gazette — {closing_label(closing)}", ""]
        web_dir = Path(settings.famileo_web_path)

        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for i, p in enumerate(ordered, start=1):
                arc = f"{i:02d}.jpg"
                src = web_dir / p.web_path if p.web_path else None
                if src and src.is_file():
                    zf.write(src, arc)
                when = p.taken_at.strftime("%Y-%m-%d") if p.taken_at else "date inconnue"
                where = f" — {p.city}" if p.city else ""
                legendes.append(f"[{i:02d}] {arc}  ({when}{where})")
                legendes.append(p.caption or "(pas de légende)")
                legendes.append("")
            zf.writestr("legendes.txt", "\n".join(legendes))

        edition.status = "exported"
        db.commit()
        return str(zip_path), zip_name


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
