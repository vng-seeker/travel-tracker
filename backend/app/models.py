import secrets
from datetime import datetime, date
from sqlalchemy import (
    Integer, String, Float, DateTime, Date, Text, LargeBinary, Boolean,
    ForeignKey, UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .database import Base


class User(Base):
    """An admin account. Multiple admins can coexist; visitor access is still
    handled separately via TripShare. The first admin is seeded on startup from
    ADMIN_PASSWORD (username = "admin")."""
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    # Carried in the session cookie as `sv` and re-checked in require_admin.
    # Starts RANDOM (not 1) so that deleting a user and later recreating one with
    # the same username does not resurrect the old cookie — the new user gets a
    # fresh unpredictable value. Bumped (+1) on every password reset to drop
    # previously issued cookies.
    session_version: Mapped[int] = mapped_column(Integer, default=lambda: secrets.randbits(32))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class Trip(Base):
    __tablename__ = "trips"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    country: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    travel_style: Mapped[str | None] = mapped_column(String(100), nullable=True)
    ai_context: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str] = mapped_column(String(10), default="fr")
    center_lat: Mapped[float] = mapped_column(Float, default=20.0)
    center_lng: Mapped[float] = mapped_column(Float, default=0.0)
    center_zoom: Mapped[int] = mapped_column(Integer, default=6)
    cover_photo_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Which content menus are shown (CSV) and the default landing view. Applies
    # to both the owner nav and the visitor (share) nav.
    enabled_views: Mapped[str] = mapped_column(String(255), default="map,timeline,album,folders,people")
    default_view: Mapped[str] = mapped_column(String(20), default="timeline")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    # Pre-built download archives. Each goes through: idle -> building -> ready
    # (or error). "stale" means a new photo was added after the archive was
    # built — it can still be downloaded, but the UI nudges admin to rebuild.
    zip_original_status: Mapped[str] = mapped_column(String(20), default="idle")
    zip_original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    zip_original_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    zip_original_built_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    zip_original_photo_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    zip_web_status: Mapped[str] = mapped_column(String(20), default="idle")
    zip_web_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    zip_web_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    zip_web_built_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    zip_web_photo_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    photos: Mapped[list["Photo"]] = relationship("Photo", back_populates="trip", cascade="all, delete-orphan")
    summaries: Mapped[list["DaySummary"]] = relationship("DaySummary", back_populates="trip", cascade="all, delete-orphan")
    people: Mapped[list["Person"]] = relationship("Person", back_populates="trip", cascade="all, delete-orphan")
    saved_albums: Mapped[list["SavedAlbum"]] = relationship("SavedAlbum", back_populates="trip", cascade="all, delete-orphan")
    shares: Mapped[list["TripShare"]] = relationship("TripShare", back_populates="trip", cascade="all, delete-orphan")
    folders: Mapped[list["Folder"]] = relationship("Folder", back_populates="trip", cascade="all, delete-orphan")


