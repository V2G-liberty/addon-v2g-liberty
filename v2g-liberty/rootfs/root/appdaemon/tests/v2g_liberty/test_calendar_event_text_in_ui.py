"""A calendar event whose text has & ' " < or > is one change, not one per poll.

The main app HTML-escaped the summary and description in the event dicts
themselves. Those are the reservations client's own, which it compares with
its next poll, so such an event differed every poll and every poll asked for
a new schedule. Seen on 12 and 13 December 2026: a schedule request every
5 minutes for a day and a half, for an event with an apostrophe in it.

The main app now escapes a copy, and the client sends copies, so no listener
can cause this again by changing the events it is given. The answer to the
dismiss question still reaches the main app's targets with copies.
"""

from datetime import timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.event_bus import EventBus
from apps.v2g_liberty.main_app import V2Gliberty
from apps.v2g_liberty.reservations_client import ReservationsClient
from apps.v2g_liberty.v2g_globals import get_local_now

TZ = timezone(timedelta(hours=1))
SUMMARY = "Sam's trip & back"
DESCRIPTION = 'Charge to 80% "before" <noon>'


@pytest.fixture(autouse=True)
def settings(monkeypatch):
    monkeypatch.setattr(c, "TZ", TZ, raising=False)
    monkeypatch.setattr(c, "CAR_CALENDAR_SOURCE", "localIntegration", raising=False)
    monkeypatch.setattr(
        c, "INTEGRATION_CALENDAR_ENTITY_NAME", "calendar.car", raising=False
    )
    monkeypatch.setattr(c, "CAR_MAX_SOC_IN_PERCENT", 80, raising=False)
    monkeypatch.setattr(c, "CAR_MAX_CAPACITY_IN_PERCENT", 97, raising=False)
    monkeypatch.setattr(c, "CAR_MIN_SOC_IN_PERCENT", 20, raising=False)
    monkeypatch.setattr(c, "CAR_MAX_CAPACITY_IN_KWH", 60, raising=False)
    monkeypatch.setattr(c, "EVENT_RESOLUTION", timedelta(minutes=15), raising=False)
    # A class attribute, so shared by every client: each test gets its own.
    monkeypatch.setattr(ReservationsClient, "events_dismissed_statuses", {})


@pytest.fixture
def main_app():
    hass = AsyncMock()
    hass.log = MagicMock()
    return V2Gliberty(hass=hass, event_bus=MagicMock(), notifier=AsyncMock())


def _calendar_answer():
    start = get_local_now().replace(microsecond=0) + timedelta(days=1)
    event = {
        "start": start.isoformat(),
        "end": (start + timedelta(hours=2)).isoformat(),
        "summary": SUMMARY,
        "description": DESCRIPTION,
    }
    return {"result": {"response": {"calendar.car": {"events": [event]}}}}


def _wired_client(main_app):
    """A reservations client whose changes go to the main app, as in the app,
    and the list of changes it sends."""
    hass = AsyncMock()
    hass.call_service = AsyncMock(return_value=_calendar_answer())
    client = ReservationsClient(hass, event_bus=AsyncMock(spec=EventBus))
    changes = []

    async def record(v2g_events=None, v2g_args=None):
        changes.append(v2g_args)

    client.on("calendar_change", record)
    client.on("calendar_change", main_app.handle_calendar_change)
    main_app.reservations_client = client
    main_app.notifier.clear_notification = MagicMock()
    main_app.has_kicked_off = False
    return client, changes


async def _poll(client, times=1):
    with patch.object(
        client, "_ReservationsClient__set_caldav_connection_status", AsyncMock()
    ):
        for _ in range(times):
            await client._ReservationsClient__poll_calendar_integration()


def _written_events(main_app):
    """The events in the last calendar written to the UI entity."""
    attributes = main_app.hass.set_state.await_args.kwargs["attributes"]
    return [e for day in attributes["v2g_ui_event_calendar"] for e in day["events"]]


