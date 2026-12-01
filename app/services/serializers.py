"""Turn ORM rows into the API shapes in docs/api-contract (Media, Event, ShareLink)."""
import uuid
from datetime import datetime, timezone

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.event import Event
from app.models.guest import Guest
from app.models.media import Media
from app.models.share_link import ShareLink
from app.schemas.event import EventOut, EventSettings, EventStats
from app.schemas.media import AIInfo, GuestRef, MediaOut
from app.schemas.share import ShareLinkOut

settings = get_settings()


def guest_upload_url(event: Event) -> str:
    return f"{settings.FRONTEND_URL}/e/{event.event_token}"


def photographer_url(token: str) -> str:
    return f"{settings.FRONTEND_URL}/p/{token}"


def share_url(token: str) -> str:
    return f"{settings.FRONTEND_URL}/share/{token}"


def media_out(m: Media, *, include_ai: bool = True) -> MediaOut:
    return MediaOut(
        id=m.id,
        media_type=m.media_type,
        url=m.cloudinary_url,
        thumbnail_url=m.thumbnail_url,
        status=m.status,
        source=m.source,
        origin=m.origin,
        guest=GuestRef(id=m.guest.id, name=m.guest.display_name) if m.guest is not None else None,
        photographer_name=m.photographer_name,
        width=m.width,
        height=m.height,
        duration=m.duration,
        file_size=m.file_size,
        ai=AIInfo(
            quality_score=m.quality_score,
            flags=m.ai_flags or [],
            tags=m.ai_tags or [],
            caption=m.ai_caption,
            checked=m.ai_checked_at is not None,
        )
        if include_ai
        else None,
        uploaded_at=m.uploaded_at,
    )


def event_settings(event: Event) -> EventSettings:
    return EventSettings(
        require_approval=event.require_approval,
        disposable_mode=event.disposable_mode,
        shot_limit=event.shot_limit,
        reveal_at=event.reveal_at,
        ai_assist=event.ai_assist,
        face_search=event.face_search_enabled,
    )


async def event_stats(db: AsyncSession, event_ids: list[uuid.UUID]) -> dict[uuid.UUID, EventStats]:
    stats = {eid: EventStats() for eid in event_ids}
    if not event_ids:
        return stats
    rows = await db.execute(
        select(
            Media.event_id,
            func.count().filter(Media.media_type == "photo"),
            func.count().filter(Media.media_type == "video"),
            func.count().filter(Media.status == "pending"),
            func.count().filter(Media.status == "approved"),
            func.count().filter(Media.status == "hidden"),
        )
        .where(Media.event_id.in_(event_ids))
        .group_by(Media.event_id)
    )
    for eid, photos, videos, pending, approved, hidden in rows:
        s = stats[eid]
        s.photos, s.videos, s.pending, s.approved, s.hidden = photos, videos, pending, approved, hidden
    guest_rows = await db.execute(
        select(Guest.event_id, func.count()).where(Guest.event_id.in_(event_ids)).group_by(Guest.event_id)
    )
    for eid, n in guest_rows:
        stats[eid].guests = n
    return stats


async def event_covers(db: AsyncSession, event_ids: list[uuid.UUID], n: int = 3) -> dict[uuid.UUID, list[str]]:
    covers: dict[uuid.UUID, list[str]] = {eid: [] for eid in event_ids}
    if not event_ids:
        return covers
    ranked = (
        select(
            Media.event_id,
            func.coalesce(Media.thumbnail_url, Media.cloudinary_url).label("thumb"),
            func.row_number()
            .over(partition_by=Media.event_id, order_by=Media.uploaded_at.desc())
            .label("rn"),
        )
        .where(Media.event_id.in_(event_ids), Media.status == "approved", Media.media_type == "photo")
        .subquery()
    )
    rows = await db.execute(select(ranked.c.event_id, ranked.c.thumb).where(ranked.c.rn <= n).order_by(ranked.c.rn))
    for eid, thumb in rows:
        covers[eid].append(thumb)
    return covers


async def events_out(db: AsyncSession, events: list[Event]) -> list[EventOut]:
    ids = [e.id for e in events]
    stats = await event_stats(db, ids)
    covers = await event_covers(db, ids)
    return [
        EventOut(
            id=e.id,
            name=e.name,
            event_type=e.event_type,
            event_token=e.event_token,
            upload_url=guest_upload_url(e),
            starts_at=e.starts_at,
            ends_at=e.ends_at,
            status=e.status,
            settings=event_settings(e),
            stats=stats[e.id],
            cover_urls=covers[e.id],
            created_at=e.created_at,
        )
        for e in events
    ]


async def event_out(db: AsyncSession, event: Event) -> EventOut:
    return (await events_out(db, [event]))[0]


def share_link_out(link: ShareLink) -> ShareLinkOut:
    now = datetime.now(timezone.utc)
    return ShareLinkOut(
        id=link.id,
        token=link.token,
        url=share_url(link.token),
        expires_at=link.expires_at,
        is_active=link.is_active,
        is_expired=link.expires_at <= now,
        view_count=link.view_count,
        allow_downloads=link.allow_downloads,
        created_at=link.created_at,
    )
