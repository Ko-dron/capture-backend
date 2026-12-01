"""Many events per account.

Moves the event fields off `users` into a new `events` table (one event per
existing user, keeping the same event_token so printed QR codes keep working),
re-points media and share links at the event, and drops upload_sessions.

Revision ID: b1a2c3d4e5f6
Revises: e3ad510ef83c
Create Date: 2026-12-01
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b1a2c3d4e5f6"
down_revision: Union[str, Sequence[str], None] = "e3ad510ef83c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "events",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("owner_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("event_type", sa.String(50), nullable=False, server_default="other"),
        sa.Column("event_token", sa.String(64), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("require_approval", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_events_owner_id", "events", ["owner_id"])
    op.create_index("ix_events_event_token", "events", ["event_token"], unique=True)

    # One event per existing account. Reuse the user id as the event id so the
    # backfill below is a simple column copy. Existing events auto-approved
    # uploads, so keep that behaviour for them.
    op.execute(
        """
        INSERT INTO events (id, owner_id, name, event_type, event_token, require_approval, created_at)
        SELECT id, id, event_name, event_type, event_token, false, created_at
        FROM users
        WHERE event_token IS NOT NULL
        """
    )

    # media: user_id -> event_id, is_approved -> status
    op.add_column("media", sa.Column("event_id", sa.Uuid(), nullable=True))
    op.add_column("media", sa.Column("status", sa.String(10), nullable=False, server_default="approved"))
    op.add_column("media", sa.Column("width", sa.Integer(), nullable=True))
    op.add_column("media", sa.Column("height", sa.Integer(), nullable=True))
    op.add_column("media", sa.Column("duration", sa.Float(), nullable=True))
    op.execute("UPDATE media SET event_id = user_id")
    op.execute(
        "UPDATE media SET status = CASE WHEN is_approved IS FALSE THEN 'hidden' ELSE 'approved' END"
    )
    op.execute("DELETE FROM media WHERE event_id NOT IN (SELECT id FROM events) OR cloudinary_url = ''")
    op.alter_column("media", "event_id", nullable=False)
    op.create_foreign_key("fk_media_event_id", "media", "events", ["event_id"], ["id"], ondelete="CASCADE")
    op.create_index("ix_media_event_id", "media", ["event_id"])
    op.create_index("ix_media_status", "media", ["status"])
    op.create_index("ix_media_uploaded_at", "media", ["uploaded_at"])
    op.drop_index("ix_media_user_id", table_name="media")
    op.drop_column("media", "user_id")
    op.drop_column("media", "is_approved")

    # share_links: user_id -> event_id, plus downloads flag and screenshot counter
    op.add_column("share_links", sa.Column("event_id", sa.Uuid(), nullable=True))
    op.add_column("share_links", sa.Column("allow_downloads", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("share_links", sa.Column("screenshot_attempts", sa.Integer(), nullable=False, server_default="0"))
    op.execute("UPDATE share_links SET event_id = user_id")
    op.execute("DELETE FROM share_links WHERE event_id NOT IN (SELECT id FROM events)")
    op.alter_column("share_links", "event_id", nullable=False)
    op.create_foreign_key(
        "fk_share_links_event_id", "share_links", "events", ["event_id"], ["id"], ondelete="CASCADE"
    )
    op.create_index("ix_share_links_event_id", "share_links", ["event_id"])
    op.drop_column("share_links", "user_id")

    # upload_sessions only held IPs and user agents; guests replace it.
    op.drop_table("upload_sessions")

    op.drop_index("ix_users_event_token", table_name="users")
    op.drop_constraint("users_event_token_key", "users", type_="unique")
    for col in ("event_name", "event_type", "event_token", "qr_code_data"):
        op.drop_column("users", col)


def downgrade() -> None:
    # Restores the one-event-per-account shape using each user's oldest event.
    op.add_column("users", sa.Column("event_name", sa.String(100), nullable=True))
    op.add_column("users", sa.Column("event_type", sa.String(50), nullable=True))
    op.add_column("users", sa.Column("event_token", sa.String(64), nullable=True))
    op.add_column("users", sa.Column("qr_code_data", sa.Text(), nullable=True))
    op.execute(
        """
        UPDATE users u SET event_name = e.name, event_type = e.event_type, event_token = e.event_token
        FROM (SELECT DISTINCT ON (owner_id) * FROM events ORDER BY owner_id, created_at) e
        WHERE e.owner_id = u.id
        """
    )
    op.execute("UPDATE users SET event_name = 'My event', event_type = 'other' WHERE event_name IS NULL")
    op.alter_column("users", "event_name", nullable=False)
    op.alter_column("users", "event_type", nullable=False)
    op.create_unique_constraint("users_event_token_key", "users", ["event_token"])
    op.create_index("ix_users_event_token", "users", ["event_token"])

    op.create_table(
        "upload_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("session_token", sa.String(64), unique=True),
        sa.Column("device_info", sa.String(255)),
        sa.Column("ip_address", sa.String(45)),
        sa.Column("media_count", sa.Integer(), server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    op.add_column("share_links", sa.Column("user_id", sa.Uuid(), nullable=True))
    op.execute("UPDATE share_links s SET user_id = e.owner_id FROM events e WHERE e.id = s.event_id")
    op.alter_column("share_links", "user_id", nullable=False)
    op.create_foreign_key("share_links_user_id_fkey", "share_links", "users", ["user_id"], ["id"])
    op.drop_index("ix_share_links_event_id", table_name="share_links")
    op.drop_constraint("fk_share_links_event_id", "share_links", type_="foreignkey")
    op.drop_column("share_links", "event_id")
    op.drop_column("share_links", "allow_downloads")
    op.drop_column("share_links", "screenshot_attempts")

    op.add_column("media", sa.Column("user_id", sa.Uuid(), nullable=True))
    op.add_column("media", sa.Column("is_approved", sa.Boolean(), server_default=sa.false()))
    op.execute("UPDATE media m SET user_id = e.owner_id FROM events e WHERE e.id = m.event_id")
    op.execute("UPDATE media SET is_approved = (status = 'approved')")
    op.alter_column("media", "user_id", nullable=False)
    op.create_foreign_key("media_user_id_fkey", "media", "users", ["user_id"], ["id"])
    op.create_index("ix_media_user_id", "media", ["user_id"])
    op.drop_index("ix_media_uploaded_at", table_name="media")
    op.drop_index("ix_media_status", table_name="media")
    op.drop_index("ix_media_event_id", table_name="media")
    op.drop_constraint("fk_media_event_id", "media", type_="foreignkey")
    for col in ("event_id", "status", "width", "height", "duration"):
        op.drop_column("media", col)

    op.drop_table("events")
