"""Host-side, event-scoped API. Every route here needs a signed-in host who owns the event."""
import math
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.models.event import Event
from app.models.media import Media
from app.models.share_link import ShareLink
from app.models.user import User
from app.schemas.event import EventCreate, EventOut, EventUpdate
from app.schemas.media import BulkActionRequest, BulkActionResponse, MediaListResponse
from app.schemas.share import ShareLinkCreateRequest, ShareLinkOut
from app.services.ingest import delete_media_assets
from app.services.serializers import event_out, events_out, media_out, share_link_out
from app.utils.auth import get_current_user
from app.utils.events import get_owned_event
from app.utils.tokens import new_event_token

router = APIRouter(prefix="/api/events", tags=["Events"])


def _apply_settings(event: Event, patch) -> None:
    if patch is None:
        return
    for key, value in patch.model_dump(exclude_unset=True).items():
        if value is not None or key in event.NULLABLE_SETTINGS:
            setattr(event, key, value)


# --------------------------------------------------------------------------- events


@router.get("", response_model=list[EventOut])
async def list_events(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await db.execute(
        select(Event).where(Event.owner_id == current_user.id).order_by(Event.created_at.desc())
    )
    return await events_out(db, list(result.scalars().all()))


@router.post("", response_model=EventOut, status_code=status.HTTP_201_CREATED)
async def create_event(
    data: EventCreate,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    event = Event(
        owner_id=current_user.id,
        name=data.name,
        event_type=data.event_type.value,
        event_token=new_event_token(),
        starts_at=data.starts_at,
        ends_at=data.ends_at,
    )
    _apply_settings(event, data.settings)
    db.add(event)
    await db.flush()
    await db.refresh(event)
    return await event_out(db, event)


@router.get("/{event_id}", response_model=EventOut)
async def get_event(event: Event = Depends(get_owned_event), db: AsyncSession = Depends(get_db)):
    return await event_out(db, event)


@router.patch("/{event_id}", response_model=EventOut)
async def update_event(
    data: EventUpdate,
    event: Event = Depends(get_owned_event),
    db: AsyncSession = Depends(get_db),
):
    fields = data.model_dump(exclude_unset=True, exclude={"settings"})
    for key, value in fields.items():
        if key == "event_type" and value is not None:
            value = value.value if hasattr(value, "value") else value
        if key in ("name", "event_type") and value is None:
            continue
        setattr(event, key, value)
    _apply_settings(event, data.settings)
    await db.flush()
    await db.refresh(event)
    return await event_out(db, event)


@router.post("/{event_id}/close", response_model=EventOut)
async def close_event(event: Event = Depends(get_owned_event), db: AsyncSession = Depends(get_db)):
    """End the event now. Guests can no longer upload."""
    event.ends_at = datetime.now(timezone.utc)
    await db.flush()
    await db.refresh(event)
    return await event_out(db, event)


@router.post("/{event_id}/rotate-token", response_model=EventOut)
async def rotate_event_token(event: Event = Depends(get_owned_event), db: AsyncSession = Depends(get_db)):
    """Issue a new guest link / QR code. The old one stops working."""
    event.event_token = new_event_token()
    await db.flush()
    await db.refresh(event)
    return await event_out(db, event)


@router.delete("/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_event(
    background: BackgroundTasks,
    event: Event = Depends(get_owned_event),
    db: AsyncSession = Depends(get_db),
):
    items = (await db.execute(select(Media).where(Media.event_id == event.id))).scalars().all()
    background.add_task(delete_media_assets, list(items))
    await db.delete(event)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------- media


def _media_filters(event_id, status_, media_type):
    conds = [Media.event_id == event_id]
    if status_:
        conds.append(Media.status == status_)
    if media_type:
        conds.append(Media.media_type == media_type)
    return conds


@router.get("/{event_id}/media", response_model=MediaListResponse)
async def list_event_media(
    page: int = Query(1, ge=1),
    per_page: int = Query(40, ge=1, le=200),
    status_: str | None = Query(None, alias="status", pattern="^(pending|approved|hidden)$"),
    media_type: str | None = Query(None, pattern="^(photo|video)$"),
    event: Event = Depends(get_owned_event),
    db: AsyncSession = Depends(get_db),
):
    conds = _media_filters(event.id, status_, media_type)
    total = (await db.execute(select(func.count()).select_from(Media).where(*conds))).scalar_one()
    rows = await db.execute(
        select(Media)
        .where(*conds)
        .order_by(Media.uploaded_at.desc(), Media.id)
        .offset((page - 1) * per_page)
        .limit(per_page)
    )
    return MediaListResponse(
        media=[media_out(m) for m in rows.scalars().all()],
        total=total,
        page=page,
        per_page=per_page,
        total_pages=max(1, math.ceil(total / per_page)),
    )


@router.post("/{event_id}/media/bulk", response_model=BulkActionResponse)
async def bulk_media_action(
    data: BulkActionRequest,
    background: BackgroundTasks,
    event: Event = Depends(get_owned_event),
    db: AsyncSession = Depends(get_db),
):
    if not data.ids:
        return BulkActionResponse(updated=0)
    scope = [Media.event_id == event.id, Media.id.in_(data.ids)]
    if data.action == "delete":
        items = list((await db.execute(select(Media).where(*scope))).scalars().all())
        await db.execute(delete(Media).where(*scope))
        background.add_task(delete_media_assets, items)
        return BulkActionResponse(updated=len(items))
    new_status = {"approve": "approved", "hide": "hidden", "pending": "pending"}[data.action]
    result = await db.execute(update(Media).where(*scope).values(status=new_status))
    return BulkActionResponse(updated=result.rowcount or 0)


@router.delete("/{event_id}/media/{media_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_one_media(
    media_id: uuid.UUID,
    background: BackgroundTasks,
    event: Event = Depends(get_owned_event),
    db: AsyncSession = Depends(get_db),
):
    media = (
        await db.execute(select(Media).where(Media.id == media_id, Media.event_id == event.id))
    ).scalar_one_or_none()
    if media is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Media not found")
    await db.delete(media)
    background.add_task(delete_media_assets, [media])
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------- share links


@router.post("/{event_id}/share", response_model=ShareLinkOut, status_code=status.HTTP_201_CREATED)
async def create_share_link(
    data: ShareLinkCreateRequest | None = None,
    event: Event = Depends(get_owned_event),
    db: AsyncSession = Depends(get_db),
):
    data = data or ShareLinkCreateRequest()
    link = ShareLink(
        event_id=event.id,
        token=secrets.token_urlsafe(32),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=data.hours),
        allow_downloads=data.allow_downloads,
        is_active=True,
        view_count=0,
    )
    db.add(link)
    await db.flush()
    await db.refresh(link)
    return share_link_out(link)


@router.get("/{event_id}/share", response_model=list[ShareLinkOut])
async def list_share_links(event: Event = Depends(get_owned_event), db: AsyncSession = Depends(get_db)):
    rows = await db.execute(
        select(ShareLink).where(ShareLink.event_id == event.id).order_by(ShareLink.created_at.desc())
    )
    return [share_link_out(link) for link in rows.scalars().all()]
