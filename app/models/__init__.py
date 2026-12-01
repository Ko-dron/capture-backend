from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def import_all_models() -> None:
    """Import every model module so Base.metadata knows all tables."""
    from app.models import user, event, media, share_link  # noqa: F401
