import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models import Base


class Event(Base):
    """One event (wedding, birthday...). Guests, media and share links hang off it."""

    __tablename__ = "events"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    event_type: Mapped[str] = mapped_column(String(50), nullable=False, default="other")
    # Public token in the guest URL / QR code. Kept from the old users.event_token
    # so QR codes printed before the restructure keep working.
    event_token: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    # Settings
    require_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now(), nullable=True
    )

    owner = relationship("User", back_populates="events")

    # Settings that PATCH may set back to null.
    NULLABLE_SETTINGS: frozenset[str] = frozenset()

    def status_at(self, now: datetime | None = None) -> str:
        now = now or datetime.now(timezone.utc)
        if self.ends_at is not None and self.ends_at <= now:
            return "ended"
        if self.starts_at is not None and self.starts_at > now:
            return "draft"
        return "live"

    @property
    def status(self) -> str:
        return self.status_at()

    @property
    def is_ended(self) -> bool:
        return self.status == "ended"
