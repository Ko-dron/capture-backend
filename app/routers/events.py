"""Host-side, event-scoped API. Every route here needs a signed-in host who owns the event."""
import math
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from sqlalchemy import cast, delete, func, select, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_db
from app.config import get_settings
from app.models.activity import Activity
from app.models.event import Event
from app.models.guest import Guest
from app.models.media import Media
from app.models.share_link import ShareLink
from app.models.user import User
from app.schemas.event import ActivityOut, EventCreate, EventOut, EventUpdate, GuestOut, PhotographerLinkOut
from app.schemas.media import BulkActionRequest, BulkActionResponse, MediaListResponse, MediaOut
from app.schemas.share import ShareLinkCreateRequest, ShareLinkOut
from app.services.activity import log_activity
from app.services.faces import purge_event_faces, queue_event_for_indexing
from app.services.ingest import clean_client_id, delete_media_assets, ingest_upload, read_and_validate
from app.services.pipeline import after_upload
from app.services.plans import check_event_quota, check_media_quota, plan_for, require_feature
from app.services.serializers import (
    event_out,
    events_out,
    guest_upload_url,
    media_out,
    photographer_url,
    share_link_out,
)
from app.services.zip_export import zip_filename, zip_stream
from app.utils.auth import get_current_user
from app.utils.events import get_owned_event
from app.utils.tokens import new_event_token, new_secret_token

router = APIRouter(prefix="/api/events", tags=["Events"])


_SETTING_COLUMNS = {"face_search": "face_search_enabled"}


def _apply_settings(event: Event, patch, owner: User) -> None:
    if patch is None:
        return
    for key, value in patch.model_dump(exclude_unset=True).items():
        column = _SETTING_COLUMNS.get(key, key)
        if value is None and column not in event.NULLABLE_SETTINGS:
            continue
        if column == "face_search_enabled" and value and not event.face_search_enabled:
            require_feature(owner, "face_search")
            if event.is_ended:
                raise HTTPException(status.HTTP_409_CONFLICT, detail="event_ended")
            if not get_settings().FACE_SERVICE_URL:
                raise HTTPException(status.HTTP_409_CONFLICT, detail="face_search_unavailable")
            event.faces_purged_at = None
        if column == "ai_assist" and value:
            require_feature(owner, "ai_assist")
        setattr(event, column, value)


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
    await check_event_quota(db, current_user)
    event = Event(
        owner_id=current_user.id,
        name=data.name,
        event_type=data.event_type.value,
        event_token=new_event_token(),
        starts_at=data.starts_at,
        ends_at=data.ends_at,
    )
    _apply_settings(event, data.settings, current_user)
    db.add(event)
    await db.flush()
    if event.face_search_enabled:
        await queue_event_for_indexing(db, event.id)
    await db.refresh(event)
    return await event_out(db, event)


@router.get("/{event_id}", response_model=EventOut)
async def get_event(event: Event = Depends(get_owned_event), db: AsyncSession = Depends(get_db)):
    return await event_out(db, event)


