import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.schemas.auth import EventType, reject_html


class EventSettings(BaseModel):
    require_approval: bool = True


class EventSettingsPatch(BaseModel):
    require_approval: bool | None = None


class EventStats(BaseModel):
    photos: int = 0
    videos: int = 0
    guests: int = 0
    pending: int = 0
    approved: int = 0
    hidden: int = 0


class EventOut(BaseModel):
    id: uuid.UUID
    name: str
    event_type: str
    event_token: str
    upload_url: str
    starts_at: datetime | None
    ends_at: datetime | None
    status: str
    settings: EventSettings
    stats: EventStats
    cover_urls: list[str]
    created_at: datetime


def _clean_name(v: str | None) -> str | None:
    if v is None:
        return None
    v = v.strip()
    reject_html(v, "Event name")
    if not v:
        raise ValueError("Event name must not be empty")
    return v


class EventCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    event_type: EventType = EventType.other
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    settings: EventSettingsPatch | None = None

    @field_validator("name")
    @classmethod
    def _v_name(cls, v):
        return _clean_name(v)


class EventUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    event_type: EventType | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    settings: EventSettingsPatch | None = None

    @field_validator("name")
    @classmethod
    def _v_name(cls, v):
        return _clean_name(v)