@pytest.mark.asyncio
async def test_an_event_with_an_apostrophe_is_one_change_not_one_per_poll(main_app):
    answer = _calendar_answer()
    hass = AsyncMock()
    hass.call_service = AsyncMock(return_value=answer)
    client = ReservationsClient(hass, event_bus=AsyncMock(spec=EventBus))
    changes = []

    async def on_change(v2g_events=None, v2g_args=None):
        changes.append(v2g_args)
        # What the main app does with them first.
        await main_app._V2Gliberty__write_events_in_ui_entity(v2g_events=v2g_events)

    client.on("calendar_change", on_change)
    with patch.object(
        client, "_ReservationsClient__set_caldav_connection_status", AsyncMock()
    ):
        for _ in range(3):
            await client._ReservationsClient__poll_calendar_integration()

    assert changes == ["changed v2g_events"]


@pytest.mark.asyncio
async def test_what_a_listener_changes_in_the_events_is_not_a_calendar_change():
    hass = AsyncMock()
    hass.call_service = AsyncMock(return_value=_calendar_answer())
    client = ReservationsClient(hass, event_bus=AsyncMock(spec=EventBus))
    changes = []

    async def on_change(v2g_events=None, v2g_args=None):
        changes.append(v2g_args)
        for v2g_event in v2g_events:
            v2g_event["summary"] += " (seen)"
            v2g_event["dismissed"] = False

    client.on("calendar_change", on_change)
    with patch.object(
        client, "_ReservationsClient__set_caldav_connection_status", AsyncMock()
    ):
        for _ in range(3):
            await client._ReservationsClient__poll_calendar_integration()

    assert changes == ["changed v2g_events"]
    assert [e["summary"] for e in client.v2g_events] == [SUMMARY]


@pytest.mark.asyncio
async def test_a_dismissed_reservation_is_no_target_and_stays_dismissed(main_app):
    client, changes = _wired_client(main_app)
    await _poll(client)
    assert len(main_app.calendar_targets) == 1
    hid = client.v2g_events[0]["hash_id"]

    answer = f"{main_app.RESERVATION_ACTION_DISMISS}+{hid}"
    await main_app._cb_ask_user__dismiss_event_or_not(answer)
    await _poll(client, times=2)

    assert changes == ["changed v2g_events", "dismissed calendar event"]
    assert main_app.calendar_targets == []


@pytest.mark.asyncio
async def test_a_kept_reservation_stays_a_target_and_changes_nothing(main_app):
    client, changes = _wired_client(main_app)
    await _poll(client)
    [target] = main_app.calendar_targets
    hid = client.v2g_events[0]["hash_id"]

    answer = f"{main_app.RESERVATION_ACTION_KEEP}+{hid}"
    await main_app._cb_ask_user__dismiss_event_or_not(answer)
    await _poll(client, times=2)

    assert changes == ["changed v2g_events"]
    assert main_app.calendar_targets == [target]
    assert client.v2g_events[0]["dismissed"] is False


@pytest.mark.asyncio
async def test_the_ui_gets_the_text_escaped_and_the_events_keep_theirs(main_app):
    start = get_local_now() + timedelta(hours=3)
    event = {
        "start": start,
        "end": start + timedelta(hours=1),
        "summary": SUMMARY,
        "description": DESCRIPTION,
        "target_soc_percent": 80,
        "hash_id": "abc",
        "dismissed": None,
    }
    before = dict(event)

    write = main_app._V2Gliberty__write_events_in_ui_entity
    await write(v2g_events=[event])
    await write(v2g_events=[event])  # written again: escaped once, not twice

    assert event == before
    [shown] = _written_events(main_app)
    assert shown["summary"] == "Sam&apos;s trip &amp; back"
    assert shown["description"] == "Charge to 80% &quot;before&quot; &lt;noon&gt;"
    assert {k: v for k, v in shown.items() if k not in ("summary", "description")} == {
        k: v for k, v in before.items() if k not in ("summary", "description")
    }
