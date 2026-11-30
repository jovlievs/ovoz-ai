"""Transcription through a hosted speech-to-text service.

Both the endpoint and the key live in configuration, never in this file: the
repository should not have to change to point at a different service, and a
missing key must stop the work rather than send an unauthenticated request
that would fail anyway.
"""

from __future__ import annotations

import logging
from pathlib import Path

import httpx

from app.config import get_settings
from app.services.stt.base import (
    SttConfigurationError,
    SttError,
    SttStatus,
)

log = logging.getLogger(__name__)

SUBMIT_TIMEOUT = 60.0
POLL_TIMEOUT = 15.0


class HostedProvider:
    name = "hosted"
    label = "transcription service"

    def __init__(self, *, api_url: str | None = None, api_key: str | None = None):
        settings = get_settings()
        self._api_url = (api_url or settings.stt_api_url).rstrip("/")
        self._api_key = api_key if api_key is not None else settings.stt_api_key

    # -- transport ---------------------------------------------------------

    @property
    def _headers(self) -> dict[str, str]:
        """Authentication, and the point at which missing settings are caught.

        Both checks live here because every request goes through it, so a new
        method cannot be added that quietly skips them. Without the URL check
        an unset endpoint would send requests to a relative path and surface
        as a confusing transport error instead of the configuration problem it
        actually is.
        """
        if not self._api_url:
            raise SttConfigurationError(
                "No API URL configured for the transcription service"
            )
        if not self._api_key:
            raise SttConfigurationError(
                "No API key configured for the transcription service"
            )
        return {"x-api-key": self._api_key}

    def _json(self, response: httpx.Response) -> dict:
        if response.status_code != 200:
            # The body can echo the request; log it but never the key.
            raise SttError(
                f"{self.label} returned HTTP {response.status_code}: "
                f"{response.text[:300]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise SttError(f"{self.label} returned a non-JSON body") from exc

        if not isinstance(payload, dict):
            raise SttError(f"{self.label} returned an unexpected body")

        return payload

    # -- provider ----------------------------------------------------------

    def submit(self, audio_path: Path, *, filename: str, content_type: str) -> str:
        headers = self._headers

        try:
            with audio_path.open("rb") as handle:
                response = httpx.post(
                    f"{self._api_url}/post/",
                    headers=headers,
                    files={"audio": (filename, handle, content_type)},
                    data={"language": "uz"},
                    timeout=SUBMIT_TIMEOUT,
                )
        except httpx.HTTPError as exc:
            raise SttError(f"Could not reach the {self.label}: {exc}") from exc

        payload = self._json(response)

        external_id = payload.get("id")
        if not external_id:
            raise SttError(f"{self.label} did not return a transcription id")

        return str(external_id)

    def poll(self, external_id: str) -> SttStatus:
        headers = self._headers

        try:
            response = httpx.get(
                f"{self._api_url}/get/{external_id}/",
                headers=headers,
                timeout=POLL_TIMEOUT,
            )
        except httpx.HTTPError as exc:
            raise SttError(f"Could not reach the {self.label}: {exc}") from exc

        payload = self._json(response)
        status = str(payload.get("status", "")).upper()

        if status == "SUCCESS":
            text = payload.get("transcript")
            # A success without text is treated as not ready, rather than as a
            # completed but empty transcription.
            return SttStatus.completed(text) if text else SttStatus.pending()

        if status == "FAILED":
            return SttStatus.failed(str(payload.get("error") or "Unknown error"))

        return SttStatus.pending()
