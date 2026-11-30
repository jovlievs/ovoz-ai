"""Accepting audio and reporting what became of it."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import client_ip, current_device, current_user, ensure_device, verify_csrf
from app.models import Device, Job, JobSource, JobStatus, User
from app.services import audio, credits, quotas

log = logging.getLogger(__name__)

router = APIRouter(prefix="/jobs", tags=["jobs"])

#: Extensions we are willing to write to disk. The uploaded name is never
#: used as a path -- only to pick one of these -- so a crafted filename
#: cannot escape the storage directory or land as something executable.
SAFE_SUFFIXES = {
    "audio/webm": ".webm",
    "audio/ogg": ".ogg",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/wave": ".wav",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "video/webm": ".webm",
}

CHUNK = 1024 * 1024


def _suffix_for(upload: UploadFile) -> str:
    content_type = (upload.content_type or "").split(";")[0].strip().lower()

    if content_type in SAFE_SUFFIXES:
        return SAFE_SUFFIXES[content_type]

    suffix = Path(upload.filename or "").suffix.lower()
    if suffix in set(SAFE_SUFFIXES.values()):
        return suffix

    raise HTTPException(
        status_code=415,
        detail="Bu format qo'llab-quvvatlanmaydi. WAV, MP3, OGG yoki WebM yuboring.",
    )


def _storage_path(suffix: str) -> Path:
    settings = get_settings()
    today = datetime.now(timezone.utc)

    directory = settings.storage_dir / f"{today:%Y/%m/%d}"
    directory.mkdir(parents=True, exist_ok=True)

    return directory / f"{uuid.uuid4().hex}{suffix}"


async def _save_within_limit(upload: UploadFile, destination: Path) -> int:
    """Stream an upload to disk, refusing to write more than the limit.

    Checking Content-Length would be cheaper but the client sets it, so the
    cap is enforced on the bytes actually written.
    """
    limit = get_settings().max_upload_bytes
    written = 0

    with destination.open("wb") as handle:
        while chunk := await upload.read(CHUNK):
            written += len(chunk)
            if written > limit:
                handle.close()
                destination.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=413,
                    detail=f"Fayl juda katta. Maksimal {limit // (1024 * 1024)} MB.",
                )
            handle.write(chunk)

    return written


def _owns(job: Job, *, user: User | None, device: Device | None) -> bool:
    if user is not None and job.user_id == user.id:
        return True
    if device is not None and job.device_id == device.id:
        return True
    return False


@router.post("")
async def create_job(
    request: Request,
    audio_file: UploadFile = File(..., alias="audio"),
    source: str = Form("upload"),
    csrf_token: str = Form(...),
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user),
):
    verify_csrf(request, csrf_token)

    suffix = _suffix_for(audio_file)
    destination = _storage_path(suffix)
    size = await _save_within_limit(audio_file, destination)

    try:
        duration = audio.probe_duration(destination)
    except audio.FfmpegMissing:
        destination.unlink(missing_ok=True)
        log.error("ffmpeg is not installed; cannot accept uploads")
        raise HTTPException(
            status_code=503, detail="Xizmat vaqtincha ishlamayapti."
        ) from None
    except audio.AudioError as exc:
        destination.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from None

    device = None if user is not None else ensure_device(request, db)
    address = client_ip(request)

    try:
        quotas.authorise(
            db,
            user=user,
            device=device,
            client_ip=address,
            duration_seconds=duration,
        )
    except quotas.QuotaDenied as denied:
        destination.unlink(missing_ok=True)
        db.commit()  # keep the device row, if ensure_device created one
        return JSONResponse(
            status_code=429,
            content={
                "error": denied.reason,
                "message": denied.message,
                "needs_login": denied.needs_login,
                "retry_after": denied.retry_after,
                "action_url": "/register" if denied.needs_login else None,
                "action_label": "Hisob yaratish" if denied.needs_login else None,
            },
            headers=(
                {"Retry-After": str(denied.retry_after)}
                if denied.retry_after
                else None
            ),
        )

    job = Job(
        user_id=user.id if user else None,
        device_id=device.id if device else None,
        status=JobStatus.QUEUED,
        source=JobSource.RECORDING if source == "recording" else JobSource.UPLOAD,
        original_filename=(audio_file.filename or None),
        stored_path=str(destination),
        content_type=audio_file.content_type,
        size_bytes=size,
        duration_seconds=duration,
        client_ip=address,
    )
    db.add(job)
    db.flush()  # the ledger entry needs the job's id

    # An account pays for the work when it is accepted, not when it finishes:
    # charging at the end would leave a window where the transcription is
    # already done and the balance has since gone. A job that produces
    # nothing is refunded by the worker.
    if user is not None:
        try:
            credits.hold(db, user, duration / 60, job=job)
        except credits.InsufficientBalance as short:
            db.rollback()
            destination.unlink(missing_ok=True)
            return JSONResponse(
                status_code=402,
                content={
                    "error": "insufficient_balance",
                    "message": str(short),
                    "required_minutes": round(short.required, 2),
                    "available_minutes": round(short.available, 2),
                    "action_url": "/balance",
                    "action_label": "Hisobni to'ldirish",
                },
            )

    quotas.consume_trial(db, device, user=user)
    db.commit()

    allowance = quotas.allowance(db, user=user, device=device)

    return {
        "id": str(job.public_id),
        "status": job.status.value,
        "duration_seconds": duration,
        "trials_left": allowance.trials_left,
        "url": f"/j/{job.public_id}",
    }


@router.get("/{public_id}/status")
def job_status(
    public_id: uuid.UUID,
    db: Session = Depends(get_db),
    user: User | None = Depends(current_user),
    device: Device | None = Depends(current_device),
):
    job = db.query(Job).filter(Job.public_id == public_id).one_or_none()

    # A job nobody may read is reported as missing rather than forbidden, so
    # the endpoint cannot be used to discover which ids exist.
    if job is None or not _owns(job, user=user, device=device):
        raise HTTPException(status_code=404, detail="Topilmadi")

    return {
        "id": str(job.public_id),
        "status": job.status.value,
        "text": job.text,
        "duration_seconds": job.duration_seconds,
        "finished": job.is_finished,
        "error": job.error_message if job.status is JobStatus.FAILED else None,
        "created_at": job.created_at.isoformat(),
    }
