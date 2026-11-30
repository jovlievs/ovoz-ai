"""Registration, sign-in and sign-out."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import SESSION_SALT, current_user, verify_csrf
from app.models import LedgerReason, User
from app.security import (
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    hash_password,
    needs_rehash,
    sign,
    verify_password,
)
from app.services import credits
from app.templating import render

router = APIRouter(tags=["auth"])

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LENGTH = 8


def _set_session(response: RedirectResponse, user: User, *, secure: bool) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        sign(user.id, salt=SESSION_SALT),
        max_age=SESSION_MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=secure,
    )


@router.get("/register", response_class=HTMLResponse)
def register_form(request: Request, user: User | None = Depends(current_user)):
    if user is not None:
        return RedirectResponse("/", status_code=303)
    return render(request, "register.html")


@router.post("/register")
def register(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(...),
    db: Session = Depends(get_db),
):
    verify_csrf(request, csrf_token)

    email = email.strip().lower()
    errors = []

    if not EMAIL_RE.match(email):
        errors.append("Elektron pochta manzili noto'g'ri.")
    if len(password) < MIN_PASSWORD_LENGTH:
        errors.append(f"Parol kamida {MIN_PASSWORD_LENGTH} belgidan iborat bo'lsin.")

    if not errors:
        taken = db.scalar(select(User).where(func.lower(User.email) == email))
        if taken is not None:
            errors.append("Bu pochta allaqachon ro'yxatdan o'tgan.")

    if errors:
        return render(
            request, "register.html", {"errors": errors, "email": email}, status_code=400
        )

    settings = get_settings()

    user = User(
        email=email,
        password_hash=hash_password(password),
        # Read once, at sign-up. Changing the setting later does not promote
        # or demote anyone, so an account's privileges cannot shift under it
        # because a configuration file was edited.
        is_admin=bool(settings.admin_email)
        and email == settings.admin_email.strip().lower(),
    )
    db.add(user)
    db.flush()

    if settings.signup_free_minutes > 0:
        credits.grant(
            db,
            user,
            settings.signup_free_minutes,
            reason=LedgerReason.SIGNUP,
            note="Ro'yxatdan o'tish uchun bepul daqiqalar",
        )

    db.commit()

    response = RedirectResponse("/", status_code=303)
    _set_session(response, user, secure=request.url.scheme == "https")
    return response


@router.get("/login", response_class=HTMLResponse)
def login_form(request: Request, user: User | None = Depends(current_user)):
    if user is not None:
        return RedirectResponse("/", status_code=303)
    return render(request, "login.html")


@router.post("/login")
def login(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    csrf_token: str = Form(...),
    db: Session = Depends(get_db),
):
    verify_csrf(request, csrf_token)

    email = email.strip().lower()
    user = db.scalar(select(User).where(func.lower(User.email) == email))

    # One message for every failure: a different one for "no such account"
    # would let anyone test which addresses are registered.
    if user is None or not user.is_active or not verify_password(
        user.password_hash, password
    ):
        return render(
            request,
            "login.html",
            {"errors": ["Pochta yoki parol noto'g'ri."], "email": email},
            status_code=401,
        )

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
        db.commit()

    response = RedirectResponse("/", status_code=303)
    _set_session(response, user, secure=request.url.scheme == "https")
    return response


@router.post("/logout")
def logout(request: Request, csrf_token: str = Form(...)):
    verify_csrf(request, csrf_token)

    response = RedirectResponse("/", status_code=303)
    response.delete_cookie(SESSION_COOKIE)
    return response
