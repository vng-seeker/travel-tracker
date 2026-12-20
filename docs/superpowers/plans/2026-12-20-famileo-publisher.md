# Famileo Publisher — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a one-click, idempotent "Publier sur Famileo" that posts the curated gazette (photo + caption + date) to the family's Famileo wall from the MyNautilus backend.

**Architecture:** A small httpx-based client (`services/famileo_publish.py`) authenticates to `www.famileo.com` (direct `/login_check`, else a user-provided stored session), then per photo does presigned-upload + create-post. An owner-only endpoint orchestrates it; the Gazette screen triggers it with a confirm. Idempotency via a per-photo `famileo_post_id`.

**Tech Stack:** FastAPI, SQLAlchemy/SQLite, httpx (already a dep), React/TS. Tests use `httpx.MockTransport` (no new dep) run with pytest inside the backend container.

**Spec:** `docs/famileo-publisher-design.md`

## Global Constraints
- Base URL: `https://www.famileo.com`. Auth = cookies `PHPSESSID` + `XSRF-TOKEN`; every API call sends headers `Accept: application/json`, `X-Requested-With: XMLHttpRequest`, `X-XSRF-TOKEN: <url-decoded XSRF-TOKEN cookie>`.
- Credentials from `.env`: `FAMILEO_EMAIL`, `FAMILEO_PASSWORD` (never logged, never committed).
- 1 photo per post. Post payload (multipart): `text`, `image`, `published_at` (ISO), `is_private=false`, `is_mosaic_excluded=false`, `is_full_page=false`.
- Presign: `POST /api/v1/presigned_urls` JSON `{"type":"post.image"}` → `{form:{attributes:{action}, inputs:{key,...}}}`; upload = multipart POST to `action` with all `inputs` + `Content-Type` + `X-Amz-Meta-Filename` + `file`; image key = `inputs.key`.
- Famileo error body `{code,msg}`: 103 = gazette quota reached, 104 = invalid date, 5110 = full-page quota.
- French user-facing strings/messages (project convention). Migrations are ALTER-TABLE guards in `main.py:_run_migration`.
- Do not add a browser to the stack. Do not touch non-`mynautilus-*` containers.

## Review Focus
- **Session expired / login refused (reCAPTCHA on direct login):** publish must stop with a clear French message telling the user to provide/refresh a session, not post partial garbage. → Task 2 test.
- **Quota reached mid-run (code 103 on the Nth photo):** must stop, report how many were posted, and mark `quota_reached`, not keep hammering. → Task 4 + Task 5 tests.
- **Re-click after a partial run:** already-posted photos (have `famileo_post_id`) must be skipped; only remaining ones post. → Task 5 test.
- **A single photo failing (S3 or post error):** must be recorded in `failed[]` and NOT block the others. → Task 5 test.
- **`limit` for a cautious first run:** `?limit=1` posts exactly one and leaves the rest. → Task 6 test.

---

### Task 1: Schema — per-photo Famileo post tracking

**Files:**
- Modify: `backend/app/models.py` (class `FamileoPhoto`)
- Modify: `backend/app/main.py` (`_run_migration`)
- Test: `backend/app/tests/test_famileo_schema.py`

**Interfaces:**
- Produces: `FamileoPhoto.famileo_post_id: Mapped[str | None]`, `FamileoPhoto.famileo_published_at: Mapped[datetime | None]`.

- [ ] **Step 1: Write failing test** — `test_famileo_post_columns_exist`: create a `FamileoPhoto`, set `famileo_post_id="123"` and `famileo_published_at=datetime(...)`, commit, re-query, assert both round-trip.
- [ ] **Step 2: Run it, verify it fails** (`python -m pytest backend/app/tests/test_famileo_schema.py -v`) — FAIL (attribute/column missing).
- [ ] **Step 3: Add the two mapped columns** to `FamileoPhoto` (nullable), and matching `ALTER TABLE famileo_photo ADD COLUMN` guards in `_run_migration`.
- [ ] **Step 4: Run it, verify it passes.**
- [ ] **Step 5: Commit** (`feat(famileo): track Famileo post id per photo`).

### Task 2: Client auth — headers, direct login, session fallback, pad id

**Files:**
- Create: `backend/app/services/famileo_publish.py`
- Test: `backend/app/tests/test_famileo_auth.py`

**Interfaces:**
- Produces:
  - `class FamileoError(Exception)` with `code: int | None`.
  - `FAMILEO_BASE = "https://www.famileo.com"`
  - `build_headers(client: httpx.Client) -> dict[str,str]` (reads `XSRF-TOKEN` cookie, url-decoded, into `X-XSRF-TOKEN`).
  - `authenticate(client: httpx.Client) -> None` — tries `_login_direct(client)`; on failure tries `_load_session(client)`; raises `FamileoError` with a French message if neither yields a usable session.
  - `get_pad_id(client: httpx.Client) -> str` — `GET /api/user/pad`; raises `FamileoError("session Famileo expirée…")` on 401/redirect.
