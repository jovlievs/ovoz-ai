"""Request-scoped dependencies: who is asking, and from where."""

from __future__ import annotations

import ipaddress
import uuid

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Device, User
from app.security import (
    CSRF_COOKIE,
    CSRF_FIELD,
    DEVICE_COOKIE,
    DEVICE_MAX_AGE,
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    csrf_matches,
    unsign,
)

SESSION_SALT = "ovoza.session"
DEVICE_SALT = "ovoza.device"


def client_ip(request: Request) -> str | None:
    """The caller's address, or ``None`` if it is not a usable one.

    Read from the connection, never from a header. ``X-Forwarded-For`` is
    written by whoever is calling as much as by the proxy, so parsing it here
    would mean trusting a value the caller controls -- and this address
    decides a rate limit, which makes spoofing it worth the effort.

    Behind a proxy, run uvicorn with ``--proxy-headers`` and
    ``--forwarded-allow-ips`` naming that proxy. It resolves the real address
    from the forwarded chain, trusting only the hop it was told to, and sets
    it on the connection before anything here runs. The deployment files do
    this; see deploy/ovoza-web.service.

    If that is misconfigured, every caller looks like the proxy and the
    per-address limit treats the internet as one visitor. That fails towards
    refusing work rather than towards letting it through, which is the right
    way round for a limit to break.

    The result is validated before being returned: it is stored in an ``inet``
    column and compared against one, so anything that is not an address would
    turn an upload into a database error.
    """
    candidate = request.client.host if request.client else None

    if candidate is None:
        return None

    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def current_user(
    request: Request, db: Session = Depends(get_db)
) -> User | None:
    """The signed-in user, or ``None``.

    An inactive or deleted account resolves to ``None``, so disabling an
    account takes effect on the next request rather than when its cookie
    expires.
    """
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None

    user_id = unsign(token, salt=SESSION_SALT, max_age=SESSION_MAX_AGE)
    if not isinstance(user_id, int):
        return None

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return None

    return user


def require_user(user: User | None = Depends(current_user)) -> User:
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Kirish talab qilinadi"
        )
    return user


def device_id(request: Request) -> uuid.UUID | None:
    """The anonymous visitor's identifier, from a signed cookie."""
    token = request.cookies.get(DEVICE_COOKIE)
    if not token:
        return None

    raw = unsign(token, salt=DEVICE_SALT, max_age=DEVICE_MAX_AGE)
    if not isinstance(raw, str):
        return None

    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def current_device(
    request: Request, db: Session = Depends(get_db)
) -> Device | None:
    """The device row, if this visitor has ever started a job.

    A row is only created when one is first needed, so a visit that never
    uploads anything leaves nothing behind.
    """
    identifier = device_id(request)
    if identifier is None:
        return None

    return db.get(Device, identifier)


def ensure_device(request: Request, db: Session) -> Device:
    """Fetch or create the row for this visitor's device."""
    identifier = device_id(request) or uuid.uuid4()

    device = db.get(Device, identifier)
    if device is None:
        device = Device(
            id=identifier,
            first_ip=client_ip(request),
            user_agent=(request.headers.get("user-agent") or "")[:400] or None,
        )
        db.add(device)
        db.flush()

    return device


def verify_csrf(request: Request, submitted: str | None) -> None:
    """Reject a state-changing request whose token does not match the cookie."""
    if not csrf_matches(request.cookies.get(CSRF_COOKIE), submitted):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Sahifa muddati tugagan. Yangilab, qayta urinib ko'ring.",
        )


async def csrf_protect(request: Request) -> None:
    """Dependency form of :func:`verify_csrf` for form and multipart posts."""
    form = await request.form()
    verify_csrf(request, form.get(CSRF_FIELD))
