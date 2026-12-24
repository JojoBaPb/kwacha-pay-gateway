"""
Secrets: API keys and public IDs.

API keys are shown to the merchant once and never stored. We keep an HMAC-SHA256
fingerprint mixed with a server-side pepper, so a leaked database can't be used to call the API.
"""

import hashlib
import hmac
import secrets

from app.config import settings

API_KEY_PREFIX = "kp_test_"  # Sandbox keys only (a live gateway would also have kp_live_)


def new_public_id(kind: str) -> str:
    """Random, non-guessable IDs for the API, e.g. mer_3kV9xQ2... (never expose row numbers)."""
    return f"{kind}_{secrets.token_urlsafe(12)}"


def new_api_key() -> str:
    """A new API key, about 40 characters: kp_test_ + 32 random characters."""
    return API_KEY_PREFIX + secrets.token_urlsafe(24)


def fingerprint(secret: str) -> str:
    """HMAC-SHA256 fingerprint of a secret (what we store instead of the secret)."""
    return hmac.new(settings.secret_pepper.encode(), secret.encode(), hashlib.sha256).hexdigest()


def display_prefix(api_key: str) -> str:
    """First characters of a key, safe to show in dashboards: kp_test_Ab3d"""
    return api_key[: len(API_KEY_PREFIX) + 4]


def tokens_match(given: str, expected: str) -> bool:
    """Constant-time comparison (no timing leaks)."""
    return hmac.compare_digest(given.encode(), expected.encode())
