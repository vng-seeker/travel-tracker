"""Pre-built trip download archives.

We don't stream a fresh ZIP per click: for a wedding-size trip with thousands
of originals, building the archive on the fly would tie up the server for
minutes on every visitor download. Instead the admin clicks "Préparer", we
build the ZIP once into `download_storage_path/`, and visitors stream the
finished file (served like any other authenticated media).

Two formats:
    - "web"      : the downscaled JPEGs (≈1920px). Light, viewable on any
                   screen, ideal for sharing with family.
    - "original" : the photos as uploaded (HEIC already converted to JPEG by
                   `save_photo`). Heavy.

Status transitions on Trip.zip_<format>_status:
    idle -> building -> ready  (success)
                     -> error  (failure)
    ready -> stale  (when new photos arrive: kept downloadable, badge nudges
                     admin to rebuild).
"""
import logging
import secrets
import zipfile
from datetime import datetime
from pathlib import Path

from sqlalchemy.orm import Session

from ..config import settings
from ..database import SessionLocal
from ..models import Folder, Photo, Trip

logger = logging.getLogger(__name__)


FORMATS = ("web", "original")
KINDS = ("trip", "folder")


def _attr_prefix(fmt: str) -> str:
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt}")
    return f"zip_{fmt}"


def _set(obj, fmt: str, **fields) -> None:
    """Set zip_<fmt>_<field> on any archive-bearing row (Trip or Folder)."""
    prefix = _attr_prefix(fmt)
    for k, v in fields.items():
        setattr(obj, f"{prefix}_{k}", v)


def _load_target(db: Session, kind: str, target_id: int):
    if kind == "trip":
        return db.query(Trip).filter(Trip.id == target_id).first()
    if kind == "folder":
        return db.query(Folder).filter(Folder.id == target_id).first()
    raise ValueError(f"unknown kind {kind}")


def _slugify(s: str) -> str:
    keep = []
    for c in s:
        if c.isalnum():
            keep.append(c)
        elif c in " -_":
            keep.append("-")
    out = "".join(keep).strip("-").lower()
    return out or "voyage"


def _archive_member_name(photo: Photo, index: int, fmt: str) -> str:
    """Filename inside the archive — keep it predictable and unique.

    Photos in a trip may share `original_name` (Camera #4567 from two phones),
    so we prefix with chronological index. Date prefix helps people sort the
    extracted folder.
    """
    date_part = ""
    if photo.taken_at:
        date_part = photo.taken_at.strftime("%Y%m%d_%H%M%S_")
    base = photo.original_name or photo.filename
    base_stem = Path(base).stem
    base_ext = Path(base).suffix.lower() or (".jpg" if fmt == "web" else ".jpg")
    if fmt == "web":
        base_ext = ".jpg"
    return f"{index:04d}_{date_part}{base_stem}{base_ext}"


def _photos_for(kind: str, target_id: int, fmt: str, db: Session) -> list[Photo]:
    q = db.query(Photo)
    if kind == "trip":
        q = q.filter(Photo.trip_id == target_id)
    else:
        # A folder archive includes the folder's photos and those of its subtree.
        from .folders import folder_and_descendants
        q = q.filter(Photo.folder_id.in_(folder_and_descendants(db, target_id)))
    if fmt == "web":
        q = q.filter(Photo.web_path.isnot(None))
    photos = q.order_by(Photo.taken_at.asc().nullslast(), Photo.id.asc()).all()
    return photos


def mark_stale(obj) -> None:
    """Called when a target's photo set changes after a build (Trip or Folder)."""
    for fmt in FORMATS:
        status_attr = f"{_attr_prefix(fmt)}_status"
        if getattr(obj, status_attr) == "ready":
            setattr(obj, status_attr, "stale")


def build_archive(kind: str, target_id: int, fmt: str) -> None:
    """Build a ZIP synchronously for a trip or a folder. Designed to run on a
    background asyncio task via `asyncio.to_thread(...)`, so it's a regular sync
    function."""
    if fmt not in FORMATS:
        raise ValueError(f"unknown format {fmt}")
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind}")

    with SessionLocal() as db:
        target = _load_target(db, kind, target_id)
        if not target:
            return
        _set(target, fmt, status="building")
        db.commit()
        target_name = target.name

    out_dir = Path(settings.download_storage_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    # Random suffix → no conflicts when rebuilding while a previous file may
    # still be on disk; old file is removed at the end.
    filename = f"{kind}-{target_id}-{fmt}-{_slugify(target_name)}-{secrets.token_hex(4)}.zip"
    dest = out_dir / filename

    try:
        with SessionLocal() as db:
            photos = _photos_for(kind, target_id, fmt, db)
        if not photos:
            with SessionLocal() as db:
                target = _load_target(db, kind, target_id)
                _set(target, fmt, status="error", filename=None, size=None,
                     built_at=None, photo_count=0)
                db.commit()
            return

        photo_count = 0
        base = (
            Path(settings.web_storage_path) if fmt == "web"
            else Path(settings.photo_storage_path)
        )
        # ZIP_STORED: photos are already compressed; deflate would just waste CPU.
        with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as zf:
            for idx, p in enumerate(photos, start=1):
                src_name = p.web_path if fmt == "web" else p.filename
                if not src_name:
                    continue
                src_path = base / src_name
                if not src_path.is_file():
                    logger.warning("skipping missing source %s", src_path)
                    continue
                arcname = _archive_member_name(p, idx, fmt)
                zf.write(src_path, arcname)
                photo_count += 1

        size = dest.stat().st_size

        with SessionLocal() as db:
            target = _load_target(db, kind, target_id)
            old_filename = getattr(target, f"{_attr_prefix(fmt)}_filename")
            _set(
                target, fmt,
                status="ready",
                filename=filename,
                size=size,
                built_at=datetime.utcnow(),
                photo_count=photo_count,
            )
            db.commit()

        if old_filename and old_filename != filename:
            try:
                (out_dir / old_filename).unlink()
            except OSError:
                pass

    except Exception:
        logger.exception("Failed to build %s archive for %s %d", fmt, kind, target_id)
        with SessionLocal() as db:
            target = _load_target(db, kind, target_id)
            if target:
                _set(target, fmt, status="error")
                db.commit()
        try:
            dest.unlink()
        except OSError:
            pass


def delete_archives(obj) -> None:
    """Best-effort cleanup of on-disk archive files for one target (Trip/Folder)."""
    out_dir = Path(settings.download_storage_path)
    for fmt in FORMATS:
        fname = getattr(obj, f"{_attr_prefix(fmt)}_filename")
        if fname:
            try:
                (out_dir / fname).unlink()
            except OSError:
                pass
