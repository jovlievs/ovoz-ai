"""The background worker.

Run it alongside the web process::

    python -m app.worker

Two passes make up one tick:

1. **claim** the oldest queued job and hand its audio to the backend,
2. **poll** jobs already in flight and apply whatever the backend says.

Keeping them apart means a slow transcription never blocks the queue: the
worker submits a job and moves on rather than sitting on it until it finishes.

Work is claimed with ``FOR UPDATE SKIP LOCKED``, so several workers can run at
once and will never hand the same job to the backend twice -- each claim locks
its row and the others step over it. That is the whole reason this needs no
broker: Postgres already does the one hard part.
"""

from __future__ import annotations

import logging
import signal
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import FrameType

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import SessionLocal
from app.models import Job, JobStatus
from app.services import audio, credits
from app.services.stt.base import SttConfigurationError, SttError
from app.services.stt.registry import get_provider

log = logging.getLogger("ovoza.worker")

#: A job that has been in flight for longer than this is presumed lost.
STALE_AFTER = timedelta(minutes=20)

_running = True


def _stop(signum: int, frame: FrameType | None) -> None:
    global _running
    log.info("Signal %s received, finishing the current tick", signum)
    _running = False


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _fail(db: Session, job: Job, code: str, message: str) -> None:
    job.status = JobStatus.FAILED
    job.error_code = code
    job.error_message = message
    job.completed_at = _now()

    # The minutes were held when the job was accepted. It produced no
    # transcript, so they go back -- nobody should pay for work that did not
    # happen, whatever the reason it did not.
    if job.user is not None:
        credits.refund(
            db,
            job.user,
            job.duration_seconds / 60,
            job=job,
            note=f"{code}: {message}",
        )

    db.commit()
    log.warning("Job %s failed (%s): %s", job.public_id, code, message)


def _retry_or_fail(db: Session, job: Job, code: str, message: str) -> None:
    """Put a job back in the queue, unless it has used up its attempts."""
    settings = get_settings()

    if job.attempts >= settings.max_attempts:
        _fail(db, job, code, message)
        return

    job.status = JobStatus.QUEUED
    job.external_id = None
    job.error_code = code
    job.error_message = message
    db.commit()
    log.info(
        "Job %s returned to the queue (attempt %s of %s): %s",
        job.public_id,
        job.attempts,
        settings.max_attempts,
        message,
    )


def claim_one(db: Session) -> Job | None:
    """Take the oldest queued job, locking it against other workers."""
    job = db.scalar(
        select(Job)
        .where(Job.status == JobStatus.QUEUED)
        .order_by(Job.created_at)
        .limit(1)
        .with_for_update(skip_locked=True)
    )

    if job is None:
        return None

    job.status = JobStatus.PROCESSING
    job.attempts += 1
    job.started_at = job.started_at or _now()
    db.commit()

    return job


def submit(db: Session, job: Job) -> None:
    """Normalise the audio and hand it to the backend."""
    source = Path(job.stored_path)

    if not source.exists():
        _fail(db, job, "FILE_MISSING", "Audio fayl topilmadi")
        return

    try:
        # A distinct name, not just a changed suffix: an upload that is
        # already .wav would otherwise be handed to ffmpeg as both input and
        # output, which fails.
        wav = audio.to_wav(source, source.with_name(f"{source.stem}-16k.wav"))
    except audio.FfmpegMissing as exc:
        # Nothing will improve until ffmpeg is installed, so do not retry.
        _fail(db, job, "FFMPEG_MISSING", str(exc))
        return
    except audio.AudioError as exc:
        _fail(db, job, "AUDIO_UNREADABLE", str(exc))
        return

    try:
        provider = get_provider()
        external_id = provider.submit(
            wav,
            filename=f"{job.public_id}.wav",
            content_type="audio/wav",
        )
    except SttConfigurationError as exc:
        _fail(db, job, "CONFIG_ERROR", str(exc))
        return
    except SttError as exc:
        _retry_or_fail(db, job, "API_ERROR", str(exc))
        return

    job.provider = provider.name
    job.external_id = external_id
    db.commit()

    log.info("Job %s submitted to %s", job.public_id, provider.name)


def poll_in_flight(db: Session) -> None:
    """Apply the backend's verdict to every job waiting on one."""
    jobs = db.scalars(
        select(Job).where(
            Job.status == JobStatus.PROCESSING,
            Job.external_id.is_not(None),
        )
    ).all()

    for job in jobs:
        if job.started_at and _now() - job.started_at > STALE_AFTER:
            _retry_or_fail(db, job, "TIMEOUT", "Transkripsiya juda uzoq davom etdi")
            continue

        try:
            status = get_provider(job.provider).poll(job.external_id)
        except SttConfigurationError as exc:
            _fail(db, job, "CONFIG_ERROR", str(exc))
            continue
        except SttError as exc:
            # Still in flight; the next tick may well get an answer.
            log.debug("Could not poll job %s: %s", job.public_id, exc)
            continue

        if status.is_completed:
            job.status = JobStatus.COMPLETED
            job.text = status.text
            job.error_code = None
            job.error_message = None
            job.completed_at = _now()
            db.commit()
            log.info("Job %s completed", job.public_id)
        elif status.is_failed:
            _retry_or_fail(db, job, "PROVIDER_FAILED", status.error or "Unknown error")


def tick(db: Session) -> bool:
    """One pass. Returns whether there was anything to do."""
    job = claim_one(db)

    if job is not None:
        submit(db, job)

    poll_in_flight(db)

    return job is not None


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    settings = get_settings()

    if not audio.ffmpeg_available():
        log.error("ffmpeg is not on PATH. Install it before starting the worker.")

    log.info("Worker started (provider: %s)", settings.stt_provider)

    while _running:
        try:
            with SessionLocal() as db:
                busy = tick(db)
        except Exception:
            # One bad job must not take the worker down.
            log.exception("Tick failed")
            busy = False

        if not busy:
            time.sleep(settings.worker_idle_seconds)

    log.info("Worker stopped")


if __name__ == "__main__":
    main()
