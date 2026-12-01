import uuid
from datetime import datetime

from pydantic import BaseModel, Field

from app.schemas.media import MediaOut


class ShareLinkCreateRequest(BaseModel):
    hours: int = Field(24, ge=1, le=24 * 30)
    allow_downloads: bool = False


class ShareLinkOut(BaseModel):
    id: uuid.UUID
    token: str
    url: str
    expires_at: datetime
    is_active: bool
    is_expired: bool
    view_count: int
    allow_downloads: bool
    created_at: datetime


class SharedGalleryResponse(BaseModel):
    event_name: str
    host_name: str
    expires_at: datetime
    time_remaining: int
    allow_downloads: bool
    total: int
    media: list[MediaOut]
