"""Who is allowed to transcribe what, and how much.

Every limit here protects the upstream balance as much as it protects the
service: transcription is billed per minute, so an unbounded endpoint is an
unbounded bill. The checks run in four widening circles, cheapest first:

1. the audio is short enough for whoever is asking,
2. this visitor has free trials left (or is signed in),
3. this address has not already had a day's worth,
4. the service as a whole has not spent its daily budget.

All four are decided on the server. The browser is told the outcome so it can
show it, never asked for it.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import cast, func, select
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import Device, Job, JobStatus, User


class QuotaDenied(Exception):
    """A request is refused by one of the limits.

    ``reason`` is a stable code for the caller to branch on; ``message`` is
    what the visitor reads.
    """

    def __init__(self, reason: str, message: str, *, needs_login: bool = False):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.needs_login = needs_login


@dataclass(frozen=True)
class Allowance:
    """What the current visitor may do, for display."""

    trials_left: int | None
    max_duration_seconds: int
    signed_in: bool


def _day_ago() -> datetime:
    return datetime.now(timezone.utc) - timedelta(days=1)


def _billable_statuses() -> tuple[JobStatus, ...]:
    """Statuses that count against a budget.

    A job that failed before reaching the backend cost nothing, so it does not
    count; anything that was accepted for processing does.
    """
    return (JobStatus.QUEUED, JobStatus.PROCESSING, JobStatus.COMPLETED)


def allowance(db: Session, *, user: User | None, device: Device | None) -> Allowance:
    settings = get_settings()

    if user is not None:
        return Allowance(
            trials_left=None,
            max_duration_seconds=settings.user_max_duration_seconds,
            signed_in=True,
        )

    used = device.trials_used if device else 0
    return Allowance(
        trials_left=max(0, settings.guest_trial_limit - used),
        max_duration_seconds=settings.guest_max_duration_seconds,
        signed_in=False,
    )


def check_duration(duration_seconds: float, *, user: User | None) -> None:
    settings = get_settings()

    if user is not None:
        limit = settings.user_max_duration_seconds
        if duration_seconds > limit:
            raise QuotaDenied(
                "duration",
                f"Audio juda uzun. Maksimal {limit // 60} daqiqa.",
            )
        return

    limit = settings.guest_max_duration_seconds
    if duration_seconds > limit:
        raise QuotaDenied(
            "duration",
            f"Bepul sinov uchun maksimal {limit} soniya. "
            "Uzunroq audio uchun hisobingizga kiring.",
            needs_login=True,
        )


def check_trials(device: Device | None, *, user: User | None) -> None:
    """Free trials, counted on the server against the visitor's device."""
    if user is not None:
        return

    settings = get_settings()
    used = device.trials_used if device else 0

    if used >= settings.guest_trial_limit:
        raise QuotaDenied(
            "trials_exhausted",
            f"{settings.guest_trial_limit} ta bepul sinov tugadi. "
            "Davom etish uchun hisob yarating.",
            needs_login=True,
        )


def check_ip_rate(db: Session, client_ip: str | None) -> None:
    """A daily cap per address.

    Clearing cookies mints a new device and hands back three trials; this is
    the limit that makes doing so pointless.

    Unlike the minute budgets below, this counts **every** job from the
    address, failed ones included. It is an abuse control, not a spend
    control: an upload that fails still cost a write to disk, an ffmpeg
    decode and a row, so ignoring failures would leave a way to keep doing
    exactly that for free.
    """
    if not client_ip:
        return

    settings = get_settings()

    # The column is inet, and Postgres will not compare inet to a text
    # parameter, so the bound value is cast explicitly rather than left for
    # the driver to guess at.
    recent = db.scalar(
        select(func.count(Job.id)).where(
            Job.client_ip == cast(client_ip, INET),
            Job.created_at >= _day_ago(),
        )
    )

    if (recent or 0) >= settings.ip_daily_job_limit:
        raise QuotaDenied(
            "ip_rate",
            "Bu qurilmadan bugun juda ko'p so'rov yuborildi. Ertaga urinib ko'ring.",
        )


def check_user_daily_minutes(db: Session, user: User | None) -> None:
    if user is None:
        return

    settings = get_settings()

    seconds = db.scalar(
        select(func.coalesce(func.sum(Job.duration_seconds), 0.0)).where(
            Job.user_id == user.id,
            Job.created_at >= _day_ago(),
            Job.status.in_(_billable_statuses()),
        )
    )

    if (seconds or 0) / 60 >= settings.user_daily_minutes:
        raise QuotaDenied(
            "user_daily",
            f"Kunlik limit ({settings.user_daily_minutes} daqiqa) tugadi.",
        )


def check_global_budget(db: Session) -> None:
    """The last line of defence for the upstream balance."""
    settings = get_settings()

    seconds = db.scalar(
        select(func.coalesce(func.sum(Job.duration_seconds), 0.0)).where(
            Job.created_at >= _day_ago(),
            Job.status.in_(_billable_statuses()),
        )
    )

    if (seconds or 0) / 60 >= settings.global_daily_minutes:
        raise QuotaDenied(
            "global_budget",
            "Xizmat bugungi limitiga yetdi. Iltimos, ertaga urinib ko'ring.",
        )


def authorise(
    db: Session,
    *,
    user: User | None,
    device: Device | None,
    client_ip: str | None,
    duration_seconds: float,
) -> None:
    """Run every check. Raises :class:`QuotaDenied` on the first failure."""
    check_duration(duration_seconds, user=user)
    check_trials(device, user=user)
    check_ip_rate(db, client_ip)
    check_user_daily_minutes(db, user)
    check_global_budget(db)


def consume_trial(db: Session, device: Device | None, *, user: User | None) -> None:
    """Record that a free trial was used.

    Called only once the job is safely stored, so a failed upload does not
    cost the visitor a trial.
    """
    if user is not None or device is None:
        return

    device.trials_used += 1
    db.add(device)
