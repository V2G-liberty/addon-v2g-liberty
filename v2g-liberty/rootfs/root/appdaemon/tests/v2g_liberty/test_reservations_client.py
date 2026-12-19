"""Unit test (pytest) for reservations_client module."""

from datetime import timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import caldav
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
    # Kept on the client for the tests that look at the polling timer.
    client.recurring_timer_mock = AsyncMock(return_value="timer-1")

    with (
        patch(
            "apps.v2g_liberty.reservations_client.set_recurring_timer",
            client.recurring_timer_mock,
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


# ── The calendar must never stop the start-up of the app ───────────────────


@pytest.mark.asyncio
async def test_a_first_read_that_raises_does_not_stop_the_start(
    mock_log_wrapper, monkeypatch
):
    """AppDaemon raises when it does not know the calendar domain, as when Home
    Assistant's only calendar integration failed to load. kick_off_settings
    awaits the first read, so the exception ended the app's initialize(): no
    kick-off, no schedules, no charging."""
    domain_missing = Exception("domain 'calendar' does not exist in namespace")
    _, hass, sleep, status, result = await _initialise_with_answers(
        monkeypatch, [domain_missing]
    )

    assert result == "Could not read the calendar"
    assert hass.call_service.await_count == 1
    sleep.assert_not_awaited()
    assert _statuses(status) == [(False, "Could not read the calendar")]


@pytest.mark.asyncio
async def test_a_later_poll_that_raises_reports_it(mock_log_wrapper, monkeypatch):
    client, hass, _, status, _ = await _initialise_with_answers(monkeypatch, [_EVENTS])
    hass.call_service.side_effect = Exception("domain 'calendar' does not exist")

    with patch.object(
        client, "_ReservationsClient__set_caldav_connection_status", status
    ):
        assert await client._ReservationsClient__poll_calendar_integration() is False

    assert _statuses(status) == [(True, ""), (False, "Could not read the calendar")]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answers",
    [
        [_OTHER_REFUSAL],
        [_TOO_EARLY] * ReservationsClient.FIRST_POLL_ATTEMPTS,
        [Exception("domain 'calendar' does not exist")],
    ],
)
async def test_a_first_read_that_fails_is_tried_again_soon(
    mock_log_wrapper, monkeypatch, answers
):
    """The retries cover a few seconds, while AppDaemon refreshes its service
    list once a minute. A first read that still fails was retried only by the
    poll five minutes later; the first schedules missed the reservations."""
    client, _, _, _, _ = await _initialise_with_answers(monkeypatch, answers)

    recurring = client.recurring_timer_mock
    assert recurring.await_count == 2
    soon = recurring.await_args_list[-1].kwargs
    # A moment 90 s ahead. "now+90" meant 90 s plus the 300 s interval in
    # AppDaemon 4.5.11, so the retry came after six and a half minutes.
    from apps.v2g_liberty.v2g_globals import get_local_now

    wait = (soon["start"] - get_local_now()).total_seconds()
    assert client.FIRST_POLL_FALLBACK_SECONDS - 5 < wait
    assert wait <= client.FIRST_POLL_FALLBACK_SECONDS
    assert soon["interval"] == client.POLLING_INTERVAL_SECONDS
    # The poll of the timer, not the first read with its retry handling.
    assert recurring.await_args_list[-1].args[2] == (
        client._ReservationsClient__poll_calendar_integration
    )


@pytest.mark.asyncio
async def test_a_first_read_that_works_keeps_the_regular_poll(
    mock_log_wrapper, monkeypatch
):
    client, _, _, _, _ = await _initialise_with_answers(monkeypatch, [_EVENTS])

    client.recurring_timer_mock.assert_awaited_once()
    assert client.recurring_timer_mock.await_args.kwargs["start"] == "now"


# ── CalDAV ─────────────────────────────────────────────────────────────────


@pytest.fixture
def caldav_settings(monkeypatch):
    from apps.v2g_liberty import constants as c

    monkeypatch.setattr(c, "TZ", timezone(timedelta(hours=1)), raising=False)
    monkeypatch.setattr(c, "CAR_MAX_SOC_IN_PERCENT", 80, raising=False)
    monkeypatch.setattr(c, "CAR_MAX_CAPACITY_IN_PERCENT", 97, raising=False)
    monkeypatch.setattr(c, "CAR_MIN_SOC_IN_PERCENT", 20, raising=False)
    monkeypatch.setattr(c, "CAR_CALENDAR_SOURCE", "remoteCaldav", raising=False)
    monkeypatch.setattr(
        c, "CALENDAR_ACCOUNT_INIT_URL", "https://dav.example/", raising=False
    )
    monkeypatch.setattr(c, "CALENDAR_ACCOUNT_USERNAME", "me", raising=False)
    monkeypatch.setattr(c, "CALENDAR_ACCOUNT_PASSWORD", "pw", raising=False)
    monkeypatch.setattr(c, "CAR_CALENDAR_NAME", "Car", raising=False)
    monkeypatch.setattr(ReservationsClient, "events_dismissed_statuses", {})


def _caldav_item(body: str):
    """A CalDAV item two days ahead; ``{day}`` in the body is that date."""
    from apps.v2g_liberty.v2g_globals import get_local_now

    day = (get_local_now() + timedelta(days=2)).strftime("%Y%m%d")
    ics = (
        "BEGIN:VCALENDAR\nVERSION:2.0\nPRODID:-//x//y//EN\nBEGIN:VEVENT\nUID:1\n"
        "DTSTAMP:20261218T100000Z\n" + body.format(day=day) + "\nSUMMARY:Trip\n"
        "END:VEVENT\nEND:VCALENDAR\n"
    )
    return caldav.Event(client=None, data=ics)


async def _read_caldav(items):
    """Initialise a CalDAV calendar that holds these items. Returns the
    result, the reservations sent and the DAVClient mock."""
    calendar = MagicMock()
    calendar.search = MagicMock(return_value=items)
    dav = MagicMock()
    dav.principal.return_value.calendar.return_value = calendar
    dav_class = MagicMock(return_value=dav)
    hass = AsyncMock()
    client = ReservationsClient(hass, event_bus=AsyncMock(spec=EventBus))
    sent = []

    async def record(v2g_events=None, v2g_args=None):
        sent.append(v2g_events)

    client.on("calendar_change", record)
    with (
        patch("apps.v2g_liberty.reservations_client.caldav.DAVClient", dav_class),
        patch(
            "apps.v2g_liberty.reservations_client.set_recurring_timer",
            AsyncMock(return_value="timer-1"),
        ),
    ):
        result = await client.initialise_calendar()
    return result, sent, dav_class


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, duration",
    [
        # RFC 5545 allows an item without DTEND: a start date alone is that
        # one day (shown until 23:59), a DURATION gives the end, and a start
        # time alone is a moment, stretched to the minimum of 30 minutes.
        ("DTSTART;VALUE=DATE:{day}", timedelta(hours=23, minutes=59)),
        ("DTSTART:{day}T090000Z\nDURATION:PT2H", timedelta(hours=2)),
        ("DTSTART:{day}T090000Z", timedelta(minutes=30)),
        # A moment at local midnight is no whole day either: it must not end
        # a minute before it starts.
        ("DTSTART;TZID=Europe/Amsterdam:{day}T000000", timedelta(minutes=30)),
        (
            (
                "DTSTART;TZID=Europe/Amsterdam:{day}T000000\n"
                "DTEND;TZID=Europe/Amsterdam:{day}T000000"
            ),
            timedelta(minutes=30),
        ),
    ],
)
async def test_a_caldav_item_without_dtend_is_read(
    mock_log_wrapper, caldav_settings, body, duration
):
    """Reading DTEND without a guard raised a KeyError, which ended the app's
    initialize() and, later, made every poll fail."""
    result, sent, _ = await _read_caldav([_caldav_item(body)])

    assert result == "Successfully connected"
    (event,) = sent[-1]
    assert event["end"] - event["start"] == duration


