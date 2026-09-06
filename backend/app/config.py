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
    claude_model: str = "claude-sonnet-4-20250514"
    face_similarity_threshold: float = 0.4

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
