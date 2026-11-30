"""Who may administer.

The rule has to hold at request time rather than being decided once when an
account is created. Deciding it at sign-up looked tidier and was wrong in
practice: setting ADMIN_EMAIL after the account already existed left the
owner locked out of their own service with a 404 and no clue why.
"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.models import User


@pytest.fixture
def settings_with(monkeypatch):
    """Rebuild settings with a given ADMIN_EMAIL, then restore them."""

    def apply(admin_email: str):
        monkeypatch.setenv("ADMIN_EMAIL", admin_email)
        get_settings.cache_clear()
        return get_settings()

    yield apply

    get_settings.cache_clear()


def an_account(email: str, *, is_admin: bool = False) -> User:
    return User(email=email, password_hash="x", is_admin=is_admin)


def test_the_configured_address_may_administer(settings_with):
    settings_with("owner@example.test")

    assert an_account("owner@example.test").can_administer


def test_it_is_decided_now_not_at_sign_up(settings_with):
    """An account created before the setting existed still gets in."""
    account = an_account("owner@example.test", is_admin=False)

    settings_with("")
    assert not account.can_administer

    settings_with("owner@example.test")
    assert account.can_administer


def test_the_match_ignores_case_and_spacing(settings_with):
    settings_with("  Owner@Example.Test  ")

    assert an_account("owner@example.test").can_administer


def test_everybody_else_may_not(settings_with):
    settings_with("owner@example.test")

    assert not an_account("someone@example.test").can_administer


def test_an_unset_address_promotes_nobody(settings_with):
    """Otherwise a blank setting would match an account with a blank email,
    and any deployment that forgot to configure one would be wide open."""
    settings_with("")

    assert not an_account("").can_administer
    assert not an_account("someone@example.test").can_administer


def test_the_stored_flag_still_works(settings_with):
    """Granting the flag directly stays possible, so administrators are not
    limited to the single configured address."""
    settings_with("owner@example.test")

    assert an_account("other@example.test", is_admin=True).can_administer
