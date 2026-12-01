from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def import_all_models() -> None:
    """Import every model module so Base.metadata knows all tables."""
    from app.models import activity, event, face, guest, media, share_link, user  # noqa: F401
