from tests.conftest import make_jpeg


def _set_plan(username_headers, client, plan):
    import asyncio

    from sqlalchemy import update

    from app.database import async_session
    from app.models.user import User

    me = client.get("/api/auth/me", headers=username_headers).json()

    async def go():
        async with async_session() as db:
            await db.execute(update(User).where(User.username == me["username"]).values(plan=plan))
            await db.commit()

    asyncio.run(go())


def test_host_bulk_upload_is_approved(client, host, event):
    r = client.post(
        f"/api/events/{event['id']}/media/upload",
        files={"file": ("a.jpg", make_jpeg(), "image/jpeg")},
        data={"source": "host"},
        headers=host,
    )
    assert r.status_code == 201, r.text
    m = r.json()
    assert m["status"] == "approved" and m["source"] == "host" and m["guest"] is None
    act = client.get(f"/api/events/{event['id']}/activity", headers=host).json()
    assert act[0]["kind"] == "bulk_upload"


def test_host_upload_as_photographer(client, host, event):
    r = client.post(
        f"/api/events/{event['id']}/media/upload",
        files={"file": ("a.jpg", make_jpeg(), "image/jpeg")},
        data={"source": "photographer", "photographer_name": "Studio Lumen"},
        headers=host,
    )
    assert r.json()["photographer_name"] == "Studio Lumen"
    listing = client.get(f"/api/events/{event['id']}/media?source=photographer", headers=host).json()
    assert listing["total"] == 1


def test_photographer_link_needs_plan(client, host, event):
    r = client.post(f"/api/events/{event['id']}/photographer-link", headers=host)
    assert r.status_code == 402 and r.json()["detail"] == "plan_limit:photographer_link"


def test_photographer_link_flow(client, host, event):
    _set_plan(host, client, "plus")
    link = client.post(f"/api/events/{event['id']}/photographer-link", headers=host).json()
    assert link["url"] == f"https://ora.test/p/{link['token']}"
    info = client.get(f"/api/photographer/{link['token']}").json()
    assert info["event_name"] == "Ada & Sam"
    r = client.post(
        f"/api/photographer/{link['token']}/upload",
        files={"file": ("a.jpg", make_jpeg(), "image/jpeg")},
        data={"photographer_name": "Jo"},
    )
    assert r.json()["status"] == "approved"
    m = client.get(f"/api/events/{event['id']}/media", headers=host).json()["media"][0]
    assert m["source"] == "photographer" and m["photographer_name"] == "Jo"

    # Upload-only: the token gives no gallery access anywhere.
    assert client.get(f"/api/share/{link['token']}").status_code == 404

    assert client.delete(f"/api/events/{event['id']}/photographer-link", headers=host).status_code == 204
    assert client.get(f"/api/photographer/{link['token']}").status_code == 404


def test_event_quota_on_free_plan(client, host):
    for i in range(3):
        assert client.post("/api/events", json={"name": f"E{i}"}, headers=host).status_code == 201
    r = client.post("/api/events", json={"name": "one too many"}, headers=host)
    assert r.status_code == 402 and r.json()["detail"] == "plan_limit:events"
    me = client.get("/api/auth/me", headers=host).json()
    assert me["plan"]["name"] == "free" and me["usage"]["events"] == 3


def test_media_quota(client, host, event, monkeypatch):
    from app.services import plans

    monkeypatch.setitem(plans.PLANS, "free", plans.Plan("free", 3, 1, False, False, True, 168))
    tok = event["event_token"]
    ok = client.post(f"/api/guest/{tok}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")})
    assert ok.status_code == 200
    r = client.post(f"/api/guest/{tok}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")})
    assert r.status_code == 402 and r.json()["detail"] == "plan_limit:media"


def test_share_hours_capped_by_plan(client, host, event):
    r = client.post(f"/api/events/{event['id']}/share", json={"hours": 24 * 20}, headers=host)
    assert r.status_code == 402