@pytest.mark.asyncio
async def test_an_unreadable_caldav_item_does_not_cost_the_others(
    mock_log_wrapper, caldav_settings
):
    broken = MagicMock()
    broken.icalendar_component = {}  # no DTSTART at all
    good = _caldav_item("DTSTART:{day}T090000Z\nDTEND:{day}T110000Z")

    result, sent, _ = await _read_caldav([broken, good])

    assert result == "Successfully connected"
    assert len(sent[-1]) == 1


@pytest.mark.asyncio
async def test_caldav_requests_have_a_time_out(mock_log_wrapper, caldav_settings):
    """Without one, a server that stops answering blocked the whole app: the
    CalDAV calls are synchronous, on AppDaemon's event loop."""
    _, _, dav_class = await _read_caldav([])
    assert (
        dav_class.call_args.kwargs["timeout"]
        == ReservationsClient.CALDAV_TIMEOUT_SECONDS
    )

    client = ReservationsClient(AsyncMock(), event_bus=AsyncMock(spec=EventBus))
    with patch(
        "apps.v2g_liberty.reservations_client.caldav.DAVClient", dav_class
    ) as tested:
        client.test_caldav_connection("https://dav.example/", "me", "pw")
    assert tested.call_args.kwargs["timeout"] == client.CALDAV_TIMEOUT_SECONDS


@pytest.mark.asyncio
async def test_switching_source_ends_the_old_poll(
    mock_log_wrapper, caldav_settings, monkeypatch
):
    """From an HA calendar to a CalDAV account that fails: the HA calendar's
    poll kept running, kept sending its items as the reservations and, at
    every poll, reported "Successfully connected" over the CalDAV error."""
    from apps.v2g_liberty import constants as c

    hass = AsyncMock()
    hass.call_service = AsyncMock(return_value=_EVENTS)
    client = ReservationsClient(hass, event_bus=AsyncMock(spec=EventBus))
    dav = MagicMock()
    dav.principal.side_effect = caldav.lib.error.AuthorizationError
    monkeypatch.setattr(
        c, "INTEGRATION_CALENDAR_ENTITY_NAME", "calendar.car", raising=False
    )
    with (
        patch(
            "apps.v2g_liberty.reservations_client.set_recurring_timer",
            AsyncMock(return_value="timer-ha"),
        ),
        patch(
            "apps.v2g_liberty.reservations_client.caldav.DAVClient", return_value=dav
        ),
    ):
        monkeypatch.setattr(c, "CAR_CALENDAR_SOURCE", "localIntegration", raising=False)
        assert await client.initialise_calendar() == "Successfully connected"

        monkeypatch.setattr(c, "CAR_CALENDAR_SOURCE", "remoteCaldav", raising=False)
        assert await client.initialise_calendar() == "Authorization error"

    hass.cancel_timer.assert_awaited_once_with("timer-ha", silent=True)
    assert client.poll_timer_id == ""
