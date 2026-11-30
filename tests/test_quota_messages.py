"""What a refusal tells the visitor.

A limit that says "try tomorrow" when it actually frees up in twenty minutes
sends somebody away for the rest of the day. The window slides -- each job
ages out twenty-four hours after it was made, not at midnight -- so the
message has to say when, not when-ish.
"""

from __future__ import annotations

import pytest

from app.services.quotas import _describe


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (0, "bir daqiqadan kam"),
        (59, "bir daqiqadan kam"),
        (60, "1 daqiqa"),
        (90, "1 daqiqa"),
        (20 * 60, "20 daqiqa"),
        (3600, "1 soat"),
        (3600 + 59, "1 soat"),
        (3600 + 25 * 60, "1 soat 25 daqiqa"),
        (23 * 3600 + 59 * 60, "23 soat 59 daqiqa"),
    ],
)
def test_waits_are_described_the_way_a_person_would_say_them(seconds, expected):
    assert _describe(seconds) == expected


def test_a_round_hour_does_not_say_zero_minutes():
    """"2 soat 0 daqiqa" reads like a bug, so the minutes are dropped when
    there are none."""
    assert _describe(2 * 3600) == "2 soat"
