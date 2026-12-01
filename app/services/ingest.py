"""One upload pipeline for every way media gets into an event
(guest camera, guest camera roll, host bulk upload, photographer link)."""
import secrets
from dataclasses import dataclass

from fastapi import HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.event import Event
from app.models.media import Media
from app.services import cloudinary_service
from app.utils.file_validation import (
    ALLOWED_IMAGE_TYPES,
    strip_exif,
    validate_file_size,
    validate_file_type,
)


@dataclass
class PreparedFile:
    data: bytes
    mime: str
    media_type: str  # "photo" | "video"

    @property
    def is_image(self) -> bool:
        return self.media_type == "photo"


async def read_and_validate(file: UploadFile) -> PreparedFile:
    data = await file.read()
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Empty file")
    mime = validate_file_type(data, file.content_type)
    media_type = "photo" if mime in ALLOWED_IMAGE_TYPES else "video"
    validate_file_size(data, media_type)
    if media_type == "photo":
        data = strip_exif(data)
    return PreparedFile(data=data, mime=mime, media_type=media_type)


async def store_media(
    db: AsyncSession,
    event: Event,
    prepared: PreparedFile,
    *,
    status_: str,
    public_id: str | None = None,
    **fields,
) -> Media:
    folder = f"ora/{event.id}/{'photos' if prepared.is_image else 'videos'}"
    public_id = public_id or secrets.token_hex(12)
    try:
        if prepared.is_image:
            res = await cloudinary_service.upload_image(prepared.data, folder, public_id)
        else:
            res = await cloudinary_service.upload_video(prepared.data, folder, public_id)
    except Exception:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not save the file to storage. Please try again.",
        )

    media = Media(
        event_id=event.id,
        cloudinary_url=res.cloudinary_url,
        cloudinary_public_id=res.cloudinary_public_id,
        thumbnail_url=res.thumbnail_url,
        media_type=prepared.media_type,
        file_size=len(prepared.data),
        width=res.width,
        height=res.height,
        duration=res.duration,
        status=status_,
        **fields,
    )
    db.add(media)
    await db.flush()
    return media


async def delete_media_assets(items: list[Media]) -> None:
    for m in items:
        if m.cloudinary_public_id:
            await cloudinary_service.delete_media(
                m.cloudinary_public_id, "video" if m.media_type == "video" else "image"
            )
