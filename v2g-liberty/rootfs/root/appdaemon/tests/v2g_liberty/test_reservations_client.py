"""Unit test (pytest) for reservations_client module."""

from datetime import timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from apps.v2g_liberty.event_bus import EventBus
from apps.v2g_liberty.reservations_client import ReservationsClient


@pytest.fixture
def event_bus():
    return AsyncMock(spec=EventBus)


# Mock the log_wrapper to avoid actual logging
@pytest.fixture
def mock_log_wrapper():
    with patch(
        "apps.v2g_liberty.reservations_client.get_class_method_logger",
        return_value=MagicMock(),
    ):
        yield


# Test cases
@pytest.mark.parametrize(
    "summary, description, expected_soc",
    [
        ("Bla bla", "", 80),  # No number nor % or km, use default
        (None, None, 80),  # No summary or description use default
        ("", "", 80),  # No summary or description use default
        ("Bla bla km %", "", 80),  # No number use default
        ("Bla bla 13:55 ", "", 80),  # No % or km, use default
        ("Blabla 50%", "", 50),
        ("BlaBla 50 %", "", 50),  # Space between number and %-sign
        ("", "BlaBla 15%", 20),  # Should be raised to min SOC
        ("BlaBla 99%", "", 97),  # Should be lowered to max SOC
        ("", "75km ver", 25),  # 75km out of 300km range
        ("BlaBla 150km", "", 50),  # 150km out of 300km range
        ("Bla 150 KM", "", 50),  # 150km out of 300km range
        ("Blæblä 10km", "", 20),  # Should be raised to min SOC, no fail on diacrites
    ],
)
def test_add_target_soc(
    mock_log_wrapper, monkeypatch, summary, description, expected_soc
):
    """Test the _add_target_soc method
    Assumed defaults in constants.py
    c.CAR_MAX_SOC_IN_PERCENT = 80
    c.CAR_MAX_CAPACITY_IN_PERCENT = 97
    c.CAR_MIN_SOC_IN_PERCENT = 20
    """

    # Arrange
    hass = MagicMock()
    reservations_client = ReservationsClient(hass, event_bus=event_bus)

    # TODO: The ReservationsClient should not have a method to set/get_constant_range_in_km
    # but it is the only way i could get this to work.
    org_value = reservations_client.get_constant_range_in_km()
    reservations_client.set_constant_range_in_km(300)

    v2g_event = {"summary": summary, "description": description}

    # Act
    result = reservations_client._ReservationsClient__add_target_soc(v2g_event)

    # Assert
    assert result["target_soc_percent"] == expected_soc, (
        f"Test failed for summary: {summary}, description: {description}. Expected {expected_soc}, but got {result['target_soc_percent']}."
    )

    # TODO: The ReservationsClient should not have a method set_constant_range_in_km
    # but it is the only way i could get this to work.
    reservations_client.set_constant_range_in_km(org_value)


@pytest.mark.asyncio
async def test_the_calendar_is_read_during_initialisation_not_on_a_timer(
    mock_log_wrapper, monkeypatch
):
    """AppDaemon discards timer callbacks that fire while initialize() still
    runs, and ours runs for close to a minute, so a "shortly after start-up"
    timer never ran and the first schedule did not know the reservations.
    The first read is therefore awaited directly in initialise_calendar."""
    from apps.v2g_liberty import constants as c

    monkeypatch.setattr(c, "TZ", timezone(timedelta(hours=1)), raising=False)
    monkeypatch.setattr(c, "CAR_CALENDAR_SOURCE", "localIntegration", raising=False)
    monkeypatch.setattr(
        c, "INTEGRATION_CALENDAR_ENTITY_NAME", "calendar.car", raising=False
    )
    hass = AsyncMock()
    hass.call_service = AsyncMock(
        return_value={"result": {"response": {"calendar.car": {"events": []}}}}
    )
    client = ReservationsClient(hass, event_bus=AsyncMock(spec=EventBus))
    recurring = AsyncMock(return_value="timer-1")

    with (
        patch("apps.v2g_liberty.reservations_client.set_recurring_timer", recurring),
        patch.object(
            client, "_ReservationsClient__set_caldav_connection_status", AsyncMock()
        ),
    ):
        result = await client.initialise_calendar()

    assert result == "Successfully connected"
    hass.call_service.assert_awaited_once()  # the calendar was read, now
    hass.run_in.assert_not_called()  # and not left to a timer
    assert recurring.await_args.kwargs["start"] == "now"
    assert recurring.await_args.kwargs["interval"] == client.POLLING_INTERVAL_SECONDS


