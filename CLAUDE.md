# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Travel Tracker: a self-hosted, multi-trip photo journal. Photos are uploaded per-trip, placed on a map via EXIF GPS or AI geocoding, analyzed by a vision LLM (description + category + location guess), and grouped by detected faces. The UI is in French; AI prompts and most user-facing strings are French by default (trip `language` field can override the AI output language).

## Running

Everything runs through Docker Compose. There is no separate local dev tooling expected.

```bash
cp .env.example .env          # set ANTHROPIC_API_KEY and ADMIN_PASSWORD (required to log in), optionally AI_PROVIDER/OLLAMA_*
docker compose up -d --build  # frontend :5173, backend :8000
```

`ADMIN_PASSWORD` is **required**: with it empty, login is disabled and the whole
site stays locked. New auth/share env vars (`ADMIN_PASSWORD`, `SECRET_KEY`,
`COOKIE_SECURE`, `CORS_ORIGINS`) must be listed in both `.env` **and** the
backend `environment:` block in `docker-compose.yml` to reach the container.
Set `COOKIE_SECURE=true` when serving over HTTPS (e.g. behind a Cloudflare
Tunnel that must route `/`, `/api`, `/photos`, `/thumbnails`, `/face_crops` to
the right service so the session cookie stays same-origin).

- Frontend dev server (Vite, HMR) and backend (uvicorn) both run inside containers; edits hot-reload.
- Backend creates tables and runs an ad-hoc SQLite migration on startup (`_run_migration` in `main.py`) — no Alembic. Schema changes to existing tables must be added there as `ALTER TABLE ... ADD COLUMN` guards.
- Data (SQLite DB, photos, thumbnails, face crops) and the InsightFace model live in Docker named volumes (`photo_data`, `face_models`). `docker compose down -v` wipes everything.

There is no test suite, linter config, or CI in this repo. Frontend type-checking: `cd frontend && npm run build` (runs `tsc -b`).

## Architecture

### Backend (`backend/app/`) — FastAPI + SQLAlchemy 2.0 + SQLite

- `main.py` — all HTTP routes (no router split). Endpoints are scoped by trip: `/api/trips/{trip_id}/...`. Serves `/photos/{filename}`, `/thumbnails/{filename}`, `/face_crops/{filename}` through **authenticated route handlers** (not open static mounts) — see Access control below.
- `models.py` — `Trip` → (`Photo`, `DaySummary`, `Person`, `SavedAlbum`, `TripShare`); `Photo` → `Face`; `Face` → `Person` (nullable, `SET NULL`). Face embeddings stored as raw `LargeBinary`.
- `auth.py` — access control. Stdlib-only (no crypto deps): HMAC-signed cookie sessions, `scrypt` password hashing. Dependencies `require_admin` and `require_trip_access`.
- `config.py` — `settings` singleton (pydantic-settings, env-driven). `ai_provider` / `ollama_*` are **mutable at runtime** via `PATCH /api/settings`, so they are not pure config.
- `services/` — `ai_analyzer` (LLM), `face_detection` (InsightFace), `geocoding` (Nominatim), `exif`, `photos` (save + thumbnail).

### Access control (`auth.py`)

Two session kinds, both carried in one HMAC-signed HttpOnly cookie (`mn_session`):

- **owner** — single password (`ADMIN_PASSWORD`), full read/write. Dependency: `require_admin`.
- **visitor** — unlocks a per-trip **share link** (`TripShare`: secret token, optional password, optional expiry, revocable). Read-only access to that trip only. The cookie stores share **ids**, re-validated against the DB on every request, so revoking/expiring a link cuts access immediately — even for already-unlocked visitors.

