import io
import zipfile
from datetime import datetime, timedelta, timezone

import httpx

from tests.conftest import make_jpeg


def _approve_all(client, host, event):
    client.patch(f"/api/events/{event['id']}", json={"settings": {"require_approval": False}}, headers=host)


def test_wall_polling(client, host, event):
    _approve_all(client, host, event)
    tok = event["event_token"]
    for _ in range(2):
        client.post(f"/api/guest/{tok}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")})
    wall = client.get(f"/api/events/{event['id']}/wall", headers=host).json()
    assert wall["total_approved"] == 2 and len(wall["media"]) == 2
    assert wall["upload_url"].endswith(tok)
    assert "ai" not in wall["media"][0] or wall["media"][0]["ai"] is None

    newest = wall["media"][0]["uploaded_at"]
    assert client.get(f"/api/events/{event['id']}/wall", params={"since": newest}, headers=host).json()["media"] == []
    client.post(f"/api/guest/{tok}/upload", files={"file": ("b.jpg", make_jpeg(), "image/jpeg")})
    new = client.get(f"/api/events/{event['id']}/wall", params={"since": newest}, headers=host).json()
    assert len(new["media"]) == 1 and new["total_approved"] == 3


def test_wall_excludes_pending(client, host, event):
    client.post(f"/api/guest/{event['event_token']}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")})
    assert client.get(f"/api/events/{event['id']}/wall", headers=host).json()["media"] == []


def test_zip_download(client, host, event, monkeypatch):
    from app.services import zip_export

    _approve_all(client, host, event)
    tok = event["event_token"]
    g = client.post(f"/api/guest/{tok}/join", json={"name": "May"}).json()["guest_token"]
    for _ in range(3):
        client.post(
            f"/api/guest/{tok}/upload",
            files={"file": ("a.jpg", make_jpeg(), "image/jpeg")},
            headers={"X-Guest-Token": g},
        )

    async def fake_fetch(_client, url):
        return b"JPEGDATA:" + url.encode()

    monkeypatch.setattr(zip_export, "_fetch", fake_fetch)
    r = client.get(f"/api/events/{event['id']}/media/download.zip", headers=host)
    assert r.status_code == 200
    assert r.headers["content-disposition"] == 'attachment; filename="ada-sam.zip"'
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = zf.namelist()
    assert names == ["photos/0001-may.jpg", "photos/0002-may.jpg", "photos/0003-may.jpg"]
    assert zf.read(names[0]).startswith(b"JPEGDATA:")

    ids = [m["id"] for m in client.get(f"/api/events/{event['id']}/media", headers=host).json()["media"]][:1]
    r = client.get(f"/api/events/{event['id']}/media/download.zip", params={"ids": ",".join(ids)}, headers=host)
    assert len(zipfile.ZipFile(io.BytesIO(r.content)).namelist()) == 1


def test_zip_is_host_only(client, host, event):
    assert client.get(f"/api/events/{event['id']}/media/download.zip").status_code in (401, 403)
    assert client.get(f"/api/events/{event['id']}/media/download.zip", headers=host).status_code == 404
