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
    what the visitor reads. ``retry_after`` is seconds until the limit
    actually frees up, where that can be worked out.
    """

    def __init__(
        self,
        reason: str,
        message: str,
        *,
        needs_login: bool = False,
        retry_after: int | None = None,
    ):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.needs_login = needs_login
        self.retry_after = retry_after


def _describe(seconds: int) -> str:
    """Seconds as something a person would say."""
    if seconds < 60:
        return "bir daqiqadan kam"

    minutes = seconds // 60
    hours, minutes = divmod(minutes, 60)

    if hours and minutes:
        return f"{hours} soat {minutes} daqiqa"
    if hours:
        return f"{hours} soat"
    return f"{minutes} daqiqa"


@dataclass(frozen=True)
class Allowance:
    """What the current visitor may do, for display."""

    trials_left: int | None
    max_duration_seconds: int
    signed_in: bool
    balance_minutes: float | None = None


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
            balance_minutes=float(user.minute_balance or 0),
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

    limit = settings.ip_daily_job_limit

    if (recent or 0) < limit:
        return

    # The window slides: it is not "tomorrow", it is twenty-four hours after
    # each job. The one that frees a slot is the limit-th most recent, so
    # when that ages out the count drops back under. Saying "try tomorrow"
    # sends somebody away for longer than the limit actually holds them.
    oldest_counted = db.scalar(
        select(Job.created_at)
        .where(Job.client_ip == cast(client_ip, INET), Job.created_at >= _day_ago())
        .order_by(Job.created_at.desc())
        .offset(limit - 1)
        .limit(1)
    )

    retry_after = None
    when = ""

    if oldest_counted is not None:
        seconds = int(
            (oldest_counted + timedelta(days=1) - datetime.now(timezone.utc))
            .total_seconds()
        )
        if seconds > 0:
            retry_after = seconds
            when = f" {_describe(seconds)}dan keyin yana urinib ko'ring."

    raise QuotaDenied(
        "ip_rate",
        f"Bu qurilmadan kuniga {limit} tagacha so'rov yuborish mumkin.{when}",
        retry_after=retry_after,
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
        # Also a sliding window, so no promise of midnight here either.
        raise QuotaDenied(
            "global_budget",
            f"Xizmat oxirgi sutkadagi limitiga ({settings.global_daily_minutes} "
            "daqiqa) yetdi. Birozdan keyin urinib ko'ring.",
        )


def authorise(
    db: Session,
    *,
    user: User | None,
    device: Device | None,
    client_ip: str | None,
    duration_seconds: float,
) -> None:
    """Run every check. Raises :class:`QuotaDenied` on the first failure.

    A signed-in account's own limit is its minute balance, which is held
    rather than merely checked -- see app.services.credits. This function
    covers the limits that apply before any balance is touched.
    """
    check_duration(duration_seconds, user=user)
    check_trials(device, user=user)
    check_ip_rate(db, client_ip)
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
