"""Public guest API: everything a guest does after scanning the QR code."""
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models.event import Event
from app.services.ingest import read_and_validate, store_media
from app.utils.events import get_event_by_token

router = APIRouter(prefix="/api/guest", tags=["Guests"])
legacy_router = APIRouter(prefix="/api/media", tags=["Legacy"], include_in_schema=False)


def _guest_event_info(event: Event) -> dict:
    return {
        "event_name": event.name,
        "event_type": event.event_type,
        "host_name": event.owner.username,
        "status": event.status,
        "settings": {"require_approval": event.require_approval},
    }


async def _load_event(db: AsyncSession, event_token: str) -> Event:
    event = (
        await db.execute(
            select(Event).where(Event.event_token == event_token).options(selectinload(Event.owner))
        )
    ).scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid or expired event link")
    return event


@router.get("/{event_token}")
async def guest_event_info(event_token: str, db: AsyncSession = Depends(get_db)):
    return _guest_event_info(await _load_event(db, event_token))


@router.post("/{event_token}/upload")
async def guest_upload(
    event_token: str,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    event = await get_event_by_token(db, event_token)
    if event.is_ended:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="event_ended")
    prepared = await read_and_validate(file)
    media = await store_media(
        db, event, prepared, status_="pending" if event.require_approval else "approved"
    )
    return {"media_id": str(media.id), "status": media.status}


# Old guest endpoints, kept so the current frontend and QR codes keep working
# until the new UI ships.
@legacy_router.get("/validate/{event_token}")
async def legacy_validate(event_token: str, db: AsyncSession = Depends(get_db)):
    event = await get_event_by_token(db, event_token)
    return {"event_name": event.name, "event_type": event.event_type}


@legacy_router.post("/upload/{event_token}")
async def legacy_upload(event_token: str, file: UploadFile = File(...), db: AsyncSession = Depends(get_db)):
    return await guest_upload(event_token, file=file, db=db)
