"""Tests run against a real Postgres (the app uses Postgres-only features).

Set TEST_DATABASE_URL, e.g.
    postgresql+asyncpg://postgres:postgres@localhost:5432/ora_test
The schema is built with `alembic upgrade head`, so migrations are tested too.
"""
import asyncio
import io
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEST_DB = os.environ.get(
    "TEST_DATABASE_URL", "postgresql+asyncpg://postgres:postgres@localhost:5432/ora_test"
)
os.environ["DATABASE_URL"] = TEST_DB
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["DB_NULLPOOL"] = "true"
os.environ["BACKGROUND_JOBS"] = "false"
os.environ["SECRET_KEY"] = "test-secret"
os.environ["FRONTEND_URL"] = "https://ora.test"
os.environ.setdefault("AI_PROVIDER", "none")

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402
from sqlalchemy import text  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from sqlalchemy.pool import NullPool  # noqa: E402

from app.services import cloudinary_service  # noqa: E402


async def _reset_schema():
    engine = create_async_engine(TEST_DB, poolclass=NullPool)
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    await engine.dispose()


async def _truncate():
    engine = create_async_engine(TEST_DB, poolclass=NullPool)
    async with engine.begin() as conn:
        tables = (
            await conn.execute(
                text("SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'")
            )
        ).scalars().all()
        if tables:
            await conn.execute(text("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " CASCADE"))
    await engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def database():
    asyncio.run(_reset_schema())
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT,
        check=True,
        env={**os.environ},
        capture_output=True,
    )
    yield


@pytest.fixture(autouse=True)
def clean_tables():
    asyncio.run(_truncate())
    yield


class FakeCloudinary:
    def __init__(self):
        self.uploads: dict[str, bytes] = {}
        self.deleted: list[str] = []

    async def upload(self, data, folder, public_id, kind):
        pid = f"{folder}/{public_id}"
        self.uploads[pid] = data
        ext = "jpg" if kind == "image" else "mp4"
        return cloudinary_service.UploadResult(
            cloudinary_url=f"https://res.cloudinary.test/{pid}.{ext}",
            cloudinary_public_id=pid,
            thumbnail_url=f"https://res.cloudinary.test/thumb/{pid}.jpg",
            width=64,
            height=48,
            duration=3.5 if kind == "video" else None,
        )


@pytest.fixture(autouse=True)
def fake_cloudinary(monkeypatch):
    fake = FakeCloudinary()

    async def up_img(data, folder, public_id):
        return await fake.upload(data, folder, public_id, "image")

    async def up_vid(data, folder, public_id):
        return await fake.upload(data, folder, public_id, "video")

    async def delete(public_id, resource_type="image"):
        fake.deleted.append(public_id)
        return True

    monkeypatch.setattr(cloudinary_service, "upload_image", up_img)
    monkeypatch.setattr(cloudinary_service, "upload_video", up_vid)
    monkeypatch.setattr(cloudinary_service, "delete_media", delete)
    return fake


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app, base_url="https://testserver") as c:
        yield c


def make_jpeg(color=(200, 120, 90), size=(64, 48)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def make_mp4() -> bytes:
    return b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64


@pytest.fixture
def jpeg():
    return make_jpeg


@pytest.fixture
def host(client):
    """Register a host and return (client, auth headers)."""
    name = "host_" + uuid.uuid4().hex[:8]
    r = client.post("/api/auth/register", json={"username": name, "password": "Passw0rd!"})
    assert r.status_code == 200, r.text
    headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    return headers


@pytest.fixture
def event(client, host):
    r = client.post("/api/events", json={"name": "Ada & Sam", "event_type": "wedding"}, headers=host)
    assert r.status_code == 201, r.text
    return r.json()
