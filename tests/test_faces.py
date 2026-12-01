import asyncio
import math
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, update

from app.database import async_session
from app.face.detector import DetectedFace
from app.models.face import FaceEmbedding
from app.models.media import Media
from app.models.user import User
from tests.conftest import make_jpeg


def _unit(seed: int) -> list[float]:
    v = [math.sin(seed * (i + 1)) for i in range(512)]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def _run(coro):
    return asyncio.run(coro)


async def _set_plan(username, plan):
    async with async_session() as db:
        await db.execute(update(User).where(User.username == username).values(plan=plan))
        await db.commit()


@pytest.fixture
def face_on(monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "FACE_SERVICE_URL", "http://face.internal")
    monkeypatch.setattr(get_settings(), "FACE_SERVICE_SECRET", "s3cret")


def _enable(client, host, event):
    me = client.get("/api/auth/me", headers=host).json()
    _run(_set_plan(me["username"], "plus"))
    r = client.patch(
        f"/api/events/{event['id']}",
        json={"settings": {"face_search": True, "require_approval": False}},
        headers=host,
    )
    assert r.status_code == 200, r.text
    assert r.json()["settings"]["face_search"] is True


def test_find_me_501_when_not_configured(client, host, event):
    link = client.post(f"/api/events/{event['id']}/share", headers=host).json()
    r = client.post(f"/api/share/{link['token']}/find-me", files={"selfie": ("s.jpg", make_jpeg(), "image/jpeg")})
    assert r.status_code == 501


def test_face_search_needs_plan(client, host, event, face_on):
    r = client.patch(f"/api/events/{event['id']}", json={"settings": {"face_search": True}}, headers=host)
    assert r.status_code == 402


def test_index_and_find_me_end_to_end(client, host, event, face_on, monkeypatch):
    from app.face import worker
    from app.services import faces

    _enable(client, host, event)
    tok = event["event_token"]
    for _ in range(3):
        client.post(f"/api/guest/{tok}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")})

    # The worker indexes: photo 1 has "me", photo 2 has someone else, photo 3 has both.
    plan = iter([[_unit(1)], [_unit(2)], [_unit(2), _unit(1)]])

    async def detect(_bytes):
        return [DetectedFace(embedding=e, bbox=[0, 0, 100, 100], det_score=0.9) for e in next(plan)]

    async def fetch(url):
        assert "/upload/c_limit,w_1600/" in url or "cloudinary.test" in url
        return b"img"

    async def index():
        async with async_session() as db:
            return await worker.index_batch(db, fetch=fetch, detect=detect)

    assert _run(index()) == 3
    assert _run(index()) == 0

    seen = {}

    async def fake_embed(image):
        seen["bytes"] = len(image)
        return _unit(1)

    monkeypatch.setattr("app.routers.faces.embed_selfie", fake_embed)
    link = client.post(f"/api/events/{event['id']}/share", headers=host).json()
    url = f"/api/share/{link['token']}/find-me"
    files = {"selfie": ("s.jpg", make_jpeg(), "image/jpeg")}

    assert client.post(url, files=files).status_code == 422  # consent required
    r = client.post(url, files=files, data={"consent": "true"})
    assert r.status_code == 200, r.text
    assert r.json()["matched"] == 2
    assert seen["bytes"] > 0

    # Hidden photos never come back.
    mid = r.json()["media"][0]["id"]
    client.post(f"/api/events/{event['id']}/media/bulk", json={"ids": [mid], "action": "hide"}, headers=host)
    assert client.post(url, files=files, data={"consent": "true"}).json()["matched"] == 1

    # Closing the event deletes all face data.
    client.post(f"/api/events/{event['id']}/close", headers=host)

    async def count():
        async with async_session() as db:
            n = (await db.execute(select(func.count()).select_from(FaceEmbedding))).scalar_one()
            pending = (await db.execute(select(func.count()).select_from(Media).where(Media.face_status.is_not(None)))).scalar_one()
            return n, pending

    assert _run(count()) == (0, 0)


def test_turning_face_search_off_deletes_data(client, host, event, face_on):
    from app.face import worker

    _enable(client, host, event)
    client.post(f"/api/guest/{event['event_token']}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")})

    async def detect(_b):
        return [DetectedFace(embedding=_unit(3), bbox=[0, 0, 50, 50], det_score=0.9)]

    async def fetch(_u):
        return b"x"

    async def index_and_count():
        async with async_session() as db:
            await worker.index_batch(db, fetch=fetch, detect=detect)
        async with async_session() as db:
            return (await db.execute(select(func.count()).select_from(FaceEmbedding))).scalar_one()

    assert _run(index_and_count()) == 1
    client.patch(f"/api/events/{event['id']}", json={"settings": {"face_search": False}}, headers=host)

    async def count():
        async with async_session() as db:
            return (await db.execute(select(func.count()).select_from(FaceEmbedding))).scalar_one()

    assert _run(count()) == 0


def test_sweeper_purges_events_that_ended_on_schedule(client, host, event, face_on):
    from app.services.faces import purge_ended_events

    _enable(client, host, event)
    # ends_at set in the past directly (as if the scheduled end time passed)
    async def end_and_sweep():
        from app.models.event import Event

        async with async_session() as db:
            await db.execute(
                update(Event)
                .where(Event.id == uuid.UUID(event["id"]))
                .values(ends_at=datetime.now(timezone.utc) - timedelta(minutes=1))
            )
            await db.commit()
        async with async_session() as db:
            n = await purge_ended_events(db)
            await db.commit()
        async with async_session() as db:
            again = await purge_ended_events(db)
        return n, again

    assert _run(end_and_sweep()) == (1, 0)


def test_worker_embed_endpoint_auth(monkeypatch):
    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.face import worker

    monkeypatch.setenv("FACE_INDEXER", "0")
    monkeypatch.setattr(get_settings(), "FACE_SERVICE_SECRET", "s3cret")
    monkeypatch.setattr(
        worker.detector, "detect", lambda b: [DetectedFace(embedding=[0.1] * 512, bbox=[0, 0, 9, 9], det_score=0.99)]
    )
    with TestClient(worker.app) as c:
        assert c.post("/embed", content=b"x", headers={"X-Face-Secret": "wrong"}).status_code == 401
        r = c.post("/embed", content=b"x", headers={"X-Face-Secret": "s3cret"})
        assert r.status_code == 200 and len(r.json()["faces"][0]["embedding"]) == 512
