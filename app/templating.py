"""Template rendering with the things every page needs already in scope."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.templating import Jinja2Templates

from app.security import CSRF_FIELD

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.trim_blocks = True
templates.env.lstrip_blocks = True


def render(
    request: Request,
    name: str,
    context: dict[str, Any] | None = None,
    *,
    status_code: int = 200,
):
    """Render a template.

    The CSRF token and the signed-in user are injected here rather than passed
    by every route, so a new page cannot forget them.
    """
    data: dict[str, Any] = {
        "request": request,
        "csrf_token": getattr(request.state, "csrf_token", ""),
        "csrf_field": CSRF_FIELD,
        "user": getattr(request.state, "user", None),
        "allowance": getattr(request.state, "allowance", None),
    }
    data.update(context or {})

    return templates.TemplateResponse(
        request=request, name=name, context=data, status_code=status_code
    )
