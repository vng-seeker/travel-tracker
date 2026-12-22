import asyncio
import logging
import shutil
from collections import OrderedDict, defaultdict
from datetime import date, datetime
from pathlib import Path

from datetime import timedelta

from fastapi import FastAPI, UploadFile, File, Form, Header, HTTPException, Depends, status, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session
from sqlalchemy import func, distinct, text, or_
import secrets

from .config import settings
from .database import Base, engine, get_db, SessionLocal
from .models import Trip, Photo, DaySummary, Person, Face, SavedAlbum, TripShare, User, Upload, Folder, ShareFolder
from .models import FamileoToken, FamileoPhoto, GazetteEdition, GazetteMoment, GazetteSettings
from . import auth
from .schemas import (
    TripCreate, TripUpdate, TripOut,
    PhotoOut, PhotoUploadResponse, PhotoUpdate,
    BulkDeleteRequest,
    FolderCreate, FolderUpdate, FolderOut, PhotoMoveRequest, TripAccessOut,
    DaySummaryOut, DaySummaryUpdate, GenerateSummaryRequest, TripStatsOut,
    PersonCreate, PersonOut, FaceOut, AssignFacesRequest, FaceGroupOut, MergePayload,
    AlbumGenerateRequest, AlbumOut,
    AlbumSaveRequest, SavedAlbumSummary, SavedAlbumFull,
    AppSettingsOut, AppSettingsUpdate,
    FamileoIngestResponse,
    FamileoPhotoOut, FamileoMomentOut, FamileoEditionOut,
    FamileoPhotoPatch, FamileoMomentPatch, FamilyNotePayload, NameFacePayload,
    LoginRequest, SessionInfo, ShareCreate, ShareOut, ShareInfo, ShareUnlock,
    UserCreate, UserPasswordUpdate, UserOut,
    DownloadFormatStatus, TripDownloadsOut, PrepareDownloadRequest,
    UploadInitRequest, UploadStatus,
)
import uuid as _uuid
from datetime import timedelta as _timedelta
from .services.photos import validate_extension, save_photo, generate_thumbnail, generate_web_version
from .services.exif import extract_metadata_from_bytes
from .services.ai_analyzer import analyze_photo, generate_day_summary, generate_album_selection, generate_famileo_caption, TripContext
from .services.geocoding import reverse_geocode, reverse_geocode_city, forward_geocode, geocode_country
from .services import famileo as famileo_svc
from .services import famileo_publish as famileo_pub
from .services import famileo_pdf
from .services.face_detection import detect_faces, find_matching_person, cluster_faces
from .services.zip_import import extract_and_ingest_zip
from .services import downloads as downloads_svc
from .services import folders as folders_svc

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

_processing_queue: asyncio.Queue = asyncio.Queue()
_zip_queue: asyncio.Queue = asyncio.Queue()

Base.metadata.create_all(bind=engine)

app = FastAPI(title="myNautilus", version="2.1.0")

_cors_origins = ["http://localhost:5173", "http://127.0.0.1:5173"]
_cors_origins += [o.strip() for o in settings.cors_origins.split(",") if o.strip()]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ── Authenticated media serving ─────────────────────────────
# Photos/thumbnails are NOT served as open static files: each request is gated
# by the session (owner, or a visitor who unlocked a share for that photo's
# trip). Face crops are owner-only. <img> tags work transparently because the
# browser attaches the session cookie automatically.

def _safe_media_path(base_dir: str, filename: str) -> Path:
    """Resolve `filename` inside `base_dir`, refusing path traversal."""
    base = Path(base_dir).resolve()
    target = (base / filename).resolve()
    if base != target.parent and base not in target.parents:
        raise HTTPException(status_code=404, detail="Fichier non trouvé")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Fichier non trouvé")
    return target


# Cache authenticated media in the browser so a gallery doesn't re-request the
# same thumbnails on every render. `private` = never cached by shared caches.
_MEDIA_CACHE = {"Cache-Control": "private, max-age=86400"}


def _authorize_media(request: Request, column, filename: str, need_download: bool = False) -> None:
    """Look up the photo owning this media file and check access, using a
    short-lived DB session that is released *before* the file is streamed.

    This is critical: the file transfer can take seconds over the tunnel, and
    holding a pooled connection for its whole duration exhausts the pool when a
    gallery loads many images at once (QueuePool timeout -> 504 everywhere).

    Access respects the share's folder scope. `need_download=True` requires the
    download right (originals are effectively a download); read suffices for
    thumbnails and the web-size renditions."""
    db = SessionLocal()
    try:
        photo = db.query(Photo).filter(column == filename).first()
        if not photo:
            raise HTTPException(status_code=404, detail="Fichier non trouvé")
        fa = auth.folder_access(db, auth.get_session(request), photo.trip_id)
        allowed = fa.can_download_photo(photo.folder_id) if need_download else fa.can_read_photo(photo.folder_id)
        if not allowed:
            raise HTTPException(status_code=401, detail="Accès non autorisé")
    finally:
        db.close()


@app.get("/photos/{filename}")
async def serve_photo(filename: str, request: Request):
    # The original file is heavy and effectively a download → gate on download right.
    _authorize_media(request, Photo.filename, filename, need_download=True)
    return FileResponse(_safe_media_path(settings.photo_storage_path, filename), headers=_MEDIA_CACHE)


@app.get("/thumbnails/{filename}")
async def serve_thumbnail(filename: str, request: Request):
    _authorize_media(request, Photo.thumbnail_path, filename)
    return FileResponse(_safe_media_path(settings.thumbnail_storage_path, filename), headers=_MEDIA_CACHE)


@app.get("/photos_web/{filename}")
async def serve_web_photo(filename: str, request: Request):
    _authorize_media(request, Photo.web_path, filename)
    return FileResponse(_safe_media_path(settings.web_storage_path, filename), headers=_MEDIA_CACHE)


@app.get("/face_crops/{filename}")
async def serve_face_crop(filename: str, _: dict = Depends(auth.require_admin)):
    # Facial recognition crops are owner-only; never exposed through shares.
    return FileResponse(_safe_media_path(settings.face_crop_path, filename), headers=_MEDIA_CACHE)


_FACES_CREATE = """CREATE TABLE {name} (
    id INTEGER NOT NULL PRIMARY KEY,
    photo_id INTEGER,
    famileo_photo_id INTEGER,
    person_id INTEGER,
    confirmed BOOLEAN DEFAULT 0,
    embedding BLOB,
    crop_path VARCHAR(500),
    bbox_x FLOAT,
    bbox_y FLOAT,
    bbox_w FLOAT,
    bbox_h FLOAT,
    confidence FLOAT,
    created_at DATETIME,
    FOREIGN KEY(photo_id) REFERENCES photos(id) ON DELETE CASCADE,
    FOREIGN KEY(famileo_photo_id) REFERENCES famileo_photos(id) ON DELETE CASCADE,
    FOREIGN KEY(person_id) REFERENCES people(id) ON DELETE SET NULL
)"""

_PEOPLE_CREATE = """CREATE TABLE {name} (
    id INTEGER NOT NULL PRIMARY KEY,
    trip_id INTEGER,
    name VARCHAR(255),
    role VARCHAR(255),
    description TEXT,
    created_at DATETIME,
    FOREIGN KEY(trip_id) REFERENCES trips(id)
)"""


