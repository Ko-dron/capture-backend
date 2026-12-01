"""Media analysis: quality checks, moderation hints, tags and captions.

Order of work for every upload:
  1. LocalFilter (OpenCV, free, runs on our server): blur, too dark, too bright.
  2. A vision model, if one is configured (AI_PROVIDER): Gemini and/or
     OpenRouter, tried in order until one answers. It adds a quality opinion,
     an "unsafe" moderation hint, short tags and a caption.

Privacy rules:
  * Faces are never sent anywhere for recognition. The prompt asks the model
    not to identify people, and Find my photos runs locally (app/face).
  * Every failure "fails open": the upload is kept and the host decides.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import tempfile
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)

ISSUES = ("blurry", "too_dark", "too_bright", "obstructed", "accidental")


@dataclass
class FilterResult:
    is_approved: bool
    quality_score: float  # 0.0 to 1.0
    rejection_reason: str | None  # first issue found, or None
    issues: list[str] = field(default_factory=list)
    unsafe: bool = False
    tags: list[str] = field(default_factory=list)
    caption: str | None = None
    provider: str = "local"


def _ok(provider: str = "local") -> FilterResult:
    return FilterResult(is_approved=True, quality_score=0.5, rejection_reason=None, provider=provider)


class MediaFilter(ABC):
    name = "base"

    @abstractmethod
    async def analyze_image(self, image_bytes: bytes) -> FilterResult: ...

    async def analyze_video(self, video_bytes: bytes) -> FilterResult:
        frame = await asyncio.to_thread(_extract_video_frame, video_bytes, 1.0)
        if frame is None:
            logger.info("Could not extract a video frame; skipping analysis")
            return _ok(self.name)
        return await self.analyze_image(frame)


def _extract_video_frame(video_bytes: bytes, timestamp_sec: float = 1.0) -> bytes | None:
    import cv2

    path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
            tmp.write(video_bytes)
            path = tmp.name
        cap = cv2.VideoCapture(path)
        if not cap.isOpened():
            return None
        fps = cap.get(cv2.CAP_PROP_FPS) or 30
        frame_no = int(timestamp_sec * fps)
        if frame_no >= int(cap.get(cv2.CAP_PROP_FRAME_COUNT)):
            frame_no = 0
        cap.set(cv2.CAP_PROP_POS_FRAMES, frame_no)
        ok, frame = cap.read()
        cap.release()
        if not ok or frame is None:
            return None
        ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])
        return buf.tobytes() if ok else None
    except Exception as e:  # pragma: no cover - depends on codecs
        logger.warning("Video frame extraction failed: %s", e)
        return None
    finally:
        if path:
            try:
                os.unlink(path)
            except OSError:
                pass


# =============================================================================
# Local OpenCV checks (always first)
# =============================================================================


class LocalFilter(MediaFilter):
    name = "local"
    BLUR_THRESHOLD = 100
    DARK_THRESHOLD = 40
    BRIGHT_THRESHOLD = 220
    APPROVAL_THRESHOLD = 0.4

    async def analyze_image(self, image_bytes: bytes) -> FilterResult:
        return await asyncio.to_thread(self._analyze_sync, image_bytes)

    def _analyze_sync(self, image_bytes: bytes) -> FilterResult:
        try:
            import cv2
            import numpy as np

            img = cv2.imdecode(np.frombuffer(image_bytes, dtype=np.uint8), cv2.IMREAD_COLOR)
            if img is None:
                return _ok()
            # Work on a bounded size so big photos are fast and thresholds are stable.
            h, w = img.shape[:2]
            scale = 1024 / max(h, w)
            if scale < 1:
                img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)

            lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            sharpness = min(lap_var / 1000.0, 1.0)
            brightness = float(gray.mean())
            if brightness < self.DARK_THRESHOLD:
                bright_score = brightness / self.DARK_THRESHOLD * 0.3
            elif brightness > self.BRIGHT_THRESHOLD:
                bright_score = max(0.0, 1.0 - (brightness - self.BRIGHT_THRESHOLD) / 35.0) * 0.5
            else:
                bright_score = 0.7 + 0.3 * (1.0 - abs(brightness - 130) / 130.0)
            contrast = min(float(gray.std()) / 80.0, 1.0)
            score = round(max(0.0, min(1.0, sharpness * 0.5 + bright_score * 0.3 + contrast * 0.2)), 3)

            issues = []
            if brightness < self.DARK_THRESHOLD:
                issues.append("too_dark")
            elif brightness > self.BRIGHT_THRESHOLD:
                issues.append("too_bright")
            elif lap_var < self.BLUR_THRESHOLD:
                issues.append("blurry")
            approved = score >= self.APPROVAL_THRESHOLD and not issues
            return FilterResult(
                is_approved=approved,
                quality_score=score,
                rejection_reason=issues[0] if issues else None,
                issues=issues,
            )
        except Exception as e:
            logger.error("LocalFilter failed: %s", e)
            return _ok()


# =============================================================================
# Vision model providers
# =============================================================================

PROMPT = (
    "You review photos guests took at a private event (wedding, birthday, party) "
    "for the host. Reply with ONLY a JSON object with these keys:\n"
    '  "quality_score": number 0.0-1.0, how good a keepsake this photo is;\n'
    '  "issues": array, any of "blurry","too_dark","too_bright","obstructed","accidental" '
    "(accidental = pocket shot, floor, finger over lens);\n"
    '  "unsafe": true only for nudity, sexual content, graphic violence or hateful symbols;\n'
    '  "tags": up to 6 short lowercase tags about the scene (e.g. "dance floor", "cake", "group", "toast");\n'
    '  "caption": one short, warm sentence describing the moment.\n'
    "Never identify or name people, and never guess age, ethnicity or other personal traits."
)


def _sniff_mime(b: bytes) -> str:
    if b[:4] == b"\x89PNG":
        return "image/png"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def _shrink(image_bytes: bytes, max_side: int = 1024) -> bytes:
    """Send a small JPEG: cheaper, faster, and enough for this job."""
    try:
        import io

        from PIL import Image

        img = Image.open(io.BytesIO(image_bytes))
        img = img.convert("RGB")
        img.thumbnail((max_side, max_side))
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=85)
        return out.getvalue()
    except Exception:
        return image_bytes


def parse_model_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        text = text.rsplit("```", 1)[0]
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in model reply")
    return json.loads(text[start : end + 1])


def result_from_model(data: dict, provider: str) -> FilterResult:
    try:
        score = float(data.get("quality_score", 0.5))
    except (TypeError, ValueError):
        score = 0.5
    score = max(0.0, min(1.0, score))
    issues = [i for i in (data.get("issues") or []) if i in ISSUES]
    tags = []
    for t in data.get("tags") or []:
        if isinstance(t, str) and t.strip():
            tags.append(t.strip().lower()[:30])
    caption = data.get("caption")
    caption = caption.strip()[:200] if isinstance(caption, str) and caption.strip() else None
    unsafe = data.get("unsafe") is True
    return FilterResult(
        is_approved=not unsafe and not issues,
        quality_score=round(score, 3),
        rejection_reason=issues[0] if issues else None,
        issues=issues,
        unsafe=unsafe,
        tags=tags[:6],
        caption=caption,
        provider=provider,
    )


class _HTTPVisionFilter(MediaFilter):
    timeout = 30.0
    retries = 2

    async def analyze_image(self, image_bytes: bytes) -> FilterResult:
        small = await asyncio.to_thread(_shrink, image_bytes)
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    text = await self._call(client, small, _sniff_mime(small))
                return result_from_model(parse_model_json(text), self.name)
            except Exception as e:
                last = e
                if attempt < self.retries:
                    await asyncio.sleep(1.5 * (2**attempt))
        raise RuntimeError(f"{self.name} failed: {last}")

    async def _call(self, client: httpx.AsyncClient, image: bytes, mime: str) -> str:
        raise NotImplementedError


class GeminiFilter(_HTTPVisionFilter):
    """Google Gemini via the Generative Language REST API."""

    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, api_key: str, model: str):
        self.api_key, self.model = api_key, model

    async def _call(self, client, image, mime):
        r = await client.post(
            self.URL.format(model=self.model),
            headers={"x-goog-api-key": self.api_key},
            json={
                "contents": [
                    {
                        "role": "user",
                        "parts": [
                            {"inline_data": {"mime_type": mime, "data": base64.b64encode(image).decode()}},
                            {"text": PROMPT},
                        ],
                    }
                ],
                "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
            },
        )
        r.raise_for_status()
        body = r.json()
        return body["candidates"][0]["content"]["parts"][0]["text"]


class OpenRouterFilter(_HTTPVisionFilter):
    """Any vision model on OpenRouter (OpenAI-compatible chat API)."""

    name = "openrouter"
    URL = "https://openrouter.ai/api/v1/chat/completions"

    def __init__(self, api_key: str, model: str):
        self.api_key, self.model = api_key, model

    async def _call(self, client, image, mime):
        data_url = f"data:{mime};base64,{base64.b64encode(image).decode()}"
        r = await client.post(
            self.URL,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "X-Title": "Ora",
            },
            json={
                "model": self.model,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": PROMPT},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    }
                ],
            },
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


# =============================================================================
# Combining local checks and providers
# =============================================================================


class AnalysisChain(MediaFilter):
    """OpenCV first, then the first vision provider that answers."""

    name = "chain"

    def __init__(self, providers: list[MediaFilter]):
        self.local = LocalFilter()
        self.providers = providers

    async def _remote(self, kind: str, data: bytes) -> FilterResult | None:
        for p in self.providers:
            try:
                return await (p.analyze_image(data) if kind == "image" else p.analyze_video(data))
            except Exception as e:
                logger.warning("AI provider %s failed, trying next: %s", p.name, e)
        return None

    @staticmethod
    def _merge(local: FilterResult, remote: FilterResult | None) -> FilterResult:
        if remote is None:
            return local
        issues = list(dict.fromkeys(local.issues + remote.issues))
        score = round(local.quality_score * 0.4 + remote.quality_score * 0.6, 3)
        return FilterResult(
            is_approved=not remote.unsafe and not issues,
            quality_score=score,
            rejection_reason=issues[0] if issues else None,
            issues=issues,
            unsafe=remote.unsafe,
            tags=remote.tags,
            caption=remote.caption,
            provider=remote.provider,
        )

    async def analyze_image(self, image_bytes: bytes) -> FilterResult:
        local = await self.local.analyze_image(image_bytes)
        return self._merge(local, await self._remote("image", image_bytes))

    async def analyze_video(self, video_bytes: bytes) -> FilterResult:
        frame = await asyncio.to_thread(_extract_video_frame, video_bytes, 1.0)
        if frame is None:
            return _ok()
        return await self.analyze_image(frame)


def configured_providers() -> list[MediaFilter]:
    s = get_settings()
    out: list[MediaFilter] = []
    for name in [p.strip().lower() for p in s.AI_PROVIDER.split(",") if p.strip()]:
        if name == "gemini" and s.GEMINI_API_KEY:
            out.append(GeminiFilter(s.GEMINI_API_KEY, s.GEMINI_MODEL))
        elif name == "openrouter" and s.OPENROUTER_API_KEY:
            out.append(OpenRouterFilter(s.OPENROUTER_API_KEY, s.OPENROUTER_MODEL))
        elif name in ("gemini", "openrouter"):
            logger.warning("AI_PROVIDER lists %s but its API key is not set; skipping it", name)
    return out


def get_media_filter() -> MediaFilter:
    """OpenCV plus whichever providers AI_PROVIDER lists (e.g. "gemini,openrouter")."""
    return AnalysisChain(configured_providers())
