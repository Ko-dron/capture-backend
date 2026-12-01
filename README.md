# Ora API

Backend for **Ora** (formerly Capture): guests at an event scan a QR code, take
or pick photos and videos in the browser, and the host collects, reviews and
shares everything. FastAPI, async SQLAlchemy, Postgres (with pgvector),
Alembic and Cloudinary, deployed on Render.

## What it does

| Area | Summary |
| --- | --- |
| Accounts and events | One host account runs many events. Each event has its own guest link and QR code, settings, media, share links and stats. |
| Guests | No account. Optional name, a guest token kept on the phone, camera or camera-roll uploads, and idempotent uploads (`client_id`) so an offline queue can retry safely. |
| Hosts and photographers | Host bulk upload, plus an upload-only link for a hired photographer. Every item records its `source`: guest, host or photographer. |
| Review | Guest uploads can wait in a `pending` queue (`require_approval`). Bulk approve, hide or delete. |
| AI helpers | OpenCV checks always run first. Then Gemini and/or OpenRouter add a quality score, an "unsafe" hint, tags and a caption. Unsafe guest uploads are pulled back into review. |
| Live wall | A polling feed of approved media for a slideshow screen. |
| Zip | Host-only streamed zip of originals. |
| Find my photos | Optional selfie search on a shared gallery, run on our own face worker. See [Privacy](#find-my-photos-and-privacy). |
| Disposable mode | A per-guest shot limit, with guests' own shots hidden until a reveal time. |
| Plans | `free`, `plus` and `pro` limits on events, uploads, share-link length and features. |

## Layout

```
app/
  main.py               FastAPI app, middleware, housekeeping loop
  config.py             all settings (env vars)
  models/               User, Event, Guest, Media, ShareLink, Activity, FaceEmbedding
  routers/
    auth.py             /api/auth/*
    events.py           /api/events/* (host, signed in): events, media, review,
                        uploads, guests, activity, photographer link, wall, zip, share
    qr.py               /api/events/{id}/qr(.png)
    guest.py            /api/guest/{event_token}/* (public) + legacy /api/media routes
    photographer.py     /api/photographer/{token}/* (public, upload only)
    share.py            /api/share/* (public galleries, link management)
    faces.py            /api/share/{token}/find-me
  services/
    ingest.py           the one upload pipeline (validate, strip EXIF, store, dedupe)
    pipeline.py         background work after an upload (AI checks, face queue)
    ai_filter.py        LocalFilter (OpenCV), GeminiFilter, OpenRouterFilter, AnalysisChain
    faces.py            selfie embedding call, pgvector matching, face-data purge
    zip_export.py       streamed zip
    plans.py            plan limits
    serializers.py      API response shapes
  face/                 the separate face worker (InsightFace)
  scripts/set_plan.py   change a host's plan
alembic/versions/       migrations
tests/                  pytest suite (needs Postgres with pgvector)
```

The full route list with request and response schemas is at `/docs` when the
app is running. `docs/API.md` lists what changed for the frontend.

## Running locally

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env            # fill in DATABASE_URL, SECRET_KEY, Cloudinary keys
alembic upgrade head
uvicorn app.main:app --reload
```

### Tests

The tests use a real Postgres, because the app relies on Postgres features
(pgvector, JSONB queries, row locks). Point `TEST_DATABASE_URL` at an empty
database you don't mind wiping:

```bash
docker run -d --name ora-pg -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=ora_test -p 5432:5432 pgvector/pgvector:pg16
TEST_DATABASE_URL=postgresql+asyncpg://postgres:postgres@localhost:5432/ora_test python -m pytest -q
```

The schema is built with `alembic upgrade head`, so migrations are tested on
every run. Cloudinary, the AI providers and the face model are faked. GitHub
Actions runs the same suite on every pull request.

## Configuration

| Variable | Needed for | Notes |
| --- | --- | --- |
| `DATABASE_URL` | everything | `postgres://` URLs from Render are converted automatically. |
| `SECRET_KEY` | auth | Long random string. |
| `CLOUDINARY_CLOUD_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET` | uploads | New uploads go to `ora/<event_id>/photos|videos`. |
| `FRONTEND_URL` | links, CORS | Guest links are `FRONTEND_URL/e/<event_token>`. |
| `EXTRA_CORS_ORIGINS` | CORS | Comma separated. |
| `AI_PROVIDER` | AI helpers | Order to try providers, default `gemini,openrouter`. A provider without a key is skipped. |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | AI helpers | Default model `gemini-2.5-flash`. |
| `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` | AI helpers | Any vision model on OpenRouter; default `google/gemini-2.5-flash`. |
| `FACE_SERVICE_URL`, `FACE_SERVICE_SECRET` | Find my photos | URL of the face worker and a shared secret. Empty URL = feature off (find-me returns 501). |
| `FACE_MATCH_DISTANCE` | Find my photos | Cosine distance for a match, default `0.55`. Lower is stricter. |

## AI helpers

For every upload, in the background after the guest gets their response:

1. `LocalFilter` (OpenCV, on our server): blur, too dark, too bright.
2. The first provider in `AI_PROVIDER` that answers: a JSON verdict with a
   quality score, issues, an `unsafe` flag, up to 6 tags and a caption.

The results land on each media item as `ai: {quality_score, flags, tags, caption, checked}`
and can be filtered with `?flagged=true` or `?tag=cake`. Nothing is ever deleted
automatically: low quality is only a flag, and an `unsafe` guest upload is moved
back to `pending` for the host to decide. Every failure keeps the upload.
Hosts can turn this off per event (`settings.ai_assist`).

## Find my photos and privacy

* **Off by default.** The host turns it on per event (`settings.face_search`),
  and it needs a plan that includes it.
* **Own infrastructure only.** Faces are detected and embedded by InsightFace in
  `app/face/worker.py`, a separate private service. Photos are never sent to
  Gemini or OpenRouter for anything face related, and their prompt tells them
  not to identify people.
* **Consent.** `find-me` requires `consent=true` from the guest.
* **Selfie never stored.** It is read into memory, sent to the worker, matched
  against the event's embeddings in pgvector, and dropped. It never reaches
  disk, the database, Cloudinary or logs.
* **Deleted when the event ends.** Closing the event, its end time passing
  (checked every 10 minutes), or switching the toggle off deletes all of the
  event's face embeddings.

### Running the face worker on Render

The worker needs about 2 GB of RAM for the model, so it is a paid private
service and is commented out in `render.yaml`. To turn the feature on:

1. Uncomment the `ora-face` service in `render.yaml` (or create a private
   service by hand with `pip install -r requirements-face.txt` and
   `uvicorn app.face.worker:app --host 0.0.0.0 --port 10000`).
2. Give it the same `DATABASE_URL` and a `FACE_SERVICE_SECRET`.
3. On the web service set `FACE_SERVICE_URL=http://ora-face:10000` and the same
   `FACE_SERVICE_SECRET`.
4. Make sure the database has pgvector (Render Postgres does). If the
   migration ran on a database without it, the face table was skipped; rerun
   with `alembic downgrade c2b3d4e5f6a7 && alembic upgrade head`.

**Model licence:** InsightFace's pretrained model packs (`buffalo_l`, the
default) are licensed for non-commercial research. Before charging for this
feature, license a model for commercial use and set `FACE_MODEL` to it.

## Plans

Limits live in `app/services/plans.py`. There is no billing yet; set a host's
plan with:

```bash
python -m app.scripts.set_plan <username> plus
```

| | free | plus | pro |
| --- | --- | --- | --- |
| Events per account | 3 | 20 | unlimited |
| Uploads per event | 300 | 3,000 | 20,000 |
| Longest share link | 7 days | 30 days | 30 days |
| Photographer link | no | yes | yes |
| Find my photos | no | yes | yes |

When a limit is hit the API answers `402` with `detail: "plan_limit:<what>"`.

## Upgrading an existing database

Migration `b1a2c3d4e5f6` turns each existing account into an account with one
event. It keeps the old `event_token`, so QR codes already printed keep
working, and keeps old events auto-approving uploads as before. New events
default to `require_approval: true`. Old guest routes (`/api/media/validate`,
`/api/media/upload`) still work. The old host routes (`/api/media`,
`/api/qr/*`, `/api/share/create`) are replaced by the event-scoped ones, so
ship the new frontend together with this backend.