- Consumes: `settings.famileo_email`, `settings.famileo_password` (add to `config.py`), session file path `settings.famileo_session_path` = `data/famileo/famileo_session.json`.

- [ ] **Step 1: Write failing tests** (using `httpx.MockTransport`):
  - `test_build_headers_decodes_xsrf`: client with cookie `XSRF-TOKEN=a%2Bb`; assert `build_headers()["X-XSRF-TOKEN"]=="a+b"` and the two fixed headers present.
  - `test_get_pad_id_parses`: mock `GET /api/user/pad` → `{"pad_id":"777"}`; assert `get_pad_id()=="777"`.
  - `test_get_pad_id_raises_on_401`: mock 401 → raises `FamileoError`.
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** `FamileoError`, `build_headers`, `_login_direct` (`POST /login_check` form `_username`/`_password`; success = a `PHPSESSID` cookie present after the call), `_load_session` (read JSON cookie list into `client.cookies`), `authenticate`, `get_pad_id`. Add the three settings to `config.py`.
- [ ] **Step 4: Run, verify pass.**
- [ ] **Step 5: Commit** (`feat(famileo): auth client (direct login + session fallback)`).

### Task 3: Client — image upload (presign + S3)

**Files:**
- Modify: `backend/app/services/famileo_publish.py`
- Test: `backend/app/tests/test_famileo_upload.py`

**Interfaces:**
- Produces: `upload_image(client: httpx.Client, image_path: str) -> str` (returns the image key).

- [ ] **Step 1: Write failing tests** (MockTransport routing two hosts):
  - `test_upload_returns_key`: mock `POST /api/v1/presigned_urls` → `{"form":{"attributes":{"action":"https://s3.example/up"},"inputs":{"key":"img/abc","policy":"p"}}}`; mock `POST https://s3.example/up` → 204; assert `upload_image(...)=="img/abc"` and that the S3 request carried a `file` part + the `inputs`.
  - `test_upload_incomplete_presign_raises`: presign missing `form` → `FamileoError`.
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** `upload_image` per Global Constraints (JSON presign with headers incl. `Content-Type: application/json`; then multipart S3 POST; key = `inputs.key`).
- [ ] **Step 4: Run, verify pass.**
- [ ] **Step 5: Commit** (`feat(famileo): presigned image upload`).

### Task 4: Client — create post

**Files:**
- Modify: `backend/app/services/famileo_publish.py`
- Test: `backend/app/tests/test_famileo_post.py`

**Interfaces:**
- Produces: `create_post(client, pad_id: str, *, text: str, image_key: str, published_at: str) -> str` (returns `wall_post_id`).

- [ ] **Step 1: Write failing tests:**
  - `test_create_post_returns_wall_id`: mock `POST /api/families/777/posts` → `{"familyPost":{"wall_post_id":9001}}`; assert returns `"9001"` and request multipart had `text`, `image`, `published_at`, `is_private="false"`.
  - `test_create_post_quota_raises_103`: mock response `{"code":103,"msg":"quota"}` with non-2xx; assert raises `FamileoError` whose `.code==103` and message mentions the quota (French).
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** `create_post` (multipart fields from Global Constraints; parse `familyPost.wall_post_id`; on `{code}` body raise `FamileoError(code=…)` with the French mapping for 103/104/5110).
- [ ] **Step 4: Run, verify pass.**
- [ ] **Step 5: Commit** (`feat(famileo): create post with caption/date`).

### Task 5: Orchestration — `publish_edition`

**Files:**
- Modify: `backend/app/services/famileo_publish.py`
- Test: `backend/app/tests/test_famileo_publish_edition.py`

**Interfaces:**
- Produces: `publish_edition(closing: date, limit: int | None = None) -> dict` returning `{"published": int, "skipped": int, "failed": [{"id": int, "error": str}], "quota_reached": bool}`.
- Consumes: Tasks 2-4; `famileo_svc.current_closing/period`, `FamileoPhoto`, edition from `models`.

