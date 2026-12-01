"""Selfie "Find my photos" on a shared gallery.

The selfie is read into memory, sent to our own face worker for an embedding,
compared with the event's face index, and dropped. It is never written to
disk, the database, Cloudinary or logs, and never sent to an AI provider.
"""
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.media import Media
from app.routers.share import get_live_share_link
from app.services.faces import embed_selfie, face_service_configured, matching_media_ids
from app.services.serializers import media_out
from app.utils.file_validation import ALLOWED_IMAGE_TYPES, validate_file_type

router = APIRouter(prefix="/api/share", tags=["Find my photos"])
MAX_SELFIE_BYTES = 8 * 1024 * 1024


@router.post("/{token}/find-me")
async def find_me(
    token: str,
    selfie: UploadFile = File(...),
    consent: bool = Form(False, description="Guest agreed to a one-time face match"),
    db: AsyncSession = Depends(get_db),
):
    link = await get_live_share_link(db, token)
    if not face_service_configured():
        raise HTTPException(status_code=status.HTTP_501_NOT_IMPLEMENTED, detail="face_search_not_available")
    if not link.event.face_search_enabled:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="face_search_off")
    if not consent:
        raise HTTPException(status_code=422, detail="consent_required")

    data = await selfie.read(MAX_SELFIE_BYTES + 1)
    if len(data) > MAX_SELFIE_BYTES:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="Selfie too large")
    if validate_file_type(data, selfie.content_type) not in ALLOWED_IMAGE_TYPES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Selfie must be a photo")

    embedding = await embed_selfie(data)
    del data
    ids = await matching_media_ids(db, link.event_id, embedding)
    if not ids:
        return {"matched": 0, "media": []}
    rows = (await db.execute(select(Media).where(Media.id.in_(ids)))).scalars().all()
    by_id = {m.id: m for m in rows}
    media = [media_out(by_id[i], include_ai=False) for i in ids if i in by_id]
    return {"matched": len(media), "media": media}
