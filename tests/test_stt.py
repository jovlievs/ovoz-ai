"""The backend boundary.

These tests pin the two things a provider must get right: translating one
service's vocabulary into ours, and telling a transport failure apart from a
transcription that failed. Everything downstream -- retries, job status, what
the visitor sees -- is decided from that distinction.
"""

from __future__ import annotations

import httpx
import pytest

from app.services.stt import registry
from app.services.stt.hosted import HostedProvider
from app.services.stt.base import SttConfigurationError, SttError, SttStatus


class FakeResponse:
    def __init__(self, status_code: int, payload=None, text: str = ""):
        self.status_code = status_code
        self._payload = payload
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


@pytest.fixture
def provider() -> HostedProvider:
    return HostedProvider(api_url="https://example.test/api", api_key="test-key")


# --- the shape the application reads ---------------------------------------


def test_status_states_are_exclusive():
    assert SttStatus.pending().is_pending
    assert not SttStatus.pending().is_completed

    done = SttStatus.completed("salom")
    assert done.is_completed and done.text == "salom"

    bad = SttStatus.failed("nope")
    assert bad.is_failed and bad.error == "nope"


# --- translating the service's answers --------------------------------------


def test_success_with_transcript_is_completed(provider, monkeypatch):
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *a, **k: FakeResponse(200, {"status": "SUCCESS", "transcript": "salom"}),
    )

    status = provider.poll("abc")

    assert status.is_completed
    assert status.text == "salom"


def test_success_without_transcript_is_pending(provider, monkeypatch):
    """An empty success means "not ready", not "transcribed to nothing".

    Treating it as completed would store a blank result and stop polling, so
    the visitor would be shown an empty page for audio that was still being
    worked on.
    """
    monkeypatch.setattr(
        httpx, "get", lambda *a, **k: FakeResponse(200, {"status": "SUCCESS"})
    )

    assert provider.poll("abc").is_pending


def test_failed_status_carries_the_reason(provider, monkeypatch):
    monkeypatch.setattr(
        httpx,
        "get",
        lambda *a, **k: FakeResponse(200, {"status": "FAILED", "error": "too noisy"}),
    )

    status = provider.poll("abc")

    assert status.is_failed
    assert status.error == "too noisy"


def test_unknown_status_is_pending(provider, monkeypatch):
    """An unrecognised state must not be read as a failure.

    Retrying costs a poll; giving up discards work the service may still be
    doing and that we have already paid for.
    """
    monkeypatch.setattr(
        httpx, "get", lambda *a, **k: FakeResponse(200, {"status": "WHATEVER"})
    )

    assert provider.poll("abc").is_pending


# --- transport failures are not transcription failures ----------------------


def test_http_error_raises_rather_than_failing_the_job(provider, monkeypatch):
    monkeypatch.setattr(
        httpx, "get", lambda *a, **k: FakeResponse(502, text="bad gateway")
    )

    with pytest.raises(SttError):
        provider.poll("abc")


def test_network_error_raises(provider, monkeypatch):
    def boom(*args, **kwargs):
        raise httpx.ConnectError("unreachable")

    monkeypatch.setattr(httpx, "get", boom)

    with pytest.raises(SttError):
        provider.poll("abc")


def test_non_json_body_raises(provider, monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *a, **k: FakeResponse(200, None, "<html>"))

    with pytest.raises(SttError):
        provider.poll("abc")


def test_missing_key_is_a_configuration_error(monkeypatch):
    """Distinct from a transport error, because retrying cannot fix it."""
    provider = HostedProvider(api_url="https://example.test/api", api_key="")

    with pytest.raises(SttConfigurationError):
        provider.poll("abc")


def test_error_messages_never_leak_the_key(provider, monkeypatch):
    monkeypatch.setattr(
        httpx, "get", lambda *a, **k: FakeResponse(500, text="server error")
    )

    with pytest.raises(SttError) as caught:
        provider.poll("abc")

    assert "test-key" not in str(caught.value)


# --- submission -------------------------------------------------------------


def test_submit_returns_the_external_id(provider, monkeypatch, tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF")

    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(200, {"id": 42}))

    assert provider.submit(audio, filename="a.wav", content_type="audio/wav") == "42"


def test_submit_without_an_id_raises(provider, monkeypatch, tmp_path):
    audio = tmp_path / "a.wav"
    audio.write_bytes(b"RIFF")

    monkeypatch.setattr(httpx, "post", lambda *a, **k: FakeResponse(200, {"ok": True}))

    with pytest.raises(SttError):
        provider.submit(audio, filename="a.wav", content_type="audio/wav")


# --- the registry -----------------------------------------------------------


def test_registry_keys_match_provider_names():
    for name in registry.available():
        assert registry.get_provider(name).name == name


def test_unknown_provider_is_a_configuration_error():
    with pytest.raises(SttConfigurationError):
        registry.get_provider("nope")