@router.patch("/{event_id}", response_model=EventOut)
async def update_event(
    data: EventUpdate,
    event: Event = Depends(get_owned_event),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    fields = data.model_dump(exclude_unset=True, exclude={"settings"})
    for key, value in fields.items():
        if key == "event_type" and value is not None:
            value = value.value if hasattr(value, "value") else value
        if key in ("name", "event_type") and value is None:
            continue
        setattr(event, key, value)
    had_faces = event.face_search_enabled
    _apply_settings(event, data.settings, current_user)
    if event.face_search_enabled and not had_faces:
        await queue_event_for_indexing(db, event.id)
    elif had_faces and not event.face_search_enabled:
        await purge_event_faces(db, event)
    if event.is_ended and event.faces_purged_at is None:
        await purge_event_faces(db, event)
    await db.flush()
    await db.refresh(event)
    return await event_out(db, event)


@router.post("/{event_id}/close", response_model=EventOut)
async def close_event(event: Event = Depends(get_owned_event), db: AsyncSession = Depends(get_db)):
    """End the event now. Guests can no longer upload and face data is deleted."""
    event.ends_at = datetime.now(timezone.utc)
    await purge_event_faces(db, event)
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


def _media_filters(event_id, status_=None, media_type=None, source=None, guest_id=None, flagged=None, tag=None):
    conds = [Media.event_id == event_id]
    if status_:
        conds.append(Media.status == status_)
    if media_type:
        conds.append(Media.media_type == media_type)
    if source:
        conds.append(Media.source == source)
    if guest_id:
        conds.append(Media.guest_id == guest_id)
    if flagged is True:
        conds.append(func.coalesce(func.json_array_length(Media.ai_flags), 0) > 0)
    elif flagged is False:
        conds.append(func.coalesce(func.json_array_length(Media.ai_flags), 0) == 0)
    if tag:
        conds.append(cast(Media.ai_tags, JSONB).contains([tag.lower()]))
    return conds


@router.get("/{event_id}/media", response_model=MediaListResponse)
async def list_event_media(
    page: int = Query(1, ge=1),
    per_page: int = Query(40, ge=1, le=200),
    status_: str | None = Query(None, alias="status", pattern="^(pending|approved|hidden)$"),
    media_type: str | None = Query(None, pattern="^(photo|video)$"),
    source: str | None = Query(None, pattern="^(guest|host|photographer)$"),
    guest_id: uuid.UUID | None = None,
    flagged: bool | None = Query(None, description="Only media the AI checks flagged (or not)"),
    tag: str | None = Query(None, max_length=30),
    event: Event = Depends(get_owned_event),
    db: AsyncSession = Depends(get_db),
):
    conds = _media_filters(event.id, status_, media_type, source, guest_id, flagged, tag)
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


@router.post("/{event_id}/media/upload", response_model=MediaOut, status_code=status.HTTP_201_CREATED)
async def host_upload(
    background: BackgroundTasks,
    file: UploadFile = File(...),
    source: str = Form("host", pattern="^(host|photographer)$"),
    photographer_name: str | None = Form(None, max_length=60),
    client_id: str | None = Form(None),
    event: Event = Depends(get_owned_event),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Host bulk upload: one file per request, call it in parallel. Host uploads
    are approved straight away and work even after the event has ended."""
    event.owner = current_user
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
        source=source,
        photographer_name=name if source == "photographer" else None,
        origin="upload",
    )
    if created:
        await log_activity(db, event.id, "bulk_upload", name if source == "photographer" else None)
        after_upload(background, event, media, prepared)
        # Commit now: background analysis runs before the request's own commit.
        await db.commit()
    return media_out(media)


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


# --------------------------------------------------------------------------- guests and activity


@router.get("/{event_id}/guests", response_model=list[GuestOut])
async def list_guests(event: Event = Depends(get_owned_event), db: AsyncSession = Depends(get_db)):
    rows = await db.execute(
        select(Guest, func.count(Media.id))
        .outerjoin(Media, Media.guest_id == Guest.id)
        .where(Guest.event_id == event.id)
        .group_by(Guest.id)
        .order_by(func.count(Media.id).desc(), Guest.created_at)
    )
    return [GuestOut(id=g.id, name=g.display_name, uploads=n, joined_at=g.created_at) for g, n in rows]


@router.get("/{event_id}/activity", response_model=list[ActivityOut])
async def list_activity(
    limit: int = Query(10, ge=1, le=100),
    event: Event = Depends(get_owned_event),
    db: AsyncSession = Depends(get_db),
):
    rows = await db.execute(
        select(Activity).where(Activity.event_id == event.id).order_by(Activity.at.desc()).limit(limit)
    )
    return [ActivityOut(kind=a.kind, actor=a.actor, count=a.count, at=a.at) for a in rows.scalars().all()]


# --------------------------------------------------------------------------- photographer link


def _photographer_link(event: Event) -> PhotographerLinkOut:
    t = event.photographer_token
    return PhotographerLinkOut(token=t, url=photographer_url(t) if t else None)


@router.get("/{event_id}/photographer-link", response_model=PhotographerLinkOut)
async def get_photographer_link(event: Event = Depends(get_owned_event)):
    return _photographer_link(event)


@router.post("/{event_id}/photographer-link", response_model=PhotographerLinkOut)
async def create_photographer_link(
    event: Event = Depends(get_owned_event),
    current_user: User = Depends(get_current_user),
):
    """Create (or replace) the upload-only link for a hired photographer."""
    require_feature(current_user, "photographer_link")
    event.photographer_token = new_secret_token()
    return _photographer_link(event)


@router.delete("/{event_id}/photographer-link", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_photographer_link(event: Event = Depends(get_owned_event)):
    event.photographer_token = None
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------- live wall


@router.get("/{event_id}/wall")
async def live_wall(
    since: datetime | None = None,
    limit: int = Query(30, ge=1, le=100),
    event: Event = Depends(get_owned_event),
    db: AsyncSession = Depends(get_db),
):
    """Approved media for the live slideshow, newest first. Poll with `since`
    set to the newest `uploaded_at` you have to get only new items."""
    conds = [Media.event_id == event.id, Media.status == "approved"]
    total = (await db.execute(select(func.count()).select_from(Media).where(*conds))).scalar_one()
    if since is not None:
        conds.append(Media.uploaded_at > since)
    rows = await db.execute(select(Media).where(*conds).order_by(Media.uploaded_at.desc()).limit(limit))
    return {
        "event_name": event.name,
        "upload_url": guest_upload_url(event),
        "total_approved": total,
        "server_time": datetime.now(timezone.utc),
        "media": [media_out(m, include_ai=False) for m in rows.scalars().all()],
    }


# --------------------------------------------------------------------------- zip download


@router.get("/{event_id}/media/download.zip")
async def download_zip(
    status_: str | None = Query("approved", alias="status", pattern="^(pending|approved|hidden|all)$"),
    ids: str | None = Query(None, description="Comma-separated media ids; overrides status"),
    event: Event = Depends(get_owned_event),
    db: AsyncSession = Depends(get_db),
):
    """Host-only download of the originals as one zip, streamed."""
    conds = [Media.event_id == event.id]
    if ids:
        try:
            wanted = [uuid.UUID(x) for x in ids.split(",") if x.strip()]
        except ValueError:
            raise HTTPException(status_code=422, detail="Invalid ids")
        conds.append(Media.id.in_(wanted))
    elif status_ != "all":
        conds.append(Media.status == status_)
    items = list((await db.execute(select(Media).where(*conds).order_by(Media.uploaded_at))).scalars().all())
    if not items:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No media to download")
    return StreamingResponse(
        zip_stream(items),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{zip_filename(event.name)}"'},
    )


# --------------------------------------------------------------------------- share links


@router.post("/{event_id}/share", response_model=ShareLinkOut, status_code=status.HTTP_201_CREATED)
async def create_share_link(
    data: ShareLinkCreateRequest | None = None,
    event: Event = Depends(get_owned_event),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    data = data or ShareLinkCreateRequest()
    max_hours = plan_for(current_user).share_link_max_hours
    if data.hours > max_hours:
        raise HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail="plan_limit:share_link_hours")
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