_TOO_EARLY = {
    "success": False,
    "error": {
        "code": "service_validation_error",
        "message": "Validation error: The action requires responses and must be "
        "called with return_response=True",
    },
}
# The same refusal with a text Home Assistant may give it one day; older
# versions had another text already.
_TOO_EARLY_OTHER_TEXT = {
    "success": False,
    "error": {
        "code": "service_validation_error",
        "message": "Validation error: This action returns a response",
    },
}
# A failure that asking again does not cure.
_OTHER_REFUSAL = {
    "success": False,
    "error": {
        "code": "home_assistant_error",
        "message": "Error communicating with the calendar",
    },
}
_EVENTS = {"result": {"response": {"calendar.car": {"events": []}}}}


async def _initialise_with_answers(monkeypatch, answers):
    """Run initialise_calendar on a calendar integration that gives these
    answers in turn. Returns the client, its hass, the sleep mock, the
    connection-status mock and the result."""
    from apps.v2g_liberty import constants as c

    monkeypatch.setattr(c, "TZ", timezone(timedelta(hours=1)), raising=False)
    monkeypatch.setattr(c, "CAR_CALENDAR_SOURCE", "localIntegration", raising=False)
    monkeypatch.setattr(
        c, "INTEGRATION_CALENDAR_ENTITY_NAME", "calendar.car", raising=False
    )
    hass = AsyncMock()
    hass.call_service = AsyncMock(side_effect=answers)
    client = ReservationsClient(hass, event_bus=AsyncMock(spec=EventBus))
    sleep = AsyncMock()
    status = AsyncMock()

    with (
        patch(
            "apps.v2g_liberty.reservations_client.set_recurring_timer",
            AsyncMock(return_value="timer-1"),
        ),
        patch.object(
            client, "_ReservationsClient__set_caldav_connection_status", status
        ),
        patch("apps.v2g_liberty.reservations_client.asyncio.sleep", sleep),
    ):
        result = await client.initialise_calendar()
    return client, hass, sleep, status, result


def _statuses(status):
    """The connection statuses set, in order, as (connected, error_message)."""
    return [
        (call.kwargs["connected"], call.kwargs.get("error_message", ""))
        for call in status.await_args_list
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [_TOO_EARLY, _TOO_EARLY_OTHER_TEXT])
async def test_a_first_read_asked_too_early_is_asked_again(
    mock_log_wrapper, monkeypatch, refusal
):
    """Right after AppDaemon starts, its list of Home Assistant services can
    still be empty, so calendar.get_events goes out without return_response
    and is refused. The first schedule then did not know the reservations
    until the next poll, five minutes later."""
    client, hass, sleep, status, result = await _initialise_with_answers(
        monkeypatch, [refusal, _EVENTS]
    )

    assert result == "Successfully connected"
    assert hass.call_service.await_count == 2
    sleep.assert_awaited_once_with(client.FIRST_POLL_RETRY_SECONDS)
    # No error status flashes up while it is asked again.
    assert _statuses(status) == [(True, "")]


@pytest.mark.asyncio
async def test_a_calendar_asked_too_early_every_time_is_left_to_the_timer(
    mock_log_wrapper, monkeypatch
):
    attempts = ReservationsClient.FIRST_POLL_ATTEMPTS
    _, hass, sleep, status, result = await _initialise_with_answers(
        monkeypatch, [_TOO_EARLY] * attempts
    )

    assert result == "Could not read the calendar"
    assert hass.call_service.await_count == attempts
    assert sleep.await_count == attempts - 1
    assert _statuses(status) == [(False, "Could not read the calendar")]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [_OTHER_REFUSAL, None])
