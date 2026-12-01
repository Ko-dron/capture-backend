import asyncio
import json

import httpx
import pytest

from app.services import ai_filter
from app.services.ai_filter import (
    AnalysisChain,
    FilterResult,
    GeminiFilter,
    LocalFilter,
    OpenRouterFilter,
    parse_model_json,
    result_from_model,
)
from tests.conftest import make_jpeg

MODEL_REPLY = {
    "quality_score": 0.9,
    "issues": [],
    "unsafe": False,
    "tags": ["Cake", "toast", "x" * 50],
    "caption": "Friends raise a toast by the cake.",
}


def test_parse_model_json_handles_fences():
    assert parse_model_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_model_json('Sure! {"a": 2} hope that helps') == {"a": 2}


def test_result_from_model_sanitises():
    r = result_from_model({**MODEL_REPLY, "issues": ["blurry", "made_up"], "quality_score": 7}, "gemini")
    assert r.issues == ["blurry"] and r.quality_score == 1.0
    assert r.tags[0] == "cake" and len(r.tags[2]) == 30
    assert r.is_approved is False


def test_local_filter_flags_dark_image():
    r = asyncio.run(LocalFilter().analyze_image(make_jpeg(color=(5, 5, 5))))
    assert r.issues == ["too_dark"] and not r.is_approved


def _mock_transport(handler):
    real = httpx.AsyncClient

    def factory(*a, **kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(*a, **kw)

    return factory


def test_gemini_request_shape(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        seen["key"] = request.headers["x-goog-api-key"]
        body = json.loads(request.content)
        seen["parts"] = body["contents"][0]["parts"]
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps(MODEL_REPLY)}]}}]})

    monkeypatch.setattr(ai_filter.httpx, "AsyncClient", _mock_transport(handler))
    r = asyncio.run(GeminiFilter("k123", "gemini-2.5-flash").analyze_image(make_jpeg()))
    assert "models/gemini-2.5-flash:generateContent" in seen["url"]
    assert seen["key"] == "k123"
    assert seen["parts"][0]["inline_data"]["mime_type"] == "image/jpeg"
    assert r.caption == MODEL_REPLY["caption"] and r.provider == "gemini"


def test_openrouter_request_shape(monkeypatch):
    seen = {}

    def handler(request):
        seen["auth"] = request.headers["authorization"]
        body = json.loads(request.content)
        seen["model"] = body["model"]
        seen["image"] = body["messages"][0]["content"][1]["image_url"]["url"][:23]
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({**MODEL_REPLY, "unsafe": True})}}]})

    monkeypatch.setattr(ai_filter.httpx, "AsyncClient", _mock_transport(handler))
    r = asyncio.run(OpenRouterFilter("or-key", "google/gemini-2.5-flash").analyze_image(make_jpeg()))
    assert seen == {"auth": "Bearer or-key", "model": "google/gemini-2.5-flash", "image": "data:image/jpeg;base64,"}
    assert r.unsafe is True


class _Boom(ai_filter.MediaFilter):
    name = "boom"

    async def analyze_image(self, b):
        raise RuntimeError("down")


class _Fixed(ai_filter.MediaFilter):
    name = "fixed"

    def __init__(self, result):
        self.result = result

    async def analyze_image(self, b):
        return self.result


def test_chain_falls_back_to_next_provider():
    good = result_from_model(MODEL_REPLY, "openrouter")
    r = asyncio.run(AnalysisChain([_Boom(), _Fixed(good)]).analyze_image(make_jpeg()))
    assert r.provider == "openrouter" and r.tags[0] == "cake"


def test_chain_with_no_providers_is_local_only():
    r = asyncio.run(AnalysisChain([]).analyze_image(make_jpeg()))
    assert r.provider == "local"


def test_providers_from_settings(monkeypatch):
    from app.config import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "AI_PROVIDER", "gemini,openrouter")
    monkeypatch.setattr(s, "GEMINI_API_KEY", "")
    monkeypatch.setattr(s, "OPENROUTER_API_KEY", "x")
    assert [p.name for p in ai_filter.configured_providers()] == ["openrouter"]


def test_unsafe_upload_is_held_for_review(client, host, event, monkeypatch):
    unsafe = FilterResult(False, 0.8, None, unsafe=True, tags=["party"], caption="A party.", provider="gemini")
    monkeypatch.setattr("app.services.pipeline.get_media_filter", lambda: _Fixed(unsafe))
    client.patch(f"/api/events/{event['id']}", json={"settings": {"require_approval": False}}, headers=host)
    r = client.post(f"/api/guest/{event['event_token']}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")})
    assert r.json()["status"] == "approved"  # instant response...
    m = client.get(f"/api/events/{event['id']}/media", headers=host).json()["media"][0]
    assert m["status"] == "pending"  # ...then pulled back by the background check
    assert m["ai"]["flags"] == ["unsafe"] and m["ai"]["tags"] == ["party"] and m["ai"]["checked"]

    flagged = client.get(f"/api/events/{event['id']}/media", params={"flagged": True}, headers=host).json()
    assert flagged["total"] == 1
    tagged = client.get(f"/api/events/{event['id']}/media", params={"tag": "party"}, headers=host).json()
    assert tagged["total"] == 1


def test_ai_assist_off_skips_analysis(client, host, event, monkeypatch):
    called = []
    monkeypatch.setattr("app.services.pipeline.get_media_filter", lambda: called.append(1))
    client.patch(f"/api/events/{event['id']}", json={"settings": {"ai_assist": False}}, headers=host)
    client.post(f"/api/guest/{event['event_token']}/upload", files={"file": ("a.jpg", make_jpeg(), "image/jpeg")})
    assert called == []