- [ ] **Step 1: Write failing tests** (monkeypatch `authenticate`, `get_pad_id`, `upload_image`, `create_post`; seed an edition with include-photos in a temp SQLite):
  - `test_skips_already_published`: photos with a `famileo_post_id` are not re-posted (`skipped` counts them).
  - `test_records_post_id_and_sets_published`: successful posts get `famileo_post_id`+`famileo_published_at`; when all include-photos are posted, `GazetteEdition.status=="published"`.
  - `test_single_failure_isolated`: one `create_post` raising a non-quota `FamileoError` lands in `failed[]`; others still publish.
  - `test_quota_stops_run`: `create_post` raising `FamileoError(code=103)` sets `quota_reached=True` and stops further posting.
  - `test_limit_posts_n`: `limit=1` posts exactly one include-photo.
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** `publish_edition`: open one `httpx.Client` (cookies, timeout 120s), `authenticate` → `get_pad_id`; select include-photos ordered by `taken_at` without a `famileo_post_id` (apply `limit`); per photo: `upload_image(web_path)` → `create_post(text=caption, image_key, published_at=taken_at.isoformat())` → store id + commit; sleep ~1.5s between posts; catch `FamileoError` per photo (code 103 → set quota_reached, break; else append to `failed`); auth errors propagate as a single `FamileoError`. Set edition status when no include-photo remains unposted.
- [ ] **Step 4: Run, verify pass.**
- [ ] **Step 5: Commit** (`feat(famileo): publish_edition orchestration`).

### Task 6: API endpoint

**Files:**
- Modify: `backend/app/main.py`
- Test: `backend/app/tests/test_famileo_publish_endpoint.py`

**Interfaces:**
- Produces: `POST /api/famileo/editions/current/publish?limit=<int?>` (`require_admin`) → the `publish_edition` dict. Auth errors → HTTP 409 with the French message; other errors → 500.

- [ ] **Step 1: Write failing tests** (FastAPI `TestClient`, admin cookie, `publish_edition` monkeypatched):
  - `test_publish_requires_admin`: no session → 401.
  - `test_publish_passes_limit`: `?limit=1` → `publish_edition` called with `limit=1`; body echoed.
  - `test_publish_auth_error_409`: `publish_edition` raising `FamileoError` (auth) → 409 with French detail.
- [ ] **Step 2: Run, verify fail.**
- [ ] **Step 3: Implement** the route: run `publish_edition` via `run_in_threadpool`; map `FamileoError` → 409; return dict.
- [ ] **Step 4: Run, verify pass.**
- [ ] **Step 5: Commit** (`feat(famileo): publish endpoint`).

### Task 7: Frontend — "Publier sur Famileo" button

**Files:**
- Modify: `frontend/src/components/Gazette/Gazette.tsx`
- Modify: `frontend/src/types/index.ts` (add `famileo_post_id?: string|null` to `FamileoPhoto`)
- Verify: `cd frontend && npm run build`

**Interfaces:**
- Consumes: `POST /api/famileo/editions/current/publish`.

- [ ] **Step 1: Add** a "Publier sur Famileo" button in the Gazette top actions. On click: `window.confirm("Publier N photos sur Famileo ?")` (N = count of include photos without `famileo_post_id`); on confirm, POST the publish endpoint; show a result line (`X publiées, Y en échec, quota atteint ?`). Provide a secondary "Essai (1 photo)" action calling `?limit=1`. Disable while in flight; refresh the edition after.
- [ ] **Step 2: Type-check/build** (`cd frontend && npm run build`) — passes.
- [ ] **Step 3: Commit** (`feat(famileo): publish-to-Famileo button`).

### Task 8: Docs + wiring verification

**Files:**
- Modify: `CLAUDE.md` (Gazette section: document the publish flow, auth, `.env` keys, `?limit`).
- Modify: `.env.example` (add `FAMILEO_EMAIL=`, `FAMILEO_PASSWORD=`).

- [ ] **Step 1:** Document the publisher (endpoint, auth A/B, quota behaviour, how to provide a session for fallback). Add the two example env keys.
- [ ] **Step 2: Commit** (`docs(famileo): document the Famileo publisher`).

---

## Self-Review
- **Spec coverage:** auth A/B → T2; presign/upload → T3; post w/ caption+date → T4; idempotent/quota/limit/isolation → T5; button+confirm+essai → T7; `.env`/docs → T8; schema/idempotency column → T1. ✓
- **Step scan:** bodies omitted except where the signature+test leave a real choice; no "TBD"/"handle edge cases" lines. ✓
- **Type consistency:** `FamileoError.code`, `upload_image→key`, `create_post→wall_post_id (str)`, `publish_edition→{published,skipped,failed,quota_reached}`, `get_pad_id→str` used consistently across T2-T6. ✓
- **Review Focus:** each of the 5 lines maps to a test in T2/T4/T5/T6. ✓
- **Proportion:** plan ≈ spec length; mostly interfaces + test names, not code bodies. ✓
- **Open empirical risk:** whether direct login (A) works is unproven (classifier blocked the manual test); T2 supports A with B fallback, and the first real `?limit=1` publish from the app is the live verification.
