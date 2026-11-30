"""Passwords, sessions and CSRF.

Standard, unexciting choices on purpose:

- Argon2id for password hashing, the current default recommendation.
- A signed, HttpOnly session cookie. No token in JavaScript's reach, so a
  cross-site script cannot read it.
- A double-submit CSRF token on every state-changing form.

Sessions carry the user id and nothing else, so a stolen cookie reveals no
personal data, and revoking a user is a database change rather than a
key rotation.
"""

from __future__ import annotations

import secrets
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.config import get_settings

SESSION_COOKIE = "ovoza_session"
DEVICE_COOKIE = "ovoza_device"
CSRF_COOKIE = "ovoza_csrf"
CSRF_FIELD = "csrf_token"

#: Sessions last a fortnight; a device is remembered far longer, because it is
#: what keeps free trials from resetting.
SESSION_MAX_AGE = 60 * 60 * 24 * 14
DEVICE_MAX_AGE = 60 * 60 * 24 * 365

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """Whether a stored hash used weaker parameters than we use today."""
    try:
        return _hasher.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False


def _serializer(salt: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key, salt=salt)


def sign(value: Any, *, salt: str) -> str:
    return _serializer(salt).dumps(value)


def unsign(token: str, *, salt: str, max_age: int) -> Any | None:
    """Return the signed value, or ``None`` if the token is bad or expired."""
    try:
        return _serializer(salt).loads(token, max_age=max_age)
    except (BadSignature, ValueError):
        return None


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_matches(cookie_token: str | None, form_token: str | None) -> bool:
    """Compare in constant time, and never accept an empty pair as a match."""
    if not cookie_token or not form_token:
        return False
    return secrets.compare_digest(cookie_token, form_token)
