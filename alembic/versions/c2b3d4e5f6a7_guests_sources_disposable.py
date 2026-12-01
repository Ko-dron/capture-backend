"""Guests, media source/origin, idempotent uploads, activity feed,
disposable mode, photographer links, AI and face-search fields, plans.

Revision ID: c2b3d4e5f6a7
Revises: b1a2c3d4e5f6
Create Date: 2026-12-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c2b3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "b1a2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "guests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("event_id", sa.Uuid(), sa.ForeignKey("events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(60), nullable=True),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_guests_event_id", "guests", ["event_id"])

    op.create_table(
        "activity",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("event_id", sa.Uuid(), sa.ForeignKey("events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("actor", sa.String(100), nullable=True),
        sa.Column("count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_activity_event_id", "activity", ["event_id"])
    op.create_index("ix_activity_at", "activity", ["at"])

    op.add_column("media", sa.Column("guest_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_media_guest_id", "media", "guests", ["guest_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_media_guest_id", "media", ["guest_id"])
    op.add_column("media", sa.Column("source", sa.String(15), nullable=False, server_default="guest"))
    op.add_column("media", sa.Column("photographer_name", sa.String(60), nullable=True))
    op.add_column("media", sa.Column("origin", sa.String(10), nullable=True))
    op.add_column("media", sa.Column("client_id", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_media_event_client_id", "media", ["event_id", "client_id"])

    op.add_column("events", sa.Column("disposable_mode", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("events", sa.Column("shot_limit", sa.Integer(), nullable=True))
    op.add_column("events", sa.Column("reveal_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("events", sa.Column("photographer_token", sa.String(64), nullable=True))
    op.create_unique_constraint("uq_events_photographer_token", "events", ["photographer_token"])
    op.add_column("events", sa.Column("ai_assist", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column("events", sa.Column("face_search_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("events", sa.Column("faces_purged_at", sa.DateTime(timezone=True), nullable=True))

    op.add_column("media", sa.Column("ai_tags", sa.JSON(), nullable=True))
    op.add_column("media", sa.Column("ai_caption", sa.Text(), nullable=True))
    op.add_column("media", sa.Column("ai_flags", sa.JSON(), nullable=True))
    op.add_column("media", sa.Column("ai_checked_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("media", sa.Column("face_status", sa.String(10), nullable=True))
    op.create_index("ix_media_face_status", "media", ["face_status"])

    op.add_column("users", sa.Column("plan", sa.String(20), nullable=False, server_default="free"))


def downgrade() -> None:
    op.drop_column("users", "plan")
    op.drop_index("ix_media_face_status", table_name="media")
    for col in ("face_status", "ai_checked_at", "ai_flags", "ai_caption", "ai_tags"):
        op.drop_column("media", col)
    for col in ("faces_purged_at", "face_search_enabled", "ai_assist"):
        op.drop_column("events", col)
    op.drop_constraint("uq_events_photographer_token", "events", type_="unique")
    for col in ("photographer_token", "reveal_at", "shot_limit", "disposable_mode"):
        op.drop_column("events", col)
    op.drop_constraint("uq_media_event_client_id", "media", type_="unique")
    for col in ("client_id", "origin", "photographer_name", "source"):
        op.drop_column("media", col)
    op.drop_index("ix_media_guest_id", table_name="media")
    op.drop_constraint("fk_media_guest_id", "media", type_="foreignkey")
    op.drop_column("media", "guest_id")
    op.drop_table("activity")
    op.drop_table("guests")
