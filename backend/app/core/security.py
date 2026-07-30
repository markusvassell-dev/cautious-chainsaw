"""Password hashing and session tokens.

Passwords use bcrypt. Because bcrypt silently truncates input at 72 bytes, passwords are
SHA-256'd and base64-encoded first — this makes the whole password contribute to the hash
regardless of length, which a bare `bcrypt.hashpw(password)` does not.

Session tokens are random 256-bit values handed to the client in an HttpOnly cookie and
stored only as a SHA-256 hash, so a database disclosure does not yield usable sessions.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta

import bcrypt

SESSION_COOKIE_NAME = "cba_session"
_TOKEN_BYTES = 32
_MIN_PASSWORD_LENGTH = 12


def _prepare(password: str) -> bytes:
    """SHA-256 then base64 so bcrypt's 72-byte limit never truncates a real password."""
    digest = hashlib.sha256(password.encode("utf-8")).digest()
    return base64.b64encode(digest)


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_prepare(password), bcrypt.gensalt()).decode("utf-8")


def verify_password(password: str, password_hash: str) -> bool:
    if not password_hash:
        return False
    try:
        return bcrypt.checkpw(_prepare(password), password_hash.encode("utf-8"))
    except ValueError:
        # Malformed stored hash — treat as a failed login rather than a 500.
        return False


def password_problems(password: str) -> list[str]:
    """Return human-readable reasons a password is unacceptable; empty means fine."""
    problems: list[str] = []
    if len(password) < _MIN_PASSWORD_LENGTH:
        problems.append(f"must be at least {_MIN_PASSWORD_LENGTH} characters")
    if password.lower() == password or password.upper() == password:
        problems.append("must mix upper and lower case")
    if not any(character.isdigit() for character in password):
        problems.append("must contain at least one digit")
    return problems


def generate_session_token() -> str:
    """A fresh opaque session token. Returned to the client exactly once."""
    return secrets.token_urlsafe(_TOKEN_BYTES)


def hash_session_token(token: str) -> str:
    """Hash for storage. SHA-256 is right here: tokens are already high-entropy."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def tokens_match(candidate_hash: str, stored_hash: str) -> bool:
    return hmac.compare_digest(candidate_hash, stored_hash)


def session_expiry(lifetime_minutes: int) -> datetime:
    return datetime.now(UTC) + timedelta(minutes=lifetime_minutes)