class TripShare(Base):
    """A secret, revocable share link. Read-only by default; `can_download`
    additionally grants archive downloads. Scope is either the whole trip
    (`scope_all=True`) or a set of folders (`scope_all=False` + rows in
    `share_folders`)."""
    __tablename__ = "trip_shares"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    trip_id: Mapped[int] = mapped_column(Integer, ForeignKey("trips.id"), index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    label: Mapped[str | None] = mapped_column(String(255), nullable=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    # Whether visitors may download archives (originals/web ZIPs). Read-only when False.
    can_download: Mapped[bool] = mapped_column(Boolean, default=False)
    # True = whole event; False = limited to the folders in `share_folders`. Kept
    # explicit so a folder-scoped link whose folders are later deleted grants
    # nothing, instead of silently widening to the whole event.
    scope_all: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    trip: Mapped["Trip"] = relationship("Trip", back_populates="shares")
    folders: Mapped[list["Folder"]] = relationship("Folder", secondary="share_folders")

    def is_valid(self) -> bool:
        if self.revoked:
            return False
        if self.expires_at and self.expires_at < datetime.utcnow():
            return False
        return True


class Folder(Base):
    """An organisational sub-container inside a trip. A photo belongs to at most
    one folder (`Photo.folder_id`); unfiled photos stay at the trip root.

    Carries the same pre-built download archive bookkeeping as Trip, so a folder
    can be zipped (web/original) independently — see services/downloads.py."""
    __tablename__ = "folders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    trip_id: Mapped[int] = mapped_column(Integer, ForeignKey("trips.id"), index=True)
    parent_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("folders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    zip_original_status: Mapped[str] = mapped_column(String(20), default="idle")
    zip_original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    zip_original_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    zip_original_built_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    zip_original_photo_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    zip_web_status: Mapped[str] = mapped_column(String(20), default="idle")
    zip_web_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    zip_web_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    zip_web_built_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    zip_web_photo_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    trip: Mapped["Trip"] = relationship("Trip", back_populates="folders")
    photos: Mapped[list["Photo"]] = relationship("Photo", back_populates="folder")
    parent: Mapped["Folder | None"] = relationship(
        "Folder", remote_side="Folder.id", back_populates="children"
    )
    children: Mapped[list["Folder"]] = relationship(
        "Folder", back_populates="parent", overlaps="parent"
    )


class ShareFolder(Base):
    """Join table scoping a folder-limited share to specific folders."""
    __tablename__ = "share_folders"

    share_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("trip_shares.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    folder_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("folders.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class Photo(Base):
    __tablename__ = "photos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    trip_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("trips.id"), nullable=True, index=True)
    folder_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("folders.id", ondelete="SET NULL"), nullable=True, index=True
    )
    filename: Mapped[str] = mapped_column(String(255), unique=True)
    original_name: Mapped[str] = mapped_column(String(255))
    taken_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    location_name: Mapped[str | None] = mapped_column(String(500), nullable=True)
    category: Mapped[str | None] = mapped_column(String(100), nullable=True)
    ai_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    thumbnail_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Web-friendly downscaled JPEG (≈1920px longest side) for fast viewer
    # downloads. Generated alongside the thumbnail at upload time.
    web_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    processing_status: Mapped[str] = mapped_column(String(20), default="done")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    trip: Mapped["Trip | None"] = relationship("Trip", back_populates="photos")
    folder: Mapped["Folder | None"] = relationship("Folder", back_populates="photos")
    faces: Mapped[list["Face"]] = relationship("Face", back_populates="photo", cascade="all, delete-orphan")


class DaySummary(Base):
    __tablename__ = "day_summaries"
    __table_args__ = (UniqueConstraint("trip_id", "day", name="uq_trip_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    trip_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("trips.id"), nullable=True, index=True)
    day: Mapped[date] = mapped_column(Date)
    ai_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    highlights: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    trip: Mapped["Trip | None"] = relationship("Trip", back_populates="summaries")


class SavedAlbum(Base):
    __tablename__ = "saved_albums"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    trip_id: Mapped[int] = mapped_column(Integer, ForeignKey("trips.id"), index=True)
    title: Mapped[str] = mapped_column(String(500))
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    photo_ids_json: Mapped[str] = mapped_column(Text)
    photo_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    trip: Mapped["Trip"] = relationship("Trip", back_populates="saved_albums")


class Person(Base):
    __tablename__ = "people"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # Nullable since the identity-globalization refonte: a Person is an app-wide
    # identity; trip_id is only its origin hint, no longer a membership filter.
    trip_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("trips.id"), index=True, nullable=True)
    name: Mapped[str] = mapped_column(String(255))
    role: Mapped[str | None] = mapped_column(String(255), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    trip: Mapped["Trip | None"] = relationship("Trip", back_populates="people")
    faces: Mapped[list["Face"]] = relationship("Face", back_populates="person")


class Upload(Base):
    """Chunked-upload session for files too large for a single HTTP request
    through Cloudflare (~100 MB cap on Free/Pro). The client uploads ≤80 MB
    chunks via PATCH; each chunk is appended to `temp_filename`. Once
    `received == total_size`, the client calls `/finalize` which moves the
    file to its final destination (e.g. zip_staging) and enqueues processing.

    Sessions are abandoned automatically (cron) past `upload_ttl_hours`.
    """
    __tablename__ = "uploads"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    trip_id: Mapped[int] = mapped_column(Integer, ForeignKey("trips.id", ondelete="CASCADE"), index=True)
    folder_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    filename: Mapped[str] = mapped_column(String(500))
    total_size: Mapped[int] = mapped_column(Integer)
    received: Mapped[int] = mapped_column(Integer, default=0)
    temp_filename: Mapped[str] = mapped_column(String(500))
    kind: Mapped[str] = mapped_column(String(20), default="zip")
    skip_ai: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default="in_progress")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class Face(Base):
    __tablename__ = "faces"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    # A face comes from EITHER a trip photo OR a gazette photo (exactly one set).
    photo_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("photos.id", ondelete="CASCADE"), nullable=True, index=True)
    famileo_photo_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("famileo_photos.id", ondelete="CASCADE"), nullable=True, index=True)
    person_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("people.id", ondelete="SET NULL"), nullable=True, index=True)
    # True only when the owner manually assigned this face. Auto-matches set
    # person_id but leave confirmed=False, and only confirmed faces name a person
    # in a gazette caption.
    confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    embedding: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    crop_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    bbox_x: Mapped[float] = mapped_column(Float, default=0)
    bbox_y: Mapped[float] = mapped_column(Float, default=0)
    bbox_w: Mapped[float] = mapped_column(Float, default=0)
    bbox_h: Mapped[float] = mapped_column(Float, default=0)
    confidence: Mapped[float] = mapped_column(Float, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    photo: Mapped["Photo | None"] = relationship("Photo", back_populates="faces")
    person: Mapped["Person | None"] = relationship("Person", back_populates="faces")


# ── Gazette Famileo ─────────────────────────────────────────
# Dedicated pipeline, independent from trips: an iOS Shortcut pushes recent
# phone photos weekly to a write-only ingest endpoint; MyNautilus prepares a
# gazette draft (auto-selection + caption + date) the owner validates on mobile.
# A gazette "edition" closes every 28 days (Sunday 23:59 Europe/Paris), anchored
# on settings.famileo_reference_closing.


class FamileoToken(Base):
    """A revocable Bearer token for the ingest endpoint. Only the scrypt hash is
    stored; the plaintext is shown once at creation (see app.famileo_tokens CLI).
    `prefix` holds the first chars so a token can be identified in a listing
    without exposing it."""
    __tablename__ = "famileo_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    label: Mapped[str] = mapped_column(String(255))
    token_hash: Mapped[str] = mapped_column(String(255))
    prefix: Mapped[str] = mapped_column(String(16), default="")
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class GazetteEdition(Base):
    """One 28-day gazette period, keyed by its closing date (a Sunday). Built
    lazily on demand (no scheduler): `draft` once auto-selection has run,
    `validated` when the owner has reviewed, `exported` after a ZIP export."""
    __tablename__ = "gazette_editions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    closing_date: Mapped[date] = mapped_column(Date, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    prepared_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    moments: Mapped[list["GazetteMoment"]] = relationship(
        "GazetteMoment", back_populates="edition", cascade="all, delete-orphan"
    )
    photos: Mapped[list["FamileoPhoto"]] = relationship("FamileoPhoto", back_populates="edition")


class GazetteSettings(Base):
    """Singleton (id=1) holding the owner's free-text « profil famille » note —
    names, roles, pets, lasting context the face recognition can't cover —
    injected into every gazette caption."""
    __tablename__ = "gazette_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    family_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class GazetteMoment(Base):
    """A cluster of photos close in time and place within one edition. Keeps at
    most 1-2 candidate photos. `context` is the owner's free-text note (e.g.
    « anniversaire de mamie ») that re-seeds caption generation for its photos."""
    __tablename__ = "gazette_moments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    edition_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("gazette_editions.id", ondelete="CASCADE"), index=True
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    city: Mapped[str | None] = mapped_column(String(255), nullable=True)
    context: Mapped[str | None] = mapped_column(Text, nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    edition: Mapped["GazetteEdition"] = relationship("GazetteEdition", back_populates="moments")
    photos: Mapped[list["FamileoPhoto"]] = relationship("FamileoPhoto", back_populates="moment")


class FamileoPhoto(Base):
    """A photo ingested for the gazette pipeline, stored independently of trips.

    GPS (`latitude`/`longitude`) is kept for clustering but NEVER returned by the
    API nor sent to the LLM — only `city` is exposed. `phash`/`blur_score`/
    `is_screenshot`/`face_count` feed auto-selection. A photo belongs to at most
    one edition; `is_candidate` marks the auto-selected ones, `include` is the
    owner's « à publier » toggle, `caption` the editable legend."""
    __tablename__ = "famileo_photos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    filename: Mapped[str] = mapped_column(String(255), unique=True)
    original_name: Mapped[str] = mapped_column(String(255))
    taken_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    latitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    longitude: Mapped[float | None] = mapped_column(Float, nullable=True)
    city: Mapped[str | None] = mapped_column(String(255), nullable=True)
    width: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int] = mapped_column(Integer, default=0)
    thumbnail_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    web_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    phash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    blur_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    is_screenshot: Mapped[bool] = mapped_column(Boolean, default=False)
    face_count: Mapped[int] = mapped_column(Integer, default=0)
    # True once face detection has run on this photo (even if it found none),
    # so re-running the backfill skips it instead of re-detecting for nothing.
    faces_scanned: Mapped[bool] = mapped_column(Boolean, default=False)
    processing_status: Mapped[str] = mapped_column(String(20), default="pending")

    edition_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("gazette_editions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    moment_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("gazette_moments.id", ondelete="SET NULL"), nullable=True, index=True
    )
    is_candidate: Mapped[bool] = mapped_column(Boolean, default=False)
    include: Mapped[bool] = mapped_column(Boolean, default=False)
    caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Set once this photo has been published to Famileo (idempotency guard):
    # the Famileo wall post id and when we posted it. NULL = not yet published.
    famileo_post_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    famileo_published_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)

    edition: Mapped["GazetteEdition | None"] = relationship("GazetteEdition", back_populates="photos")
    moment: Mapped["GazetteMoment | None"] = relationship("GazetteMoment", back_populates="photos")
