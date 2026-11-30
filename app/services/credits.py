"""An account's minute balance, and the record of how it got that way.

Two rules hold everywhere in this module:

1. A balance never moves without a ledger row written in the same
   transaction. The number on the account is a cache of the ledger, not a
   separate source of truth, so any balance can be explained.

2. The account row is locked for the length of the change. Two uploads
   arriving at once would otherwise both read the same balance and both find
   it sufficient -- the mistake that lets a service give away work it was
   supposed to charge for.

Minutes are held when a job is accepted, not when it finishes. Checking at
the start and charging at the end leaves a window where the work is already
done and the balance has since gone; holding the minutes up front closes it,
and a job that never produces a transcript gets them back.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Job, LedgerEntry, LedgerReason, User

log = logging.getLogger(__name__)


class InsufficientBalance(Exception):
    """The account does not have the minutes this would cost."""

    def __init__(self, *, required: float, available: float):
        super().__init__(
            f"Balansda {available:.2f} daqiqa bor, {required:.2f} daqiqa kerak."
        )
        self.required = required
        self.available = available


def _as_minutes(value: float | Decimal) -> Decimal:
    """Round to the precision the column stores, so the balance and the
    ledger can never disagree by a rounding step."""
    return Decimal(str(value)).quantize(Decimal("0.01"))


def _locked(db: Session, user: User) -> User:
    """Re-read the account with its row locked until the transaction ends."""
    locked = db.scalar(select(User).where(User.id == user.id).with_for_update())
    if locked is None:
        raise ValueError(f"Account {user.id} no longer exists")
    return locked


def _move(
    db: Session,
    user: User,
    minutes: Decimal,
    reason: LedgerReason,
    *,
    job: Job | None = None,
    actor: User | None = None,
    note: str | None = None,
) -> LedgerEntry:
    """Apply a signed change and record it. The caller owns the commit."""
    account = _locked(db, user)
    balance = _as_minutes(account.minute_balance) + minutes

    account.minute_balance = balance

    entry = LedgerEntry(
        user_id=account.id,
        minutes=minutes,
        balance_after=balance,
        reason=reason,
        job_id=job.id if job else None,
        actor_id=actor.id if actor else None,
        note=note,
    )
    db.add(entry)
    db.flush()

    return entry


def grant(
    db: Session,
    user: User,
    minutes: float,
    *,
    actor: User | None = None,
    note: str | None = None,
    reason: LedgerReason = LedgerReason.GRANT,
) -> LedgerEntry:
    """Add minutes to an account.

    Raises:
        ValueError: the amount is not positive. Taking minutes away is a
            different operation and should not be reachable by passing a
            negative number to the one named "grant".
    """
    amount = _as_minutes(minutes)

    if amount <= 0:
        raise ValueError("A grant must be a positive number of minutes")

    entry = _move(db, user, amount, reason, actor=actor, note=note)

    log.info(
        "Granted %.2f minutes to user %s (by %s): balance %.2f",
        amount,
        user.id,
        actor.id if actor else "system",
        entry.balance_after,
    )
    return entry


def hold(db: Session, user: User, minutes: float, *, job: Job) -> LedgerEntry:
    """Take the minutes a job will cost, before the work is handed out.

    Raises:
        InsufficientBalance: the account cannot cover it.
    """
    amount = _as_minutes(minutes)
    account = _locked(db, user)
    available = _as_minutes(account.minute_balance)

    if available < amount:
        raise InsufficientBalance(required=float(amount), available=float(available))

    return _move(db, account, -amount, LedgerReason.USAGE, job=job)


def refund(db: Session, user: User, minutes: float, *, job: Job, note: str) -> None:
    """Return minutes for a job that produced nothing.

    Refunding twice for one job would hand out free minutes on every retry,
    so this checks the ledger first and does nothing if a refund is already
    recorded against the job.
    """
    amount = _as_minutes(minutes)

    if amount <= 0:
        return

    already = db.scalar(
        select(LedgerEntry).where(
            LedgerEntry.job_id == job.id,
            LedgerEntry.reason == LedgerReason.REFUND,
        )
    )
    if already is not None:
        return

    _move(db, user, amount, LedgerReason.REFUND, job=job, note=note[:300])

    log.info("Refunded %.2f minutes to user %s for job %s", amount, user.id, job.public_id)


def statement(db: Session, user: User, limit: int = 50) -> list[LedgerEntry]:
    return list(
        db.scalars(
            select(LedgerEntry)
            .where(LedgerEntry.user_id == user.id)
            .order_by(LedgerEntry.created_at.desc(), LedgerEntry.id.desc())
            .limit(limit)
        )
    )
