import uuid
from datetime import datetime, timedelta, timezone

from tests.conftest import make_jpeg, make_mp4


def _upload(client, token, guest_token=None, client_id=None, origin="camera", data=None, name="a.jpg", mime="image/jpeg"):
    headers = {"X-Guest-Token": guest_token} if guest_token else {}
    form = {"origin": origin}
    if client_id:
        form["client_id"] = client_id
    return client.post(
        f"/api/guest/{token}/upload",
        files={"file": (name, data or make_jpeg(), mime)},
        data=form,
        headers=headers,
    )


def test_guest_info_join_and_named_upload(client, host, event):
    tok = event["event_token"]
    info = client.get(f"/api/guest/{tok}").json()
    assert info["event_name"] == "Ada & Sam"
    assert info["settings"]["require_approval"] is True
    assert info["host_name"].startswith("host_")

    j = client.post(f"/api/guest/{tok}/join", json={"name": "  Auntie   May "}).json()
    assert j["name"] == "Auntie May" and j["shots_left"] is None

    r = _upload(client, tok, j["guest_token"], origin="roll")
    assert r.status_code == 200, r.text
    media = client.get(f"/api/events/{event['id']}/media", headers=host).json()["media"]
    assert media[0]["guest"] == {"id": j["guest_id"], "name": "Auntie May"}
    assert media[0]["origin"] == "roll" and media[0]["source"] == "guest"

    guests = client.get(f"/api/events/{event['id']}/guests", headers=host).json()
    assert guests[0]["name"] == "Auntie May" and guests[0]["uploads"] == 1

    act = client.get(f"/api/events/{event['id']}/activity", headers=host).json()
    assert act[0]["kind"] == "guest_upload" and act[0]["actor"] == "Auntie May"


def test_join_without_name_and_rename(client, event):
    tok = event["event_token"]
    j = client.post(f"/api/guest/{tok}/join", json={}).json()
    assert j["name"] is None
    r = client.patch(f"/api/guest/{tok}/me", json={"name": "Leo"}, headers={"X-Guest-Token": j["guest_token"]})
    assert r.json()["name"] == "Leo"


def test_bad_guest_token_rejected(client, event):
    r = _upload(client, event["event_token"], guest_token="nope")
    assert r.status_code == 401


def test_offline_retry_is_idempotent(client, host, event, fake_cloudinary):
    tok = event["event_token"]
    g = client.post(f"/api/guest/{tok}/join", json={"name": "Kim"}).json()["guest_token"]
    cid = str(uuid.uuid4())
    first = _upload(client, tok, g, client_id=cid).json()
    again = _upload(client, tok, g, client_id=cid).json()
    assert again["media_id"] == first["media_id"]
    assert again["duplicate"] is True
    assert client.get(f"/api/events/{event['id']}", headers=host).json()["stats"]["photos"] == 1
    assert len(fake_cloudinary.uploads) == 1
    act = client.get(f"/api/events/{event['id']}/activity", headers=host).json()
    assert act[0]["count"] == 1


def test_retry_after_event_closed_still_succeeds(client, host, event):
    tok = event["event_token"]
    cid = str(uuid.uuid4())
    first = _upload(client, tok, client_id=cid).json()
    client.post(f"/api/events/{event['id']}/close", headers=host)
    again = _upload(client, tok, client_id=cid)
    assert again.status_code == 200 and again.json()["media_id"] == first["media_id"]
    assert _upload(client, tok, client_id=str(uuid.uuid4())).status_code == 403


def test_invalid_client_id(client, event):
    assert _upload(client, event["event_token"], client_id="bad id!").status_code == 422


def test_video_upload(client, host, event):
    r = _upload(client, event["event_token"], data=make_mp4(), name="v.mp4", mime="video/mp4")
    assert r.status_code == 200, r.text
    m = client.get(f"/api/events/{event['id']}/media?media_type=video", headers=host).json()["media"][0]
    assert m["duration"] == 3.5


def test_disposable_mode_shot_limit_and_reveal(client, host, event):
    reveal = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    r = client.patch(
        f"/api/events/{event['id']}",
        json={"settings": {"disposable_mode": True, "shot_limit": 2, "reveal_at": reveal}},
        headers=host,
    )
    assert r.json()["settings"]["shot_limit"] == 2
    tok = event["event_token"]

    assert _upload(client, tok).status_code == 401  # needs a guest token to count shots
    j = client.post(f"/api/guest/{tok}/join", json={"name": "Ana"}).json()
    assert j["shots_left"] == 2
    assert _upload(client, tok, j["guest_token"]).json()["shots_left"] == 1
    assert _upload(client, tok, j["guest_token"]).json()["shots_left"] == 0
    r = _upload(client, tok, j["guest_token"])
    assert r.status_code == 409 and r.json()["detail"] == "shot_limit"

    mine = client.get(f"/api/guest/{tok}/mine", headers={"X-Guest-Token": j["guest_token"]}).json()
    assert mine["shots_left"] == 0
    assert len(mine["media"]) == 2
    assert all(m["developed"] is False and m["thumbnail_url"] is None for m in mine["media"])

    # Host always sees them.
    assert client.get(f"/api/events/{event['id']}", headers=host).json()["stats"]["photos"] == 2

    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    client.patch(f"/api/events/{event['id']}", json={"settings": {"reveal_at": past}}, headers=host)
    mine = client.get(f"/api/guest/{tok}/mine", headers={"X-Guest-Token": j["guest_token"]}).json()
    assert all(m["developed"] and m["thumbnail_url"] for m in mine["media"])

    # Clearing the limit
    r = client.patch(f"/api/events/{event['id']}", json={"settings": {"shot_limit": None}}, headers=host)
    assert r.json()["settings"]["shot_limit"] is None


def test_legacy_guest_routes(client, event):
    tok = event["event_token"]
    assert client.get(f"/api/media/validate/{tok}").json()["event_name"] == "Ada & Sam"
    r = client.post(f"/api/media/upload/{tok}", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")})
    assert r.status_code == 200, r.text
