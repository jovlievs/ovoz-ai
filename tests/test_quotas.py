"""The limits that stand between an open port and an empty balance.

Every check here is the server's answer, not the browser's. Counting free
trials in the browser -- in sessionStorage, say -- would hand unlimited ones
to anyone willing to open devtools, so these tests exist to keep that
decision on the server.
"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.models import Device, User
from app.services import quotas


@pytest.fixture(autouse=True)
def settings():
    return get_settings()


def device_with(used: int) -> Device:
    return Device(trials_used=used)


def a_user() -> User:
    return User(id=1, email="a@b.test", password_hash="x")


# --- duration ---------------------------------------------------------------


def test_guest_audio_over_the_limit_is_refused(settings):
    with pytest.raises(quotas.QuotaDenied) as denied:
        quotas.check_duration(settings.guest_max_duration_seconds + 1, user=None)

    assert denied.value.reason == "duration"
    # Refusals a visitor can act on say so, which is what the page uses to
    # offer the sign-up link instead of a dead end.
    assert denied.value.needs_login


def test_guest_audio_at_the_limit_is_allowed(settings):
    quotas.check_duration(settings.guest_max_duration_seconds, user=None)


def test_a_signed_in_user_gets_the_longer_limit(settings):
    duration = settings.guest_max_duration_seconds + 1

    quotas.check_duration(duration, user=a_user())

    with pytest.raises(quotas.QuotaDenied):
        quotas.check_duration(settings.user_max_duration_seconds + 1, user=a_user())


# --- free trials ------------------------------------------------------------


def test_trials_run_out_after_the_configured_number(settings):
    limit = settings.guest_trial_limit

    quotas.check_trials(device_with(limit - 1), user=None)

    with pytest.raises(quotas.QuotaDenied) as denied:
        quotas.check_trials(device_with(limit), user=None)

    assert denied.value.reason == "trials_exhausted"
    assert denied.value.needs_login


def test_a_visitor_with_no_device_row_still_has_trials():
    quotas.check_trials(None, user=None)


def test_signing_in_lifts_the_trial_limit(settings):
    quotas.check_trials(device_with(settings.guest_trial_limit * 10), user=a_user())


# --- consuming --------------------------------------------------------------


def test_consuming_a_trial_increments_the_device(settings):
    class Recorder:
        def __init__(self):
            self.added = []

        def add(self, obj):
            self.added.append(obj)

    device = device_with(0)
    db = Recorder()

    quotas.consume_trial(db, device, user=None)

    assert device.trials_used == 1
    assert db.added == [device]


def test_a_signed_in_user_never_spends_a_trial():
    device = device_with(0)

    quotas.consume_trial(None, device, user=a_user())

    assert device.trials_used == 0


# --- what the page is told --------------------------------------------------


def test_allowance_counts_down_and_never_goes_negative(settings):
    used_everything = device_with(settings.guest_trial_limit + 5)

    allowance = quotas.allowance(None, user=None, device=used_everything)

    assert allowance.trials_left == 0
    assert not allowance.signed_in


def test_allowance_for_a_signed_in_user_has_no_trial_count(settings):
    allowance = quotas.allowance(None, user=a_user(), device=None)

    assert allowance.trials_left is None
    assert allowance.signed_in
    assert allowance.max_duration_seconds == settings.user_max_duration_seconds
