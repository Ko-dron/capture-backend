import asyncio
import contextlib
import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.middleware.rate_limiter import RateLimiterMiddleware
from app.middleware.security import SecurityHeadersMiddleware
from app.routers import auth, events, faces, guest, photographer, qr, share

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("ora")
settings = get_settings()


async def _housekeeping_loop() -> None:
    """Every 10 minutes: delete face data for events that have ended."""
    from app.database import async_session
    from app.services.faces import purge_ended_events

    await asyncio.sleep(30)
    while True:
        try:
            async with async_session() as db:
                n = await purge_ended_events(db)
                await db.commit()
                if n:
                    logger.info("Purged face data for %d ended event(s)", n)
        except Exception:
            logger.exception("Housekeeping failed")
        await asyncio.sleep(600)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(_housekeeping_loop()) if settings.BACKGROUND_JOBS else None
    yield
    if task:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(
    lifespan=lifespan,
    title="Ora API",
    description="Event photo and video sharing: guests scan a QR code, hosts collect everything.",
    version="2.0.0",
)

# Middleware runs bottom-to-top: CORS -> security headers -> rate limiter.
app.add_middleware(RateLimiterMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(events.router)
app.include_router(qr.router)
app.include_router(guest.router)
app.include_router(guest.legacy_router)
app.include_router(photographer.router)
app.include_router(share.router)
app.include_router(faces.router)


@app.get("/")
async def root():
    return {"message": "Welcome to the Ora API", "docs": "/docs"}


@app.get("/api/health")
async def health_check():
    return {"status": "healthy"}
