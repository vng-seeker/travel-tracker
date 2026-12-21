from datetime import datetime, date
from pydantic import BaseModel, constr, field_validator


class TripCreate(BaseModel):
    name: constr(min_length=1, max_length=255)
    country: constr(min_length=1, max_length=255)
    start_date: date | None = None
    end_date: date | None = None
    travel_style: str | None = None
    ai_context: str | None = None
    language: str = "fr"
    enabled_views: list[str] | None = None
    default_view: str | None = None


class TripUpdate(BaseModel):
    name: str | None = None
    country: str | None = None
    description: str | None = None
    start_date: date | None = None
    end_date: date | None = None
    travel_style: str | None = None
    ai_context: str | None = None
    language: str | None = None
    center_lat: float | None = None
    center_lng: float | None = None
    center_zoom: int | None = None
    cover_photo_id: int | None = None
    enabled_views: list[str] | None = None
    default_view: str | None = None


class TripOut(BaseModel):
    id: int
    name: str
    country: str
    description: str | None
    start_date: date | None
    end_date: date | None
    travel_style: str | None
    ai_context: str | None
    language: str
    center_lat: float
    center_lng: float
    center_zoom: int
    cover_photo_id: int | None
    enabled_views: list[str] = []
    default_view: str = "timeline"
    created_at: datetime
    photo_count: int = 0
    date_range_start: str | None = None
    date_range_end: str | None = None

    model_config = {"from_attributes": True}

    @field_validator("enabled_views", mode="before")
    @classmethod
    def _split_views(cls, v):
        # Stored as a CSV string on the model; expose as a list.
        if isinstance(v, str):
            return [x for x in v.split(",") if x]
        return v


class PhotoOut(BaseModel):
    id: int
    trip_id: int | None
    folder_id: int | None = None
    filename: str
    original_name: str
    taken_at: datetime | None
    latitude: float | None
    longitude: float | None
    location_name: str | None
    category: str | None
    ai_description: str | None
    thumbnail_path: str | None
    web_path: str | None = None
    processing_status: str = "done"
    created_at: datetime

    model_config = {"from_attributes": True}


class PhotoUploadResponse(BaseModel):
    photo: PhotoOut
    message: str


class PhotoUpdate(BaseModel):
    ai_description: str | None = None
    category: str | None = None
    location_name: str | None = None


class DaySummaryUpdate(BaseModel):
    ai_summary: str | None = None
    highlights: str | None = None


class DaySummaryOut(BaseModel):
    id: int
    trip_id: int | None
    day: date
    ai_summary: str | None
    highlights: str | None
    created_at: datetime

    model_config = {"from_attributes": True}


class BulkDeleteRequest(BaseModel):
    ids: list[int]


# ── Folders ─────────────────────────────────────────────────

class FolderCreate(BaseModel):
    name: constr(min_length=1, max_length=255)
    description: str | None = None
    parent_id: int | None = None


class FolderUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    position: int | None = None
    parent_id: int | None = None


class FolderOut(BaseModel):
    id: int
    trip_id: int
    parent_id: int | None = None
    name: str
    description: str | None = None
    position: int = 0
    photo_count: int = 0
    cover_thumbnail: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class PhotoMoveRequest(BaseModel):
    ids: list[int]
    folder_id: int | None = None  # None = unfile (move to trip root)


class TripAccessOut(BaseModel):
    """The current session's effective rights on a trip — drives the UI (which
    folders to show, whether to offer downloads)."""
    is_owner: bool
    read_all: bool
    download_all: bool
    read_folders: list[int] = []
    download_folders: list[int] = []


class GenerateSummaryRequest(BaseModel):
    day: date


class TripStatsOut(BaseModel):
    total_photos: int
    total_days: int
    categories: dict[str, int]
    date_range: dict[str, str | None]


class PersonCreate(BaseModel):
    name: constr(min_length=1, max_length=255)
    role: str | None = None
    description: str | None = None


class MergePayload(BaseModel):
    source_id: int


class PersonOut(BaseModel):
    id: int
    trip_id: int | None = None
    name: str
    role: str | None = None
    description: str | None = None
    face_count: int = 0
    photo_count: int = 0
    sample_crops: list[str] = []
    created_at: datetime

    model_config = {"from_attributes": True}


class FaceOut(BaseModel):
    id: int
    photo_id: int
    person_id: int | None
    crop_path: str | None
    bbox_x: float
    bbox_y: float
    bbox_w: float
    bbox_h: float
    confidence: float
    person_name: str | None = None

    model_config = {"from_attributes": True}


class AssignFacesRequest(BaseModel):
    face_ids: list[int]


class FaceGroupOut(BaseModel):
    representative_crop: str | None
    face_ids: list[int]
    crops: list[str]
    count: int


class AlbumGenerateRequest(BaseModel):
    count: int
    instructions: str | None = None


class AlbumOut(BaseModel):
    album_title: str
    album_description: str
    photos: list[PhotoOut]
    filter_summary: str | None = None


class AlbumSaveRequest(BaseModel):
    title: str
    description: str
    photo_ids: list[int]


