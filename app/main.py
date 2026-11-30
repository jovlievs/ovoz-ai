"""Application entry point."""

from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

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

app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")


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
        response.set_cookie(
            CSRF_COOKIE, csrf, httponly=False, samesite="lax", secure=secure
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


app.include_router(pages.router)
app.include_router(auth.router)
app.include_router(jobs.router)
app.include_router(admin.router)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"ok": True, "ffmpeg": audio.ffmpeg_available()}
