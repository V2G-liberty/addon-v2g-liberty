"""main_app hands the reaction rules of a schedule to the engine and takes
them away when the schedule's timers go.

The engine runs in shadow, so these tests only pin the hand-over: install
on a schedule that carries rules (the engine bridges to it from the old
ones), clear on one that does not and on every cancel of the charging
timers. Without an engine (older tests, no wiring)
nothing changes.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.main_app import V2Gliberty

TEST_TZ = timezone(timedelta(hours=1))
TEST_NOW = datetime(2026, 2, 22, 12, 0, 0, tzinfo=TEST_TZ)


def _schedule(rules=None):
    schedule = {
        "values": [0.001] * 12,
        "duration": "PT1H",
        "start": (TEST_NOW + timedelta(hours=1)).isoformat(),
        "scheduler_info": {"scheduler": "StorageScheduler"},
        "reaction_rules": rules,
    }
    return schedule


@pytest.fixture
def v2g(monkeypatch):
    monkeypatch.setattr(c, "TZ", TEST_TZ, raising=False)
    monkeypatch.setattr(c, "EVENT_RESOLUTION", timedelta(minutes=5), raising=False)
    monkeypatch.setattr(c, "CAR_MAX_CAPACITY_IN_KWH", 60, raising=False)
    monkeypatch.setattr(c, "ROUNDTRIP_EFFICIENCY_FACTOR", 0.85, raising=False)

    hass = AsyncMock()
    hass.log = MagicMock()
    hass.get_state = AsyncMock(return_value="Automatic")
    hass.run_at = AsyncMock(return_value="handle")

    app = V2Gliberty(hass=hass, event_bus=MagicMock(), notifier=MagicMock())
    app.scheduling_timer_handles = []
    app.scheduling_timers_lock = asyncio.Lock()
    app.in_boost_to_reach_min_soc = False
    app.discharge_refused_reason = None
    app.evse_client_app = AsyncMock()
    app.evse_client_app.is_car_connected = AsyncMock(return_value=True)
    app.electric_vehicle = MagicMock()
    app.electric_vehicle.soc = 50
    app.handle_no_new_schedule = AsyncMock()
    app.reaction_engine = AsyncMock()
    with (
        patch("apps.v2g_liberty.main_app.cancel_timer_silent", AsyncMock()),
        patch("apps.v2g_liberty.main_app.get_local_now", return_value=TEST_NOW),
        patch.object(app, "_V2Gliberty__set_charge_power", AsyncMock()),
    ):
        yield app


@pytest.mark.asyncio
async def test_a_schedule_with_rules_installs_them(v2g):
    """Without clearing first: the engine keeps the previous rules until the
    new schedule starts, as the charger keeps the previous power."""
    rules = MagicMock(name="ReactionSchedule")
    await v2g._V2Gliberty__process_schedule(_schedule(rules))
    v2g.reaction_engine.install.assert_awaited_once_with(rules)
    v2g.reaction_engine.clear.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_schedule_without_rules_clears_the_old_ones(v2g):
    await v2g._V2Gliberty__process_schedule(_schedule(None))
    v2g.reaction_engine.install.assert_not_awaited()
    v2g.reaction_engine.clear.assert_awaited()


@pytest.mark.asyncio
async def test_cancelling_the_timers_clears_the_rules(v2g):
    """Leaving Automatic, a disconnect and a boost all cancel the timers;
    the rules go with them."""
    await v2g._V2Gliberty__cancel_charging_timers()
    v2g.reaction_engine.clear.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_rejected_schedule_installs_nothing(v2g):
    v2g.hass.get_state = AsyncMock(return_value="Max boost now")
    await v2g._V2Gliberty__process_schedule(_schedule(MagicMock()))
    v2g.reaction_engine.install.assert_not_awaited()


@pytest.mark.asyncio
async def test_processing_says_the_schedule_was_put_in_force(v2g):
    assert await v2g._V2Gliberty__process_schedule(_schedule(MagicMock())) is True


@pytest.mark.asyncio
async def test_a_refused_discharge_still_puts_the_schedule_in_force(v2g):
    """Only the prognosis is left undrawn: the timers and the rules are in."""
    v2g.discharge_refused_reason = "the charger refuses to discharge"
    rules = MagicMock(name="ReactionSchedule")
    assert await v2g._V2Gliberty__process_schedule(_schedule(rules)) is True
    v2g.reaction_engine.install.assert_awaited_once_with(rules)
    assert len(v2g.scheduling_timer_handles) == 13


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "why",
    [
        "the charge mode changed",
        "the charge mode changed while waiting for the timer lock",
        "the car is gone",
        "the soc is unknown",
        "no values",
        "an invalid fallback schedule",
        "a boost to the minimum soc runs",
    ],
)
async def test_a_schedule_turned_away_says_so_and_changes_nothing(v2g, why):
    """What the schedule request record calls rejected: the schedule came
    in, and the timers and the rules stay as they were."""
    schedule = _schedule(MagicMock())
    if why == "the charge mode changed":
        v2g.hass.get_state = AsyncMock(return_value="Max boost now")
    elif why == "the charge mode changed while waiting for the timer lock":
        v2g.hass.get_state = AsyncMock(side_effect=["Automatic", "Stop"])
    elif why == "the car is gone":
        v2g.evse_client_app.is_car_connected = AsyncMock(return_value=False)
    elif why == "the soc is unknown":
        v2g.electric_vehicle.soc = "unknown"
    elif why == "no values":
        del schedule["values"]
    elif why == "an invalid fallback schedule":
        schedule["scheduler_info"] = {"scheduler": "StorageFallbackScheduler"}
    elif why == "a boost to the minimum soc runs":
        v2g.in_boost_to_reach_min_soc = True
    v2g.scheduling_timer_handles = ["the previous schedule's timer"]

    assert await v2g._V2Gliberty__process_schedule(schedule) is False

    v2g.reaction_engine.install.assert_not_awaited()
    v2g.reaction_engine.clear.assert_not_awaited()
    assert v2g.scheduling_timer_handles == ["the previous schedule's timer"]


@pytest.mark.parametrize("rules", [MagicMock(name="ReactionSchedule"), None])
@pytest.mark.asyncio
async def test_a_failing_engine_does_not_stop_the_schedule(v2g, rules):
    """The engine runs in shadow: when it fails on a new schedule, the
    schedule still goes into force and its prognosis still reaches the
    chart."""
    v2g.reaction_engine.install.side_effect = RuntimeError("boom")
    v2g.reaction_engine.clear.side_effect = RuntimeError("boom")
    v2g.set_records_in_chart = AsyncMock()
    assert await v2g._V2Gliberty__process_schedule(_schedule(rules)) is True
    assert len(v2g.scheduling_timer_handles) == 13
    v2g.set_records_in_chart.assert_awaited_once()
    assert v2g.set_records_in_chart.await_args.kwargs["records"]


@pytest.mark.asyncio
async def test_without_an_engine_a_schedule_still_goes_through(v2g):
    v2g.reaction_engine = None
    await v2g._V2Gliberty__process_schedule(_schedule(MagicMock()))
    assert len(v2g.scheduling_timer_handles) == 13
