"""What happens after an upload is stored: AI checks in the background,
and queueing photos for the face worker when Find my photos is on."""
import asyncio
import logging
import uuid
from datetime import datetime, timezone

from fastapi import BackgroundTasks

from app.database import async_session
from app.models.event import Event
from app.models.media import Media
from app.services.ai_filter import get_media_filter
from app.services.ingest import PreparedFile

logger = logging.getLogger(__name__)


def after_upload(background: BackgroundTasks, event: Event, media: Media, prepared: PreparedFile) -> None:
    if event.face_search_enabled and media.media_type == "photo":
        media.face_status = "pending"
    if event.ai_assist:
        background.add_task(analyze_media, media.id, prepared.data, prepared.is_image)


async def analyze_media(media_id: uuid.UUID, data: bytes, is_image: bool) -> None:
    try:
        f = get_media_filter()
        result = await (f.analyze_image(data) if is_image else f.analyze_video(data))
    except Exception:
        logger.exception("Analysis failed for media %s", media_id)
        return

    # The upload's own transaction may still be committing; wait for the row.
    for attempt in range(5):
        async with async_session() as db:
            media = await db.get(Media, media_id)
            if media is None:
                await asyncio.sleep(0.5 * (attempt + 1))
                continue
            flags = list(result.issues)
            if result.unsafe:
                flags.append("unsafe")
                # Never let a flagged photo go straight to the wall or share link.
                if media.status == "approved" and media.source == "guest":
                    media.status = "pending"
            media.quality_score = result.quality_score
            media.rejection_reason = result.rejection_reason
            media.ai_flags = flags
            media.ai_tags = result.tags or None
            media.ai_caption = result.caption
            media.ai_checked_at = datetime.now(timezone.utc)
            await db.commit()
            return
    logger.warning("Media %s vanished before analysis was saved", media_id)
