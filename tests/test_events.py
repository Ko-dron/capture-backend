from tests.conftest import make_jpeg


def test_register_without_event_then_create_many(client, host):
    assert client.get("/api/events", headers=host).json() == []
    for name in ("Wedding", "Birthday"):
        r = client.post("/api/events", json={"name": name, "event_type": "birthday"}, headers=host)
        assert r.status_code == 201
    events = client.get("/api/events", headers=host).json()
    assert [e["name"] for e in events] == ["Birthday", "Wedding"]
    e = events[0]
    assert e["status"] == "live"
    assert e["upload_url"] == f"https://ora.test/e/{e['event_token']}"
    assert e["settings"]["require_approval"] is True
    assert e["stats"]["photos"] == 0


def test_legacy_register_creates_first_event(client):
    r = client.post(
        "/api/auth/register",
        json={"username": "legacy_host", "password": "Passw0rd!", "event_name": "Old flow", "event_type": "wedding"},
    )
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    events = client.get("/api/events", headers=h).json()
    assert [(e["name"], e["event_type"]) for e in events] == [("Old flow", "wedding")]
    me = client.get("/api/auth/me", headers=h).json()
    assert me["username"] == "legacy_host"


def test_events_are_private_to_owner(client, host, event):
    r = client.post("/api/auth/register", json={"username": "intruder", "password": "Passw0rd!"})
    other = {"Authorization": f"Bearer {r.json()['access_token']}"}
    assert client.get(f"/api/events/{event['id']}", headers=other).status_code == 404
    assert client.get(f"/api/events/{event['id']}/media", headers=other).status_code == 404
    assert client.delete(f"/api/events/{event['id']}", headers=other).status_code == 404
    assert client.get(f"/api/events/{event['id']}", headers=host).status_code == 200


def test_patch_close_and_delete(client, host, event):
    eid = event["id"]
    r = client.patch(
        f"/api/events/{eid}", json={"name": "Renamed", "settings": {"require_approval": False}}, headers=host
    )
    assert r.json()["name"] == "Renamed"
    assert r.json()["settings"]["require_approval"] is False
    r = client.post(f"/api/events/{eid}/close", headers=host)
    assert r.json()["status"] == "ended"
    up = client.post(
        f"/api/guest/{event['event_token']}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")}
    )
    assert up.status_code == 403
    assert client.delete(f"/api/events/{eid}", headers=host).status_code == 204
    assert client.get(f"/api/events/{eid}", headers=host).status_code == 404


def test_rotate_token_kills_old_link(client, host, event):
    old = event["event_token"]
    new = client.post(f"/api/events/{event['id']}/rotate-token", headers=host).json()["event_token"]
    assert new != old
    assert client.get(f"/api/guest/{old}").status_code == 404
    assert client.get(f"/api/guest/{new}").status_code == 200


def test_media_scoped_per_event_and_bulk(client, host, event, fake_cloudinary):
    other = client.post("/api/events", json={"name": "Other"}, headers=host).json()
    for ev in (event, event, other):
        r = client.post(
            f"/api/guest/{ev['event_token']}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")}
        )
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "pending"

    listing = client.get(f"/api/events/{event['id']}/media?status=pending", headers=host).json()
    assert listing["total"] == 2
    ids = [m["id"] for m in listing["media"]]
    m = listing["media"][0]
    assert m["url"].startswith("https://res.cloudinary.test/ora/")
    assert m["width"] == 64

    r = client.post(f"/api/events/{event['id']}/media/bulk", json={"ids": ids, "action": "approve"}, headers=host)
    assert r.json() == {"updated": 2}
    ev = client.get(f"/api/events/{event['id']}", headers=host).json()
    assert ev["stats"]["approved"] == 2 and ev["stats"]["pending"] == 0
    assert len(ev["cover_urls"]) == 2

    # Bulk actions can't reach another event's media.
    other_ids = [m["id"] for m in client.get(f"/api/events/{other['id']}/media", headers=host).json()["media"]]
    r = client.post(f"/api/events/{event['id']}/media/bulk", json={"ids": other_ids, "action": "delete"}, headers=host)
    assert r.json() == {"updated": 0}

    r = client.post(f"/api/events/{event['id']}/media/bulk", json={"ids": ids[:1], "action": "delete"}, headers=host)
    assert r.json() == {"updated": 1}
    assert len(fake_cloudinary.deleted) == 1


def test_qr_png(client, host, event):
    r = client.get(f"/api/events/{event['id']}/qr.png", headers=host)
    assert r.status_code == 200
    assert r.content[:4] == b"\x89PNG"
