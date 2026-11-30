"""Application entry point."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.config import get_settings
from app.db import SessionLocal
from app.deps import DEVICE_SALT, current_user, device_id
from app.models import Device
from app.routers import admin, auth, jobs, pages
from app.security import (
    CSRF_COOKIE,
    DEVICE_COOKIE,
    DEVICE_MAX_AGE,
    new_csrf_token,
    sign,
)
from app.services import audio, quotas
from app.templating import render

log = logging.getLogger("ovoza")

BASE_DIR = Path(__file__).parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.storage_dir.mkdir(parents=True, exist_ok=True)

    if not audio.ffmpeg_available():
        log.warning(
            "ffmpeg was not found on PATH. Uploads will be refused until it is "
            "installed."
        )
    if not settings.stt_api_key:
        log.warning("No transcription API key configured; jobs will fail.")

    yield


# The schema and its docs pages are off: this is a server-rendered site, not
# a public API, so there is nothing to publish and one less surface to probe.
app = FastAPI(
    title="Ovoza",
    lifespan=lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

app.add_middleware(TrustedHostMiddleware, allowed_hosts=get_settings().allowed_host_list)

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")

# No page carries inline JavaScript -- the two that need configuration read it
# from their own script tag's data attributes -- so the policy can refuse
# inline script outright rather than weakening itself with 'unsafe-inline'.
# Inline *styles* are still allowed: the templates use style attributes in
# places, and removing them would buy far less than refusing inline script.
CONTENT_SECURITY_POLICY = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "img-src 'self' data:",
        "connect-src 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
        "base-uri 'self'",
        "object-src 'none'",
    ]
)

SECURITY_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    # Stops a browser second-guessing a declared content type, which is how an
    # uploaded file can end up executed as something it is not.
    "X-Content-Type-Options": "nosniff",
    # Belt and braces with frame-ancestors above, for older browsers.
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    # This site needs none of these, and saying so stops a page from asking.
    "Permissions-Policy": "camera=(), geolocation=(), payment=(), usb=()",
}


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)

    for header, value in SECURITY_HEADERS.items():
        response.headers.setdefault(header, value)

    # Only over HTTPS: on a plain connection browsers ignore it, and sent from
    # a development server it would pin localhost to HTTPS for a year.
    if request.url.scheme == "https":
        response.headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )

    return response


@app.middleware("http")
async def context_middleware(request: Request, call_next):
    """Give every page a CSRF token, a device identity and the current user.

    Doing it once here means a template can rely on them being present and a
    new form cannot silently ship without a token.
    """
    if request.url.path.startswith("/static"):
        return await call_next(request)

    csrf = request.cookies.get(CSRF_COOKIE)
    issue_csrf = csrf is None
    if issue_csrf:
        csrf = new_csrf_token()
    request.state.csrf_token = csrf

    identifier = device_id(request)
    issue_device = identifier is None
    if issue_device:
        identifier = uuid.uuid4()

    with SessionLocal() as db:
        user = current_user(request, db)
        device = db.get(Device, identifier) if not issue_device else None

        request.state.user = user
        request.state.allowance = quotas.allowance(db, user=user, device=device)

    response = await call_next(request)

    secure = request.url.scheme == "https"

    if issue_csrf:
        # HttpOnly: the token reaches the page through the template, in a form
        # field or a script tag's data attribute, so nothing needs to read the
        # cookie from JavaScript. Keeping it unreadable means a script that
        # does run on the page still cannot forge a request with it.
        response.set_cookie(
            CSRF_COOKIE, csrf, httponly=True, samesite="lax", secure=secure
        )
    if issue_device:
        response.set_cookie(
            DEVICE_COOKIE,
            sign(str(identifier), salt=DEVICE_SALT),
            max_age=DEVICE_MAX_AGE,
            httponly=True,
            samesite="lax",
            secure=secure,
        )

    return response


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    wants_json = request.url.path.startswith("/jobs") or "application/json" in (
        request.headers.get("accept") or ""
    )

    if exc.status_code == 401 and not wants_json:
        return RedirectResponse("/login", status_code=303)

    if wants_json:
        return JSONResponse(
            status_code=exc.status_code, content={"message": exc.detail}
        )

    return render(
        request,
        "error.html",
        {"status_code": exc.status_code, "detail": exc.detail},
        status_code=exc.status_code,
    )


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """Anything that got past the routes.

    Without this the server returns a bare "Internal Server Error" in plain
    text, which looks broken and tells a visitor nothing. The detail goes to
    the log, where it belongs; the page says only that something failed,
    because an exception message can carry a file path, a query or a
    connection string.
    """
    log.exception("Unhandled error on %s %s", request.method, request.url.path)

    wants_json = request.url.path.startswith("/jobs")

    if wants_json:
        return JSONResponse(
            status_code=500, content={"message": "Serverda xatolik yuz berdi."}
        )

    return render(
        request,
        "error.html",
        {"status_code": 500, "detail": "Serverda kutilmagan xatolik yuz berdi."},
        status_code=500,
    )


app.include_router(pages.router)
app.include_router(auth.router)
app.include_router(jobs.router)
app.include_router(admin.router)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True, "ffmpeg": audio.ffmpeg_available()}
