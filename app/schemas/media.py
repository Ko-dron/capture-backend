import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class MediaOut(BaseModel):
    id: uuid.UUID
    media_type: str
    url: str
    thumbnail_url: str | None
    status: str
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    file_size: int | None = None
    uploaded_at: datetime


class MediaListResponse(BaseModel):
    media: list[MediaOut]
    total: int
    page: int
    per_page: int
    total_pages: int


class BulkActionRequest(BaseModel):
    ids: list[uuid.UUID]
    action: Literal["approve", "hide", "delete", "pending"]


class BulkActionResponse(BaseModel):
    updated: int