async def test_a_read_that_asking_again_does_not_cure_is_not_repeated(
    mock_log_wrapper, monkeypatch, answer
):
    # Such a calendar would otherwise wait eight seconds at every start.
    _, hass, sleep, status, result = await _initialise_with_answers(
        monkeypatch, [answer]
    )

    assert result == "Could not read the calendar"
    assert hass.call_service.await_count == 1
    sleep.assert_not_awaited()
    assert _statuses(status) == [(False, "Could not read the calendar")]


@pytest.mark.asyncio
async def test_a_first_read_that_works_is_not_repeated(mock_log_wrapper, monkeypatch):
    _, hass, sleep, status, result = await _initialise_with_answers(
        monkeypatch, [_EVENTS]
    )

    assert result == "Successfully connected"
    assert hass.call_service.await_count == 1
    sleep.assert_not_awaited()
    assert _statuses(status) == [(True, "")]


@pytest.mark.asyncio
async def test_a_later_poll_that_works_sets_the_status_back(
    mock_log_wrapper, monkeypatch
):
    client, _, _, status, _ = await _initialise_with_answers(
        monkeypatch, [_OTHER_REFUSAL, _EVENTS]
    )

    with patch.object(
        client, "_ReservationsClient__set_caldav_connection_status", status
    ):
        assert await client._ReservationsClient__poll_calendar_integration() is True

    assert _statuses(status) == [
        (False, "Could not read the calendar"),
        (True, ""),
    ]


@pytest.mark.asyncio
async def test_a_later_poll_that_is_refused_as_invalid_reports_it(
    mock_log_wrapper, monkeypatch
):
    # Only the first read can have been asked too early. Later, a calendar
    # that was renamed while running is refused this way, and that is an
    # error to show.
    client, _, _, status, _ = await _initialise_with_answers(
        monkeypatch, [_EVENTS, _TOO_EARLY]
    )

    with patch.object(
        client, "_ReservationsClient__set_caldav_connection_status", status
    ):
        assert await client._ReservationsClient__poll_calendar_integration() is False

    assert _statuses(status) == [
        (True, ""),
        (False, "Could not read the calendar"),
    ]


@pytest.mark.parametrize("password", ["s3cret-calendar-pw", ""])
def test_the_connection_test_keeps_the_password_out_of_the_log(caplog, password):
    """Users share their logs for support, so the calendar password must not
    be in them. Whether one was given is enough to help."""
    import logging

    import requests

    client = ReservationsClient(MagicMock(), event_bus=AsyncMock(spec=EventBus))
    caplog.set_level(logging.INFO)
    with patch(
        "apps.v2g_liberty.reservations_client.caldav.DAVClient",
        side_effect=requests.exceptions.ConnectionError,
    ):
        result = client.test_caldav_connection(
            "https://calendar.example/dav", "someone", password
        )

    assert result == "Connection error"
    assert "someone" in caplog.text
    assert f"password {'given' if password else 'empty'}" in caplog.text
    if password:
        assert password not in caplog.text


def test_the_connection_test_keeps_a_password_in_the_url_out_of_the_log(caplog):
    """A user may type the username and password into the URL, and an error
    may repeat that URL: neither may put the password in the log."""
    import logging

    client = ReservationsClient(MagicMock(), event_bus=AsyncMock(spec=EventBus))
    caplog.set_level(logging.INFO)
    url = "https://someone:s3cret-calendar-pw@calendar.example/dav"
    with patch(
        "apps.v2g_liberty.reservations_client.caldav.DAVClient",
        side_effect=ValueError(f"cannot read {url}"),
    ):
        result = client.test_caldav_connection(url, "", "")

    assert result == "Unknown error"
    assert "s3cret-calendar-pw" not in caplog.text
    assert "https://***@calendar.example/dav" in caplog.text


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
    from apps.v2g_liberty.reservations_client import _without_credentials

    assert _without_credentials(text) == expected
