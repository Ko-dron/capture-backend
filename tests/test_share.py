from tests.conftest import make_jpeg


def _approved_upload(client, host, event):
    client.patch(f"/api/events/{event['id']}", json={"settings": {"require_approval": False}}, headers=host)
    r = client.post(f"/api/guest/{event['event_token']}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")})
    assert r.json()["status"] == "approved"


def test_share_link_lifecycle(client, host, event):
    _approved_upload(client, host, event)
    r = client.post(f"/api/events/{event['id']}/share", json={"hours": 48, "allow_downloads": True}, headers=host)
    assert r.status_code == 201
    link = r.json()
    assert link["url"] == f"https://ora.test/share/{link['token']}"

    g = client.get(f"/api/share/{link['token']}").json()
    assert g["event_name"] == "Ada & Sam"
    assert g["total"] == 1 and g["allow_downloads"] is True
    assert 47 * 3600 < g["time_remaining"] <= 48 * 3600

    assert client.post(f"/api/share/{link['token']}/screenshot-detected").status_code == 204
    links = client.get(f"/api/events/{event['id']}/share", headers=host).json()
    assert links[0]["view_count"] == 1

    assert client.delete(f"/api/share/links/{link['id']}", headers=host).status_code == 204
    assert client.get(f"/api/share/{link['token']}").status_code == 410


def test_debug_endpoint_is_gone(client):
    assert client.get("/api/debug/db").status_code == 404
