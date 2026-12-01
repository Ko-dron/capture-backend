"""Public, time-limited view-only galleries, plus owner management of links."""
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database import get_db
from app.models.event import Event
from app.models.media import Media
from app.models.share_link import ShareLink
from app.models.user import User
from app.schemas.share import SharedGalleryResponse
from app.services.serializers import media_out
from app.utils.auth import get_current_user

router = APIRouter(prefix="/api/share", tags=["Share Links"])


async def get_live_share_link(db: AsyncSession, token: str) -> ShareLink:
    link = (
        await db.execute(
            select(ShareLink)
            .where(ShareLink.token == token)
            .options(selectinload(ShareLink.event).selectinload(Event.owner))
        )
    ).scalar_one_or_none()
    if link is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Share link not found")
    if not link.is_active or link.expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="This link has expired")
    return link


@router.delete("/links/{link_id}", status_code=status.HTTP_204_NO_CONTENT)
async def deactivate_share_link(
    link_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Turn a share link off (owner only)."""
    link = (
        await db.execute(
            select(ShareLink)
            .join(Event, Event.id == ShareLink.event_id)
            .where(ShareLink.id == link_id, Event.owner_id == current_user.id)
        )
    ).scalar_one_or_none()
    if link is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Share link not found")
    link.is_active = False
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{token}", response_model=SharedGalleryResponse)
async def get_shared_gallery(token: str, db: AsyncSession = Depends(get_db)):
    link = await get_live_share_link(db, token)
    link.view_count = (link.view_count or 0) + 1

    rows = await db.execute(
        select(Media)
        .where(Media.event_id == link.event_id, Media.status == "approved")
        .order_by(Media.uploaded_at.desc())
    )
    items = rows.scalars().all()
    now = datetime.now(timezone.utc)
    return SharedGalleryResponse(
        event_name=link.event.name,
        host_name=link.event.owner.username,
        expires_at=link.expires_at,
        time_remaining=max(int((link.expires_at - now).total_seconds()), 0),
        allow_downloads=link.allow_downloads,
        total=len(items),
        media=[media_out(m) for m in items],
    )


@router.post("/{token}/screenshot-detected", status_code=status.HTTP_204_NO_CONTENT)
async def log_screenshot_attempt(token: str, db: AsyncSession = Depends(get_db)):
    """Clients ping this when they detect a screenshot of a shared gallery.
    Always 204, stores no personal data."""
    link = (await db.execute(select(ShareLink).where(ShareLink.token == token))).scalar_one_or_none()
    if link is not None:
        link.screenshot_attempts = (link.screenshot_attempts or 0) + 1
    return Response(status_code=status.HTTP_204_NO_CONTENT)
