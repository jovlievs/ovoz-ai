"""The contract every speech-to-text backend implements.

A provider is a transport. It hands audio to a service and reports what that
service says. It does not touch the database, does not know about retries, and
does not decide what a failure means -- the worker owns all of that.

Keeping the boundary here is what lets a second backend (an in-house model,
say) replace the first without a single caller changing.
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


class SttError(RuntimeError):
    """The backend could not be reached, or answered unintelligibly.

    This is a transport failure, not a transcription that failed: a queued
    transcription and a rejected one are ordinary answers and come back as a
    :class:`SttStatus`.
    """


class SttConfigurationError(SttError):
    """The backend is missing configuration it cannot work without.

    Separate from :class:`SttError` because retrying will not help; somebody
    has to supply the setting.
    """


class SttState(str, enum.Enum):
    PENDING = "pending"
    COMPLETED = "completed"
    FAILED = "failed"


@dataclass(frozen=True)
class SttStatus:
    """What a backend reports about one submitted transcription.

    Backends disagree on vocabulary -- one says ``SUCCESS`` and returns a
    ``transcript`` field, another says ``completed`` and returns ``text``.
    This is the single shape the rest of the application reads, so those
    differences stay inside the provider that owns them.
    """

    state: SttState
    text: str | None = None
    error: str | None = None

    @classmethod
    def pending(cls) -> "SttStatus":
        return cls(SttState.PENDING)

    @classmethod
    def completed(cls, text: str) -> "SttStatus":
        return cls(SttState.COMPLETED, text=text)

    @classmethod
    def failed(cls, error: str) -> "SttStatus":
        return cls(SttState.FAILED, error=error)

    @property
    def is_pending(self) -> bool:
        return self.state is SttState.PENDING

    @property
    def is_completed(self) -> bool:
        return self.state is SttState.COMPLETED

    @property
    def is_failed(self) -> bool:
        return self.state is SttState.FAILED


class SttProvider(Protocol):
    """One speech-to-text backend."""

    name: str
    label: str

    def submit(self, audio_path: Path, *, filename: str, content_type: str) -> str:
        """Send audio for transcription and return the backend's own id.

        Raises:
            SttConfigurationError: the backend is not configured.
            SttError: the backend could not be reached.
        """
        ...

    def poll(self, external_id: str) -> SttStatus:
        """Ask what became of a previously submitted transcription.

        Raises:
            SttConfigurationError: the backend is not configured.
            SttError: the backend could not be reached.
        """
        ...