class SavedAlbumSummary(BaseModel):
    id: int
    trip_id: int
    title: str
    description: str | None
    photo_count: int
    cover_thumbnail: str | None = None
    created_at: datetime

    model_config = {"from_attributes": True}


class SavedAlbumFull(BaseModel):
    id: int
    title: str
    description: str | None
    photos: list[PhotoOut]
    created_at: datetime


class AppSettingsOut(BaseModel):
    ai_provider: str
    ollama_base_url: str
    ollama_model: str
    llamacpp_base_url: str
    llamacpp_model: str
    claude_model: str


class AppSettingsUpdate(BaseModel):
    ai_provider: str | None = None
    ollama_base_url: str | None = None
    ollama_model: str | None = None
    llamacpp_base_url: str | None = None
    llamacpp_model: str | None = None


# ── Auth & sharing ──────────────────────────────────────────

class LoginRequest(BaseModel):
    # `username` was added when we moved to multi-admin. Older clients (and the
    # bootstrap path) still work with just a password — we then try the legacy
    # "admin" user.
    username: str | None = None
    password: str


class SessionInfo(BaseModel):
    authenticated: bool = False
    role: str | None = None  # "admin" | "share" | None
    username: str | None = None


# ── User management (admin accounts) ────────────────────────

class UserCreate(BaseModel):
    username: constr(min_length=1, max_length=64)
    password: constr(min_length=4, max_length=255)


class UserPasswordUpdate(BaseModel):
    password: constr(min_length=4, max_length=255)


class UserOut(BaseModel):
    id: int
    username: str
    created_at: datetime
    last_login_at: datetime | None

    model_config = {"from_attributes": True}


# ── Trip downloads (pre-built archives) ─────────────────────

class DownloadFormatStatus(BaseModel):
    status: str  # idle | building | ready | error | stale
    size: int | None = None
    built_at: datetime | None = None
    photo_count: int | None = None
    available: bool = False  # convenience: "ready" or "stale" with a file on disk


class TripDownloadsOut(BaseModel):
    web: DownloadFormatStatus
    original: DownloadFormatStatus


class PrepareDownloadRequest(BaseModel):
    format: str  # "web" | "original"


# ── Resumable chunked uploads ──────────────────────────────

class UploadInitRequest(BaseModel):
    filename: constr(min_length=1, max_length=500)
    total_size: int  # bytes
    kind: str = "zip"  # only "zip" is supported for now
    skip_ai: bool = False
    folder_id: int | None = None


class UploadStatus(BaseModel):
    upload_id: str
    filename: str
    total_size: int
    received: int
    chunk_size: int
    status: str  # in_progress | complete | failed
    kind: str
    skip_ai: bool
    folder_id: int | None = None


class ShareCreate(BaseModel):
    label: str | None = None
    password: str | None = None
    expires_in_days: int | None = None  # None = no expiry
    can_download: bool = False
    folder_ids: list[int] | None = None  # None/empty = whole event


class ShareOut(BaseModel):
    """Owner-facing view of a share link (includes the secret token)."""
    id: int
    trip_id: int
    token: str
    label: str | None
    has_password: bool
    expires_at: datetime | None
    revoked: bool
    can_download: bool
    scope_all: bool
    folder_ids: list[int] = []
    folder_names: list[str] = []
    created_at: datetime
    last_accessed_at: datetime | None


class ShareInfo(BaseModel):
    """Public, pre-unlock view of a share link. Reveals as little as possible."""
    trip_name: str
    requires_password: bool
    valid: bool


class ShareUnlock(BaseModel):
    password: str | None = None


# ── Gazette Famileo ─────────────────────────────────────────

class FamileoIngestResponse(BaseModel):
    """Write-only ingest result. Per request one file is sent, so values are 0/1;
    the iOS Shortcut sums them across the batch for its final notification."""
    received: int
    duplicates: int


class FamileoPhotoOut(BaseModel):
    id: int
    taken_at: datetime | None
    city: str | None
    caption: str | None
    include: bool
    face_count: int
    width: int
    height: int
    thumb_url: str
    web_url: str


class FamileoMomentOut(BaseModel):
    id: int
    position: int
    started_at: datetime | None
    city: str | None
    context: str | None
    photos: list[FamileoPhotoOut]


class FamileoEditionOut(BaseModel):
    """Current gazette draft. When `prepared` is False the client should offer a
    « Préparer la gazette » action; `photos_in_period` says how many await it."""
    closing_date: date | None
    closing_label: str | None
    status: str | None
    prepared: bool
    prepared_at: datetime | None
    period_start: datetime | None
    period_end: datetime | None
    photos_in_period: int
    included_count: int
    target_min: int
    target_max: int
    moments: list[FamileoMomentOut]


class FamileoPhotoPatch(BaseModel):
    taken_at: datetime | None = None
    caption: str | None = None
    include: bool | None = None


class FamileoMomentPatch(BaseModel):
    context: str | None = None
    regenerate: bool = False  # re-generate captions for this moment's photos


class FamilyNotePayload(BaseModel):
    family_note: str | None = None


class NameFacePayload(BaseModel):
    name: str
