"""set_next_action reports every request for a schedule on the event bus,
for a recorder (dev tools): when it went out, what asked for it and what
came of it, where "schedule" means the plan was put in force, not that it
came in. Only when something listens."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.main_app import V2Gliberty

TZ = timezone(timedelta(hours=1))
T0 = datetime(2026, 12, 10, 12, 3, 41, tzinfo=TZ)
TOOK = timedelta(seconds=4)  # FlexMeasures, to answer
PROCESSING = timedelta(milliseconds=500)  # the app, to set the timers
START = "2026-12-10T12:05:00+01:00"


class Clock:
    def __init__(self):
        self.now = T0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def v2g(monkeypatch, clock):
    monkeypatch.setattr(c, "TZ", TZ, raising=False)
    monkeypatch.setattr(c, "EVENT_RESOLUTION", timedelta(minutes=5), raising=False)
    monkeypatch.setattr(c, "CAR_MIN_SOC_IN_PERCENT", 17, raising=False)
    monkeypatch.setattr(c, "CAR_MAX_SOC_IN_KWH", 50, raising=False)
    monkeypatch.setattr(c, "ALLOWED_DURATION_ABOVE_MAX_SOC", 12, raising=False)
    hass = AsyncMock()
    hass.log = MagicMock()
    hass.get_state = AsyncMock(return_value="Automatic")
    app = V2Gliberty(hass=hass, event_bus=MagicMock(), notifier=AsyncMock())
    # As it is: not async.
    app.notifier.clear_notification = MagicMock()
    app.in_boost_to_reach_min_soc = False
    app.back_to_max_soc = None
    app.unknown_car_ev_id = None
    app.calendar_targets = []
    app.timer_handle_set_next_action = None
    app.has_kicked_off = True
    app.evse_client_app = AsyncMock()
    app.evse_client_app.is_car_connected = AsyncMock(return_value=True)
    app.evse_client_app.try_get_new_soc_in_process = False
    app.electric_vehicle = MagicMock()
    app.electric_vehicle.soc = 50
    app.electric_vehicle.soc_kwh = 30.0
    app.fm_client_app = MagicMock()
    app.fm_client_app.fm_busy_getting_schedule = False
    app.fm_client_app.schedule_request_deferred = False
    app.fm_client_app.pop_deferred_schedule_request = MagicMock(return_value=False)
    answers(app, clock, {"start": START, "reaction_rules": object()})
    app.processing = processes(clock, puts_in_force=True)
    with (
        patch("apps.v2g_liberty.main_app.set_oneshot_timer", AsyncMock()),
        patch("apps.v2g_liberty.main_app.get_local_now", clock),
        patch.object(
            app,
            "_V2Gliberty__process_schedule",
            AsyncMock(side_effect=lambda schedule: app.processing(schedule)),
        ),
    ):
        yield app


def answers(app, clock, schedule):
    """FlexMeasures answers after TOOK with ``schedule``."""

    async def get_new_schedule(**kwargs):
        clock.now += TOOK
        return schedule

    app.fm_client_app.get_new_schedule = AsyncMock(side_effect=get_new_schedule)


def processes(clock, puts_in_force=None, raises=None):
    """Processing takes PROCESSING, then says whether the schedule was put
    in force, or raises."""

    def process(schedule):
        clock.now += PROCESSING
        if raises is not None:
            raise raises
        return puts_in_force

    return process


def reported(v2g) -> dict:
    v2g.event_bus.emit_event.assert_called_once()
    assert v2g.event_bus.emit_event.call_args.args == ("schedule_request",)
    return v2g.event_bus.emit_event.call_args.kwargs


@pytest.mark.asyncio
async def test_a_schedule_put_in_force_is_reported_with_its_reason(v2g):
    """arrived_at is when it came in, before the processing."""
    await v2g.set_next_action(v2g_args="significant_soc_change")
    assert reported(v2g) == {
        "sent_at": T0,
        "reason": "significant_soc_change",
        "outcome": "schedule",
        "arrived_at": T0 + TOOK,
        "schedule_start": START,
        "has_rules": True,
    }


@pytest.mark.asyncio
async def test_a_schedule_that_is_turned_away_is_rejected(v2g, clock):
    """The charge mode changed, the car left, a boost runs or the schedule
    is invalid: it came in, and nothing was put in force."""
    v2g.processing = processes(clock, puts_in_force=False)
    await v2g.set_next_action(v2g_args="timer")
    assert reported(v2g) == {
        "sent_at": T0,
        "reason": "timer",
        "outcome": "rejected",
        "arrived_at": T0 + TOOK,
        "schedule_start": START,
        "has_rules": True,
    }


@pytest.mark.asyncio
async def test_processing_that_raises_is_an_error_and_still_a_row(v2g, clock):
    """Whether the plan is in force is not known then; the request must not
    drop out of the record, and the exception goes on as before."""
    v2g.processing = processes(clock, raises=RuntimeError("no chart"))
    with pytest.raises(RuntimeError, match="no chart"):
        await v2g.set_next_action(v2g_args="timer")
    assert reported(v2g)["outcome"] == "error"
    assert reported(v2g)["arrived_at"] == T0 + TOOK


@pytest.mark.asyncio
async def test_the_fifteen_minute_refresh_is_a_timer(v2g):
    """AppDaemon hands a timer callback its kwargs as a dict."""
    await v2g.set_next_action({"__thread_id": "MainThread"})
    assert reported(v2g)["reason"] == "timer"


@pytest.mark.asyncio
async def test_a_call_without_a_source_is_unknown(v2g):
    await v2g.set_next_action()
    assert reported(v2g)["reason"] == "unknown"


@pytest.mark.asyncio
async def test_a_schedule_without_rules_says_so(v2g, clock):
    answers(v2g, clock, {"start": START, "reaction_rules": None})
    await v2g.set_next_action(v2g_args="timer")
    assert reported(v2g)["has_rules"] is False


@pytest.mark.asyncio
async def test_a_request_that_brings_nothing_is_none(v2g, clock):
    """It went out, and FlexMeasures gave no schedule or the request failed."""
    answers(v2g, clock, None)
    await v2g.set_next_action(v2g_args="handle_car_connect")
    assert reported(v2g) == {
        "sent_at": T0,
        "reason": "handle_car_connect",
        "outcome": "none",
        "arrived_at": None,
        "schedule_start": None,
        "has_rules": False,
    }


@pytest.mark.asyncio
async def test_a_request_that_raises_is_none(v2g):
    v2g.fm_client_app.get_new_schedule = AsyncMock(side_effect=TimeoutError())
    await v2g.set_next_action(v2g_args="timer")
    assert reported(v2g)["outcome"] == "none"


@pytest.mark.asyncio
async def test_without_a_client_nothing_went_out(v2g, clock):
    """At a start, before the login: not FlexMeasures giving no schedule."""
    answers(v2g, clock, None)
    v2g.fm_client_app.client = None
    await v2g.set_next_action(v2g_args="initialise")
    assert reported(v2g)["outcome"] == "not_sent"


@pytest.mark.asyncio
async def test_a_request_refused_while_another_is_in_flight_is_waiting(v2g, clock):
    """fm_client refuses it and remembers it; the request that follows the
    one in flight carries the reason deferred_schedule_request."""
    answers(v2g, clock, None)
    v2g.fm_client_app.fm_busy_getting_schedule = True
    v2g.fm_client_app.schedule_request_deferred = True
    await v2g.set_next_action(v2g_args="significant_soc_change")
    assert reported(v2g)["outcome"] == "waiting"
    assert reported(v2g)["reason"] == "significant_soc_change"


@pytest.mark.asyncio
async def test_a_lost_request_replaced_by_one_that_fails_is_none(v2g, clock):
    """Busy for longer than the client allows: fm_client sends a new request
    after all, and that one failing is no deferral."""
    answers(v2g, clock, None)
    v2g.fm_client_app.fm_busy_getting_schedule = True
    v2g.fm_client_app.schedule_request_deferred = False
    await v2g.set_next_action(v2g_args="timer")
    assert reported(v2g)["outcome"] == "none"


@pytest.mark.asyncio
async def test_without_a_listener_nothing_is_emitted(v2g):
    """The bus warns about an event nobody hears; a normal installation has
    no recorder."""
    v2g.event_bus.listeners.return_value = []
    await v2g.set_next_action(v2g_args="timer")
    v2g.event_bus.listeners.assert_called_with("schedule_request")
    v2g.event_bus.emit_event.assert_not_called()


@pytest.mark.asyncio
async def test_no_request_no_report(v2g):
    v2g.evse_client_app.is_car_connected = AsyncMock(return_value=False)
    await v2g.set_next_action(v2g_args="timer")
    v2g.event_bus.emit_event.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "given, source", [(None, "settings_change"), ("initialise", "initialise")]
)
async def test_a_kick_off_without_a_source_is_a_settings_change(v2g, given, source):
    """The settings savers in v2g_globals kick off without naming one."""
    with patch.object(v2g, "set_next_action", AsyncMock()) as set_next_action:
        await v2g.kick_off_v2g_liberty(**({} if given is None else {"v2g_args": given}))
    set_next_action.assert_awaited_once_with(v2g_args=source)
