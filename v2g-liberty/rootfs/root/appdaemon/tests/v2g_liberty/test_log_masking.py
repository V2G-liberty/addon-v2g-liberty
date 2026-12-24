"""Credentials stay out of the log: logs are shared for support."""

import pytest
from apps.v2g_liberty.util.log_masking import (
    ERROR_LENGTH_IN_THE_LOG,
    MASK,
    error_for_the_log,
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


def test_a_short_error_is_left_as_it_is():
    assert error_for_the_log(ValueError("Bad request")) == "Bad request"


def test_an_error_with_a_web_page_in_it_is_cut_to_one_short_line():
    """A CalDAV server under maintenance answered with a 2.8 MB HTML page."""
    page = "<!DOCTYPE html>\n<html>\n<head>\n    <title>Site under maintenance</title>"
    error = Exception(f"ReportError at '502 Bad Gateway\n\n{page}\n{'x' * 2_800_000}")
    text = error_for_the_log(error)
    assert text.startswith("ReportError at '502 Bad Gateway <!DOCTYPE html> <html>")
    assert "Site under maintenance" in text
    assert "\n" not in text
    assert len(text) < ERROR_LENGTH_IN_THE_LOG + 50
    assert text.endswith("more characters)")


def test_a_cut_error_keeps_its_credentials_masked():
    """The mask goes over the whole text before the cut, so a cut cannot leave
    half a URL that the mask no longer recognises."""
    prefix = "x" * (ERROR_LENGTH_IN_THE_LOG - 15)
    text = error_for_the_log(f"{prefix} https://user:secret@host/dav")
    assert "user" not in text
    assert "secret" not in text
