import hashlib
import secrets


def new_event_token() -> str:
    # 128 bits, short enough for a clean QR code.
    return secrets.token_urlsafe(16)


def new_secret_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
