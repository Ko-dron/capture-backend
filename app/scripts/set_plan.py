"""Set a host's plan: python -m app.scripts.set_plan <username> <free|plus|pro>"""
import asyncio
import sys

from sqlalchemy import select

from app.database import async_session
from app.models import import_all_models
from app.models.user import User
from app.services.plans import PLANS


async def main(username: str, plan: str) -> None:
    if plan not in PLANS:
        sys.exit(f"Unknown plan {plan!r}. Choose one of: {', '.join(PLANS)}")
    import_all_models()
    async with async_session() as db:
        user = (await db.execute(select(User).where(User.username == username))).scalar_one_or_none()
        if user is None:
            sys.exit(f"No user named {username!r}")
        user.plan = plan
        await db.commit()
    print(f"{username} is now on the {plan} plan")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1], sys.argv[2]))
