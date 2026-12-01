"""Upload-only link for a hired photographer. No gallery access, no account."""
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models.event import Event
from app.services.activity import log_activity
from app.services.ingest import clean_client_id, ingest_upload, read_and_validate
from app.services.pipeline import after_upload
from app.services.plans import check_media_quota

router = APIRouter(prefix="/api/photographer", tags=["Photographer link"])


async def _event_for(db: AsyncSession, token: str) -> Event:
    event = (
        await db.execute(
            select(Event).where(Event.photographer_token == token).options(selectinload(Event.owner))
        )
    ).scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid photographer link")
    return event


@router.get("/{token}")
async def photographer_info(token: str, db: AsyncSession = Depends(get_db)):
    event = await _event_for(db, token)
    return {"event_name": event.name, "host_name": event.owner.username, "status": event.status}


@router.post("/{token}/upload")
async def photographer_upload(
    token: str,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    photographer_name: str | None = Form(None, max_length=60),
    client_id: str | None = Form(None),
    db: AsyncSession = Depends(get_db),
):
    event = await _event_for(db, token)
    client_id = clean_client_id(client_id)
    await check_media_quota(db, event)
    prepared = await read_and_validate(file)
    name = photographer_name.strip() if photographer_name and photographer_name.strip() else None
    media, created = await ingest_upload(
        db,
        event,
        prepared,
        status_="approved",
        client_id=client_id,
        source="photographer",
        photographer_name=name,
        origin="upload",
    )
    if created:
        await log_activity(db, event.id, "bulk_upload", name or "Photographer")
        after_upload(background, event, media, prepared)
        # Commit now: background analysis runs before the request's own commit.
        await db.commit()
    return {"media_id": str(media.id), "status": media.status, "duplicate": not created}
