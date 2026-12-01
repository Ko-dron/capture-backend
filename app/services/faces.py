"""Find my photos, web side.

Face detection and embeddings run in the separate face worker (app/face),
never in an outside AI provider. The web app only:
  * asks the worker to embed a selfie (in memory, never stored),
  * compares that embedding with the event's stored embeddings (pgvector),
  * deletes face data when face search is turned off or the event ends.
"""
import logging
import uuid
from datetime import datetime, timezone

import httpx
from fastapi import HTTPException, status
from sqlalchemy import delete, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.event import Event
from app.models.media import Media

logger = logging.getLogger(__name__)


def face_service_configured() -> bool:
    return bool(get_settings().FACE_SERVICE_URL)


async def embed_selfie(image: bytes) -> list[float]:
    """Return the embedding of the largest face in the selfie."""
    s = get_settings()
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            r = await client.post(
                s.FACE_SERVICE_URL.rstrip("/") + "/embed",
                content=image,
                headers={"X-Face-Secret": s.FACE_SERVICE_SECRET, "Content-Type": "application/octet-stream"},
            )
            r.raise_for_status()
            faces = r.json().get("faces", [])
    except Exception as e:
        logger.warning("Face worker unavailable: %s", e)
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="face_service_unavailable")
    if not faces:
        raise HTTPException(status_code=422, detail="no_face_found")
    biggest = max(faces, key=lambda f: (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1]))
    return biggest["embedding"]


async def matching_media_ids(db: AsyncSession, event_id: uuid.UUID, embedding: list[float]) -> list[uuid.UUID]:
    """Approved media in this event with a face close to `embedding`, best first."""
    threshold = get_settings().FACE_MATCH_DISTANCE
    vec = "[" + ",".join(f"{x:.6f}" for x in embedding) + "]"
    rows = await db.execute(
        text(
            """
            SELECT f.media_id, MIN(f.embedding <=> CAST(:q AS vector)) AS d
            FROM face_embeddings f
            JOIN media m ON m.id = f.media_id
            WHERE f.event_id = :event_id AND m.status = 'approved'
            GROUP BY f.media_id
            HAVING MIN(f.embedding <=> CAST(:q AS vector)) < :threshold
            ORDER BY d
            LIMIT 500
            """
        ),
        {"q": vec, "event_id": event_id, "threshold": threshold},
    )
    return [r[0] for r in rows]


async def queue_event_for_indexing(db: AsyncSession, event_id: uuid.UUID) -> None:
    await db.execute(
        update(Media)
        .where(Media.event_id == event_id, Media.media_type == "photo", Media.face_status.is_(None))
        .values(face_status="pending")
    )


async def purge_event_faces(db: AsyncSession, event: Event) -> None:
    """Delete every face embedding for the event and stop indexing it."""
    from app.models.face import FaceEmbedding

    try:
        async with db.begin_nested():
            await db.execute(delete(FaceEmbedding).where(FaceEmbedding.event_id == event.id))
    except Exception as e:  # table missing when pgvector is unavailable
        logger.info("No face table to purge: %s", e)
    await db.execute(update(Media).where(Media.event_id == event.id).values(face_status=None))
    event.faces_purged_at = datetime.now(timezone.utc)


async def purge_ended_events(db: AsyncSession) -> int:
    """Find events that ended and still hold face data, and purge them."""
    now = datetime.now(timezone.utc)
    events = (
        await db.execute(
            select(Event).where(Event.ends_at.is_not(None), Event.ends_at <= now, Event.faces_purged_at.is_(None))
        )
    ).scalars().all()
    for event in events:
        await purge_event_faces(db, event)
    return len(events)
