import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.middleware.rate_limiter import RateLimiterMiddleware
from app.middleware.security import SecurityHeadersMiddleware
from app.routers import auth, events, guest, qr, share

logging.basicConfig(level=logging.INFO)
settings = get_settings()

app = FastAPI(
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
app.include_router(share.router)


@app.get("/")
async def root():
    return {"message": "Welcome to the Ora API", "docs": "/docs"}


@app.get("/api/health")
async def health_check():
    return {"status": "healthy"}
