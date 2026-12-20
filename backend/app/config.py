from pydantic_settings import BaseSettings
from pathlib import Path


class Settings(BaseSettings):
    anthropic_api_key: str = ""
    ai_provider: str = "anthropic"  # text provider: anthropic | ollama | llamacpp (vision is always Anthropic)
    ollama_base_url: str = "http://host.docker.internal:11434"
    ollama_model: str = "qwen3.5:9b"
    llamacpp_base_url: str = "http://host.docker.internal:8181"
    llamacpp_model: str = "qwen"  # llama-server accepts any value; the OpenAI API just requires the field
    database_url: str = "sqlite:///./data/travel_tracker.db"
    photo_storage_path: str = "./data/photos"
    thumbnail_storage_path: str = "./data/thumbnails"
    web_storage_path: str = "./data/photos_web"
    face_crop_path: str = "./data/face_crops"
    download_storage_path: str = "./data/downloads"
    zip_staging_path: str = "./data/zip_staging"
    upload_staging_path: str = "./data/upload_staging"
    max_file_size: int = 50 * 1024 * 1024  # 50 MB per photo (RAW from a phone can exceed 20)
    max_zip_size: int = 20 * 1024 * 1024 * 1024  # 20 GB per zip — Gaëlle's wedding can be large
    # Chunk size for resumable uploads. 10 MB keeps each PATCH well under
    # Cloudflare's ~100s per-request timeout even on slow consumer uplinks
    # (1 Mbps ≈ 80s for 10 MB). Bigger chunks = fewer round-trips but more
    # exposure to a single mid-stream disconnect aborting the chunk.
    upload_chunk_size: int = 10 * 1024 * 1024
    # Drop unfinished upload sessions older than this many hours.
    upload_ttl_hours: int = 48
    thumbnail_width: int = 400
    web_max_width: int = 1920
    web_quality: int = 85
    face_crop_size: int = 160
    claude_model: str = "claude-sonnet-5-5"
    face_similarity_threshold: float = 0.4

    # ── Gazette Famileo ──────────────────────────────────
    # Anchor: a known Famileo closing date (a Sunday). The gazette closes every
    # 28 days; the next closing = this date + n*28 days. Empty disables the
    # cycle maths (the feature stays reachable but shows no current edition).
    famileo_reference_closing: str = ""  # ISO date, e.g. 2026-12-20
    famileo_cycle_days: int = 28
    famileo_timezone: str = "Europe/Paris"  # closing is Sunday 23:59 local
    # Ingest accepts only these content types; size capped like a phone JPEG.
    famileo_max_file_size: int = 30 * 1024 * 1024  # 30 MB per photo
    # Auto-selection targets (see services + routes).
    famileo_target_min: int = 24   # pad toward this; Famileo gazette holds 28
    famileo_target_max: int = 28   # never propose more than the gazette can hold
    # Auto-selection thresholds (tunable without code changes).
    famileo_blur_threshold: float = 25.0        # Laplacian variance; below = blurry
    famileo_flatness_threshold: float = 0.33    # flat-colour fraction; above = screenshot
    famileo_phash_distance: int = 6             # Hamming ≤ this = near-duplicate
    famileo_moment_gap_minutes: int = 120       # time gap that starts a new moment
    # Separate storage so gazette media never mixes with trip galleries.
    famileo_storage_path: str = "./data/famileo/photos"
    famileo_thumbnail_path: str = "./data/famileo/thumbnails"
    famileo_web_path: str = "./data/famileo/web"
    famileo_export_path: str = "./data/famileo/exports"
    # Autonomous publishing to the family Famileo wall.
    famileo_base_url: str = "https://www.famileo.com"
    famileo_email: str = ""
    famileo_password: str = ""
    # Target family when the account belongs to several. Pick by family code
    # (preferred — stable, what the user knows) or pad id. Empty = first pad.
    famileo_family_code: str = ""
    famileo_pad_id: str = ""
    # Fallback session (Playwright/browser-exported cookies) when direct login
    # is refused by reCAPTCHA. A JSON list of {name,value,domain,path}.
    famileo_session_path: str = "./data/famileo/famileo_session.json"
    famileo_post_delay_seconds: float = 1.5  # pacing between posts

    # ── Auth / access control ────────────────────────────
    # Single owner password (plaintext, read from env). Empty = login disabled
    # and the API stays locked (no one can authenticate).
    admin_password: str = ""
    # HMAC key for signing session cookies. Empty -> a persistent key is
    # generated under data/.secret_key on first boot (see auth.py).
    secret_key: str = ""
    # Set True when served over HTTPS (e.g. behind a Cloudflare Tunnel) so the
    # session cookie carries the Secure flag. Keep False for plain-http local dev.
    cookie_secure: bool = False
    # Owner session lifetime and visitor (share) session lifetime, in seconds.
    session_max_age: int = 60 * 60 * 24 * 14   # 14 days
    share_session_max_age: int = 60 * 60 * 24 * 7  # 7 days
    # Extra CORS origins (comma-separated), appended to the localhost dev origins.
    cors_origins: str = ""

    model_config = {"env_file": ".env"}


settings = Settings()

Path(settings.photo_storage_path).mkdir(parents=True, exist_ok=True)
Path(settings.thumbnail_storage_path).mkdir(parents=True, exist_ok=True)
Path(settings.web_storage_path).mkdir(parents=True, exist_ok=True)
Path(settings.face_crop_path).mkdir(parents=True, exist_ok=True)
Path(settings.download_storage_path).mkdir(parents=True, exist_ok=True)
Path(settings.zip_staging_path).mkdir(parents=True, exist_ok=True)
Path(settings.upload_staging_path).mkdir(parents=True, exist_ok=True)
Path(settings.famileo_storage_path).mkdir(parents=True, exist_ok=True)
Path(settings.famileo_thumbnail_path).mkdir(parents=True, exist_ok=True)
Path(settings.famileo_web_path).mkdir(parents=True, exist_ok=True)
Path(settings.famileo_export_path).mkdir(parents=True, exist_ok=True)
