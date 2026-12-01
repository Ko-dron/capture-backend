"""Ora face worker: a private service that keeps face recognition on our own
machines. Run it as a Render *private service*:

    uvicorn app.face.worker:app --host 0.0.0.0 --port $PORT

It does two jobs:
  1. Indexes event photos. It polls for media with face_status='pending'
     (only in events with face search on and not ended), detects faces with
     InsightFace and stores 512-d embeddings in face_embeddings (pgvector).
  2. POST /embed: returns embeddings for a selfie sent by the web app. The
     selfie is processed in memory and never stored.
It also deletes face data of events that have ended.
"""
import asyncio
import contextlib
import hmac
import logging
import os
import re
import uuid

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from sqlalchemy import select, text

from app.config import get_settings
from app.database import async_session
from app.face.detector import FaceDetector
from app.models import import_all_models

import_all_models()

from app.models.event import Event  # noqa: E402
from app.models.face import FaceEmbedding  # noqa: E402
from app.models.media import Media  # noqa: E402
from app.services.faces import purge_ended_events  # noqa: E402

logger = logging.getLogger("ora.face")
logging.basicConfig(level=logging.INFO)

POLL_SECONDS = float(os.environ.get("FACE_POLL_SECONDS", "5"))
BATCH = int(os.environ.get("FACE_BATCH", "8"))
MAX_SELFIE_BYTES = 8 * 1024 * 1024

detector = FaceDetector(model_name=os.environ.get("FACE_MODEL", "buffalo_l"))


def sized_url(url: str, width: int = 1600) -> str:
    """Ask Cloudinary for a bounded size: faster download, plenty for detection."""
    return re.sub(r"/upload/", f"/upload/c_limit,w_{width}/", url, count=1) if "/upload/" in url else url


async def index_batch(db, fetch=None, detect=None) -> int:
    """Index up to BATCH pending photos. Returns how many were processed."""
    detect = detect or (lambda b: asyncio.to_thread(detector.detect, b))
    rows = (
        await db.execute(
            select(Media)
            .join(Event, Event.id == Media.event_id)
            .where(
                Media.face_status == "pending",
                Media.media_type == "photo",
                Event.face_search_enabled.is_(True),
                Event.faces_purged_at.is_(None),
            )
            .order_by(Media.uploaded_at)
            .limit(BATCH)
            .with_for_update(of=Media, skip_locked=True)
        )
    ).scalars().all()
    if not rows:
        return 0

    async def default_fetch(url):
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as c:
            r = await c.get(url)
            r.raise_for_status()
            return r.content

    fetch = fetch or default_fetch
    for m in rows:
        try:
            faces = await detect(await fetch(sized_url(m.cloudinary_url)))
            await db.execute(text("DELETE FROM face_embeddings WHERE media_id = :m"), {"m": m.id})
            for f in faces:
                db.add(
                    FaceEmbedding(
                        id=uuid.uuid4(),
                        event_id=m.event_id,
                        media_id=m.id,
                        embedding=f.embedding,
                        bbox=f.bbox,
                        det_score=f.det_score,
                    )
                )
            m.face_status = "done"
        except Exception as e:
            logger.warning("Face indexing failed for %s: %s", m.id, e)
            m.face_status = "failed"
    await db.commit()
    return len(rows)


async def _loop():
    await asyncio.to_thread(detector.load)
    tick = 0
    while True:
        try:
            async with async_session() as db:
                n = await index_batch(db)
            if tick % 120 == 0:
                async with async_session() as db:
                    if await purge_ended_events(db):
                        await db.commit()
            tick += 1
            if n == 0:
                await asyncio.sleep(POLL_SECONDS)
        except Exception:
            logger.exception("Face loop error")
            await asyncio.sleep(POLL_SECONDS * 4)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_loop()) if os.environ.get("FACE_INDEXER", "1") == "1" else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="Ora face worker", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/embed")
async def embed(request: Request, x_face_secret: str = Header("")):
    secret = get_settings().FACE_SERVICE_SECRET
    if not secret or not hmac.compare_digest(x_face_secret, secret):
        raise HTTPException(status_code=401, detail="unauthorized")
    body = await request.body()
    if len(body) > MAX_SELFIE_BYTES:
        raise HTTPException(status_code=413, detail="too large")
    faces = await asyncio.to_thread(detector.detect, body)
    del body
    return {"faces": [{"embedding": f.embedding, "bbox": f.bbox, "det_score": f.det_score} for f in faces]}