def _migrate_identity_globalization(conn):
    """Identity-globalization refonte: make ``people.trip_id`` and
    ``faces.photo_id`` nullable, and add ``faces.famileo_photo_id`` +
    ``faces.confirmed``. SQLite enforces NOT NULL, so relaxing it needs a table
    rebuild (CREATE new + copy + DROP + RENAME + recreate indexes). Guarded by
    PRAGMA so it's idempotent. FK enforcement is OFF on this app's connections,
    so DROP/RENAME don't touch referencing tables.
    """
    # Defensive: a destructive rebuild must never let FK enforcement rewrite or
    # cascade references, even if a future change hardens connections with
    # foreign_keys=ON. OFF is the current default (database.py), set it anyway.
    conn.execute(text("PRAGMA foreign_keys=OFF"))

    def info(table):
        return {row[1]: row for row in conn.execute(text(f"PRAGMA table_info({table})"))}

    # --- faces: rebuild to drop NOT NULL on photo_id, add new columns ---
    faces = info("faces")
    if faces:
        photo_notnull = faces.get("photo_id") is not None and faces["photo_id"][3] == 1
        if photo_notnull:
            fam_src = "famileo_photo_id" if "famileo_photo_id" in faces else "NULL"
            conf_src = "confirmed" if "confirmed" in faces else "0"
            conn.execute(text(_FACES_CREATE.format(name="faces_new")))
            conn.execute(text(
                "INSERT INTO faces_new (id, photo_id, person_id, embedding, crop_path, "
                "bbox_x, bbox_y, bbox_w, bbox_h, confidence, created_at, famileo_photo_id, confirmed) "
                "SELECT id, photo_id, person_id, embedding, crop_path, bbox_x, bbox_y, bbox_w, bbox_h, "
                f"confidence, created_at, {fam_src}, {conf_src} FROM faces"
            ))
            conn.execute(text("DROP TABLE faces"))
            conn.execute(text("ALTER TABLE faces_new RENAME TO faces"))
            for idx in (
                "CREATE INDEX IF NOT EXISTS ix_faces_id ON faces (id)",
                "CREATE INDEX IF NOT EXISTS ix_faces_photo_id ON faces (photo_id)",
                "CREATE INDEX IF NOT EXISTS ix_faces_person_id ON faces (person_id)",
                "CREATE INDEX IF NOT EXISTS ix_faces_famileo_photo_id ON faces (famileo_photo_id)",
            ):
                conn.execute(text(idx))
            logger.info("Rebuilt faces table (photo_id nullable, +famileo_photo_id, +confirmed)")
        else:
            if "famileo_photo_id" not in faces:
                conn.execute(text("ALTER TABLE faces ADD COLUMN famileo_photo_id INTEGER REFERENCES famileo_photos(id)"))
            if "confirmed" not in faces:
                conn.execute(text("ALTER TABLE faces ADD COLUMN confirmed BOOLEAN DEFAULT 0"))

    # --- people: rebuild to drop NOT NULL on trip_id ---
    people = info("people")
    if people:
        trip_notnull = people.get("trip_id") is not None and people["trip_id"][3] == 1
        if trip_notnull:
            conn.execute(text(_PEOPLE_CREATE.format(name="people_new")))
            conn.execute(text(
                "INSERT INTO people_new (id, trip_id, name, role, description, created_at) "
                "SELECT id, trip_id, name, role, description, created_at FROM people"
            ))
            conn.execute(text("DROP TABLE people"))
            conn.execute(text("ALTER TABLE people_new RENAME TO people"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_people_id ON people (id)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_people_trip_id ON people (trip_id)"))
            logger.info("Rebuilt people table (trip_id nullable)")


def _run_migration():  # noqa: C901
    """Add trip_id columns to existing tables and migrate orphaned data."""
    with engine.connect() as conn:
        result = conn.execute(text("PRAGMA table_info(photos)"))
        columns = [row[1] for row in result]
        if "trip_id" not in columns:
            conn.execute(text("ALTER TABLE photos ADD COLUMN trip_id INTEGER REFERENCES trips(id)"))
            logger.info("Added trip_id column to photos")
        if "processing_status" not in columns:
            conn.execute(text("ALTER TABLE photos ADD COLUMN processing_status VARCHAR(20) DEFAULT 'done'"))
            logger.info("Added processing_status column to photos")
        result2 = conn.execute(text("PRAGMA table_info(day_summaries)"))
        columns2 = [row[1] for row in result2]
        if "trip_id" not in columns2:
            conn.execute(text("ALTER TABLE day_summaries ADD COLUMN trip_id INTEGER REFERENCES trips(id)"))
            logger.info("Added trip_id column to day_summaries")
        # Trip new columns
        result_trips = conn.execute(text("PRAGMA table_info(trips)"))
        trip_cols = [row[1] for row in result_trips]
        for col, sql in [
            ("start_date", "ALTER TABLE trips ADD COLUMN start_date DATE"),
            ("end_date", "ALTER TABLE trips ADD COLUMN end_date DATE"),
            ("travel_style", "ALTER TABLE trips ADD COLUMN travel_style VARCHAR(100)"),
            ("ai_context", "ALTER TABLE trips ADD COLUMN ai_context TEXT"),
            ("language", "ALTER TABLE trips ADD COLUMN language VARCHAR(10) DEFAULT 'fr'"),
        ]:
            if col not in trip_cols:
                conn.execute(text(sql))
                logger.info("Added %s column to trips", col)

        # User new columns
        result_users = conn.execute(text("PRAGMA table_info(users)"))
        user_cols = [row[1] for row in result_users]
        if "session_version" not in user_cols:
            conn.execute(text("ALTER TABLE users ADD COLUMN session_version INTEGER DEFAULT 1"))
            logger.info("Added session_version column to users")

        # Person new columns
        result_people = conn.execute(text("PRAGMA table_info(people)"))
        people_cols = [row[1] for row in result_people]
        for col, sql in [
            ("role", "ALTER TABLE people ADD COLUMN role VARCHAR(255)"),
            ("description", "ALTER TABLE people ADD COLUMN description TEXT"),
        ]:
            if col not in people_cols:
                conn.execute(text(sql))
                logger.info("Added %s column to people", col)

        # Photo: web-size download path
        if "web_path" not in columns:
            conn.execute(text("ALTER TABLE photos ADD COLUMN web_path VARCHAR(500)"))
            logger.info("Added web_path column to photos")

        # Photo: folder membership (folders + share_folders tables come from create_all)
        if "folder_id" not in columns:
            conn.execute(text("ALTER TABLE photos ADD COLUMN folder_id INTEGER REFERENCES folders(id)"))
            logger.info("Added folder_id column to photos")

        # Folder: nested-folder parent link (folders table already exists in prod)
        result_folders = conn.execute(text("PRAGMA table_info(folders)"))
        folder_cols = [row[1] for row in result_folders]
        if folder_cols and "parent_id" not in folder_cols:
            conn.execute(text("ALTER TABLE folders ADD COLUMN parent_id INTEGER REFERENCES folders(id)"))
            logger.info("Added parent_id column to folders")

        # Trip: configurable menus + default landing view
        for col, sql in [
            ("enabled_views", "ALTER TABLE trips ADD COLUMN enabled_views VARCHAR(255) DEFAULT 'map,timeline,album,folders,people'"),
            ("default_view", "ALTER TABLE trips ADD COLUMN default_view VARCHAR(20) DEFAULT 'timeline'"),
        ]:
            if col not in trip_cols:
                conn.execute(text(sql))
                logger.info("Added %s column to trips", col)

        # TripShare: per-link download right + scope flag
        result_shares = conn.execute(text("PRAGMA table_info(trip_shares)"))
        share_cols = [row[1] for row in result_shares]
        for col, sql in [
            ("can_download", "ALTER TABLE trip_shares ADD COLUMN can_download BOOLEAN DEFAULT 0"),
            ("scope_all", "ALTER TABLE trip_shares ADD COLUMN scope_all BOOLEAN DEFAULT 1"),
        ]:
            if col not in share_cols:
                conn.execute(text(sql))
                logger.info("Added %s column to trip_shares", col)

        # Upload: target folder carried to finalization
        result_uploads = conn.execute(text("PRAGMA table_info(uploads)"))
        upload_cols = [row[1] for row in result_uploads]
        if upload_cols and "folder_id" not in upload_cols:
            conn.execute(text("ALTER TABLE uploads ADD COLUMN folder_id INTEGER"))
            logger.info("Added folder_id column to uploads")

        # Trip: pre-built download archive bookkeeping
        for col, sql in [
            ("zip_original_status", "ALTER TABLE trips ADD COLUMN zip_original_status VARCHAR(20) DEFAULT 'idle'"),
            ("zip_original_filename", "ALTER TABLE trips ADD COLUMN zip_original_filename VARCHAR(255)"),
            ("zip_original_size", "ALTER TABLE trips ADD COLUMN zip_original_size INTEGER"),
            ("zip_original_built_at", "ALTER TABLE trips ADD COLUMN zip_original_built_at DATETIME"),
            ("zip_original_photo_count", "ALTER TABLE trips ADD COLUMN zip_original_photo_count INTEGER"),
            ("zip_web_status", "ALTER TABLE trips ADD COLUMN zip_web_status VARCHAR(20) DEFAULT 'idle'"),
            ("zip_web_filename", "ALTER TABLE trips ADD COLUMN zip_web_filename VARCHAR(255)"),
            ("zip_web_size", "ALTER TABLE trips ADD COLUMN zip_web_size INTEGER"),
            ("zip_web_built_at", "ALTER TABLE trips ADD COLUMN zip_web_built_at DATETIME"),
            ("zip_web_photo_count", "ALTER TABLE trips ADD COLUMN zip_web_photo_count INTEGER"),
        ]:
            if col not in trip_cols:
                conn.execute(text(sql))
                logger.info("Added %s column to trips", col)

        # FamileoPhoto: per-photo Famileo publish tracking (idempotency)
        result_fam = conn.execute(text("PRAGMA table_info(famileo_photos)"))
        fam_cols = [row[1] for row in result_fam]
        if fam_cols:
            for col, sql in [
                ("famileo_post_id", "ALTER TABLE famileo_photos ADD COLUMN famileo_post_id VARCHAR(64)"),
                ("famileo_published_at", "ALTER TABLE famileo_photos ADD COLUMN famileo_published_at DATETIME"),
                ("faces_scanned", "ALTER TABLE famileo_photos ADD COLUMN faces_scanned BOOLEAN DEFAULT 0"),
            ]:
                if col not in fam_cols:
                    conn.execute(text(sql))
                    logger.info("Added %s column to famileo_photos", col)

        # Identity-globalization refonte (people/faces rebuild). Must run after
        # famileo_photos exists (faces.famileo_photo_id references it).
        _migrate_identity_globalization(conn)

        conn.commit()

    with SessionLocal() as db:
        orphan_count = db.query(Photo).filter(Photo.trip_id.is_(None)).count()
        trip_count = db.query(Trip).count()
        if orphan_count > 0 and trip_count == 0:
            trip = Trip(name="Vietnam", country="Vietnam", center_lat=16.0, center_lng=107.0, center_zoom=6)
            db.add(trip)
            db.commit()
            db.query(Photo).filter(Photo.trip_id.is_(None)).update({"trip_id": trip.id})
            db.query(DaySummary).filter(DaySummary.trip_id.is_(None)).update({"trip_id": trip.id})
            db.commit()
            logger.info("Migrated %d orphan photos to trip '%s'", orphan_count, trip.name)


async def _process_single_photo(photo_id: int):
    """Background: AI analysis, geocoding, face detection for one photo."""
    with SessionLocal() as db:
        photo = db.query(Photo).filter(Photo.id == photo_id).first()
        if not photo or photo.processing_status not in ("pending", "processing"):
            return

        photo.processing_status = "processing"
        db.commit()

        trip = db.query(Trip).filter(Trip.id == photo.trip_id).first()
        photo_path = Path(settings.photo_storage_path) / photo.filename
        ctx = _build_trip_context(trip, db) if trip else TripContext()

        try:
            ai_result = await analyze_photo(photo_path, ctx=ctx)

            if ai_result.get("location_guess"):
                if not photo.location_name:
                    photo.location_name = ai_result["location_guess"]
                if not photo.latitude or not photo.longitude:
                    lat, lng = await forward_geocode(ai_result["location_guess"], trip.country if trip else None)
                    if lat and lng:
                        photo.latitude = lat
                        photo.longitude = lng

            photo.category = ai_result.get("category", "autre")
            photo.ai_description = ai_result.get("description", "")

            detected_faces = detect_faces(photo_path)
            known_people = _get_known_embeddings(db)
            for fd in detected_faces:
                person_id = find_matching_person(fd["embedding"], known_people) if known_people else None
                face = Face(
                    photo_id=photo.id,
                    person_id=person_id,
                    embedding=fd["embedding"],
                    crop_path=fd["crop_path"],
                    bbox_x=fd["bbox_x"],
                    bbox_y=fd["bbox_y"],
                    bbox_w=fd["bbox_w"],
                    bbox_h=fd["bbox_h"],
                    confidence=fd["confidence"],
                )
                db.add(face)

            photo.processing_status = "done"
            db.commit()
            logger.info("Processed photo %d (%s)", photo.id, photo.original_name)

        except Exception as e:
            logger.error("Error processing photo %d: %s", photo.id, e)
            photo.processing_status = "error"
            db.commit()


async def _photo_processing_worker():
    """Background loop that processes photos from the queue one at a time."""
    logger.info("Photo processing worker started")
    while True:
        photo_id = await _processing_queue.get()
        try:
            await _process_single_photo(photo_id)
        except Exception as e:
            logger.error("Unexpected worker error for photo %d: %s", photo_id, e)
        finally:
            _processing_queue.task_done()


async def _zip_worker():
    """Drains uploaded ZIPs one at a time: extracts photos, ingests each via
    the usual pipeline, then deletes the staging file."""
    logger.info("ZIP extraction worker started")
    while True:
        job = await _zip_queue.get()
        try:
            res = await extract_and_ingest_zip(
                zip_path=Path(job["zip_path"]),
                trip_id=job["trip_id"],
                skip_ai=job["skip_ai"],
                db_factory=SessionLocal,
                enqueue_for_ai=_processing_queue.put,
                folder_id=job.get("folder_id"),
            )
            # Photo set has changed -> invalidate any pre-built archives (trip +
            # every folder photos landed in, which also marks their ancestors).
            with SessionLocal() as db:
                trip = db.query(Trip).filter(Trip.id == job["trip_id"]).first()
                if trip:
                    downloads_svc.mark_stale(trip)
                    db.commit()
                touched = set(res.touched_folders) if res else set()
                touched.add(job.get("folder_id"))
                for fid in touched:
                    _mark_folder_archives_stale(db, fid)
        except Exception:
            logger.exception("ZIP worker error for %s", job.get("zip_path"))
        finally:
            _zip_queue.task_done()


@app.on_event("startup")
async def on_startup():
    _run_migration()
    # Seed the initial admin from ADMIN_PASSWORD (idempotent, see auth.py).
    with SessionLocal() as db:
        auth.seed_initial_admin(db)
    # Backfill web-size renditions for photos uploaded before that pipeline existed.
    _backfill_web_versions()
    # Reset any archive jobs that were interrupted by a restart.
    with SessionLocal() as db:
        for model in (Trip, Folder):
            db.query(model).filter(model.zip_original_status == "building").update(
                {"zip_original_status": "error"}
            )
            db.query(model).filter(model.zip_web_status == "building").update(
                {"zip_web_status": "error"}
            )
        db.commit()
    # Re-queue photos that were left pending/processing (e.g. after restart)
    with SessionLocal() as db:
        stuck = db.query(Photo).filter(Photo.processing_status.in_(["pending", "processing"])).all()
        for p in stuck:
            await _processing_queue.put(p.id)
        if stuck:
            logger.info("Re-queued %d stuck photos for processing", len(stuck))
    # Pick up any staged ZIPs that were uploaded but not yet processed.
    staging = Path(settings.zip_staging_path)
    if staging.exists():
        for zf in staging.glob("*.zip"):
            # Filename convention: trip-<id>-f<fid>-<token>[.skip_ai].zip (4 parts).
            # Legacy files have 3 parts (trip-<id>-<token>) and no folder.
            parts = zf.stem.split("-")
            if len(parts) >= 2 and parts[0] == "trip":
                try:
                    trip_id = int(parts[1])
                except ValueError:
                    continue
                folder_id: int | None = None
                if len(parts) >= 4 and parts[2].startswith("f") and parts[2][1:].isdigit():
                    folder_id = int(parts[2][1:]) or None
                await _zip_queue.put({
                    "zip_path": str(zf),
                    "trip_id": trip_id,
                    "skip_ai": ".skip_ai" in zf.name,
                    "folder_id": folder_id,
                })
    asyncio.create_task(_photo_processing_worker())
    asyncio.create_task(_zip_worker())
    # GC orphan/stale upload sessions periodically.
    asyncio.create_task(_upload_gc_worker())


async def _upload_gc_worker():
    while True:
        try:
            _gc_stale_uploads()
        except Exception:
            logger.exception("Upload GC failure")
        await asyncio.sleep(60 * 60)  # hourly


def _backfill_web_versions() -> None:
    """Generate the 1920px JPEG for any Photo that hasn't got one yet.

    Cheap to call on every startup: it skips photos that already have
    `web_path` set. Runs synchronously inside the startup hook so the API only
    starts serving once every photo is downloadable.
    """
    with SessionLocal() as db:
        missing = db.query(Photo).filter(Photo.web_path.is_(None)).all()
    if not missing:
        return
    logger.info("Backfilling web-size versions for %d photo(s)…", len(missing))
    failed = 0
    for p in missing:
        src = Path(settings.photo_storage_path) / p.filename
        if not src.is_file():
            failed += 1
            continue
        try:
            web_name = generate_web_version(p.filename)
            with SessionLocal() as db:
                photo = db.query(Photo).filter(Photo.id == p.id).first()
                if photo:
                    photo.web_path = web_name
                    db.commit()
        except Exception:
            logger.exception("Failed to build web version for photo %d", p.id)
            failed += 1
    logger.info("Web-size backfill done (failed: %d)", failed)


# ── Health ──────────────────────────────────────────────

@app.get("/api/health")
async def health():
    return {"status": "ok"}


# ── Gazette Famileo — write-only ingest ──────────────────
# Reached by the weekly iOS Shortcut. Defence in depth:
#   1. Cloudflare Access service token (CF-Access-Client-Id / -Secret),
#      enforced at the edge — configured in the Zero Trust dashboard, not here.
#   2. A revocable application Bearer token, hashed (scrypt) in famileo_tokens,
#      verified below. Manage via `python -m app.famileo_tokens`.
# The endpoint ONLY writes: it never reads back or lists photos. GPS is stored
# but never returned nor sent to the LLM (only the resolved city is).

def require_ingest_token(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> FamileoToken:
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    tok = famileo_svc.verify_ingest_token(db, token)
    if tok is None:
        raise HTTPException(status_code=401, detail="Token d'ingestion invalide")
    return tok


@app.post("/api/famileo/ingest", response_model=FamileoIngestResponse)
async def famileo_ingest(
    file: UploadFile = File(...),
    taken_at: str | None = Form(default=None),
    filename: str | None = Form(default=None),
    db: Session = Depends(get_db),
    _tok: FamileoToken = Depends(require_ingest_token),
):
    original_name = filename or file.filename or "photo.jpg"

    contents = await file.read()
    if not contents:
        raise HTTPException(status_code=400, detail="Fichier vide")
    if len(contents) > settings.famileo_max_file_size:
        raise HTTPException(status_code=413, detail="Fichier trop volumineux")

    # Validate on the real magic bytes, not the filename/content-type: an iOS
    # Shortcut can send a photo whose 'Name' has no (or an odd) extension even
    # though the bytes are a genuine JPEG. Fall back to the declared type only
    # if the bytes are unrecognisable.
    if famileo_svc.sniff_image(contents) is None and not famileo_svc.allowed_upload(
        file.content_type, original_name
    ):
        raise HTTPException(status_code=415, detail="Type de fichier non supporté (JPEG/HEIC uniquement)")

    # Dedup on the raw bytes: a photo already received returns 200 without creating.
    digest = famileo_svc.sha256_bytes(contents)
    if db.query(FamileoPhoto.id).filter(FamileoPhoto.sha256 == digest).first():
        return FamileoIngestResponse(received=0, duplicates=1)

    # EXIF read from the ORIGINAL bytes (before any HEIC→JPEG conversion).
    meta = extract_metadata_from_bytes(contents)
    taken = meta.get("taken_at") or famileo_svc.parse_taken_at(taken_at)

    try:
        # Pillow decode/resize is blocking (and CPU-bound): keep it off the event loop.
        saved = await run_in_threadpool(famileo_svc.save_famileo_image, contents, original_name)
    except Exception:
        logger.exception("Famileo ingest: unreadable or oversized image %s", original_name)
        raise HTTPException(status_code=422, detail="Image illisible ou trop grande")

    lat, lng = meta.get("latitude"), meta.get("longitude")
    city = await reverse_geocode_city(lat, lng) if (lat and lng) else None

    photo = FamileoPhoto(
        sha256=digest,
        filename=saved["filename"],
        original_name=original_name,
        taken_at=taken,
        latitude=lat,
        longitude=lng,
        city=city,
        width=saved["width"] or meta.get("width") or 0,
        height=saved["height"] or meta.get("height") or 0,
        thumbnail_path=saved["thumbnail_path"],
        web_path=saved["web_path"],
        processing_status="pending",
    )
    db.add(photo)
    db.commit()
    return FamileoIngestResponse(received=1, duplicates=0)


# ── Gazette Famileo — owner review screen ────────────────
# Everything below is owner-only (require_admin). Media is served by photo id
# under /api/... so the existing nginx proxy reaches it (no new prefix needed).

def _famileo_photo_out(p: FamileoPhoto) -> FamileoPhotoOut:
    return FamileoPhotoOut(
        id=p.id, taken_at=p.taken_at, city=p.city, caption=p.caption,
        include=bool(p.include), face_count=p.face_count or 0,
        width=p.width or 0, height=p.height or 0,
        thumb_url=f"/api/famileo/photos/{p.id}/thumb",
        web_url=f"/api/famileo/photos/{p.id}/web",
    )


def _famileo_moment_out(db: Session, m: GazetteMoment) -> FamileoMomentOut:
    photos = (
        db.query(FamileoPhoto)
        .filter(FamileoPhoto.moment_id == m.id)
        .all()
    )
    photos.sort(key=lambda p: (p.taken_at or p.created_at or datetime.min))
    return FamileoMomentOut(
        id=m.id, position=m.position, started_at=m.started_at, city=m.city,
        context=m.context, photos=[_famileo_photo_out(p) for p in photos],
    )


def list_editions(db: Session) -> list[dict]:
    """All gazette editions, most recent first, each with its counts and a cover
    photo id (the first « à publier » photo), for the Archives list."""
    editions = (
        db.query(GazetteEdition).order_by(GazetteEdition.closing_date.desc()).all()
    )
    out: list[dict] = []
    for ed in editions:
        included = famileo_svc.included_photos_ordered(db, ed)
        photo_count = (
            db.query(FamileoPhoto).filter(FamileoPhoto.edition_id == ed.id).count()
        )
        out.append({
            "closing_date": ed.closing_date,
            "closing_label": famileo_svc.closing_label(ed.closing_date),
            "status": ed.status,
            "prepared_at": ed.prepared_at,
            "included_count": len(included),
            "photo_count": photo_count,
            "cover_photo_id": included[0].id if included else None,
        })
    return out


def _famileo_current_payload(db: Session) -> FamileoEditionOut:
    return _famileo_edition_payload(db, famileo_svc.current_closing())


def _famileo_edition_payload(db: Session, closing: date | None) -> FamileoEditionOut:
    if closing is None:
        return FamileoEditionOut(
            closing_date=None, closing_label=None, status=None, prepared=False,
            prepared_at=None, period_start=None, period_end=None,
            photos_in_period=0, included_count=0,
            target_min=settings.famileo_target_min, target_max=settings.famileo_target_max,
            moments=[],
        )
    start, end = famileo_svc.period_bounds(closing)
    in_period = sum(
        1 for p in db.query(FamileoPhoto).all()
        if (p.taken_at or p.created_at) and start < (p.taken_at or p.created_at) <= end
    )
    edition = db.query(GazetteEdition).filter(GazetteEdition.closing_date == closing).first()
    moments_out: list[FamileoMomentOut] = []
    included = 0
    if edition is not None:
        moments = (
            db.query(GazetteMoment)
            .filter(GazetteMoment.edition_id == edition.id)
            .order_by(GazetteMoment.position)
            .all()
        )
        moments_out = [_famileo_moment_out(db, m) for m in moments]
        included = (
            db.query(FamileoPhoto)
            .filter(FamileoPhoto.edition_id == edition.id, FamileoPhoto.include.is_(True))
            .count()
        )
    return FamileoEditionOut(
        closing_date=closing,
        closing_label=famileo_svc.closing_label(closing),
        status=(edition.status if edition else None),
        prepared=bool(edition and edition.prepared_at),
        prepared_at=(edition.prepared_at if edition else None),
        period_start=start, period_end=end,
        photos_in_period=in_period, included_count=included,
        target_min=settings.famileo_target_min, target_max=settings.famileo_target_max,
        moments=moments_out,
    )


@app.get("/api/famileo/family-note")
def famileo_get_family_note(db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    return {"family_note": get_family_note(db) or ""}


@app.put("/api/famileo/family-note")
def famileo_set_family_note(payload: FamilyNotePayload, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    return {"family_note": set_family_note(db, payload.family_note) or ""}


def _edition_faces_list(db: Session, edition: GazetteEdition) -> list[dict]:
    """Faces on one edition's photos, with their proposed/confirmed identity, so
    the owner can confirm who is who (only confirmed faces name)."""
    photo_ids = [p.id for p in db.query(FamileoPhoto).filter(FamileoPhoto.edition_id == edition.id).all()]
    if not photo_ids:
        return []
    faces = db.query(Face).filter(Face.famileo_photo_id.in_(photo_ids)).all()
    out = []
    for f in faces:
        per = db.get(Person, f.person_id) if f.person_id else None
        out.append({
            "face_id": f.id,
            "famileo_photo_id": f.famileo_photo_id,
            "crop_path": f.crop_path,
            "person_id": f.person_id,
            "person_name": per.name if per else None,
            "role": per.role if per else None,
            "confirmed": bool(f.confirmed),
        })
    return out


def backfill_edition_faces(db: Session, edition: GazetteEdition) -> int:
    """(Re)run face detection + annuaire auto-matching on an edition's photos, so
    a gazette prepared before that step (or a fresh one) gets named identities to
    confirm. Idempotent per photo (``detect_and_store_famileo_faces`` skips a
    photo once it has been scanned, even if that scan found no face; a photo whose
    scan failed stays re-scannable). CPU-heavy — call off the event loop. Returns
    the number of faces stored this pass."""
    photos = db.query(FamileoPhoto).filter(FamileoPhoto.edition_id == edition.id).all()
    known = famileo_svc.global_known_people(db)
    total = 0
    for p in photos:
        total += famileo_svc.detect_and_store_famileo_faces(db, p, known_people=known)
    db.commit()
    return total


@app.get("/api/famileo/faces")
def famileo_list_faces(db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    """Faces on the current edition's photos (see ``_edition_faces_list``)."""
    closing = famileo_svc.current_closing()
    edition = db.query(GazetteEdition).filter(GazetteEdition.closing_date == closing).first() if closing else None
    if edition is None:
        return []
    return _edition_faces_list(db, edition)


@app.post("/api/famileo/faces/{face_id}/name")
def famileo_name_face(face_id: int, payload: NameFacePayload, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    try:
        person = name_face(db, face_id, payload.name)
    except KeyError:
        raise HTTPException(status_code=404, detail="Visage non trouvé")
    return {"person_id": person.id, "name": person.name}


@app.get("/api/famileo/editions/current", response_model=FamileoEditionOut)
def famileo_current_edition(db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    return _famileo_current_payload(db)


@app.get("/api/famileo/editions")
def famileo_list_editions(db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    """Archives : toutes les éditions passées, plus récente d'abord."""
    return list_editions(db)


@app.post("/api/famileo/editions/current/prepare", response_model=FamileoEditionOut)
async def famileo_prepare_current(db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    closing = famileo_svc.current_closing()
    if closing is None:
        raise HTTPException(status_code=400, detail="Cycle Famileo non configuré (FAMILEO_REFERENCE_CLOSING)")
    # Signals + face counting are CPU-heavy → off the event loop.
    await run_in_threadpool(famileo_svc.prepare_edition, closing)
    return _famileo_current_payload(db)


async def _generate_caption_for(photo_id: int, context: str | None) -> None:
    """Generate and persist a caption for one photo, in its own DB session."""
    with SessionLocal() as db:
        p = db.query(FamileoPhoto).filter(FamileoPhoto.id == photo_id).first()
        if not p:
            return
        src = Path(settings.famileo_web_path) / p.web_path if p.web_path else Path(settings.famileo_storage_path) / p.filename
        date_str = p.taken_at.strftime("%d/%m/%Y") if p.taken_at else None

        # Only CONFIRMED faces name a person (never an uncertain auto-match).
        confirmed = (
            db.query(Face)
            .filter(Face.famileo_photo_id == p.id, Face.confirmed.is_(True), Face.person_id.isnot(None))
            .all()
        )
        people, seen = [], set()
        for f in confirmed:
            if f.person_id in seen:
                continue
            seen.add(f.person_id)
            per = db.get(Person, f.person_id)
            if per:
                people.append({"name": per.name, "role": per.role, "description": per.description})

        caption = await generate_famileo_caption(
            src, date_str, p.city, context,
            people=people or None,
            family_note=get_family_note(db),
        )
        if caption:
            p.caption = caption
            db.commit()


def _edition_payload_after_writes(db: Session, closing: date | None) -> FamileoEditionOut:
    """Edition payload AFTER expiring the request session's identity map, so
    captions written in the per-photo sub-sessions of ``_generate_caption_for``
    are reflected — otherwise ``_caption_targets`` has already cached those rows in
    ``db`` and the payload serves their stale captions."""
    db.expire_all()
    return _famileo_edition_payload(db, closing)


def _caption_targets(db: Session, edition: GazetteEdition, force: bool) -> list[tuple[int, str | None]]:
    """``(photo_id, moment context)`` for the edition's candidates to (re)caption.
    Without ``force``, only photos lacking a caption. Context is resolved now so
    generation can run on fresh per-photo sessions afterwards."""
    q = db.query(FamileoPhoto).filter(FamileoPhoto.edition_id == edition.id, FamileoPhoto.is_candidate.is_(True))
    if not force:
        q = q.filter((FamileoPhoto.caption.is_(None)) | (FamileoPhoto.caption == ""))
    return [(p.id, (p.moment.context if p.moment else None)) for p in q.all()]


@app.post("/api/famileo/editions/current/captions", response_model=FamileoEditionOut)
async def famileo_generate_captions(
    force: bool = False,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    """Generate captions for the current edition's candidates. By default only
    fills photos without one; `force=true` regenerates all of them."""
    closing = famileo_svc.current_closing()
    edition = db.query(GazetteEdition).filter(GazetteEdition.closing_date == closing).first() if closing else None
    if edition is None:
        raise HTTPException(status_code=404, detail="Aucune édition préparée")
    for pid, ctx in _caption_targets(db, edition, force):
        await _generate_caption_for(pid, ctx)
    return _edition_payload_after_writes(db, closing)


def _famileo_photo_or_404(db: Session, photo_id: int) -> FamileoPhoto:
    p = db.query(FamileoPhoto).filter(FamileoPhoto.id == photo_id).first()
    if not p:
        raise HTTPException(status_code=404, detail="Photo non trouvée")
    return p


@app.get("/api/famileo/photos/{photo_id}/thumb")
def famileo_photo_thumb(photo_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    p = _famileo_photo_or_404(db, photo_id)
    if not p.thumbnail_path:
        raise HTTPException(status_code=404, detail="Vignette non trouvée")
    return FileResponse(_safe_media_path(settings.famileo_thumbnail_path, p.thumbnail_path), headers=_MEDIA_CACHE)


@app.get("/api/famileo/photos/{photo_id}/web")
def famileo_photo_web(photo_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    p = _famileo_photo_or_404(db, photo_id)
    if not p.web_path:
        raise HTTPException(status_code=404, detail="Image non trouvée")
    return FileResponse(_safe_media_path(settings.famileo_web_path, p.web_path), headers=_MEDIA_CACHE)


@app.patch("/api/famileo/photos/{photo_id}", response_model=FamileoPhotoOut)
def famileo_update_photo(
    photo_id: int, payload: FamileoPhotoPatch,
    db: Session = Depends(get_db), _: dict = Depends(auth.require_admin),
):
    p = _famileo_photo_or_404(db, photo_id)
    if payload.taken_at is not None:
        p.taken_at = payload.taken_at
    if payload.caption is not None:
        p.caption = payload.caption
    if payload.include is not None:
        p.include = payload.include
    db.commit()
    db.refresh(p)
    return _famileo_photo_out(p)


@app.patch("/api/famileo/moments/{moment_id}", response_model=FamileoMomentOut)
async def famileo_update_moment(
    moment_id: int, payload: FamileoMomentPatch,
    db: Session = Depends(get_db), _: dict = Depends(auth.require_admin),
):
    m = db.query(GazetteMoment).filter(GazetteMoment.id == moment_id).first()
    if not m:
        raise HTTPException(status_code=404, detail="Moment non trouvé")
    if payload.context is not None:
        m.context = payload.context
        db.commit()
    if payload.regenerate:
        ctx = m.context
        ids = [p.id for p in db.query(FamileoPhoto).filter(FamileoPhoto.moment_id == m.id).all()]
        for pid in ids:
            await _generate_caption_for(pid, ctx)
    db.refresh(m)
    return _famileo_moment_out(db, m)


@app.get("/api/famileo/editions/current/export")
async def famileo_export_current(db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    closing = famileo_svc.current_closing()
    if closing is None:
        raise HTTPException(status_code=400, detail="Cycle Famileo non configuré")
    result = await run_in_threadpool(famileo_svc.build_export, closing)
    if result is None:
        raise HTTPException(status_code=404, detail="Rien à exporter (aucune photo « à publier »)")
    zip_path, download_name = result
    return FileResponse(zip_path, media_type="application/zip", filename=download_name)


async def _gazette_pdf_response(db: Session, closing: date) -> Response:
    html_str = famileo_pdf.build_gazette_html(db, closing)
    if not html_str:
        raise HTTPException(status_code=404, detail="Rien à exporter (aucune photo « à publier »)")
    # WeasyPrint rendering is CPU-heavy → off the event loop.
    pdf_bytes = await run_in_threadpool(famileo_pdf.render_pdf, html_str)
    name = f"gazette-{closing.isoformat()}.pdf"
    return Response(
        content=pdf_bytes, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.get("/api/famileo/editions/current/pdf")
async def famileo_pdf_current(db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    closing = famileo_svc.current_closing()
    if closing is None:
        raise HTTPException(status_code=400, detail="Cycle Famileo non configuré")
    return await _gazette_pdf_response(db, closing)


@app.post("/api/famileo/editions/current/publish")
async def famileo_publish_current(
    limit: int | None = None, _: dict = Depends(auth.require_admin)
):
    """Publish the current edition's to-publish photos to Famileo. Idempotent:
    re-calling only posts what isn't posted yet. ``limit`` caps the count (e.g.
    1 for a cautious first run). 409 when the Famileo session can't be
    established."""
    closing = famileo_svc.current_closing()
    if closing is None:
        raise HTTPException(status_code=400, detail="Cycle Famileo non configuré")
    try:
        return await run_in_threadpool(famileo_pub.publish_edition, closing, limit)
    except famileo_pub.FamileoError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.get("/api/famileo/editions/{closing}", response_model=FamileoEditionOut)
def famileo_edition_detail(
    closing: date, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)
):
    """A past edition, read-only (Archives). Declared after all /editions/current/*
    routes so « current » never matches this {closing} parameter."""
    return _famileo_edition_payload(db, closing)


@app.get("/api/famileo/editions/{closing}/pdf")
async def famileo_pdf_edition(
    closing: date, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)
):
    """Souvenir PDF of a past edition (Archives download)."""
    return await _gazette_pdf_response(db, closing)


def _edition_or_404(db: Session, closing: date) -> GazetteEdition:
    edition = db.query(GazetteEdition).filter(GazetteEdition.closing_date == closing).first()
    if edition is None:
        raise HTTPException(status_code=404, detail="Aucune édition préparée")
    return edition


@app.get("/api/famileo/editions/{closing}/faces")
def famileo_edition_faces(
    closing: date, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)
):
    """Faces of a past edition's photos, with proposed/confirmed identities."""
    return _edition_faces_list(db, _edition_or_404(db, closing))


@app.post("/api/famileo/editions/{closing}/faces/detect")
async def famileo_edition_detect_faces(
    closing: date, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)
):
    """Backfill: run face detection + annuaire matching on a past edition's photos
    (for a gazette prepared before that step existed), then return its faces to
    confirm. CPU-heavy → off the event loop."""
    edition = _edition_or_404(db, closing)
    await run_in_threadpool(backfill_edition_faces, db, edition)
    return _edition_faces_list(db, edition)


@app.post("/api/famileo/editions/{closing}/captions", response_model=FamileoEditionOut)
async def famileo_edition_captions(
    closing: date, force: bool = False,
    db: Session = Depends(get_db), _: dict = Depends(auth.require_admin),
):
    """Regenerate captions for a past edition (same rules as the current one)."""
    edition = _edition_or_404(db, closing)
    for pid, ctx in _caption_targets(db, edition, force):
        await _generate_caption_for(pid, ctx)
    return _edition_payload_after_writes(db, closing)


# ── Auth (owner login) ───────────────────────────────────

@app.post("/api/auth/login", response_model=SessionInfo)
async def login(payload: LoginRequest, response: Response, db: Session = Depends(get_db)):
    # When the user table is empty (very fresh install) refuse the request
    # rather than locking everyone out: the operator must set ADMIN_PASSWORD
    # in the env so the startup seed creates the first user.
    user_count = db.query(func.count(User.id)).scalar() or 0
    if user_count == 0:
        raise HTTPException(
            status_code=503,
            detail="Aucun compte administrateur configuré. Définissez ADMIN_PASSWORD puis redémarrez le service.",
        )
    # Default username = "admin" so existing single-password clients still work.
    username = (payload.username or "admin").strip().lower()
    user = auth.verify_user_credentials(db, username, payload.password)
    if not user:
        raise HTTPException(status_code=401, detail="Identifiants incorrects")
    user.last_login_at = datetime.utcnow()
    db.commit()
    auth.login_owner(response, username=user.username, session_version=user.session_version)
    return SessionInfo(authenticated=True, role="admin", username=user.username)


@app.post("/api/auth/logout")
async def logout(response: Response):
    auth.clear_session(response)
    return {"message": "Déconnecté"}


@app.get("/api/auth/session", response_model=SessionInfo)
async def session_info(request: Request):
    session = auth.get_session(request)
    if auth.is_admin(session):
        return SessionInfo(authenticated=True, role="admin", username=session.get("user"))
    if session.get("shares"):
        return SessionInfo(authenticated=True, role="share")
    return SessionInfo(authenticated=False, role=None)


# ── Admin user management ────────────────────────────────

def _normalize_username(name: str) -> str:
    return name.strip().lower()


@app.get("/api/users", response_model=list[UserOut])
async def list_users(db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    return [UserOut.model_validate(u) for u in db.query(User).order_by(User.created_at.asc()).all()]


@app.post("/api/users", response_model=UserOut)
async def create_user(
    payload: UserCreate,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    username = _normalize_username(payload.username)
    if not username:
        raise HTTPException(status_code=400, detail="Nom d'utilisateur invalide")
    if db.query(User).filter(User.username == username).first():
        raise HTTPException(status_code=409, detail="Cet utilisateur existe déjà")
    user = User(username=username, password_hash=auth.hash_password(payload.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    return UserOut.model_validate(user)


@app.patch("/api/users/{user_id}/password", response_model=UserOut)
async def reset_user_password(
    user_id: int,
    payload: UserPasswordUpdate,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Utilisateur non trouvé")
    user.password_hash = auth.hash_password(payload.password)
    # Invalidate any existing cookies for this user (they carry the old `sv`).
    user.session_version = (user.session_version or 1) + 1
    db.commit()
    db.refresh(user)
    return UserOut.model_validate(user)


@app.delete("/api/users/{user_id}")
async def delete_user(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    session: dict = Depends(auth.require_admin),
):
    user = db.query(User).filter(User.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="Utilisateur non trouvé")
    # Don't let an admin lock everyone out (themselves included).
    remaining = db.query(func.count(User.id)).filter(User.id != user_id).scalar() or 0
    if remaining == 0:
        raise HTTPException(status_code=400, detail="Impossible de supprimer le dernier administrateur")
    if session.get("user") == user.username:
        raise HTTPException(status_code=400, detail="Vous ne pouvez pas supprimer votre propre compte")
    db.delete(user)
    db.commit()
    return {"message": f"Utilisateur '{user.username}' supprimé"}


# ── Share links ──────────────────────────────────────────

def _share_out(share: TripShare) -> ShareOut:
    folders = list(share.folders)
    return ShareOut(
        id=share.id,
        trip_id=share.trip_id,
        token=share.token,
        label=share.label,
        has_password=bool(share.password_hash),
        expires_at=share.expires_at,
        revoked=share.revoked,
        can_download=share.can_download,
        scope_all=share.scope_all,
        folder_ids=[f.id for f in folders],
        folder_names=[f.name for f in folders],
        created_at=share.created_at,
        last_accessed_at=share.last_accessed_at,
    )


@app.post("/api/trips/{trip_id}/shares", response_model=ShareOut)
async def create_share(
    trip_id: int,
    payload: ShareCreate,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")

    folder_ids = payload.folder_ids or []
    folders: list[Folder] = []
    if folder_ids:
        folders = db.query(Folder).filter(
            Folder.id.in_(folder_ids), Folder.trip_id == trip_id
        ).all()
        if len(folders) != len(set(folder_ids)):
            raise HTTPException(status_code=400, detail="Dossier(s) invalide(s) pour ce voyage")

    expires_at = None
    if payload.expires_in_days and payload.expires_in_days > 0:
        expires_at = datetime.utcnow() + timedelta(days=payload.expires_in_days)
    share = TripShare(
        trip_id=trip_id,
        token=secrets.token_urlsafe(24),
        label=(payload.label or None),
        password_hash=auth.hash_password(payload.password) if payload.password else None,
        expires_at=expires_at,
        can_download=payload.can_download,
        scope_all=not folders,
    )
    db.add(share)
    db.flush()  # assign share.id before linking folders
    for f in folders:
        db.add(ShareFolder(share_id=share.id, folder_id=f.id))
    db.commit()
    db.refresh(share)
    return _share_out(share)


@app.get("/api/trips/{trip_id}/shares", response_model=list[ShareOut])
async def list_shares(
    trip_id: int,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    shares = db.query(TripShare).filter(TripShare.trip_id == trip_id).order_by(TripShare.created_at.desc()).all()
    return [_share_out(s) for s in shares]


@app.delete("/api/shares/{share_id}")
async def revoke_share(
    share_id: int,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    share = db.query(TripShare).filter(TripShare.id == share_id).first()
    if not share:
        raise HTTPException(status_code=404, detail="Lien non trouvé")
    db.query(ShareFolder).filter(ShareFolder.share_id == share_id).delete()
    db.delete(share)
    db.commit()
    return {"message": "Lien de partage révoqué"}


def _lookup_share(db: Session, token: str) -> TripShare:
    share = db.query(TripShare).filter(TripShare.token == token).first()
    if not share:
        raise HTTPException(status_code=404, detail="Lien introuvable")
    return share


@app.get("/api/shares/{token}", response_model=ShareInfo)
async def get_share_info(token: str, db: Session = Depends(get_db)):
    """Public, pre-unlock metadata for a share link."""
    share = _lookup_share(db, token)
    return ShareInfo(
        trip_name=share.trip.name if share.is_valid() else "",
        requires_password=bool(share.password_hash),
        valid=share.is_valid(),
    )


@app.post("/api/shares/{token}/unlock", response_model=SessionInfo)
async def unlock_share(token: str, payload: ShareUnlock, request: Request, response: Response, db: Session = Depends(get_db)):
    share = _lookup_share(db, token)
    if not share.is_valid():
        raise HTTPException(status_code=410, detail="Ce lien de partage n'est plus valide")
    if share.password_hash:
        if not payload.password or not auth.verify_password(payload.password, share.password_hash):
            raise HTTPException(status_code=401, detail="Mot de passe incorrect")
    share.last_accessed_at = datetime.utcnow()
    db.commit()
    auth.grant_share(request, response, share.id)
    return SessionInfo(authenticated=True, role="share")


@app.get("/api/shares/{token}/trip", response_model=TripOut)
async def get_shared_trip(token: str, request: Request, db: Session = Depends(get_db)):
    """Resolve a share token to its trip, for the read-only visitor view.
    Requires the visitor to have unlocked this share first."""
    share = _lookup_share(db, token)
    if not share.is_valid():
        raise HTTPException(status_code=410, detail="Ce lien de partage n'est plus valide")
    if not auth.can_access_trip(db, auth.get_session(request), share.trip_id):
        raise HTTPException(status_code=401, detail="Lien verrouillé")
    return _enrich_trip(share.trip, db)


# ── Settings ─────────────────────────────────────────────

def _settings_out() -> AppSettingsOut:
    return AppSettingsOut(
        ai_provider=settings.ai_provider,
        ollama_base_url=settings.ollama_base_url,
        ollama_model=settings.ollama_model,
        llamacpp_base_url=settings.llamacpp_base_url,
        llamacpp_model=settings.llamacpp_model,
        claude_model=settings.claude_model,
    )


@app.get("/api/settings", response_model=AppSettingsOut)
async def get_settings(_: dict = Depends(auth.require_admin)):
    return _settings_out()


@app.patch("/api/settings", response_model=AppSettingsOut)
async def update_settings(payload: AppSettingsUpdate, _: dict = Depends(auth.require_admin)):
    if payload.ai_provider is not None:
        if payload.ai_provider not in ("anthropic", "ollama", "llamacpp"):
            raise HTTPException(status_code=400, detail="ai_provider doit être 'anthropic', 'ollama' ou 'llamacpp'")
        settings.ai_provider = payload.ai_provider
    if payload.ollama_base_url is not None:
        settings.ollama_base_url = payload.ollama_base_url.rstrip("/")
    if payload.ollama_model is not None:
        settings.ollama_model = payload.ollama_model
    if payload.llamacpp_base_url is not None:
        settings.llamacpp_base_url = payload.llamacpp_base_url.rstrip("/")
    if payload.llamacpp_model is not None:
        settings.llamacpp_model = payload.llamacpp_model
    logger.info("Settings updated: provider=%s, ollama=%s, llamacpp=%s",
                settings.ai_provider, settings.ollama_base_url, settings.llamacpp_base_url)
    return _settings_out()


@app.get("/api/settings/llamacpp-status")
async def check_llamacpp_status(_: dict = Depends(auth.require_admin)):
    """Check if the llama.cpp server is reachable; report loaded model + vision capability."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{settings.llamacpp_base_url}/props")
            resp.raise_for_status()
            data = resp.json()
            modalities = data.get("modalities", {})
            return {
                "status": "connected",
                "model_path": data.get("model_path", ""),
                "vision": bool(modalities.get("vision", False)),
            }
    except Exception as e:
        return {"status": "error", "error": str(e)}


@app.get("/api/settings/ollama-status")
async def check_ollama_status(_: dict = Depends(auth.require_admin)):
    """Check if Ollama is reachable and list available models."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{settings.ollama_base_url}/api/tags")
            resp.raise_for_status()
            data = resp.json()
            models = [m["name"] for m in data.get("models", [])]
            current_available = any(
                settings.ollama_model in m for m in models
            )
            return {
                "status": "connected",
                "models": models,
                "current_model": settings.ollama_model,
                "current_model_available": current_available,
            }
    except Exception as e:
        return {
            "status": "error",
            "error": str(e),
            "models": [],
            "current_model": settings.ollama_model,
            "current_model_available": False,
        }


# ── Trips CRUD ──────────────────────────────────────────

# Content views selectable per trip. `upload`/`settings` are always-on admin
# actions and never configurable; `people` is admin-only (faces stay private).
ALLOWED_VIEWS = ("map", "timeline", "album", "folders", "people")


def _normalize_views(views: list[str] | None) -> str | None:
    """Validate + de-duplicate a view list into the stored CSV string."""
    if views is None:
        return None
    out: list[str] = []
    for v in views:
        if v in ALLOWED_VIEWS and v not in out:
            out.append(v)
    return ",".join(out)


def _build_trip_context(trip: Trip, db: Session) -> TripContext:
    # People to name in this trip's captions = the trip's own identities
    # (Person.trip_id) UNION anyone recognised on this trip's photos via a face
    # (cross-trip/gazette identities auto-matched here). Choix Vincent 2026-12-22.
    own_ids = {
        pid for (pid,) in db.query(Person.id).filter(Person.trip_id == trip.id)
    }
    person_ids = set(own_ids)
    # Union in identities recognised on this trip's photos, but only CONFIRMED
    # (owner-validated) faces — same gate as gazette captions — so a loose 0.4
    # auto-match never drags a wrong name (nor its PII) into a shared trip.
    # Join Face→Photo instead of an IN over the trip's photo ids: a big trip has
    # thousands of photos and that list would blow past SQLite's variable limit.
    for (pid,) in (
        db.query(Face.person_id)
        .join(Photo, Face.photo_id == Photo.id)
        .filter(Photo.trip_id == trip.id, Face.person_id.isnot(None), Face.confirmed.is_(True))
        .distinct()
    ):
        person_ids.add(pid)
    people = (
        db.query(Person).filter(Person.id.in_(person_ids)).order_by(Person.id).all()
        if person_ids else []
    )
    # For an identity pulled in from ANOTHER trip, pass only the name: its free-text
    # role/description were authored elsewhere and this trip may be shared.
    people_dicts = [
        {
            "name": p.name,
            "role": p.role if p.id in own_ids else None,
            "description": p.description if p.id in own_ids else None,
        }
        for p in people
    ] if people else None
    return TripContext(
        country=trip.country,
        travel_style=trip.travel_style,
        ai_context=trip.ai_context,
        language=trip.language or "fr",
        people=people_dicts,
    )


def _enrich_trip(trip: Trip, db: Session) -> dict:
    photo_count = db.query(func.count(Photo.id)).filter(Photo.trip_id == trip.id).scalar() or 0
    min_d = db.query(func.min(Photo.taken_at)).filter(Photo.trip_id == trip.id).scalar()
    max_d = db.query(func.max(Photo.taken_at)).filter(Photo.trip_id == trip.id).scalar()
    data = TripOut.model_validate(trip).model_dump()
    data["photo_count"] = photo_count
    data["date_range_start"] = str(min_d.date()) if min_d else None
    data["date_range_end"] = str(max_d.date()) if max_d else None
    return data


@app.post("/api/trips", response_model=TripOut)
async def create_trip(payload: TripCreate, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    lat, lng, zoom = await geocode_country(payload.country)
    trip = Trip(
        name=payload.name,
        country=payload.country,
        start_date=payload.start_date,
        end_date=payload.end_date,
        travel_style=payload.travel_style,
        ai_context=payload.ai_context,
        language=payload.language,
        center_lat=lat,
        center_lng=lng,
        center_zoom=zoom,
    )
    ev = _normalize_views(payload.enabled_views)
    if ev:
        trip.enabled_views = ev
    if payload.default_view in ALLOWED_VIEWS:
        trip.default_view = payload.default_view
    db.add(trip)
    db.commit()
    db.refresh(trip)
    return _enrich_trip(trip, db)


@app.get("/api/trips", response_model=list[TripOut])
async def list_trips(db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    trips = db.query(Trip).order_by(Trip.created_at.desc()).all()
    return [_enrich_trip(t, db) for t in trips]


@app.get("/api/trips/{trip_id}", response_model=TripOut)
async def get_trip(trip_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_trip_access)):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")
    return _enrich_trip(trip, db)


@app.put("/api/trips/{trip_id}", response_model=TripOut)
async def update_trip(trip_id: int, payload: TripUpdate, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")
    data = payload.model_dump(exclude_unset=True)
    if "enabled_views" in data:
        ev = _normalize_views(data.pop("enabled_views"))
        if ev:
            trip.enabled_views = ev
    if "default_view" in data:
        dv = data.pop("default_view")
        if dv in ALLOWED_VIEWS:
            trip.default_view = dv
    for field, value in data.items():
        setattr(trip, field, value)
    db.commit()
    db.refresh(trip)
    return _enrich_trip(trip, db)


@app.delete("/api/trips/{trip_id}")
async def delete_trip(trip_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")
    for photo in trip.photos:
        _delete_photo_files(photo)
    downloads_svc.delete_archives(trip)
    for folder in trip.folders:
        downloads_svc.delete_archives(folder)
    db.delete(trip)
    db.commit()
    return {"message": f"Voyage '{trip.name}' supprimé"}


# ── Photos (scoped by trip) ─────────────────────────────

def _delete_photo_files(photo: Photo):
    photo_path = Path(settings.photo_storage_path) / photo.filename
    if photo_path.exists():
        photo_path.unlink()
    if photo.thumbnail_path:
        thumb_path = Path(settings.thumbnail_storage_path) / photo.thumbnail_path
        if thumb_path.exists():
            thumb_path.unlink()
    if photo.web_path:
        web_path = Path(settings.web_storage_path) / photo.web_path
        if web_path.exists():
            web_path.unlink()
    for face in photo.faces:
        if face.crop_path:
            crop_path = Path(settings.face_crop_path) / face.crop_path
            if crop_path.exists():
                crop_path.unlink()


def _mark_trip_archives_stale(db: Session, trip_id: int) -> None:
    """Call whenever a trip's photo set changes — keeps download UI honest."""
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if trip:
        downloads_svc.mark_stale(trip)
        db.commit()


def _mark_folder_archives_stale(db: Session, folder_id: int | None) -> None:
    """Call whenever a folder's photo set changes (upload/move/delete).

    Marks the folder AND all its ancestors stale: a parent's archive is
    recursive, so it contains this folder's photos."""
    if folder_id is None:
        return
    ids = [folder_id] + folders_svc.ancestor_ids(db, folder_id)
    for f in db.query(Folder).filter(Folder.id.in_(ids)).all():
        downloads_svc.mark_stale(f)
    db.commit()


@app.post("/api/trips/{trip_id}/photos/upload", response_model=PhotoUploadResponse)
async def upload_photo(
    trip_id: int,
    file: UploadFile = File(...),
    skip_ai: bool = False,
    folder_id: int | None = None,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")
    if folder_id is not None and not db.query(Folder).filter(
        Folder.id == folder_id, Folder.trip_id == trip_id
    ).first():
        raise HTTPException(status_code=404, detail="Dossier non trouvé")

    if not file.filename or not validate_extension(file.filename):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Type de fichier non supporté")

    contents = await file.read()
    if len(contents) > settings.max_file_size:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Fichier trop volumineux")

    metadata = extract_metadata_from_bytes(contents)
    filename = save_photo(contents, file.filename)
    photo_path = Path(settings.photo_storage_path) / filename
    thumbnail_name = generate_thumbnail(filename)
    web_name = generate_web_version(filename)

    latitude = metadata["latitude"]
    longitude = metadata["longitude"]
    location_name = None
    if latitude and longitude:
        location_name = await reverse_geocode(latitude, longitude)

    photo = Photo(
        trip_id=trip_id,
        folder_id=folder_id,
        filename=filename,
        original_name=file.filename,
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

    if not trip.cover_photo_id:
        trip.cover_photo_id = photo.id
        db.commit()

    # New photo invalidates any cached archives (trip + its folder).
    downloads_svc.mark_stale(trip)
    db.commit()
    _mark_folder_archives_stale(db, folder_id)

    if skip_ai:
        # Mode local = aucune analyse (ni LLM, ni détection de visages). C'est
        # le mode utilisé pour les uploads "partage de photos sans IA". On peut
        # toujours relancer l'analyse plus tard via /photos/analyze-pending.
        return PhotoUploadResponse(photo=PhotoOut.model_validate(photo), message="Photo enregistrée (sans IA)")

    await _processing_queue.put(photo.id)
    return PhotoUploadResponse(photo=PhotoOut.model_validate(photo), message="Photo enregistrée, analyse en cours")


@app.post("/api/trips/{trip_id}/photos/analyze-pending")
async def analyze_pending_photos(trip_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    """Queue all photos without AI analysis for background processing."""
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")

    unanalyzed = db.query(Photo).filter(
        Photo.trip_id == trip_id,
        Photo.processing_status == "done",
        Photo.ai_description.is_(None),
    ).all()

    count = 0
    for p in unanalyzed:
        p.processing_status = "pending"
        count += 1
    db.commit()

    for p in unanalyzed:
        await _processing_queue.put(p.id)

    return {"message": f"{count} photo(s) envoyée(s) pour analyse IA", "count": count}


@app.get("/api/trips/{trip_id}/photos/processing-status")
async def get_processing_status(trip_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    pending = db.query(func.count(Photo.id)).filter(
        Photo.trip_id == trip_id, Photo.processing_status.in_(["pending", "processing"])
    ).scalar() or 0
    total = db.query(func.count(Photo.id)).filter(Photo.trip_id == trip_id).scalar() or 0
    done = db.query(func.count(Photo.id)).filter(
        Photo.trip_id == trip_id, Photo.processing_status == "done"
    ).scalar() or 0
    errors = db.query(func.count(Photo.id)).filter(
        Photo.trip_id == trip_id, Photo.processing_status == "error"
    ).scalar() or 0
    return {"pending": pending, "done": done, "errors": errors, "total": total}


# ── ZIP upload (bulk) ────────────────────────────────────

@app.post("/api/trips/{trip_id}/photos/upload-zip")
async def upload_zip(
    trip_id: int,
    files: list[UploadFile] = File(..., description="Un ou plusieurs fichiers .zip"),
    skip_ai: bool = False,
    folder_id: int | None = None,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    """Accept one or many ZIPs, persist each to staging, and enqueue extraction.

    Extraction runs in the background (`_zip_worker`), so this endpoint returns
    fast even for a 10 GB archive. Photos are ingested one by one as the worker
    walks the archive, and the AI worker picks them up.
    """
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")
    if folder_id is not None and not db.query(Folder).filter(
        Folder.id == folder_id, Folder.trip_id == trip_id
    ).first():
        raise HTTPException(status_code=404, detail="Dossier non trouvé")

    if not files:
        raise HTTPException(status_code=400, detail="Aucun fichier reçu")

    staging = Path(settings.zip_staging_path)
    staging.mkdir(parents=True, exist_ok=True)
    queued = 0

    for f in files:
        if not f.filename or not f.filename.lower().endswith(".zip"):
            raise HTTPException(
                status_code=400,
                detail=f"Seuls les fichiers .zip sont acceptés ({f.filename}).",
            )

        # Stream to disk so we never load multi-GB archives into RAM.
        # The skip_ai flag and target folder are carried in the filename so the
        # startup recovery worker can pick up where it left off.
        # Convention: trip-<tid>-f<fid>-<token>[.skip_ai].zip (fid 0 = no folder).
        suffix = ".skip_ai.zip" if skip_ai else ".zip"
        token = secrets.token_hex(6)
        target = staging / f"trip-{trip_id}-f{folder_id or 0}-{token}{suffix}"
        written = 0
        with target.open("wb") as out:
            while True:
                chunk = await f.read(8 * 1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > settings.max_zip_size:
                    out.close()
                    target.unlink(missing_ok=True)
                    raise HTTPException(
                        status_code=413,
                        detail=f"Archive trop volumineuse (>{settings.max_zip_size // (1024**3)} Go)",
                    )
                out.write(chunk)

        await _zip_queue.put({
            "zip_path": str(target),
            "trip_id": trip_id,
            "skip_ai": skip_ai,
            "folder_id": folder_id,
        })
        queued += 1

    return {
        "message": f"{queued} archive(s) en cours d'extraction. Les photos apparaîtront progressivement.",
        "queued": queued,
    }


@app.get("/api/trips/{trip_id}/photos/zip-status")
async def zip_status(trip_id: int, _: dict = Depends(auth.require_admin)):
    """How many ZIP archives are still queued for this trip (and globally)."""
    staging = Path(settings.zip_staging_path)
    pending_total = len(list(staging.glob("*.zip"))) if staging.exists() else 0
    pending_trip = len(list(staging.glob(f"trip-{trip_id}-*.zip"))) if staging.exists() else 0
    return {"pending_for_trip": pending_trip, "pending_total": pending_total}


# ── Resumable chunked uploads ───────────────────────────────
# Cloudflare's free/pro plans cap request bodies at ~100 MB. To upload large
# ZIPs (wedding archives can be many GB), the client splits the file into
# `upload_chunk_size`-sized chunks and PATCHes them one by one. Each chunk is
# appended to a per-session staging file; the session row tracks progress, so
# a dropped connection or a tab reload can resume from `received`.

def _upload_status(upload: Upload) -> UploadStatus:
    return UploadStatus(
        upload_id=upload.id,
        filename=upload.filename,
        total_size=upload.total_size,
        received=upload.received,
        chunk_size=settings.upload_chunk_size,
        status=upload.status,
        kind=upload.kind,
        skip_ai=upload.skip_ai,
        folder_id=upload.folder_id,
    )


def _upload_path(upload_id: str) -> Path:
    return Path(settings.upload_staging_path) / f"{upload_id}.part"


@app.post("/api/trips/{trip_id}/uploads", response_model=UploadStatus)
async def create_upload(
    trip_id: int,
    payload: UploadInitRequest,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")
    if payload.folder_id is not None and not db.query(Folder).filter(
        Folder.id == payload.folder_id, Folder.trip_id == trip_id
    ).first():
        raise HTTPException(status_code=404, detail="Dossier non trouvé")
    if payload.kind != "zip":
        raise HTTPException(status_code=400, detail="kind doit être 'zip'")
    if payload.total_size <= 0:
        raise HTTPException(status_code=400, detail="Taille invalide")
    if payload.total_size > settings.max_zip_size:
        raise HTTPException(
            status_code=413,
            detail=f"Fichier trop volumineux (>{settings.max_zip_size // (1024**3)} Go)",
        )

    upload_id = _uuid.uuid4().hex
    temp_name = f"{upload_id}.part"
    # Touch the staging file so PATCH calls have something to append to.
    (Path(settings.upload_staging_path) / temp_name).write_bytes(b"")

    upload = Upload(
        id=upload_id,
        trip_id=trip_id,
        folder_id=payload.folder_id,
        filename=payload.filename[:500],
        total_size=payload.total_size,
        received=0,
        temp_filename=temp_name,
        kind=payload.kind,
        skip_ai=payload.skip_ai,
        status="in_progress",
    )
    db.add(upload)
    db.commit()
    db.refresh(upload)
    return _upload_status(upload)


@app.get("/api/uploads/{upload_id}", response_model=UploadStatus)
async def get_upload(
    upload_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    upload = db.query(Upload).filter(Upload.id == upload_id).first()
    if not upload:
        raise HTTPException(status_code=404, detail="Upload introuvable")
    # Reconcile with disk in case of a previous crash: the file is the source
    # of truth, the row catches up.
    path = _upload_path(upload_id)
    actual = path.stat().st_size if path.is_file() else 0
    if actual != upload.received:
        upload.received = actual
        upload.updated_at = datetime.utcnow()
        db.commit()
    return _upload_status(upload)


@app.patch("/api/uploads/{upload_id}", response_model=UploadStatus)
async def append_upload_chunk(
    upload_id: str,
    request: Request,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    """Append a chunk to the upload. The client must send `Content-Range:
    bytes <start>-<end>/<total>` so we can validate where the chunk fits.

    Chunks must arrive in order (start == upload.received). Out-of-order
    chunks are refused with 409 — the client can call GET to find out where
    to resume from."""
    upload = db.query(Upload).filter(Upload.id == upload_id).first()
    if not upload:
        raise HTTPException(status_code=404, detail="Upload introuvable")
    if upload.status != "in_progress":
        raise HTTPException(status_code=409, detail=f"Upload déjà {upload.status}")

    range_header = request.headers.get("content-range") or request.headers.get("Content-Range")
    if not range_header or not range_header.startswith("bytes "):
        raise HTTPException(status_code=400, detail="En-tête Content-Range manquant")
    try:
        spec = range_header.removeprefix("bytes ").strip()
        range_part, total_part = spec.split("/", 1)
        start_s, end_s = range_part.split("-", 1)
        start = int(start_s)
        end = int(end_s)
        total = int(total_part)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=400, detail="Content-Range malformé")

    if total != upload.total_size:
        raise HTTPException(status_code=400, detail="Taille totale incohérente avec l'init")
    if start != upload.received:
        raise HTTPException(
            status_code=409,
            detail=f"Chunk hors séquence (attendu start={upload.received}, reçu start={start})",
        )
    if end < start or end >= total:
        raise HTTPException(status_code=400, detail="Plage invalide")

    chunk_len = end - start + 1
    path = _upload_path(upload_id)
    written = 0
    try:
        with path.open("ab") as f:
            async for raw in request.stream():
                if not raw:
                    continue
                if written + len(raw) > chunk_len:
                    # Trim if more bytes than advertised arrive (shouldn't normally happen).
                    raw = raw[: chunk_len - written]
                f.write(raw)
                written += len(raw)
                if written >= chunk_len:
                    break
    except Exception:
        logger.exception("Chunk write failed for upload %s", upload_id)
        raise HTTPException(status_code=500, detail="Écriture impossible")

    if written != chunk_len:
        raise HTTPException(
            status_code=400,
            detail=f"Chunk incomplet (attendu {chunk_len}, reçu {written})",
        )

    upload.received += written
    upload.updated_at = datetime.utcnow()
    db.commit()
    db.refresh(upload)
    return _upload_status(upload)


@app.post("/api/uploads/{upload_id}/finalize")
async def finalize_upload(
    upload_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    upload = db.query(Upload).filter(Upload.id == upload_id).first()
    if not upload:
        raise HTTPException(status_code=404, detail="Upload introuvable")
    if upload.status != "in_progress":
        raise HTTPException(status_code=409, detail=f"Upload déjà {upload.status}")
    if upload.received != upload.total_size:
        raise HTTPException(
            status_code=409,
            detail=f"Upload incomplet ({upload.received}/{upload.total_size})",
        )

    src = _upload_path(upload_id)
    if not src.is_file():
        upload.status = "failed"
        db.commit()
        raise HTTPException(status_code=500, detail="Fichier de staging introuvable")

    if upload.kind == "zip":
        # Move into zip_staging with the same naming convention as the direct
        # upload route so the existing extraction worker picks it up unchanged.
        suffix = ".skip_ai.zip" if upload.skip_ai else ".zip"
        token = secrets.token_hex(6)
        dest = Path(settings.zip_staging_path) / f"trip-{upload.trip_id}-f{upload.folder_id or 0}-{token}{suffix}"
        try:
            shutil.move(str(src), str(dest))
        except Exception:
            logger.exception("Failed to move upload %s into zip staging", upload_id)
            upload.status = "failed"
            db.commit()
            raise HTTPException(status_code=500, detail="Finalisation impossible")

        await _zip_queue.put({
            "zip_path": str(dest),
            "trip_id": upload.trip_id,
            "skip_ai": upload.skip_ai,
            "folder_id": upload.folder_id,
        })
        upload.status = "complete"
        upload.updated_at = datetime.utcnow()
        db.commit()
        return {"message": "Archive en cours d'extraction.", "queued": 1}

    upload.status = "failed"
    db.commit()
    raise HTTPException(status_code=400, detail=f"kind '{upload.kind}' non supporté")


@app.delete("/api/uploads/{upload_id}")
async def cancel_upload(
    upload_id: str,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    upload = db.query(Upload).filter(Upload.id == upload_id).first()
    if not upload:
        return {"message": "Upload déjà nettoyé"}
    path = _upload_path(upload_id)
    try:
        if path.is_file():
            path.unlink()
    except OSError:
        pass
    db.delete(upload)
    db.commit()
    return {"message": "Upload annulé"}


@app.get("/api/trips/{trip_id}/uploads", response_model=list[UploadStatus])
async def list_trip_uploads(
    trip_id: int,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    """In-progress uploads for this trip — used by the UI to detect a session
    that can be resumed after a tab reload."""
    rows = (
        db.query(Upload)
        .filter(Upload.trip_id == trip_id, Upload.status == "in_progress")
        .order_by(Upload.created_at.desc())
        .all()
    )
    return [_upload_status(u) for u in rows]


def _gc_stale_uploads() -> None:
    """Drop upload sessions older than `upload_ttl_hours` and their staging files."""
    cutoff = datetime.utcnow() - _timedelta(hours=settings.upload_ttl_hours)
    with SessionLocal() as db:
        stale = db.query(Upload).filter(Upload.updated_at < cutoff).all()
        for u in stale:
            try:
                _upload_path(u.id).unlink(missing_ok=True)
            except OSError:
                pass
            db.delete(u)
        if stale:
            db.commit()
            logger.info("GC: dropped %d stale upload session(s)", len(stale))

    # Orphan staging files (no matching row) — happens after a crash mid-init.
    staging = Path(settings.upload_staging_path)
    if not staging.exists():
        return
    with SessionLocal() as db:
        known_ids = {row[0] for row in db.query(Upload.id).all()}
    for f in staging.glob("*.part"):
        if f.stem not in known_ids:
            try:
                if datetime.utcfromtimestamp(f.stat().st_mtime) < cutoff:
                    f.unlink()
            except OSError:
                pass


# ── Trip downloads (pre-built archives) ──────────────────

def _download_status_payload(trip: Trip) -> TripDownloadsOut:
    def _one(prefix: str) -> DownloadFormatStatus:
        status = getattr(trip, f"{prefix}_status")
        filename = getattr(trip, f"{prefix}_filename")
        size = getattr(trip, f"{prefix}_size")
        built_at = getattr(trip, f"{prefix}_built_at")
        photo_count = getattr(trip, f"{prefix}_photo_count")
        on_disk = False
        if filename:
            on_disk = (Path(settings.download_storage_path) / filename).is_file()
        available = status in ("ready", "stale") and on_disk
        return DownloadFormatStatus(
            status=status if (status != "ready" or on_disk) else "error",
            size=size,
            built_at=built_at,
            photo_count=photo_count,
            available=available,
        )
    return TripDownloadsOut(web=_one("zip_web"), original=_one("zip_original"))


@app.get("/api/trips/{trip_id}/downloads", response_model=TripDownloadsOut)
async def get_trip_downloads(
    trip_id: int,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_trip_access),
):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")
    return _download_status_payload(trip)


@app.post("/api/trips/{trip_id}/downloads/prepare", response_model=TripDownloadsOut)
async def prepare_trip_download(
    trip_id: int,
    payload: PrepareDownloadRequest,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    if payload.format not in downloads_svc.FORMATS:
        raise HTTPException(status_code=400, detail="Format inconnu (web|original)")
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")

    photo_count = db.query(func.count(Photo.id)).filter(Photo.trip_id == trip_id).scalar() or 0
    if photo_count == 0:
        raise HTTPException(status_code=400, detail="Aucune photo dans ce voyage")

    current = getattr(trip, f"zip_{payload.format}_status")
    if current == "building":
        return _download_status_payload(trip)

    setattr(trip, f"zip_{payload.format}_status", "building")
    db.commit()

    # Kick off the (CPU-bound, IO-heavy) build in a worker thread so the event
    # loop stays responsive.
    asyncio.create_task(asyncio.to_thread(downloads_svc.build_archive, "trip", trip_id, payload.format))

    db.refresh(trip)
    return _download_status_payload(trip)


@app.get("/api/trips/{trip_id}/downloads/{fmt}")
async def download_trip_archive(
    trip_id: int,
    fmt: str,
    request: Request,
    db: Session = Depends(get_db),
):
    if fmt not in downloads_svc.FORMATS:
        raise HTTPException(status_code=404, detail="Format inconnu")
    # The whole-event archive contains every photo → only owner or a whole-event
    # share with download rights. Folder-scoped visitors download per folder.
    fa = auth.folder_access(db, auth.get_session(request), trip_id)
    if not fa.download_all:
        raise HTTPException(status_code=401, detail="Téléchargement non autorisé")
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")

    filename = getattr(trip, f"zip_{fmt}_filename")
    status_value = getattr(trip, f"zip_{fmt}_status")
    if not filename or status_value not in ("ready", "stale"):
        raise HTTPException(status_code=404, detail="Archive non disponible. Demandez à l'admin de la préparer.")

    path = Path(settings.download_storage_path) / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Archive introuvable sur le serveur")

    label = "originales" if fmt == "original" else "web"
    download_name = f"{trip.name} - photos {label}.zip"
    return FileResponse(
        path,
        media_type="application/zip",
        filename=download_name,
        headers={"Cache-Control": "private, max-age=0, no-cache"},
    )


# ── Folders (scoped by trip) ─────────────────────────────

@app.get("/api/trips/{trip_id}/access", response_model=TripAccessOut)
async def get_trip_access(
    trip_id: int,
    request: Request,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_trip_access),
):
    fa = auth.folder_access(db, auth.get_session(request), trip_id)
    return TripAccessOut(
        is_owner=fa.is_owner,
        read_all=fa.read_all,
        download_all=fa.download_all,
        read_folders=sorted(fa.read_folders),
        download_folders=sorted(fa.download_folders),
    )


def _folder_cover_thumbnail(db: Session, folder_id: int) -> str | None:
    first = (
        db.query(Photo)
        .filter(Photo.folder_id == folder_id, Photo.thumbnail_path.isnot(None))
        .order_by(Photo.taken_at.asc().nullslast(), Photo.id.asc())
        .first()
    )
    return first.thumbnail_path if first else None


def _enrich_folder(folder: Folder, db: Session) -> dict:
    photo_count = db.query(func.count(Photo.id)).filter(Photo.folder_id == folder.id).scalar() or 0
    data = FolderOut.model_validate(folder).model_dump()
    data["photo_count"] = photo_count
    data["cover_thumbnail"] = _folder_cover_thumbnail(db, folder.id)
    return data


@app.get("/api/trips/{trip_id}/folders", response_model=list[FolderOut])
async def list_folders(
    trip_id: int,
    request: Request,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_trip_access),
):
    fa = auth.folder_access(db, auth.get_session(request), trip_id)
    folders = (
        db.query(Folder)
        .filter(Folder.trip_id == trip_id)
        .order_by(Folder.position.asc(), Folder.created_at.asc())
        .all()
    )
    if not (fa.is_owner or fa.read_all):
        folders = [f for f in folders if f.id in fa.read_folders]
    return [_enrich_folder(f, db) for f in folders]


@app.post("/api/trips/{trip_id}/folders", response_model=FolderOut)
async def create_folder(
    trip_id: int,
    payload: FolderCreate,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")
    if payload.parent_id is not None and not db.query(Folder).filter(
        Folder.id == payload.parent_id, Folder.trip_id == trip_id
    ).first():
        raise HTTPException(status_code=404, detail="Dossier parent non trouvé")
    max_pos = db.query(func.max(Folder.position)).filter(Folder.trip_id == trip_id).scalar() or 0
    folder = Folder(
        trip_id=trip_id,
        parent_id=payload.parent_id,
        name=payload.name,
        description=payload.description,
        position=max_pos + 1,
    )
    db.add(folder)
    db.commit()
    db.refresh(folder)
    return _enrich_folder(folder, db)


@app.patch("/api/folders/{folder_id}", response_model=FolderOut)
async def update_folder(
    folder_id: int,
    payload: FolderUpdate,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    folder = db.query(Folder).filter(Folder.id == folder_id).first()
    if not folder:
        raise HTTPException(status_code=404, detail="Dossier non trouvé")
    data = payload.model_dump(exclude_unset=True)
    if "parent_id" in data:
        new_parent = data.pop("parent_id")
        if new_parent is not None and not db.query(Folder).filter(
            Folder.id == new_parent, Folder.trip_id == folder.trip_id
        ).first():
            raise HTTPException(status_code=404, detail="Dossier parent non trouvé")
        if folders_svc.would_create_cycle(db, folder.id, new_parent):
            raise HTTPException(status_code=400, detail="Déplacement impossible (cycle de dossiers)")
        folder.parent_id = new_parent
    for field, value in data.items():
        setattr(folder, field, value)
    db.commit()
    db.refresh(folder)
    return _enrich_folder(folder, db)


@app.delete("/api/folders/{folder_id}")
async def delete_folder(
    folder_id: int,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    folder = db.query(Folder).filter(Folder.id == folder_id).first()
    if not folder:
        raise HTTPException(status_code=404, detail="Dossier non trouvé")
    name = folder.name
    parent_id = folder.parent_id
    # Non-destructive: lift direct sub-folders up to this folder's parent, unfile
    # direct photos (kept), drop share scopings, clean archive files.
    db.query(Folder).filter(Folder.parent_id == folder_id).update({"parent_id": parent_id})
    db.query(Photo).filter(Photo.folder_id == folder_id).update({"folder_id": None})
    db.query(ShareFolder).filter(ShareFolder.folder_id == folder_id).delete()
    downloads_svc.delete_archives(folder)
    db.delete(folder)
    db.commit()
    # The parent chain's recursive archives no longer match.
    _mark_folder_archives_stale(db, parent_id)
    return {"message": f"Dossier '{name}' supprimé"}


@app.post("/api/photos/move")
async def move_photos(
    payload: PhotoMoveRequest,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    if len(payload.ids) > 500:
        raise HTTPException(status_code=400, detail="Maximum 500 photos à la fois")
    target: Folder | None = None
    if payload.folder_id is not None:
        target = db.query(Folder).filter(Folder.id == payload.folder_id).first()
        if not target:
            raise HTTPException(status_code=404, detail="Dossier cible non trouvé")
    photos = db.query(Photo).filter(Photo.id.in_(payload.ids)).all()
    affected_folders: set[int] = set()
    moved = 0
    for p in photos:
        # Don't move across trips.
        if target is not None and p.trip_id != target.trip_id:
            continue
        if p.folder_id is not None:
            affected_folders.add(p.folder_id)
        p.folder_id = payload.folder_id
        if payload.folder_id is not None:
            affected_folders.add(payload.folder_id)
        moved += 1
    db.commit()
    # Moves don't change the whole-event archive (same photos), only the folders'.
    for fid in affected_folders:
        _mark_folder_archives_stale(db, fid)
    return {"message": f"{moved} photo(s) déplacée(s)", "moved": moved}


# ── Folder downloads (pre-built archives) ────────────────

@app.get("/api/trips/{trip_id}/folders/{folder_id}/downloads", response_model=TripDownloadsOut)
async def get_folder_downloads(
    trip_id: int,
    folder_id: int,
    request: Request,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_trip_access),
):
    folder = db.query(Folder).filter(Folder.id == folder_id, Folder.trip_id == trip_id).first()
    if not folder:
        raise HTTPException(status_code=404, detail="Dossier non trouvé")
    fa = auth.folder_access(db, auth.get_session(request), trip_id)
    if not fa.can_read_folder(folder_id):
        raise HTTPException(status_code=401, detail="Accès non autorisé")
    return _download_status_payload(folder)


@app.post("/api/trips/{trip_id}/folders/{folder_id}/downloads/prepare", response_model=TripDownloadsOut)
async def prepare_folder_download(
    trip_id: int,
    folder_id: int,
    payload: PrepareDownloadRequest,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    if payload.format not in downloads_svc.FORMATS:
        raise HTTPException(status_code=400, detail="Format inconnu (web|original)")
    folder = db.query(Folder).filter(Folder.id == folder_id, Folder.trip_id == trip_id).first()
    if not folder:
        raise HTTPException(status_code=404, detail="Dossier non trouvé")
    # Recursive, like the archive itself: include the folder's whole subtree.
    subtree = folders_svc.folder_and_descendants(db, folder_id)
    photo_count = db.query(func.count(Photo.id)).filter(Photo.folder_id.in_(subtree)).scalar() or 0
    if photo_count == 0:
        raise HTTPException(status_code=400, detail="Aucune photo dans ce dossier")
    if getattr(folder, f"zip_{payload.format}_status") == "building":
        return _download_status_payload(folder)
    setattr(folder, f"zip_{payload.format}_status", "building")
    db.commit()
    asyncio.create_task(asyncio.to_thread(downloads_svc.build_archive, "folder", folder_id, payload.format))
    db.refresh(folder)
    return _download_status_payload(folder)


@app.get("/api/trips/{trip_id}/folders/{folder_id}/downloads/{fmt}")
async def download_folder_archive(
    trip_id: int,
    folder_id: int,
    fmt: str,
    request: Request,
    db: Session = Depends(get_db),
):
    if fmt not in downloads_svc.FORMATS:
        raise HTTPException(status_code=404, detail="Format inconnu")
    fa = auth.folder_access(db, auth.get_session(request), trip_id)
    if not fa.can_download_folder(folder_id):
        raise HTTPException(status_code=401, detail="Téléchargement non autorisé")
    folder = db.query(Folder).filter(Folder.id == folder_id, Folder.trip_id == trip_id).first()
    if not folder:
        raise HTTPException(status_code=404, detail="Dossier non trouvé")
    filename = getattr(folder, f"zip_{fmt}_filename")
    status_value = getattr(folder, f"zip_{fmt}_status")
    if not filename or status_value not in ("ready", "stale"):
        raise HTTPException(status_code=404, detail="Archive non disponible. Demandez à l'admin de la préparer.")
    path = Path(settings.download_storage_path) / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Archive introuvable sur le serveur")
    label = "originales" if fmt == "original" else "web"
    download_name = f"{folder.name} - photos {label}.zip"
    return FileResponse(
        path,
        media_type="application/zip",
        filename=download_name,
        headers={"Cache-Control": "private, max-age=0, no-cache"},
    )


def _get_known_embeddings(db: Session) -> list[dict]:
    """Global identity set for face matching (trips + gazette), app-wide — no
    trip filter since the identity-globalization refonte. Delegates to the single
    source of truth in the famileo service."""
    return famileo_svc.global_known_people(db)


def people_for_trip(db: Session, trip_id: int) -> list[Person]:
    """People shown for a trip = union of those with a face on one of the trip's
    photos and those whose origin trip_id is this trip (so a person created by
    hand, with no face assigned yet, stays visible). Ordered by name."""
    face_person_ids = {
        pid
        for (pid,) in db.query(Face.person_id)
        .join(Photo, Face.photo_id == Photo.id)
        .filter(Photo.trip_id == trip_id, Face.person_id.isnot(None))
        .all()
    }
    cond = Person.trip_id == trip_id
    if face_person_ids:
        cond = or_(cond, Person.id.in_(face_person_ids))
    return db.query(Person).filter(cond).order_by(Person.name).all()


def assign_faces(db: Session, person_id: int, face_ids: list[int]) -> int:
    """Assign faces to a person AND mark them confirmed (owner-validated). Only
    confirmed faces name a person in a gazette caption. Returns the count."""
    return (
        db.query(Face)
        .filter(Face.id.in_(face_ids))
        .update({"person_id": person_id, "confirmed": True}, synchronize_session="fetch")
    )


def merge_people(db: Session, target_id: int, source_id: int) -> Person:
    """Merge the ``source`` identity into ``target``: reassign every face, fill the
    target's empty role/description from the source, delete the source. Raises
    ValueError on a self-merge, KeyError if either person is missing."""
    if target_id == source_id:
        raise ValueError("Impossible de fusionner une personne avec elle-même")
    target = db.get(Person, target_id)
    source = db.get(Person, source_id)
    if target is None or source is None:
        raise KeyError((target_id, source_id))
    db.query(Face).filter(Face.person_id == source_id).update(
        {"person_id": target_id}, synchronize_session="fetch"
    )
    if not target.role and source.role:
        target.role = source.role
    if not target.description and source.description:
        target.description = source.description
    db.delete(source)
    db.commit()
    db.refresh(target)
    return target


def list_all_people(db: Session) -> list[dict]:
    """Every identity app-wide, with where it appears (trips + gazette) and counts.
    Powers the global directory. Ordered by name."""
    people = db.query(Person).order_by(func.lower(Person.name)).all()
    result = []
    for p in people:
        faces = db.query(Face).filter(Face.person_id == p.id).all()
        trip_photo_ids = [f.photo_id for f in faces if f.photo_id is not None]
        gazette_photo_ids = {f.famileo_photo_id for f in faces if f.famileo_photo_id is not None}
        trip_ids = set()
        if p.trip_id is not None:
            trip_ids.add(p.trip_id)
        if trip_photo_ids:
            for (tid,) in db.query(Photo.trip_id).filter(Photo.id.in_(trip_photo_ids)).distinct():
                if tid is not None:
                    trip_ids.add(tid)
        trips = []
        if trip_ids:
            trips = [
                {"id": t.id, "name": t.name}
                for t in db.query(Trip).filter(Trip.id.in_(trip_ids)).all()
            ]
            trips.sort(key=lambda x: x["name"].lower())
        result.append({
            "id": p.id,
            "trip_id": p.trip_id,
            "name": p.name,
            "role": p.role,
            "description": p.description,
            "face_count": len(faces),
            "photo_count": len(set(trip_photo_ids)) + len(gazette_photo_ids),
            "gazette_count": len(gazette_photo_ids),
            "sample_crops": [f.crop_path for f in faces[:5] if f.crop_path],
            "trips": trips,
            "created_at": p.created_at.isoformat() if p.created_at else None,
        })
    return result


def name_face(db: Session, face_id: int, name: str) -> Person:
    """Confirm a gazette face as a named person in one step: find the identity by
    name (case-insensitive) or create it, assign the face and mark it confirmed.
    Raises KeyError if the face does not exist."""
    face = db.get(Face, face_id)
    if face is None:
        raise KeyError(face_id)
    name = (name or "").strip()
    person = (
        db.query(Person).filter(func.lower(Person.name) == name.lower()).first()
        if name else None
    )
    if person is None:
        person = Person(name=name)
        db.add(person)
        db.flush()
    face.person_id = person.id
    face.confirmed = True
    db.commit()
    db.refresh(person)
    return person


def get_family_note(db: Session) -> str | None:
    """The owner's free-text « profil famille » note (singleton), or None."""
    row = db.get(GazetteSettings, 1)
    return row.family_note if row else None


def set_family_note(db: Session, note: str | None) -> str | None:
    """Create or update the singleton family note. Returns the stored value."""
    row = db.get(GazetteSettings, 1)
    if row is None:
        row = GazetteSettings(id=1, family_note=note)
        db.add(row)
    else:
        row.family_note = note
    db.commit()
    return row.family_note


@app.get("/api/trips/{trip_id}/photos", response_model=list[PhotoOut])
async def list_photos(
    trip_id: int,
    request: Request,
    limit: int = 200,
    offset: int = 0,
    category: str | None = None,
    day: date | None = None,
    person_id: int | None = None,
    folder_id: int | None = None,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_trip_access),
):
    limit = min(limit, 500)
    fa = auth.folder_access(db, auth.get_session(request), trip_id)
    query = db.query(Photo).filter(Photo.trip_id == trip_id)

    # Folder-scoped visitors only see photos in folders they can read.
    if not (fa.is_owner or fa.read_all):
        if not fa.read_folders:
            return []
        query = query.filter(Photo.folder_id.in_(fa.read_folders))

    if folder_id is not None:
        if not fa.can_read_folder(folder_id):
            raise HTTPException(status_code=401, detail="Accès non autorisé")
        query = query.filter(Photo.folder_id == folder_id)

    if category:
        query = query.filter(Photo.category == category)
    if day:
        query = query.filter(func.date(Photo.taken_at) == day)
    if person_id:
        photo_ids = [f.photo_id for f in db.query(Face.photo_id).filter(Face.person_id == person_id).all()]
        query = query.filter(Photo.id.in_(photo_ids))

    return [
        PhotoOut.model_validate(p)
        for p in query.order_by(Photo.taken_at.asc().nullslast()).offset(offset).limit(limit).all()
    ]


@app.get("/api/photos/{photo_id}", response_model=PhotoOut)
async def get_photo(photo_id: int, request: Request, db: Session = Depends(get_db)):
    photo = db.query(Photo).filter(Photo.id == photo_id).first()
    if not photo:
        raise HTTPException(status_code=404, detail="Photo non trouvée")
    fa = auth.folder_access(db, auth.get_session(request), photo.trip_id)
    if not fa.can_read_photo(photo.folder_id):
        raise HTTPException(status_code=401, detail="Accès non autorisé")
    return PhotoOut.model_validate(photo)


@app.delete("/api/photos/{photo_id}")
async def delete_photo(photo_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    photo = db.query(Photo).filter(Photo.id == photo_id).first()
    if not photo:
        raise HTTPException(status_code=404, detail="Photo non trouvée")
    trip_id = photo.trip_id
    folder_id = photo.folder_id
    _delete_photo_files(photo)
    db.delete(photo)
    db.commit()
    if trip_id is not None:
        _mark_trip_archives_stale(db, trip_id)
    _mark_folder_archives_stale(db, folder_id)
    return {"message": "Photo supprimée"}


@app.post("/api/photos/bulk-delete")
async def bulk_delete_photos(request: BulkDeleteRequest, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    if len(request.ids) > 200:
        raise HTTPException(status_code=400, detail="Maximum 200 photos à la fois")
    photos = db.query(Photo).filter(Photo.id.in_(request.ids)).all()
    affected_trips: set[int] = set()
    affected_folders: set[int] = set()
    deleted = 0
    for photo in photos:
        if photo.trip_id is not None:
            affected_trips.add(photo.trip_id)
        if photo.folder_id is not None:
            affected_folders.add(photo.folder_id)
        _delete_photo_files(photo)
        db.delete(photo)
        deleted += 1
    db.commit()
    for tid in affected_trips:
        _mark_trip_archives_stale(db, tid)
    for fid in affected_folders:
        _mark_folder_archives_stale(db, fid)
    return {"message": f"{deleted} photo(s) supprimée(s)", "deleted": deleted}


@app.patch("/api/photos/{photo_id}", response_model=PhotoOut)
async def update_photo(photo_id: int, payload: PhotoUpdate, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    photo = db.query(Photo).filter(Photo.id == photo_id).first()
    if not photo:
        raise HTTPException(status_code=404, detail="Photo non trouvée")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(photo, field, value)
    db.commit()
    db.refresh(photo)
    return PhotoOut.model_validate(photo)


# ── Days & Summaries (scoped by trip) ───────────────────

@app.get("/api/trips/{trip_id}/days")
async def list_days(trip_id: int, request: Request, db: Session = Depends(get_db), _: dict = Depends(auth.require_trip_access)):
    fa = auth.folder_access(db, auth.get_session(request), trip_id)
    day_filter = [Photo.trip_id == trip_id, Photo.taken_at.isnot(None)]
    if not (fa.is_owner or fa.read_all):
        if not fa.read_folders:
            return []
        day_filter.append(Photo.folder_id.in_(fa.read_folders))
    rows = (
        db.query(func.date(Photo.taken_at).label("day"), func.count(Photo.id).label("count"))
        .filter(*day_filter)
        .group_by(func.date(Photo.taken_at))
        .order_by(func.date(Photo.taken_at).asc())
        .all()
    )
    # Day summaries are written from the WHOLE trip's photos for that day, so they
    # may describe photos outside a folder-scoped visitor's reach. Only expose them
    # to the owner or a whole-trip share; folder-scoped visitors get counts only.
    can_see_summaries = fa.is_owner or fa.read_all
    days = []
    for row in rows:
        summary = (
            db.query(DaySummary).filter(DaySummary.trip_id == trip_id, DaySummary.day == row.day).first()
            if can_see_summaries else None
        )
        days.append({
            "day": row.day,
            "photo_count": row.count,
            "has_summary": summary is not None,
            "summary": summary.ai_summary if summary else None,
            "summary_id": summary.id if summary else None,
        })
    return days


@app.post("/api/trips/{trip_id}/summaries/generate", response_model=DaySummaryOut)
async def generate_summary(trip_id: int, request: GenerateSummaryRequest, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")

    photos = (
        db.query(Photo)
        .filter(Photo.trip_id == trip_id, func.date(Photo.taken_at) == request.day)
        .order_by(Photo.taken_at.asc())
        .all()
    )
    if not photos:
        raise HTTPException(status_code=404, detail="Aucune photo pour cette date")

    pairs = [(p.location_name, p.ai_description) for p in photos if p.ai_description]
    if not pairs:
        raise HTTPException(status_code=400, detail="Aucune description disponible")
    descriptions = [d for _, d in pairs]
    locations = [loc for loc, _ in pairs]

    ctx = _build_trip_context(trip, db)
    result = await generate_day_summary(str(request.day), descriptions, ctx=ctx, locations=locations)

    # The model occasionally returns these as a JSON list; coerce to a string for storage.
    def _as_text(v) -> str:
        if isinstance(v, list):
            return ", ".join(str(x) for x in v)
        return v or "" if isinstance(v, str) else (str(v) if v else "")

    ai_summary = _as_text(result.get("summary"))
    highlights = _as_text(result.get("highlights"))

    existing = db.query(DaySummary).filter(DaySummary.trip_id == trip_id, DaySummary.day == request.day).first()
    if existing:
        existing.ai_summary = ai_summary
        existing.highlights = highlights
        db.commit()
        db.refresh(existing)
        return DaySummaryOut.model_validate(existing)

    summary = DaySummary(trip_id=trip_id, day=request.day, ai_summary=ai_summary, highlights=highlights)
    db.add(summary)
    db.commit()
    db.refresh(summary)
    return DaySummaryOut.model_validate(summary)


@app.patch("/api/summaries/{summary_id}", response_model=DaySummaryOut)
async def update_summary(summary_id: int, payload: DaySummaryUpdate, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    summary = db.query(DaySummary).filter(DaySummary.id == summary_id).first()
    if not summary:
        raise HTTPException(status_code=404, detail="Résumé non trouvé")
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(summary, field, value)
    db.commit()
    db.refresh(summary)
    return DaySummaryOut.model_validate(summary)


@app.get("/api/trips/{trip_id}/stats", response_model=TripStatsOut)
async def get_stats(trip_id: int, request: Request, db: Session = Depends(get_db), _: dict = Depends(auth.require_trip_access)):
    fa = auth.folder_access(db, auth.get_session(request), trip_id)
    base = [Photo.trip_id == trip_id]
    if not (fa.is_owner or fa.read_all):
        # Empty set → no readable photos: an impossible filter keeps aggregates at 0.
        base.append(Photo.folder_id.in_(fa.read_folders) if fa.read_folders else Photo.id.is_(None))
    total_photos = db.query(func.count(Photo.id)).filter(*base).scalar() or 0
    total_days = (
        db.query(func.count(distinct(func.date(Photo.taken_at))))
        .filter(*base, Photo.taken_at.isnot(None))
        .scalar() or 0
    )
    cat_rows = db.query(Photo.category, func.count(Photo.id)).filter(*base).group_by(Photo.category).all()
    categories = {cat or "autre": count for cat, count in cat_rows}
    min_date = db.query(func.min(Photo.taken_at)).filter(*base).scalar()
    max_date = db.query(func.max(Photo.taken_at)).filter(*base).scalar()
    return TripStatsOut(
        total_photos=total_photos,
        total_days=total_days,
        categories=categories,
        date_range={
            "start": str(min_date.date()) if min_date else None,
            "end": str(max_date.date()) if max_date else None,
        },
    )


# ── Album ────────────────────────────────────────────────

import re as _re
import unicodedata as _ud

ALBUM_CATEGORIES = (
    "paysage", "nourriture", "temple", "rue", "plage", "marche", "transport",
    "nature", "ville", "portrait", "monument", "activite", "hotel", "autre",
)
_NEG_CUES = ("sans", "pas de", "pas la", "pas le", "ne pas", "aucun", "exclu",
             "sauf", "evite", "without", " no ", "non ", "retire", "enleve")


def _norm_txt(s: str) -> str:
    s = _ud.normalize("NFD", (s or "").lower()).replace("đ", "d")
    return "".join(c for c in s if _ud.category(c) != "Mn")


def _parse_album_instructions(text: str, people: list) -> tuple[set, set, set]:
    """Extract structured filters from the free-text instruction.

    Returns (included_people, excluded_people, included_categories) as name/category
    sets. A person is 'excluded' when a negation cue precedes its mention, else
    'included'. Anything the parser can't structure is still passed to the LLM.
    """
    t = _norm_txt(text)
    inc_p, exc_p, inc_c = set(), set(), set()
    for p in people:
        aliases = {_norm_txt(p.name)}
        for tok in _re.findall(r"[a-z]{4,}", _norm_txt(p.name)):
            if tok not in ("notre", "guide"):
                aliases.add(tok)
        pos = None
        for a in aliases:
            m = _re.search(r"\b" + _re.escape(a) + r"\b", t)
            if m and (pos is None or m.start() < pos):
                pos = m.start()
        if pos is None:
            continue
        window = t[max(0, pos - 40):pos]
        (exc_p if any(c in window for c in _NEG_CUES) else inc_p).add(p.name)
    # category words, tolerating a trailing plural "s" (paysages, portraits, …)
    cat_aliases = {
        "nourriture": ("nourriture", "repas", "plat", "manger", "cuisine", "gastronomie"),
        "marche": ("marche", "marché"),
        "activite": ("activite", "activité"),
    }
    for cat in ALBUM_CATEGORIES:
        for alias in cat_aliases.get(cat, (cat,)):
            if _re.search(r"\b" + _norm_txt(alias) + r"s?\b", t):
                inc_c.add(cat)
                break
    return inc_p, exc_p, inc_c


def _even_sample(items: list, k: int) -> list:
    """Pick k items evenly spaced across a (chronological) list."""
    if k <= 0 or not items:
        return []
    if k >= len(items):
        return list(items)
    step = len(items) / k
    return [items[min(len(items) - 1, int(i * step + step / 2))] for i in range(k)]


def _allocate_album_quota(by_day: "OrderedDict", count: int) -> "OrderedDict":
    """Spread `count` album slots across the trip's days.

    - fewer slots than days  -> keep `count` days spread evenly across the span;
    - more slots than days   -> 1 photo per day, remainder round-robin (busiest
      days first), capped by what each day actually has.
    Returns an OrderedDict {day: nb_photos} in chronological order.
    """
    days = list(by_day.keys())
    avail = {d: len(by_day[d]) for d in days}
    total = sum(avail.values())
    count = max(1, min(count, total))
    n = len(days)

    if count <= n:
        idxs = [round(i * (n - 1) / (count - 1)) if count > 1 else 0 for i in range(count)]
        seen: list[int] = []
        for x in idxs:
            if x not in seen:
                seen.append(x)
        j = 0
        while len(seen) < count:          # resolve rounding collisions
            if j not in seen:
                seen.append(j)
            j += 1
        return OrderedDict((days[k], 1) for k in sorted(seen))

    quota = {d: 1 for d in days}
    remaining = count - n
    order = sorted(days, key=lambda d: avail[d], reverse=True)
    while remaining > 0:
        progressed = False
        for d in order:
            if remaining == 0:
                break
            if quota[d] < avail[d]:
                quota[d] += 1
                remaining -= 1
                progressed = True
        if not progressed:
            break
    return OrderedDict((d, quota[d]) for d in days)


@app.post("/api/trips/{trip_id}/album/generate", response_model=AlbumOut)
async def generate_album(trip_id: int, request: AlbumGenerateRequest, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")

    count = max(1, min(request.count, 100))
    instructions = (request.instructions or "").strip()

    photos = (
        db.query(Photo)
        .filter(Photo.trip_id == trip_id)
        .order_by(Photo.taken_at.asc().nullslast())
        .all()
    )
    if not photos:
        raise HTTPException(status_code=400, detail="Aucune photo dans ce voyage")

    # People present per photo (from recognised faces) — used to filter on the
    # instruction and to enrich the LLM prompt.
    photo_people: dict[int, set[str]] = defaultdict(set)
    filter_summary: str | None = None
    pool = photos
    filtered = False

    if instructions:
        people = db.query(Person).filter(Person.trip_id == trip_id).all()
        rows = (
            db.query(Face.photo_id, Person.name)
            .join(Person, Face.person_id == Person.id)
            .filter(Person.trip_id == trip_id)
            .all()
        )
        for photo_id, name in rows:
            photo_people[photo_id].add(name)

        inc_p, exc_p, inc_c = _parse_album_instructions(instructions, people)
        positives = inc_p | inc_c

        def _eligible(p: Photo) -> bool:
            present = photo_people.get(p.id, set())
            if exc_p and (present & exc_p):
                return False
            if positives:
                return bool(present & inc_p) or (p.category in inc_c)
            return True

        if inc_p or exc_p or inc_c:
            pool = [p for p in photos if _eligible(p)]
            filtered = True
            parts = []
            if inc_p:
                parts.append("avec : " + ", ".join(sorted(inc_p)))
            if inc_c:
                parts.append("catégories : " + ", ".join(sorted(inc_c)))
            if exc_p:
                parts.append("sans : " + ", ".join(sorted(exc_p)))
            filter_summary = " • ".join(parts)
        else:
            filter_summary = "consigne transmise à l'IA"

        if not pool:
            raise HTTPException(
                status_code=400,
                detail=f"Aucune photo ne correspond à la consigne ({filter_summary}).",
            )

    count = max(1, min(count, len(pool)))

    if count >= len(pool):
        return AlbumOut(
            album_title=f"{trip.name} — L'intégrale" if not filtered else f"Album — {trip.name}",
            album_description=(
                f"Les {len(pool)} photos correspondant à la consigne." if filtered
                else f"Toutes les {len(pool)} photos de votre voyage en/au {trip.country}."
            ),
            photos=[PhotoOut.model_validate(p) for p in pool],
            filter_summary=filter_summary,
        )

    # Group by day (pool already ordered by taken_at asc, nulls last) and
    # allocate a per-day quota so the album spans the whole trip.
    by_day: "OrderedDict[str, list[Photo]]" = OrderedDict()
    for p in pool:
        key = str(p.taken_at.date()) if p.taken_at else "sans-date"
        by_day.setdefault(key, []).append(p)
    quota = _allocate_album_quota(by_day, count)

    # Send the LLM only a bounded candidate set (~130 photos total; the full
    # library overflows the local text model's context). The cap is always >=
    # the day's quota so the model can fill it; enforcement below still draws
    # from all photos if the model under-delivers.
    per_day_cap = max(1, 130 // len(quota))
    candidates: list[Photo] = []
    for day, q in quota.items():
        cap = min(len(by_day[day]), max(q, per_day_cap))
        candidates.extend(_even_sample(by_day[day], cap))
    photos_info = [
        {
            "id": p.id,
            "taken_at": str(p.taken_at.date()) if p.taken_at else None,
            "category": p.category,
            "location_name": p.location_name,
            "ai_description": p.ai_description,
            "people": sorted(photo_people.get(p.id, ())) or None,
        }
        for p in candidates
    ]

    ctx = _build_trip_context(trip, db)
    result = await generate_album_selection(
        count, photos_info, ctx=ctx, per_day_target=quota, instructions=instructions or None
    )
    llm_ids = result.get("selected_ids", [])

    # Enforce the quota: use the LLM's picks as the within-day preference,
    # then top up each day evenly so no day is over- or under-represented.
    # Top-ups draw from the (already eligibility-filtered) pool, so the
    # instruction's hard constraints are never violated.
    by_id = {p.id: p for p in pool}
    llm_by_day: dict[str, list[Photo]] = defaultdict(list)
    for pid in llm_ids:
        p = by_id.get(pid)
        if p is not None:
            key = str(p.taken_at.date()) if p.taken_at else "sans-date"
            llm_by_day[key].append(p)

    chosen: list[Photo] = []
    for day, q in quota.items():
        picks: list[Photo] = []
        picked_ids: set[int] = set()
        for p in llm_by_day.get(day, []):
            if len(picks) >= q:
                break
            picks.append(p)
            picked_ids.add(p.id)
        if len(picks) < q:
            pool = [p for p in by_day[day] if p.id not in picked_ids]
            picks.extend(_even_sample(pool, q - len(picks)))
        chosen.extend(picks)

    # Strict chronological order — the album reads forward, like the trip itself.
    chosen.sort(key=lambda p: (p.taken_at is None, p.taken_at or datetime.min))

    if not chosen:
        chosen = list(pool[:count])

    return AlbumOut(
        album_title=result.get("album_title", f"Album — {trip.name}"),
        album_description=result.get("album_description", ""),
        photos=[PhotoOut.model_validate(p) for p in chosen],
        filter_summary=filter_summary,
    )


# ── Saved Albums ─────────────────────────────────────────

@app.post("/api/trips/{trip_id}/albums", response_model=SavedAlbumSummary)
async def save_album(trip_id: int, request: AlbumSaveRequest, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")

    import json
    album = SavedAlbum(
        trip_id=trip_id,
        title=request.title,
        description=request.description,
        photo_ids_json=json.dumps(request.photo_ids),
        photo_count=len(request.photo_ids),
    )
    db.add(album)
    db.commit()
    db.refresh(album)

    cover = None
    if request.photo_ids:
        first_photo = db.query(Photo).filter(Photo.id == request.photo_ids[0]).first()
        if first_photo and first_photo.thumbnail_path:
            cover = first_photo.thumbnail_path

    data = SavedAlbumSummary.model_validate(album).model_dump()
    data["cover_thumbnail"] = cover
    return data


@app.get("/api/trips/{trip_id}/albums", response_model=list[SavedAlbumSummary])
async def list_saved_albums(trip_id: int, request: Request, db: Session = Depends(get_db), _: dict = Depends(auth.require_trip_access)):
    import json
    # A saved album can mix photos from several folders, so it's only exposed to
    # whole-event grants (owner or scope_all share), never to folder-scoped links.
    fa = auth.folder_access(db, auth.get_session(request), trip_id)
    if not (fa.is_owner or fa.read_all):
        return []
    albums = db.query(SavedAlbum).filter(SavedAlbum.trip_id == trip_id).order_by(SavedAlbum.created_at.desc()).all()
    result = []
    for album in albums:
        cover = None
        try:
            ids = json.loads(album.photo_ids_json)
            if ids:
                first_photo = db.query(Photo).filter(Photo.id == ids[0]).first()
                if first_photo and first_photo.thumbnail_path:
                    cover = first_photo.thumbnail_path
        except (json.JSONDecodeError, IndexError):
            pass
        data = SavedAlbumSummary.model_validate(album).model_dump()
        data["cover_thumbnail"] = cover
        result.append(data)
    return result


@app.get("/api/albums/{album_id}", response_model=SavedAlbumFull)
async def get_saved_album(album_id: int, request: Request, db: Session = Depends(get_db)):
    import json
    album = db.query(SavedAlbum).filter(SavedAlbum.id == album_id).first()
    if not album:
        raise HTTPException(status_code=404, detail="Album non trouvé")
    fa = auth.folder_access(db, auth.get_session(request), album.trip_id)
    if not (fa.is_owner or fa.read_all):
        raise HTTPException(status_code=401, detail="Accès non autorisé")

    photo_ids = json.loads(album.photo_ids_json)
    id_order = {pid: idx for idx, pid in enumerate(photo_ids)}
    photos = db.query(Photo).filter(Photo.id.in_(photo_ids)).all()
    photos.sort(key=lambda p: id_order.get(p.id, 999))

    return SavedAlbumFull(
        id=album.id,
        title=album.title,
        description=album.description,
        photos=[PhotoOut.model_validate(p) for p in photos],
        created_at=album.created_at,
    )


@app.delete("/api/albums/{album_id}")
async def delete_saved_album(album_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    album = db.query(SavedAlbum).filter(SavedAlbum.id == album_id).first()
    if not album:
        raise HTTPException(status_code=404, detail="Album non trouvé")
    db.delete(album)
    db.commit()
    return {"message": "Album supprimé"}


# ── People & Faces ──────────────────────────────────────

@app.get("/api/trips/{trip_id}/people", response_model=list[PersonOut])
async def list_people(trip_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    people = people_for_trip(db, trip_id)
    result = []
    for person in people:
        faces = db.query(Face).filter(Face.person_id == person.id).all()
        photo_ids = set(f.photo_id for f in faces)
        sample_crops = [f.crop_path for f in faces[:5] if f.crop_path]
        data = PersonOut.model_validate(person).model_dump()
        data["face_count"] = len(faces)
        data["photo_count"] = len(photo_ids)
        data["sample_crops"] = sample_crops
        result.append(data)
    return result


@app.post("/api/trips/{trip_id}/people", response_model=PersonOut)
async def create_person(trip_id: int, payload: PersonCreate, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")
    person = Person(trip_id=trip_id, name=payload.name, role=payload.role, description=payload.description)
    db.add(person)
    db.commit()
    db.refresh(person)
    data = PersonOut.model_validate(person).model_dump()
    data["face_count"] = 0
    data["photo_count"] = 0
    data["sample_crops"] = []
    return data


@app.get("/api/people")
async def list_global_people(db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    """Global directory: every identity app-wide, with provenance (trips + gazette)."""
    return list_all_people(db)


@app.post("/api/people/{person_id}/merge")
async def merge_person(person_id: int, payload: MergePayload, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    """Merge the source identity into this one (person_id = target kept)."""
    try:
        target = merge_people(db, person_id, payload.source_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except KeyError:
        raise HTTPException(status_code=404, detail="Personne non trouvée")
    return {"id": target.id, "name": target.name}


@app.post("/api/people", response_model=PersonOut)
async def create_global_person(payload: PersonCreate, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    """Create an app-wide identity not tied to a trip (used for people who appear
    only in the gazette). trip_id stays NULL."""
    person = Person(trip_id=None, name=payload.name, role=payload.role, description=payload.description)
    db.add(person)
    db.commit()
    db.refresh(person)
    data = PersonOut.model_validate(person).model_dump()
    data["face_count"] = 0
    data["photo_count"] = 0
    data["sample_crops"] = []
    return data


@app.put("/api/people/{person_id}", response_model=PersonOut)
async def update_person(person_id: int, payload: PersonCreate, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    person = db.query(Person).filter(Person.id == person_id).first()
    if not person:
        raise HTTPException(status_code=404, detail="Personne non trouvée")
    person.name = payload.name
    if payload.role is not None:
        person.role = payload.role
    if payload.description is not None:
        person.description = payload.description
    db.commit()
    db.refresh(person)
    faces = db.query(Face).filter(Face.person_id == person.id).all()
    data = PersonOut.model_validate(person).model_dump()
    data["face_count"] = len(faces)
    data["photo_count"] = len(set(f.photo_id for f in faces))
    data["sample_crops"] = [f.crop_path for f in faces[:5] if f.crop_path]
    return data


@app.delete("/api/people/{person_id}")
async def delete_person(person_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    person = db.query(Person).filter(Person.id == person_id).first()
    if not person:
        raise HTTPException(status_code=404, detail="Personne non trouvée")
    db.query(Face).filter(Face.person_id == person_id).update({"person_id": None})
    db.delete(person)
    db.commit()
    return {"message": f"Personne '{person.name}' supprimée"}


@app.post("/api/people/{person_id}/assign")
async def assign_faces_to_person(person_id: int, request: AssignFacesRequest, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    person = db.query(Person).filter(Person.id == person_id).first()
    if not person:
        raise HTTPException(status_code=404, detail="Personne non trouvée")
    updated = assign_faces(db, person_id, request.face_ids)
    db.commit()
    return {"message": f"{updated} visage(s) assigné(s) à {person.name}"}


@app.get("/api/trips/{trip_id}/faces/unidentified", response_model=list[FaceGroupOut])
async def list_unidentified_faces(trip_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    photo_ids = [p.id for p in db.query(Photo.id).filter(Photo.trip_id == trip_id).all()]
    if not photo_ids:
        return []

    faces = db.query(Face).filter(Face.photo_id.in_(photo_ids), Face.person_id.is_(None)).all()
    if not faces:
        return []

    face_data = [{"face_id": f.id, "embedding": f.embedding} for f in faces if f.embedding]
    groups = cluster_faces(face_data)

    face_map = {f.id: f for f in faces}
    result = []
    for group_ids in groups:
        crops = [face_map[fid].crop_path for fid in group_ids if fid in face_map and face_map[fid].crop_path]
        result.append(FaceGroupOut(
            representative_crop=crops[0] if crops else None,
            face_ids=group_ids,
            crops=crops[:8],
            count=len(group_ids),
        ))
    return result


@app.get("/api/photos/{photo_id}/faces", response_model=list[FaceOut])
async def get_photo_faces(photo_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    faces = db.query(Face).filter(Face.photo_id == photo_id).all()
    result = []
    for f in faces:
        data = FaceOut.model_validate(f).model_dump()
        if f.person:
            data["person_name"] = f.person.name
        result.append(data)
    return result
