"""The pages a visitor actually looks at."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import current_device, current_user, require_user
from app.models import Device, Job, User
from app.templating import render

router = APIRouter(tags=["pages"])


def _owns(job: Job, *, user: User | None, device: Device | None) -> bool:
    if user is not None and job.user_id == user.id:
        return True
    if device is not None and job.device_id == device.id:
        return True
    return False


@router.get("/", response_class=HTMLResponse)
def home(request: Request):
    return render(request, "index.html")


@router.get("/j/{public_id}", response_class=HTMLResponse)
def job_page(
    public_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user),
    device: Device | None = Depends(current_device),
):
    job = db.scalar(select(Job).where(Job.public_id == public_id))

    if job is None or not _owns(job, user=user, device=device):
        raise HTTPException(status_code=404, detail="Topilmadi")

    return render(request, "job.html", {"job": job})


@router.get("/history", response_class=HTMLResponse)
def history(
    request: Request,
    db: Session = Depends(get_db),
    user: User = Depends(require_user),
):
    jobs = db.scalars(
        select(Job)
        .where(Job.user_id == user.id)
        .order_by(desc(Job.created_at))
        .limit(100)
    ).all()

    return render(request, "history.html", {"jobs": jobs})
