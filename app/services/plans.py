"""Plans and limits.

There is no billing yet: a user's plan is set by an admin with
`python -m app.scripts.set_plan <username> <plan>`. The numbers below are
starting points and live in one place so they are easy to change.
"""
from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.event import Event
from app.models.media import Media
from app.models.user import User


@dataclass(frozen=True)
class Plan:
    name: str
    max_events: int | None          # events the account can have at once (None = unlimited)
    max_media_per_event: int | None
    photographer_link: bool
    face_search: bool
    ai_assist: bool
    share_link_max_hours: int


PLANS: dict[str, Plan] = {
    "free": Plan("free", 3, 300, False, False, True, 24 * 7),
    "plus": Plan("plus", 20, 3000, True, True, True, 24 * 30),
    "pro": Plan("pro", None, 20000, True, True, True, 24 * 30),
}


def plan_for(user: User) -> Plan:
    return PLANS.get(user.plan or "free", PLANS["free"])


def plan_limit_error(feature: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail=f"plan_limit:{feature}")


async def check_event_quota(db: AsyncSession, user: User) -> None:
    plan = plan_for(user)
    if plan.max_events is None:
        return
    n = (await db.execute(select(func.count()).select_from(Event).where(Event.owner_id == user.id))).scalar_one()
    if n >= plan.max_events:
        raise plan_limit_error("events")


async def check_media_quota(db: AsyncSession, event: Event) -> None:
    owner = event.owner if "owner" in event.__dict__ else await db.get(User, event.owner_id)
    plan = plan_for(owner)
    if plan.max_media_per_event is None:
        return
    n = (await db.execute(select(func.count()).select_from(Media).where(Media.event_id == event.id))).scalar_one()
    if n >= plan.max_media_per_event:
        raise plan_limit_error("media")


def require_feature(user: User, feature: str) -> None:
    if not getattr(plan_for(user), feature):
        raise plan_limit_error(feature)


def plan_out(plan: Plan) -> dict:
    return {
        "name": plan.name,
        "max_events": plan.max_events,
        "max_media_per_event": plan.max_media_per_event,
        "photographer_link": plan.photographer_link,
        "face_search": plan.face_search,
        "ai_assist": plan.ai_assist,
        "share_link_max_hours": plan.share_link_max_hours,
    }