`require_trip_access` (owner OR valid share for the path's `trip_id`) gates trip reads: get trip, photos, days, stats, saved albums. Everything that mutates, plus settings and **all people/face data** (faces are never exposed through shares), is `require_admin`. Media handlers resolve `filename → photo → trip` and apply the same check; `face_crops` is owner-only. Public, unauthenticated routes: `/api/health`, `/api/auth/*`, `GET /api/shares/{token}`, `POST /api/shares/{token}/unlock`.

Frontend: `Root.tsx` chooses between the share view (`/s/<token>`, no account), the `Login` screen, and the owner `App`. Share links are managed from the trip header (`ShareManager`). A 401 from any call broadcasts `mn-unauthorized`, dropping back to login.

**Photo processing is async and queued.** Upload (`POST .../photos/upload`) only saves the file + EXIF + reverse-geocode, sets `processing_status="pending"`, and enqueues the photo id on a module-level `asyncio.Queue`. A single background worker (`_photo_processing_worker`, started in the `startup` hook) drains it one photo at a time: AI analysis → forward-geocode the location guess if no GPS → face detection. On startup, photos still `pending`/`processing` are re-queued. The frontend polls `GET .../photos/processing-status` every 3s to reflect progress.

- `?skip_ai=true` on upload = "local mode": saves the photo and runs **local** face detection but no LLM calls. `POST .../photos/analyze-pending` later queues those photos for AI.
- `processing_status` values: `pending` → `processing` → `done` / `error`.

### AI layer (`services/ai_analyzer.py`)

- Dual provider, dispatched by `settings.ai_provider`: **Anthropic** (`AsyncAnthropic`, model in `settings.claude_model`) or **Ollama** (native `/api/chat`, `think:false`, vision via `images`).
- Three operations: `analyze_photo` (vision), `generate_day_summary`, `generate_album_selection`. Each builds a French prompt enriched with `TripContext` (country, travel_style, free-text `ai_context`, known `people` with roles, output language).
- **Every function is failure-tolerant**: on timeout/parse/API error it returns a fallback dict instead of raising, so the worker never crashes on a bad photo. `_extract_json` strips `<think>` blocks and markdown fences before parsing — keep responses JSON-only.
- Images are downscaled to ≤1024px and re-encoded JPEG q85 before sending.

### Face recognition (`services/face_detection.py`)

- InsightFace `buffalo_l`, CPU only, lazy-loaded singleton (first call downloads the model into the `face_models` volume — slow).
- `detect_faces` returns bbox + embedding + saved crop. `find_matching_person` matches a new embedding against known people's embeddings using cosine similarity vs `settings.face_similarity_threshold` (0.4). `cluster_faces` greedily groups *unidentified* faces for the "name these people" UI (`/faces/unidentified`).
- Naming a person and assigning faces to them feeds future auto-tagging (matched on subsequent uploads) and enriches the AI `TripContext`.

### Geocoding (`services/geocoding.py`)

Uses public OSM Nominatim (no key). `reverse_geocode` (GPS→name), `forward_geocode` (AI location guess→GPS), `geocode_country` (trip creation → map center+zoom). Respect Nominatim usage limits; the `User-Agent` header is required.

### Gazette Famileo (`services/famileo.py`, `services/famileo_select.py`)

A pipeline independent of trips, for the family Famileo gazette. Tables: `FamileoToken`,
`FamileoPhoto`, `GazetteEdition`, `GazetteMoment` (all created by `create_all`, no
migration). An iOS Shortcut pushes recent phone photos weekly to a **write-only** ingest
endpoint; the owner reviews a draft on mobile (Gazette screen, opened from the dashboard).

- **Ingest** `POST /api/famileo/ingest` (multipart `file`/`taken_at`/`filename`): write-only,
  never reads/lists. Two auth layers — Cloudflare Access service token at the edge
  (`CF-Access-*`, configured in the Zero Trust dashboard, scoped to this path only) **plus** a
  revocable app Bearer token hashed (scrypt) in `famileo_tokens`. Manage tokens with
  `python -m app.famileo_tokens {list,create,revoke}`. Dedup on SHA-256 (returns 200
  `{received,duplicates}`), JPEG/HEIC only, size-capped, pixel-capped (decompression-bomb
  guard, decode via `run_in_threadpool`). GPS is stored but **never** returned nor sent to the
  LLM — only the reverse-geocoded `city` is.
- **Cycle**: `FAMILEO_REFERENCE_CLOSING` (a Sunday) anchors a 28-day cycle; the "current"
  edition is derived on demand (`current_closing`/`period_bounds`). No scheduler, no
  notifications (the owner uses Famileo's own).
- **Auto-selection** (`famileo_select.py`, numpy/Pillow only): dHash near-duplicate removal,
  Laplacian-variance blur drop, flatness screenshot drop, face count (InsightFace) to favour
  people; groups into moments (time+city), 1-2 per moment, targets up to 28 (the gazette size,
`famileo_target_min`/`max`). `prepare_edition`
  is idempotent and preserves already-edited captions.
- **Captions**: `generate_famileo_caption` (Anthropic vision / `claude_model` = Sonnet), 2-3
  warm French sentences, invents nothing. Regenerable per moment via its `context`.
- **Owner screen**: all `/api/famileo/...` review routes are `require_admin`; media is served
  by photo id under `/api/famileo/photos/{id}/{thumb,web}` so the existing nginx proxy reaches
  it. Export → `/api/famileo/editions/current/export` builds a ZIP (web photos + legendes.txt).
  Media stored separately under `data/famileo/`. Test script: `scripts/famileo_test_ingest.sh`.
- **Publish** (`services/famileo_publish.py`, httpx only — no browser): `POST
  /api/famileo/editions/current/publish?limit=` (`require_admin`) posts the to-publish
  photos to the family Famileo wall (1 post/photo: caption `text`, `published_at` = taken_at).
  Idempotent via `FamileoPhoto.famileo_post_id` (re-running only posts what's missing);
  per-photo failures isolated; Famileo quota (code 103) stops the run. Returns
  `{published,skipped,failed,quota_reached}`; `FamileoError` → HTTP 409. UI: « Publier sur Famileo »
  + « Essai (1 photo) » buttons on the Gazette screen, with confirmation.
  - **Auth (important):** the direct `/login_check` is **reCAPTCHA-gated in practice** (httpx
    login fails), so the working path is the **fallback cookie session** at
    `FAMILEO_SESSION_PATH` (`data/famileo/famileo_session.json`, in the `photo_data` volume).
    Regenerate it with **`scripts/famileo_refresh_session.sh`** (real browser login via
    Playwright headless; the captured session with `REMEMBERME` lasts ~1 an). `authenticate()`
    tries the direct login first, then falls back — each verified by a real `get_pad_id` probe.
    `FAMILEO_EMAIL`/`FAMILEO_PASSWORD` live in `.env` **and** the compose `environment:`.
  - **Which family:** the account belongs to several pads, so `get_pad_id` picks by
    `FAMILEO_FAMILY_CODE` (preferred) or `FAMILEO_PAD_ID` and **raises** if the configured one
    is absent (never posts to the wrong family). Compose default = `rwefpr` (pad 713004,
    « Michelle et Jean-Pierre Vervaeke »).

### Frontend (`frontend/src/`) — React 18 + Vite + TypeScript + Tailwind + Leaflet

- `App.tsx` is the hub: holds nearly all state and owns the **upload queue** and **processing-status polling**. Two-screen model — no router: no trip selected → `TripDashboard`; trip selected → tabbed views (`map`, `timeline`, `album`, `people`, `upload`, `settings`) switched by the `view` state.
- The upload queue lives in `App` (with `useRef` mirrors of state) so it survives tab switches and uploads serially. New photos are optimistically pushed into `photos`; polling later refreshes them once AI fills in description/category/coords.
- `api/client.ts` — axios with `baseURL: "/"`. In dev, Vite proxies `/api`, `/photos`, `/thumbnails`, `/face_crops` to `http://backend:8000` (see `vite.config.ts`); no `VITE_API_BASE_URL` is actually used by the client.
- `types/index.ts` — shared types; `ViewMode` enumerates the tabs.
- Tailwind theme defines brand colors `vietnam-red`/`vietnam-gold` and an `album` serif font used by the album presentation view.

## Conventions

- User-facing strings, error `detail`s, and AI prompts are French. Match that when adding endpoints or UI.
- Adding a column to an existing table requires a guard in `_run_migration`; `Base.metadata.create_all` only creates missing tables, it won't alter existing ones.
- When changing AI output shape, update both the prompt (must stay JSON-only) and the fallback dict so the worker stays crash-proof.
- The `._*` files in the repo (e.g. `frontend/._node_modules`) are macOS AppleDouble junk — ignore them.
