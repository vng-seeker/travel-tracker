import asyncio
import logging
from collections import OrderedDict, defaultdict
from datetime import date, datetime
from pathlib import Path

from datetime import timedelta

from fastapi import FastAPI, UploadFile, File, HTTPException, Depends, status, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from sqlalchemy import func, distinct, text
import secrets

from .config import settings
from .database import Base, engine, get_db, SessionLocal
from .models import Trip, Photo, DaySummary, Person, Face, SavedAlbum, TripShare
from . import auth
from .schemas import (
    TripCreate, TripUpdate, TripOut,
    PhotoOut, PhotoUploadResponse, PhotoUpdate,
    BulkDeleteRequest,
    DaySummaryOut, DaySummaryUpdate, GenerateSummaryRequest, TripStatsOut,
    PersonCreate, PersonOut, FaceOut, AssignFacesRequest, FaceGroupOut,
    AlbumGenerateRequest, AlbumOut,
    AlbumSaveRequest, SavedAlbumSummary, SavedAlbumFull,
    AppSettingsOut, AppSettingsUpdate,
    LoginRequest, SessionInfo, ShareCreate, ShareOut, ShareInfo, ShareUnlock,
)
from .services.photos import validate_extension, save_photo, generate_thumbnail
from .services.exif import extract_metadata_from_bytes
from .services.ai_analyzer import analyze_photo, generate_day_summary, generate_album_selection, TripContext
from .services.geocoding import reverse_geocode, forward_geocode, geocode_country
from .services.face_detection import detect_faces, find_matching_person, cluster_faces

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

_processing_queue: asyncio.Queue = asyncio.Queue()

Base.metadata.create_all(bind=engine)

app = FastAPI(title="Travel Tracker", version="2.0.0")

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


@app.get("/photos/{filename}")
async def serve_photo(filename: str, request: Request, db: Session = Depends(get_db)):
    photo = db.query(Photo).filter(Photo.filename == filename).first()
    if not photo:
        raise HTTPException(status_code=404, detail="Photo non trouvée")
    if not auth.can_access_trip(db, auth.get_session(request), photo.trip_id):
        raise HTTPException(status_code=401, detail="Accès non autorisé")
    return FileResponse(_safe_media_path(settings.photo_storage_path, filename))


@app.get("/thumbnails/{filename}")
async def serve_thumbnail(filename: str, request: Request, db: Session = Depends(get_db)):
    photo = db.query(Photo).filter(Photo.thumbnail_path == filename).first()
    if not photo:
        raise HTTPException(status_code=404, detail="Miniature non trouvée")
    if not auth.can_access_trip(db, auth.get_session(request), photo.trip_id):
        raise HTTPException(status_code=401, detail="Accès non autorisé")
    return FileResponse(_safe_media_path(settings.thumbnail_storage_path, filename))


@app.get("/face_crops/{filename}")
async def serve_face_crop(filename: str, _: dict = Depends(auth.require_admin)):
    # Facial recognition crops are owner-only; never exposed through shares.
    return FileResponse(_safe_media_path(settings.face_crop_path, filename))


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
                    lat, lng = await forward_geocode(ai_result["location_guess"], country)
                    if lat and lng:
                        photo.latitude = lat
                        photo.longitude = lng

            photo.category = ai_result.get("category", "autre")
            photo.ai_description = ai_result.get("description", "")

            detected_faces = detect_faces(photo_path)
            known_people = _get_known_embeddings(db, photo.trip_id)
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


@app.on_event("startup")
async def on_startup():
    _run_migration()
    # Re-queue photos that were left pending/processing (e.g. after restart)
    with SessionLocal() as db:
        stuck = db.query(Photo).filter(Photo.processing_status.in_(["pending", "processing"])).all()
        for p in stuck:
            await _processing_queue.put(p.id)
        if stuck:
            logger.info("Re-queued %d stuck photos for processing", len(stuck))
    asyncio.create_task(_photo_processing_worker())


# ── Health ──────────────────────────────────────────────

