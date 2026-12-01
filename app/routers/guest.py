"""Public guest API: everything a guest does after scanning the QR code.

Guests have no account. `join` hands out a random guest token that the phone
keeps (localStorage) and sends back as `X-Guest-Token`. Only its hash is stored.
"""
from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Header, HTTPException, UploadFile, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models.event import Event
from app.models.guest import Guest
from app.models.media import Media
from app.schemas.auth import reject_html
from app.services.activity import log_activity
from app.services.ingest import clean_client_id, find_by_client_id, ingest_upload, read_and_validate
from app.services.pipeline import after_upload
from app.services.plans import check_media_quota
from app.utils.tokens import hash_token, new_secret_token

router = APIRouter(prefix="/api/guest", tags=["Guests"])
legacy_router = APIRouter(prefix="/api/media", tags=["Legacy"], include_in_schema=False)


class JoinRequest(BaseModel):
    name: str | None = Field(None, max_length=60)

    @field_validator("name")
    @classmethod
    def clean(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = " ".join(v.split())
        reject_html(v, "Name")
        return v or None


async def load_event(db: AsyncSession, event_token: str) -> Event:
    event = (
        await db.execute(
            select(Event).where(Event.event_token == event_token).options(selectinload(Event.owner))
        )
    ).scalar_one_or_none()
    if event is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invalid or expired event link")
    return event


async def guest_from_token(
    db: AsyncSession, event: Event, token: str | None, *, lock: bool = False
) -> Guest | None:
    if not token:
        return None
    q = select(Guest).where(Guest.event_id == event.id, Guest.token_hash == hash_token(token))
    if lock:
        q = q.with_for_update()
    guest = (await db.execute(q)).scalar_one_or_none()
    if guest is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid_guest_token")
    return guest


async def shots_left(db: AsyncSession, event: Event, guest: Guest | None) -> int | None:
    if not event.disposable_mode or not event.shot_limit or guest is None:
        return None
    used = (
        await db.execute(select(func.count()).select_from(Media).where(Media.guest_id == guest.id))
    ).scalar_one()
    return max(event.shot_limit - used, 0)


def guest_event_info(event: Event) -> dict:
    return {
        "event_name": event.name,
        "event_type": event.event_type,
        "host_name": event.owner.username,
        "status": event.status,
        "settings": {
            "require_approval": event.require_approval,
            "disposable_mode": event.disposable_mode,
            "shot_limit": event.shot_limit if event.disposable_mode else None,
            "reveal_at": event.reveal_at if event.disposable_mode else None,
            "face_search": event.face_search_enabled,
        },
    }


@router.get("/{event_token}")
async def get_guest_event(event_token: str, db: AsyncSession = Depends(get_db)):
    return guest_event_info(await load_event(db, event_token))


@router.post("/{event_token}/join")
async def join_event(event_token: str, data: JoinRequest | None = None, db: AsyncSession = Depends(get_db)):
    event = await load_event(db, event_token)
    if event.is_ended:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="event_ended")
    token = new_secret_token()
    guest = Guest(event_id=event.id, name=(data.name if data else None), token_hash=hash_token(token))
    db.add(guest)
    await db.flush()
    return {
        "guest_id": str(guest.id),
        "guest_token": token,
        "name": guest.name,
        "shots_left": await shots_left(db, event, guest),
    }


@router.patch("/{event_token}/me")
async def rename_guest(
    event_token: str,
    data: JoinRequest,
    x_guest_token: str | None = Header(None),
    db: AsyncSession = Depends(get_db),
):
    event = await load_event(db, event_token)
    guest = await guest_from_token(db, event, x_guest_token)
    if guest is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="guest_token_required")
    guest.name = data.name
    return {"guest_id": str(guest.id), "name": guest.name}


@router.post("/{event_token}/upload")
async def guest_upload(
    event_token: str,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    client_id: str | None = Form(None),
    origin: str | None = Form(None, pattern="^(camera|roll)$"),
    x_guest_token: str | None = Header(None),
    db: AsyncSession = Depends(get_db),
):
    event = await load_event(db, event_token)
    client_id = clean_client_id(client_id)
    # Lock the guest row so parallel uploads can't overrun the shot limit.
    guest = await guest_from_token(db, event, x_guest_token, lock=True)

    # A retry of something we already stored succeeds even after the event ended.
    existing = await find_by_client_id(db, event, client_id)
    if existing is not None:
        return {"media_id": str(existing.id), "status": existing.status, "shots_left": await shots_left(db, event, guest), "duplicate": True}

    if event.is_ended:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="event_ended")
    if event.disposable_mode and event.shot_limit:
        if guest is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="guest_token_required")
        if (await shots_left(db, event, guest)) <= 0:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="shot_limit")
    await check_media_quota(db, event)

    prepared = await read_and_validate(file)
    media, created = await ingest_upload(
        db,
        event,
        prepared,
        status_="pending" if event.require_approval else "approved",
        client_id=client_id,
        source="guest",
        guest_id=guest.id if guest else None,
        origin=origin,
    )
    if created:
        await log_activity(db, event.id, "guest_upload", guest.display_name if guest else None)
        after_upload(background, event, media, prepared)
        # Commit now: background analysis runs before the request's own commit.
        await db.commit()
    return {
        "media_id": str(media.id),
        "status": media.status,
        "shots_left": await shots_left(db, event, guest),
        "duplicate": not created,
    }


@router.get("/{event_token}/mine")
async def my_uploads(
    event_token: str,
    x_guest_token: str | None = Header(None),
    db: AsyncSession = Depends(get_db),
):
    event = await load_event(db, event_token)
    guest = await guest_from_token(db, event, x_guest_token)
    if guest is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="guest_token_required")
    developed = event.is_developed()
    rows = await db.execute(
        select(Media).where(Media.guest_id == guest.id).order_by(Media.uploaded_at.desc())
    )
    return {
        "shots_left": await shots_left(db, event, guest),
        "reveal_at": event.reveal_at if event.disposable_mode else None,
        "media": [
            {
                "id": str(m.id),
                "media_type": m.media_type,
                "status": m.status,
                "thumbnail_url": m.thumbnail_url if developed else None,
                "url": m.cloudinary_url if developed else None,
                "developed": developed,
                "uploaded_at": m.uploaded_at,
            }
            for m in rows.scalars().all()
        ],
    }


# Old guest endpoints, kept so the current frontend and printed QR codes keep
# working until the new UI ships.
@legacy_router.get("/validate/{event_token}")
async def legacy_validate(event_token: str, db: AsyncSession = Depends(get_db)):
    event = await load_event(db, event_token)
    return {"event_name": event.name, "event_type": event.event_type}


@legacy_router.post("/upload/{event_token}")
async def legacy_upload(
    event_token: str,
    background: BackgroundTasks,
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    return await guest_upload(
        event_token, background, file=file, client_id=None, origin="camera", x_guest_token=None, db=db
    )
