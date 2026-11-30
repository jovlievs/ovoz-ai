"""The minute balance and its ledger.

These run against a real Postgres database because the behaviour worth
testing is transactional: a balance that moves without a matching ledger row,
or a refund that pays out twice, would both pass a test that faked the
session. The suite skips itself when no database is reachable, so the rest of
the tests still run anywhere.
"""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

from app.db import SessionLocal, engine
from app.models import Job, JobStatus, LedgerReason, User
from app.security import hash_password
from app.services import credits


def _database_available() -> bool:
    try:
        with engine.connect():
            return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(
    not _database_available(), reason="Postgres mavjud emas"
)


@pytest.fixture
def db():
    session = SessionLocal()
    created: list = []

    yield session, created

    # Remove only what the test made.
    try:
        for obj in reversed(created):
            merged = session.merge(obj)
            session.delete(merged)
        session.commit()
    finally:
        session.close()


@pytest.fixture
def account(db):
    session, created = db
    user = User(
        email=f"credits+{uuid.uuid4().hex[:12]}@ovoza.test",
        password_hash=hash_password("irrelevant"),
    )
    session.add(user)
    session.commit()
    created.append(user)
    return user


def a_job(session, user, seconds: float) -> Job:
    job = Job(
        user_id=user.id,
        status=JobStatus.QUEUED,
        stored_path="/dev/null",
        duration_seconds=seconds,
    )
    session.add(job)
    session.flush()
    return job


# --- granting ---------------------------------------------------------------


def test_a_grant_raises_the_balance_and_is_recorded(db, account):
    session, _ = db

    entry = credits.grant(session, account, 30, note="birinchi")
    session.commit()

    assert Decimal(str(account.minute_balance)) == Decimal("30.00")
    assert entry.reason is LedgerReason.GRANT
    assert Decimal(str(entry.balance_after)) == Decimal("30.00")


def test_a_grant_records_which_administrator_made_it(db, account):
    session, created = db
    admin = User(
        email=f"admin+{uuid.uuid4().hex[:12]}@ovoza.test",
        password_hash=hash_password("irrelevant"),
        is_admin=True,
    )
    session.add(admin)
    session.commit()
    created.append(admin)

    entry = credits.grant(session, account, 10, actor=admin)
    session.commit()

    assert entry.actor_id == admin.id


def test_a_grant_must_be_positive(db, account):
    session, _ = db

    # Taking minutes away is a different operation; it must not be reachable
    # by passing a negative number to the one called "grant".
    for amount in (0, -5):
        with pytest.raises(ValueError):
            credits.grant(session, account, amount)


# --- holding ----------------------------------------------------------------


def test_accepting_a_job_takes_the_minutes_up_front(db, account):
    session, _ = db
    credits.grant(session, account, 10)
    job = a_job(session, account, seconds=120)

    credits.hold(session, account, 2.0, job=job)
    session.commit()

    assert Decimal(str(account.minute_balance)) == Decimal("8.00")


def test_a_hold_beyond_the_balance_is_refused(db, account):
    session, _ = db
    credits.grant(session, account, 1)
    session.commit()  # the grant is settled before the hold is attempted
    job = a_job(session, account, seconds=300)

    with pytest.raises(credits.InsufficientBalance) as refused:
        credits.hold(session, account, 5.0, job=job)

    assert refused.value.required == 5.0
    assert refused.value.available == 1.0

    session.rollback()
    session.refresh(account)
    assert Decimal(str(account.minute_balance)) == Decimal("1.00")


# --- refunding --------------------------------------------------------------


def test_a_failed_job_gives_the_minutes_back(db, account):
    session, _ = db
    credits.grant(session, account, 10)
    job = a_job(session, account, seconds=120)
    credits.hold(session, account, 2.0, job=job)

    credits.refund(session, account, 2.0, job=job, note="API_ERROR")
    session.commit()

    assert Decimal(str(account.minute_balance)) == Decimal("10.00")


def test_a_job_is_never_refunded_twice(db, account):
    """Each retry calls the failure path, so paying out every time would hand
    out free minutes to anyone whose job failed repeatedly."""
    session, _ = db
    credits.grant(session, account, 10)
    job = a_job(session, account, seconds=120)
    credits.hold(session, account, 2.0, job=job)

    credits.refund(session, account, 2.0, job=job, note="first")
    credits.refund(session, account, 2.0, job=job, note="second")
    credits.refund(session, account, 2.0, job=job, note="third")
    session.commit()

    assert Decimal(str(account.minute_balance)) == Decimal("10.00")

    refunds = [
        entry
        for entry in credits.statement(session, account)
        if entry.reason is LedgerReason.REFUND
    ]
    assert len(refunds) == 1


# --- the ledger explains the balance ----------------------------------------


def test_the_ledger_adds_up_to_the_balance(db, account):
    session, _ = db
    credits.grant(session, account, 20)
    job = a_job(session, account, seconds=90)
    credits.hold(session, account, 1.5, job=job)
    credits.grant(session, account, 5, note="qo'shimcha")
    session.commit()

    entries = credits.statement(session, account)
    total = sum(Decimal(str(entry.minutes)) for entry in entries)

    assert total == Decimal(str(account.minute_balance))
    assert Decimal(str(entries[0].balance_after)) == Decimal(str(account.minute_balance))


def test_every_movement_leaves_a_row(db, account):
    session, _ = db
    before = len(credits.statement(session, account))

    credits.grant(session, account, 5)
    job = a_job(session, account, seconds=60)
    credits.hold(session, account, 1.0, job=job)
    credits.refund(session, account, 1.0, job=job, note="x")
    session.commit()

    assert len(credits.statement(session, account)) == before + 3
