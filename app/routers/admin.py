"""The administrator's view of the service.

Three things an operator actually needs: whether the service is healthy and
what it is spending, who the accounts are and what they have left, and what
recent work looks like when somebody reports a problem.

Every page here is behind an admin check. Granting minutes is a POST with a
CSRF token and is written to the ledger with the administrator's own id, so
every grant can be traced to whoever made it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import desc, func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import require_user, verify_csrf
from app.models import Job, JobStatus, User
from app.services import credits
from app.templating import render

router = APIRouter(prefix="/admin", tags=["admin"])

MAX_GRANT_MINUTES = 10_000


def require_admin(user: User = Depends(require_user)) -> User:
    """Reject anyone who is not an administrator.

    404 rather than 403: an account that is not an administrator has no
    business learning that these pages exist.
    """
    if not user.can_administer:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Topilmadi")
    return user


def _since(hours: int) -> datetime:
    return datetime.now(timezone.utc) - timedelta(hours=hours)


@router.get("", response_class=HTMLResponse)
def dashboard(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    settings = get_settings()
    day_ago = _since(24)

    counts = dict(
        db.execute(
            select(Job.status, func.count(Job.id))
            .where(Job.created_at >= day_ago)
            .group_by(Job.status)
        ).all()
    )

    spent_seconds = db.scalar(
        select(func.coalesce(func.sum(Job.duration_seconds), 0.0)).where(
            Job.created_at >= day_ago,
            Job.status.in_(
                (JobStatus.QUEUED, JobStatus.PROCESSING, JobStatus.COMPLETED)
            ),
        )
    )
    spent_minutes = round((spent_seconds or 0) / 60, 1)

    stats = {
        "spent_minutes": spent_minutes,
        "budget_minutes": settings.global_daily_minutes,
        "budget_left": round(max(0.0, settings.global_daily_minutes - spent_minutes), 1),
        "completed": counts.get(JobStatus.COMPLETED, 0),
        "failed": counts.get(JobStatus.FAILED, 0),
        "in_flight": counts.get(JobStatus.QUEUED, 0) + counts.get(JobStatus.PROCESSING, 0),
        "users": db.scalar(select(func.count(User.id))) or 0,
    }

    # Anything stuck or failing is what an operator opens this page to find,
    # so it goes first rather than being buried in the full list.
    trouble = db.scalars(
        select(Job)
        .where(Job.status == JobStatus.FAILED, Job.created_at >= day_ago)
        .order_by(desc(Job.created_at))
        .limit(10)
    ).all()

    return render(request, "admin/dashboard.html", {"stats": stats, "trouble": trouble})


@router.get("/users", response_class=HTMLResponse)
def users(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    granted: str | None = None,
):
    week_ago = _since(24 * 7)

    usage = dict(
        db.execute(
            select(Job.user_id, func.coalesce(func.sum(Job.duration_seconds), 0.0))
            .where(Job.user_id.is_not(None), Job.created_at >= week_ago)
            .group_by(Job.user_id)
        ).all()
    )

    rows = [
        {
            "user": account,
            "minutes_week": round(usage.get(account.id, 0.0) / 60, 1),
        }
        for account in db.scalars(select(User).order_by(desc(User.created_at))).all()
    ]

    return render(request, "admin/users.html", {"rows": rows, "granted": granted})


@router.post("/users/{user_id}/grant")
def grant_minutes(
    user_id: int,
    request: Request,
    minutes: float = Form(...),
    note: str = Form(""),
    csrf_token: str = Form(...),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    verify_csrf(request, csrf_token)

    account = db.get(User, user_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Foydalanuvchi topilmadi")

    if not 0 < minutes <= MAX_GRANT_MINUTES:
        raise HTTPException(
            status_code=400,
            detail=f"Daqiqa 0 dan katta va {MAX_GRANT_MINUTES} dan kichik bo'lsin",
        )

    credits.grant(db, account, minutes, actor=admin, note=note.strip() or None)
    db.commit()

    return RedirectResponse(f"/admin/users?granted={account.email}", status_code=303)


@router.get("/users/{user_id}", response_class=HTMLResponse)
def user_detail(
    user_id: int,
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
):
    account = db.get(User, user_id)
    if account is None:
        raise HTTPException(status_code=404, detail="Foydalanuvchi topilmadi")

    jobs = db.scalars(
        select(Job)
        .where(Job.user_id == account.id)
        .order_by(desc(Job.created_at))
        .limit(50)
    ).all()

    return render(
        request,
        "admin/user.html",
        {
            "account": account,
            "jobs": jobs,
            "ledger": credits.statement(db, account, limit=50),
        },
    )


@router.get("/jobs", response_class=HTMLResponse)
def jobs(
    request: Request,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
    status_filter: str | None = None,
):
    query = select(Job).order_by(desc(Job.created_at)).limit(200)

    if status_filter in {member.value for member in JobStatus}:
        query = query.where(Job.status == JobStatus(status_filter))

    return render(
        request,
        "admin/jobs.html",
        {
            "jobs": db.scalars(query).all(),
            "status_filter": status_filter,
            "statuses": [member.value for member in JobStatus],
        },
    )
