"""Stream a zip of event originals without holding the whole archive in memory
or on disk: files are fetched from Cloudinary a few at a time and written into
a zip whose bytes are sent as soon as they exist."""
import asyncio
import logging
import re
import zipfile
from collections.abc import AsyncIterator
from datetime import timezone

import httpx

from app.models.media import Media

logger = logging.getLogger(__name__)
PREFETCH = 4


class _Sink:
    """Write-only, unseekable buffer that zipfile writes into."""

    def __init__(self):
        self._chunks: list[bytes] = []

    def write(self, b) -> int:
        self._chunks.append(bytes(b))
        return len(b)

    def flush(self) -> None:
        pass

    def drain(self) -> bytes:
        out = b"".join(self._chunks)
        self._chunks.clear()
        return out


def _slug(text: str, fallback: str) -> str:
    s = re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-").lower()
    return s[:40] or fallback


def zip_filename(event_name: str) -> str:
    return f"{_slug(event_name, 'ora-event')}.zip"


def _entry_name(index: int, m: Media) -> str:
    if m.source == "guest":
        who = m.guest.display_name if m.guest is not None else "guest"
    elif m.source == "photographer":
        who = m.photographer_name or "photographer"
    else:
        who = "host"
    ext = m.cloudinary_url.rsplit(".", 1)[-1].split("?")[0].lower()
    if not re.fullmatch(r"[a-z0-9]{2,5}", ext):
        ext = "jpg" if m.media_type == "photo" else "mp4"
    folder = "photos" if m.media_type == "photo" else "videos"
    return f"{folder}/{index:04d}-{_slug(who, 'guest')}.{ext}"


async def _fetch(client: httpx.AsyncClient, url: str) -> bytes | None:
    try:
        r = await client.get(url)
        r.raise_for_status()
        return r.content
    except Exception as e:
        logger.warning("Zip: could not fetch %s: %s", url, e)
        return None


async def zip_stream(items: list[Media], client: httpx.AsyncClient | None = None) -> AsyncIterator[bytes]:
    sink = _Sink()
    zf = zipfile.ZipFile(sink, mode="w", compression=zipfile.ZIP_STORED, allowZip64=True)
    own_client = client is None
    client = client or httpx.AsyncClient(timeout=60.0, follow_redirects=True)
    try:
        pending = [asyncio.create_task(_fetch(client, m.cloudinary_url)) for m in items[:PREFETCH]]
        for i, m in enumerate(items):
            data = await pending[i]
            nxt = i + PREFETCH
            if nxt < len(items):
                pending.append(asyncio.create_task(_fetch(client, items[nxt].cloudinary_url)))
            if data is None:
                continue
            ts = m.uploaded_at.astimezone(timezone.utc) if m.uploaded_at else None
            info = zipfile.ZipInfo(
                _entry_name(i + 1, m),
                date_time=(ts.year, ts.month, ts.day, ts.hour, ts.minute, ts.second) if ts else (1980, 1, 1, 0, 0, 0),
            )
            info.compress_type = zipfile.ZIP_STORED
            zf.writestr(info, data)
            chunk = sink.drain()
            if chunk:
                yield chunk
        zf.close()
        yield sink.drain()
    finally:
        if own_client:
            await client.aclose()
