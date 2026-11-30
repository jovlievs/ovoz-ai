"""Measuring and normalising uploaded audio.

Duration is a spend control, not a cosmetic detail: it decides whether a
visitor is inside their free allowance and how much upstream time a job will
cost. So it is measured from the bytes on disk, never taken from the browser,
which can say anything it likes.

That measurement needs ffmpeg. Audio recorded in the browser arrives as a
WebM stream whose header usually carries no duration at all -- the file is
written live and never finalised with one -- so reading tags is not enough and
the stream has to be decoded. ``ffprobe`` is tried first because it is cheap;
when it reports nothing, ``ffmpeg`` decodes the stream to find the true length.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)

FFPROBE_TIMEOUT = 30
FFMPEG_TIMEOUT = 120

#: Sample rate every backend we talk to is happy with, and the one speech
#: models are trained at. Anything higher is wasted bytes.
TARGET_SAMPLE_RATE = 16_000


class AudioError(RuntimeError):
    """The file could not be read as audio."""


class FfmpegMissing(AudioError):
    """ffmpeg is not installed, so audio cannot be measured."""


def ffmpeg_available() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _run(command: list[str], timeout: int) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise FfmpegMissing(
            "ffmpeg is required to read audio but was not found on PATH"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise AudioError("Reading the audio file timed out") from exc


def _duration_from_header(path: Path) -> float | None:
    """Duration as declared by the container, if it declares one."""
    result = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        FFPROBE_TIMEOUT,
    )

    if result.returncode != 0:
        return None

    try:
        value = json.loads(result.stdout)["format"]["duration"]
        duration = float(value)
    except (KeyError, ValueError, TypeError):
        return None

    return duration if duration > 0 else None


def _duration_by_decoding(path: Path) -> float | None:
    """Duration measured by decoding the stream.

    Slower, but it is the only thing that works on a browser recording whose
    header says nothing.
    """
    result = _run(
        ["ffmpeg", "-i", str(path), "-f", "null", "-"],
        FFMPEG_TIMEOUT,
    )

    # ffmpeg writes progress to stderr; the last "time=" it reports is the
    # length it actually decoded.
    marker = "time="
    last = None
    for line in result.stderr.splitlines():
        index = line.rfind(marker)
        while index != -1:
            candidate = line[index + len(marker) :].split(" ", 1)[0].strip()
            if candidate and candidate[0].isdigit():
                last = candidate
            index = line.rfind(marker, 0, index)

    if not last:
        return None

    try:
        hours, minutes, seconds = last.split(":")
        total = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except ValueError:
        return None

    return total if total > 0 else None


def probe_duration(path: Path) -> float:
    """Length of an audio file in seconds.

    Raises:
        AudioError: the file is not audio we can read.
        FfmpegMissing: ffmpeg is not installed.
    """
    duration = _duration_from_header(path)

    if duration is None:
        duration = _duration_by_decoding(path)

    if duration is None:
        raise AudioError("Could not determine how long this audio is")

    return round(duration, 2)


def to_wav(source: Path, destination: Path) -> Path:
    """Convert audio to mono 16 kHz WAV.

    Normalising here means the backend is handed one predictable format
    instead of whatever the browser or the user's disk produced, which removes
    a whole class of "it worked on my machine" failures.

    Raises:
        AudioError: the conversion failed.
        FfmpegMissing: ffmpeg is not installed.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)

    result = _run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(source),
            "-ac",
            "1",
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            str(destination),
        ],
        FFMPEG_TIMEOUT,
    )

    if result.returncode != 0 or not destination.exists():
        log.error("ffmpeg conversion failed: %s", result.stderr[-500:])
        raise AudioError("Could not convert this audio file")

    return destination
