import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, DateTime, Float, ForeignKey, func
from sqlalchemy.orm import Mapped, mapped_column

from app.models import Base

EMBEDDING_DIM = 512  # InsightFace ArcFace models


class FaceEmbedding(Base):
    """One detected face in one event photo. Deleted when face search is turned
    off or the event ends. Never derived from a guest selfie: selfies are
    matched in memory and thrown away."""

    __tablename__ = "face_embeddings"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("events.id", ondelete="CASCADE"), index=True, nullable=False
    )
    media_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("media.id", ondelete="CASCADE"), index=True, nullable=False
    )
    embedding = mapped_column(Vector(EMBEDDING_DIM), nullable=False)
    bbox: Mapped[list | None] = mapped_column(JSON, nullable=True)
    det_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
