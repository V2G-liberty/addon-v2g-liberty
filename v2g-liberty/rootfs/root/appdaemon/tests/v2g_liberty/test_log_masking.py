"""Credentials stay out of the log: logs are shared for support."""

import pytest
from apps.v2g_liberty.util.log_masking import (
    MASK,
    setting_for_the_log,
    settings_for_the_log,
    without_credentials,
)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("https://user:pw@host/dav", "https://***@host/dav"),
        # Not percent-encoded: the user info runs to the last @ before the path.
        ("https://user:p@ss@host/dav", "https://***@host/dav"),
        ("https://user@host", "https://***@host"),
        ("https://host/dav", "https://host/dav"),
        ("https://host/dav?mail=a@b.example", "https://host/dav?mail=a@b.example"),
        (
            "Max retries exceeded with url https://u:pw@host/dav (Caused by X)",
            "Max retries exceeded with url https://***@host/dav (Caused by X)",
        ),
    ],
)
def test_without_credentials(text, expected):
    assert without_credentials(text) == expected


@pytest.mark.parametrize(
    "entity_id",
    ["input_text.calendar_account_password", "input_text.fm_account_password"],
)
def test_the_two_passwords_are_always_masked(entity_id):
    assert setting_for_the_log(entity_id, "s3cret") == MASK


def test_a_calendar_url_loses_its_credentials():
    assert (
        setting_for_the_log(
            "input_text.calendar_account_init_url", "https://me:pw@cal.example/dav"
        )
        == "https://***@cal.example/dav"
    )


def test_all_settings_for_the_debug_log():
    settings = {
        "input_text.fm_account_password": "s3cret",
        "input_text.calendar_account_password": "",
        "input_text.calendar_account_init_url": "https://me:pw@cal.example/dav",
        "input_number.car_max_capacity_in_kwh": 59,
        "grid_connection": {"phases": 3},
    }

    shown = settings_for_the_log(settings)

    assert shown == {
        "input_text.fm_account_password": MASK,
        "input_text.calendar_account_password": MASK,
        "input_text.calendar_account_init_url": "https://***@cal.example/dav",
        "input_number.car_max_capacity_in_kwh": 59,
        "grid_connection": {"phases": 3},
    }
    # The settings themselves are untouched.
    assert settings["input_text.fm_account_password"] == "s3cret"