@app.get("/api/health")
async def health():
    return {"status": "ok"}


# ── Auth (owner login) ───────────────────────────────────

@app.post("/api/auth/login", response_model=SessionInfo)
async def login(payload: LoginRequest, response: Response):
    if not settings.admin_password:
        raise HTTPException(status_code=503, detail="Aucun mot de passe administrateur n'est configuré (ADMIN_PASSWORD).")
    if not auth.verify_admin_password(payload.password):
        raise HTTPException(status_code=401, detail="Mot de passe incorrect")
    auth.login_owner(response)
    return SessionInfo(authenticated=True, role="admin")


@app.post("/api/auth/logout")
async def logout(response: Response):
    auth.clear_session(response)
    return {"message": "Déconnecté"}


@app.get("/api/auth/session", response_model=SessionInfo)
async def session_info(request: Request):
    session = auth.get_session(request)
    if auth.is_admin(session):
        return SessionInfo(authenticated=True, role="admin")
    if session.get("shares"):
        return SessionInfo(authenticated=True, role="share")
    return SessionInfo(authenticated=False, role=None)


# ── Share links ──────────────────────────────────────────

def _share_out(share: TripShare) -> ShareOut:
    return ShareOut(
        id=share.id,
        trip_id=share.trip_id,
        token=share.token,
        label=share.label,
        has_password=bool(share.password_hash),
        expires_at=share.expires_at,
        revoked=share.revoked,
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
    expires_at = None
    if payload.expires_in_days and payload.expires_in_days > 0:
        expires_at = datetime.utcnow() + timedelta(days=payload.expires_in_days)
    share = TripShare(
        trip_id=trip_id,
        token=secrets.token_urlsafe(24),
        label=(payload.label or None),
        password_hash=auth.hash_password(payload.password) if payload.password else None,
        expires_at=expires_at,
    )
    db.add(share)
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

def _build_trip_context(trip: Trip, db: Session) -> TripContext:
    people = db.query(Person).filter(Person.trip_id == trip.id).all()
    people_dicts = [
        {"name": p.name, "role": p.role, "description": p.description}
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
    for field, value in payload.model_dump(exclude_unset=True).items():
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
    for face in photo.faces:
        if face.crop_path:
            crop_path = Path(settings.face_crop_path) / face.crop_path
            if crop_path.exists():
                crop_path.unlink()


@app.post("/api/trips/{trip_id}/photos/upload", response_model=PhotoUploadResponse)
async def upload_photo(
    trip_id: int,
    file: UploadFile = File(...),
    skip_ai: bool = False,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_admin),
):
    trip = db.query(Trip).filter(Trip.id == trip_id).first()
    if not trip:
        raise HTTPException(status_code=404, detail="Voyage non trouvé")

    if not file.filename or not validate_extension(file.filename):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Type de fichier non supporté")

    contents = await file.read()
    if len(contents) > settings.max_file_size:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Fichier trop volumineux")

    metadata = extract_metadata_from_bytes(contents)
    filename = save_photo(contents, file.filename)
    photo_path = Path(settings.photo_storage_path) / filename
    thumbnail_name = generate_thumbnail(filename)

    latitude = metadata["latitude"]
    longitude = metadata["longitude"]
    location_name = None
    if latitude and longitude:
        location_name = await reverse_geocode(latitude, longitude)

    photo = Photo(
        trip_id=trip_id,
        filename=filename,
        original_name=file.filename,
        taken_at=metadata["taken_at"],
        latitude=latitude,
        longitude=longitude,
        location_name=location_name,
        thumbnail_path=thumbnail_name,
        processing_status="done" if skip_ai else "pending",
    )
    db.add(photo)
    db.commit()
    db.refresh(photo)

    if not trip.cover_photo_id:
        trip.cover_photo_id = photo.id
        db.commit()

    if skip_ai:
        # Local-only: run face detection (local) but skip LLM calls
        try:
            detected_faces = detect_faces(photo_path)
            known_people = _get_known_embeddings(db, trip_id)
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
            db.commit()
        except Exception as e:
            logger.warning("Face detection failed for %s: %s", photo.original_name, e)

        return PhotoUploadResponse(photo=PhotoOut.model_validate(photo), message="Photo enregistrée (mode local)")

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


def _get_known_embeddings(db: Session, trip_id: int) -> list[dict]:
    people = db.query(Person).filter(Person.trip_id == trip_id).all()
    result = []
    for person in people:
        embeddings = [f.embedding for f in person.faces if f.embedding]
        if embeddings:
            result.append({"person_id": person.id, "embeddings": embeddings})
    return result


@app.get("/api/trips/{trip_id}/photos", response_model=list[PhotoOut])
async def list_photos(
    trip_id: int,
    limit: int = 200,
    offset: int = 0,
    category: str | None = None,
    day: date | None = None,
    person_id: int | None = None,
    db: Session = Depends(get_db),
    _: dict = Depends(auth.require_trip_access),
):
    limit = min(limit, 500)
    query = db.query(Photo).filter(Photo.trip_id == trip_id)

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
    if not auth.can_access_trip(db, auth.get_session(request), photo.trip_id):
        raise HTTPException(status_code=401, detail="Accès non autorisé")
    return PhotoOut.model_validate(photo)


@app.delete("/api/photos/{photo_id}")
async def delete_photo(photo_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    photo = db.query(Photo).filter(Photo.id == photo_id).first()
    if not photo:
        raise HTTPException(status_code=404, detail="Photo non trouvée")
    _delete_photo_files(photo)
    db.delete(photo)
    db.commit()
    return {"message": "Photo supprimée"}


@app.post("/api/photos/bulk-delete")
async def bulk_delete_photos(request: BulkDeleteRequest, db: Session = Depends(get_db), _: dict = Depends(auth.require_admin)):
    if len(request.ids) > 200:
        raise HTTPException(status_code=400, detail="Maximum 200 photos à la fois")
    photos = db.query(Photo).filter(Photo.id.in_(request.ids)).all()
    deleted = 0
    for photo in photos:
        _delete_photo_files(photo)
        db.delete(photo)
        deleted += 1
    db.commit()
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
async def list_days(trip_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_trip_access)):
    rows = (
        db.query(func.date(Photo.taken_at).label("day"), func.count(Photo.id).label("count"))
        .filter(Photo.trip_id == trip_id, Photo.taken_at.isnot(None))
        .group_by(func.date(Photo.taken_at))
        .order_by(func.date(Photo.taken_at).asc())
        .all()
    )
    days = []
    for row in rows:
        summary = db.query(DaySummary).filter(DaySummary.trip_id == trip_id, DaySummary.day == row.day).first()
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
async def get_stats(trip_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_trip_access)):
    total_photos = db.query(func.count(Photo.id)).filter(Photo.trip_id == trip_id).scalar() or 0
    total_days = (
        db.query(func.count(distinct(func.date(Photo.taken_at))))
        .filter(Photo.trip_id == trip_id, Photo.taken_at.isnot(None))
        .scalar() or 0
    )
    cat_rows = db.query(Photo.category, func.count(Photo.id)).filter(Photo.trip_id == trip_id).group_by(Photo.category).all()
    categories = {cat or "autre": count for cat, count in cat_rows}
    min_date = db.query(func.min(Photo.taken_at)).filter(Photo.trip_id == trip_id).scalar()
    max_date = db.query(func.max(Photo.taken_at)).filter(Photo.trip_id == trip_id).scalar()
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
async def list_saved_albums(trip_id: int, db: Session = Depends(get_db), _: dict = Depends(auth.require_trip_access)):
    import json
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
    if not auth.can_access_trip(db, auth.get_session(request), album.trip_id):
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
    people = db.query(Person).filter(Person.trip_id == trip_id).order_by(Person.name).all()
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
    updated = db.query(Face).filter(Face.id.in_(request.face_ids)).update({"person_id": person_id}, synchronize_session="fetch")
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
