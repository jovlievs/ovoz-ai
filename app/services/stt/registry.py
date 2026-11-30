"""Which speech-to-text backend is in use.

Adding a backend means adding it to ``PROVIDERS`` and nowhere else: callers
never name one directly.
"""

from __future__ import annotations

from app.config import get_settings
from app.services.stt.hosted import HostedProvider
from app.services.stt.base import SttConfigurationError, SttProvider

PROVIDERS: dict[str, type] = {
    HostedProvider.name: HostedProvider,
}


def get_provider(name: str | None = None) -> SttProvider:
    """Return the configured backend, or the one named.

    Raises:
        SttConfigurationError: the name matches no known backend.
    """
    key = name or get_settings().stt_provider

    try:
        provider_class = PROVIDERS[key]
    except KeyError:
        raise SttConfigurationError(f"Unknown transcription backend: {key}") from None

    return provider_class()


def available() -> list[str]:
    return sorted(PROVIDERS)
