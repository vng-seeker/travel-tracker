"""Import photos from one or several ZIP archives.

Workflow:
    1. The HTTP handler streams uploaded ZIPs to disk under `zip_staging/`.
    2. A background worker calls `extract_and_ingest_zip(...)` for each file.
    3. For every member that looks like a photo, we read its bytes, run the
       normal pipeline (save + thumbnail + web version + EXIF), insert the
       Photo row in `pending` state, and enqueue it for AI processing.
    4. The staging file is deleted afterwards.

We accept the same extensions as direct upload (see `services.photos`). MacOS
double-files (`__MACOSX/`, `._...`) and any non-photo content are silently
skipped. Path traversal in the archive is refused.
"""
import asyncio
import logging
import os
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from ..config import settings
from ..models import Photo, Folder
from .photos import (
    ALLOWED_EXTENSIONS,
    generate_thumbnail,
    generate_web_version,
    save_photo,
    validate_extension,
)
from .exif import extract_metadata_from_bytes
from .geocoding import reverse_geocode

logger = logging.getLogger(__name__)

# Hard cap to avoid memory blowups on absurd inputs (a single photo above this
# is almost certainly camera RAW, which we don't support anyway).
_PER_FILE_LIMIT = 200 * 1024 * 1024  # 200 MB


@dataclass
class ZipImportResult:
    total: int  # photo-like members found
    imported: int  # successfully ingested
    skipped: int  # non-photo or unreadable
    errors: list[str]
    touched_folders: set[int] = field(default_factory=set)  # leaf folders photos landed in


def _dir_segments(name: str) -> list[str]:
    """Directory components of a ZIP member path (excluding the filename and junk)."""
    rel = name.replace("\\", "/")
    return [s for s in rel.split("/")[:-1] if s and s not in (".", "__MACOSX")]


def _is_junk(name: str) -> bool:
    base = os.path.basename(name)
    if not base or name.endswith("/"):
        return True
    if base.startswith("._"):
        return True
    if name.startswith("__MACOSX/") or "/__MACOSX/" in name:
        return True
    if base.lower() in (".ds_store", "thumbs.db"):
        return True
    return False


async def extract_and_ingest_zip(
    zip_path: Path,
    trip_id: int,
    skip_ai: bool,
    db_factory: Callable,
    enqueue_for_ai: Callable[[int], "asyncio.Future"],
    folder_id: int | None = None,
) -> ZipImportResult:
    """Extract `zip_path` and ingest every photo it contains into `trip_id`
    (optionally placing them in `folder_id`).

    `db_factory()` must return a fresh SQLAlchemy session (typically
    `SessionLocal`). `enqueue_for_ai` is awaited with the new Photo id when AI
    analysis should run (it's a noop in skip_ai/local mode).

    Returns a summary. Never raises on individual photo failures — those go
    into `errors` so the worker can keep going.
    """
    result = ZipImportResult(total=0, imported=0, skipped=0, errors=[])

    # Recreate the ZIP's directory tree as nested Folders under `folder_id`
    # (the folder chosen at upload, or root). Cache resolved paths so each
    # directory is created/looked up once. Single-threaded per ZIP → no race.
    folder_cache: dict[tuple[str, ...], int | None] = {(): folder_id}

    def resolve_folder(segments: list[str]) -> int | None:
        key = tuple(segments)
        if key in folder_cache:
            return folder_cache[key]
        parent = resolve_folder(segments[:-1])
        seg = segments[-1][:255]
        with db_factory() as db:
            existing = (
                db.query(Folder)
                .filter(Folder.trip_id == trip_id, Folder.parent_id == parent, Folder.name == seg)
                .first()
            )
            if existing:
                fid = existing.id
            else:
                f = Folder(trip_id=trip_id, parent_id=parent, name=seg)
                db.add(f)
                db.commit()
                db.refresh(f)
                fid = f.id
        folder_cache[key] = fid
        return fid

    try:
        zf = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as e:
        result.errors.append(f"{zip_path.name}: archive illisible ({e})")
        return result

    with zf:
        for info in zf.infolist():
            name = info.filename
            if _is_junk(name):
                continue
            if not validate_extension(name):
                # Not a supported photo extension — skip silently unless it
                # *looks* like media so the user knows.
                if Path(name).suffix.lower() in {".raw", ".cr2", ".nef", ".arw", ".dng"}:
                    result.skipped += 1
                    result.errors.append(f"{name}: format RAW non supporté")
                continue
            # zipfile already normalises absolute paths, but defend explicitly.
            if Path(name).is_absolute() or ".." in Path(name).parts:
                result.errors.append(f"{name}: chemin refusé")
                continue
            if info.file_size > _PER_FILE_LIMIT:
                result.errors.append(f"{name}: trop volumineux ({info.file_size // (1024*1024)} Mo)")
                continue

            result.total += 1
            try:
                with zf.open(info) as src:
                    contents = src.read()
            except Exception as e:
                result.errors.append(f"{name}: lecture impossible ({e})")
                continue

            try:
                # The per-photo work below is CPU-bound (PIL re-encodes the
                # thumbnail and the 1920px web version on every photo) and
                # would otherwise block the event loop for ~1s/photo —
                # freezing the rest of the API while a big ZIP is processed.
                # Push it to a worker thread instead.
                def _cpu_work(blob: bytes, base_name: str):
                    metadata = extract_metadata_from_bytes(blob)
                    filename = save_photo(blob, base_name)
                    thumbnail_name = generate_thumbnail(filename)
                    web_name = generate_web_version(filename)
                    return metadata, filename, thumbnail_name, web_name

                metadata, filename, thumbnail_name, web_name = await asyncio.to_thread(
                    _cpu_work, contents, os.path.basename(name),
                )

                latitude = metadata["latitude"]
                longitude = metadata["longitude"]
                location_name = None
                if latitude and longitude:
                    try:
                        location_name = await reverse_geocode(latitude, longitude)
                    except Exception:
                        location_name = None

                leaf_folder_id = resolve_folder(_dir_segments(name))
                if leaf_folder_id is not None:
                    result.touched_folders.add(leaf_folder_id)

                with db_factory() as db:
                    photo = Photo(
                        trip_id=trip_id,
                        folder_id=leaf_folder_id,
                        filename=filename,
                        original_name=os.path.basename(name),
                        taken_at=metadata["taken_at"],
                        latitude=latitude,
                        longitude=longitude,
                        location_name=location_name,
                        thumbnail_path=thumbnail_name,
                        web_path=web_name,
                        processing_status="done" if skip_ai else "pending",
                    )
                    db.add(photo)
                    db.commit()
                    db.refresh(photo)
                    photo_id = photo.id

                if not skip_ai:
                    await enqueue_for_ai(photo_id)

                result.imported += 1
            except Exception as e:
                logger.exception("Failed to ingest %s from %s", name, zip_path.name)
                result.errors.append(f"{name}: {e}")

    try:
        zip_path.unlink()
    except OSError:
        pass

    return result
