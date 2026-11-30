"""Database models.

Three tables carry the whole product:

- ``User``      an account, created once a visitor runs out of free trials.
- ``Device``    an anonymous visitor, so free trials survive a page reload and
                cannot be reset from the browser.
- ``Job``       one piece of audio and what became of transcribing it.

A job belongs to a user or to a device, never to neither: that invariant is
enforced in the database, not only in Python.
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import INET, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobStatus(str, enum.Enum):
    """Where a job is in its life.

    ``queued`` and ``processing`` are the only states a worker may claim; the
    rest are terminal.
    """

    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in {JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED}


class JobSource(str, enum.Enum):
    """How the audio reached us, kept apart because the two have different
    failure modes: a recording is always WebM from the browser, an upload is
    whatever the user had on disk."""

    UPLOAD = "upload"
    RECORDING = "recording"


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str | None] = mapped_column(String(100), default=None)
    is_active: Mapped[bool] = mapped_column(default=True)
    is_admin: Mapped[bool] = mapped_column(default=False)

    #: Minutes of audio this account may still transcribe. Held here for
    #: cheap reads, but never changed on its own: every movement is written
    #: to ledger_entries in the same transaction, so the balance can always
    #: be explained by the rows that produced it.
    minute_balance: Mapped[float] = mapped_column(Numeric(10, 2), default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    @property
    def can_administer(self) -> bool:
        """Whether this account may use the admin pages.

        Two ways in: the stored flag, or matching the configured
        ``ADMIN_EMAIL``. The second is evaluated on every request rather than
        copied onto the account at sign-up, so the owner of a deployment can
        set the address at any time and it takes effect immediately, instead
        of silently doing nothing because the account already existed.

        The trade-off is deliberate: editing the setting now does change who
        may administer, so that setting belongs with the other secrets in
        .env and not somewhere casually writable.
        """
        from app.config import get_settings

        if self.is_admin:
            return True

        configured = (get_settings().admin_email or "").strip().lower()

        return bool(configured) and self.email.strip().lower() == configured

    # passive_deletes leaves the cascade to the foreign keys, which already
    # declare ON DELETE. Without it the ORM tries to null out the children's
    # user_id first, and ledger_entries.user_id is NOT NULL for good reason:
    # an entry that belongs to nobody is not a ledger entry.
    jobs: Mapped[list["Job"]] = relationship(
        back_populates="user", passive_deletes=True
    )
    ledger: Mapped[list["LedgerEntry"]] = relationship(
        back_populates="user",
        foreign_keys="LedgerEntry.user_id",
        passive_deletes=True,
    )


class LedgerReason(str, enum.Enum):
    """Why a balance moved."""

    #: Minutes an administrator added.
    GRANT = "grant"
    #: Minutes held when a job was accepted.
    USAGE = "usage"
    #: Minutes returned because the job never produced a transcript.
    REFUND = "refund"
    #: Minutes a new account starts with.
    SIGNUP = "signup"


class LedgerEntry(Base):
    """One movement of an account's balance.

    Append-only: rows are never updated or deleted. ``balance_after`` is
    stored rather than derived so a statement can be read back exactly as it
    stood, even if the rules for computing balances later change.
    """

    __tablename__ = "ledger_entries"
    __table_args__ = (
        Index("ix_ledger_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )

    #: Signed: positive adds minutes, negative takes them.
    minutes: Mapped[float] = mapped_column(Numeric(10, 2))
    balance_after: Mapped[float] = mapped_column(Numeric(10, 2))

    reason: Mapped[LedgerReason] = mapped_column(
        Enum(
            LedgerReason,
            name="ledger_reason",
            native_enum=False,
            length=20,
            values_callable=lambda enum: [member.value for member in enum],
        )
    )

    #: The job this movement belongs to, when it has one.
    job_id: Mapped[int | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="SET NULL"), default=None
    )

    #: Which administrator made the change, for grants. Null when the system
    #: moved the balance by itself.
    actor_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), default=None
    )

    note: Mapped[str | None] = mapped_column(String(300), default=None)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    user: Mapped[User] = relationship(back_populates="ledger", foreign_keys=[user_id])
    actor: Mapped[User | None] = relationship(foreign_keys=[actor_id])


class Device(Base):
    """An anonymous visitor, identified by a signed cookie.

    Free trials are counted here rather than in the browser, so clearing
    sessionStorage does not hand out three more. Clearing cookies does mint a
    new device -- that is what the per-address daily cap is for.
    """

    __tablename__ = "devices"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    trials_used: Mapped[int] = mapped_column(Integer, default=0)
    first_ip: Mapped[str | None] = mapped_column(INET, default=None)
    user_agent: Mapped[str | None] = mapped_column(String(400), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    jobs: Mapped[list["Job"]] = relationship(back_populates="device")


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        # Every job has an owner of one kind or the other.
        CheckConstraint(
            "(user_id IS NOT NULL) OR (device_id IS NOT NULL)",
            name="ck_jobs_has_owner",
        ),
        # The worker's claim query: oldest queued job first.
        Index("ix_jobs_status_created", "status", "created_at"),
        # Listing a user's history, newest first.
        Index("ix_jobs_user_created", "user_id", "created_at"),
        # Counting recent work from one address, for the daily cap.
        Index("ix_jobs_ip_created", "client_ip", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)

    #: Public identifier used in URLs. The integer id is never exposed, so a
    #: result page cannot be found by counting upwards.
    public_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, index=True, default=uuid.uuid4
    )

    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), default=None
    )
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("devices.id", ondelete="SET NULL"), default=None
    )

    # values_callable stores the member's value ("failed"), not its name
    # ("FAILED"), so a column read in psql matches what the API reports and
    # what the templates branch on.
    status: Mapped[JobStatus] = mapped_column(
        Enum(
            JobStatus,
            name="job_status",
            native_enum=False,
            length=20,
            values_callable=lambda enum: [member.value for member in enum],
        ),
        default=JobStatus.QUEUED,
    )
    source: Mapped[JobSource] = mapped_column(
        Enum(
            JobSource,
            name="job_source",
            native_enum=False,
            length=20,
            values_callable=lambda enum: [member.value for member in enum],
        ),
        default=JobSource.UPLOAD,
    )

    original_filename: Mapped[str | None] = mapped_column(String(255), default=None)
    stored_path: Mapped[str] = mapped_column(String(500))
    content_type: Mapped[str | None] = mapped_column(String(100), default=None)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    duration_seconds: Mapped[float] = mapped_column(default=0.0)

    #: Which backend produced the result, recorded per job so a change of
    #: provider does not rewrite history.
    provider: Mapped[str | None] = mapped_column(String(40), default=None)
    external_id: Mapped[str | None] = mapped_column(String(200), default=None)
    attempts: Mapped[int] = mapped_column(Integer, default=0)

    text: Mapped[str | None] = mapped_column(Text, default=None)
    error_code: Mapped[str | None] = mapped_column(String(40), default=None)
    error_message: Mapped[str | None] = mapped_column(Text, default=None)

    client_ip: Mapped[str | None] = mapped_column(INET, default=None)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )

    user: Mapped[User | None] = relationship(back_populates="jobs")
    device: Mapped[Device | None] = relationship(back_populates="jobs")

    @property
    def is_finished(self) -> bool:
        return JobStatus(self.status).is_terminal
