import io
import re

import qrcode
from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from PIL import Image, ImageDraw, ImageFont

from app.models.event import Event
from app.services.serializers import guest_upload_url
from app.utils.events import get_owned_event

router = APIRouter(prefix="/api/events", tags=["QR Code"])

INK = "#14302E"  # Ora dark teal: high contrast, scans reliably
MUTED = "#2B7E7A"


def _font(size: int):
    for name in ("DejaVuSans-Bold.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except (OSError, IOError):
            continue
    return ImageFont.load_default()


def render_qr_png(url: str, title: str) -> bytes:
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_H, box_size=20, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    qr_img = qr.make_image(fill_color=INK, back_color="white").convert("RGB")

    size, qr_side, top = 1024, 820, 40
    canvas = Image.new("RGB", (size, size), "white")
    canvas.paste(qr_img.resize((qr_side, qr_side), Image.LANCZOS), ((size - qr_side) // 2, top))

    draw = ImageDraw.Draw(canvas)
    for text, font, y, fill in (
        (title, _font(36), top + qr_side + 20, INK),
        ("Scan to share your photos  ·  Ora", _font(22), top + qr_side + 68, MUTED),
    ):
        w = draw.textbbox((0, 0), text, font=font)[2]
        draw.text(((size - w) // 2, y), text, fill=fill, font=font)

    buf = io.BytesIO()
    canvas.save(buf, format="PNG")
    return buf.getvalue()


@router.get("/{event_id}/qr")
async def qr_info(event: Event = Depends(get_owned_event)):
    return {"event_token": event.event_token, "event_name": event.name, "qr_url": guest_upload_url(event)}


@router.get("/{event_id}/qr.png")
async def qr_png(event: Event = Depends(get_owned_event)):
    png = render_qr_png(guest_upload_url(event), event.name)
    slug = re.sub(r"[^a-z0-9]+", "-", event.name.lower()).strip("-") or "event"
    return StreamingResponse(
        io.BytesIO(png),
        media_type="image/png",
        headers={"Content-Disposition": f'attachment; filename="ora-qr-{slug}.png"'},
    )
