import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.activity import Activity

MERGE_WINDOW = timedelta(minutes=10)


async def log_activity(db: AsyncSession, event_id: uuid.UUID, kind: str, actor: str | None, n: int = 1) -> None:
    """Record activity, folding repeats by the same actor within 10 minutes into one row."""
    now = datetime.now(timezone.utc)
    last = (
        await db.execute(
            select(Activity)
            .where(Activity.event_id == event_id, Activity.kind == kind, Activity.at >= now - MERGE_WINDOW)
            .where(Activity.actor.is_(None) if actor is None else Activity.actor == actor)
            .order_by(Activity.at.desc())
            .limit(1)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if last is not None:
        last.count += n
        last.at = now
    else:
        db.add(Activity(event_id=event_id, kind=kind, actor=actor, count=n, at=now))
