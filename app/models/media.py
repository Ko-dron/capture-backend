import uuid
from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base

MEDIA_STATUSES = ("pending", "approved", "hidden")
MEDIA_SOURCES = ("guest", "host", "photographer")


class Media(Base):
    __tablename__ = "media"
    __table_args__ = (UniqueConstraint("event_id", "client_id", name="uq_media_event_client_id"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True, nullable=False
    )
    guest_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("guests.id", ondelete="SET NULL"), index=True, nullable=True
    )
    source: Mapped[str] = mapped_column(String(15), nullable=False, default="guest")
    photographer_name: Mapped[str | None] = mapped_column(String(60), nullable=True)
    # "camera" (taken in the Ora camera) or "roll" (picked from the phone's library)
    origin: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # Idempotency key the client generates once per file, so offline retries
    # never create duplicates.
    client_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cloudinary_url: Mapped[str] = mapped_column(Text, nullable=False)
    cloudinary_public_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    thumbnail_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    media_type: Mapped[str] = mapped_column(String(10), nullable=False)
    file_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration: Mapped[float | None] = mapped_column(Float, nullable=True)
    status: Mapped[str] = mapped_column(String(10), nullable=False, default="approved", index=True)
    quality_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Filled in the background by app.services.pipeline
    ai_tags: Mapped[list | None] = mapped_column(JSON, nullable=True)
    ai_caption: Mapped[str | None] = mapped_column(Text, nullable=True)
    ai_flags: Mapped[list | None] = mapped_column(JSON, nullable=True)
    ai_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Face indexing state for Find my photos: null (not wanted), pending, done, failed
    face_status: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    uploaded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), index=True
    )

    event = relationship("Event")
    guest = relationship("Guest", lazy="joined")
