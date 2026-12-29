"""The boost to the minimum SoC must actually run.

It must survive a refused discharge. Found while testing the orphaned-timers
fix (2026-10-07): with the SoC below the minimum the boost starts; the user
then presses Max discharge, which the app refuses by switching back to
Automatic. That return sends 0 W to stop the manual mode — and the boost
flag, never cleared on leaving Automatic, told the next set_next_action that
the boost was still running. The charger stood at 0 W with the battery below
its minimum and the app did nothing until the car was unplugged or Stop was
pressed.

It must not start before the kick-off. Found in production (2026-12-10): a
restart with the car connected below its minimum. The charger reported the
SoC before the kick-off had activated the driver, which until then refuses
to charge. The boost never ran, but its flag stayed up and kept it from
starting again: the car stood still below its minimum and no schedule was
asked for, while the user had been told it was charging.

And when it still does not run, it is sent again. The driver can drop a
command without saying so (refused while inactive, or a 'start' skipped on a
state that still read charging), and the start-up case was not the first way
in which the flag ended up standing over a charger at rest. Rather than close
each way, the app looks: five minutes after the boost, a charger that neither
charges nor discharges, while the fuse guard leaves room, gets it again.

And when that does not help either, the user is told. The first time it is
sent again catches a dropped command; a second time means something the app
cannot fix, and the user had been told the car was charging.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.chargers.wallbox_quasar_1 import WallboxQuasar1Client
from apps.v2g_liberty.main_app import V2Gliberty

TEST_TZ = timezone(timedelta(hours=1))
TEST_NOW = datetime(2026, 2, 22, 12, 0, 0, tzinfo=TEST_TZ)


@pytest.fixture
def v2g(monkeypatch):
    monkeypatch.setattr(c, "TZ", TEST_TZ, raising=False)
    monkeypatch.setattr(c, "EVENT_RESOLUTION", timedelta(minutes=5), raising=False)
    monkeypatch.setattr(c, "CAR_MIN_SOC_IN_PERCENT", 17, raising=False)
    monkeypatch.setattr(c, "CAR_MAX_SOC_IN_KWH", 50, raising=False)
    monkeypatch.setattr(c, "CAR_MAX_CAPACITY_IN_KWH", 58, raising=False)
    monkeypatch.setattr(c, "ROUNDTRIP_EFFICIENCY_FACTOR", 0.85, raising=False)
    monkeypatch.setattr(c, "CHARGER_MAX_CHARGE_POWER", 3900, raising=False)
    monkeypatch.setattr(c, "DATE_TIME_FORMAT", "%H:%M", raising=False)

    hass = AsyncMock()
    hass.log = MagicMock()
    app = V2Gliberty(hass=hass, event_bus=MagicMock(), notifier=AsyncMock())
    # As it is: not async.
    app.notifier.clear_notification = MagicMock()

    app.mode = "Automatic"
    hass.get_state = AsyncMock(side_effect=lambda *a, **k: app.mode)

    app.scheduling_timer_handles = []
    app.scheduling_timers_lock = asyncio.Lock()
    app.in_boost_to_reach_min_soc = False
    app.back_to_max_soc = None
    app.unknown_car_ev_id = None
    app.timer_handle_set_next_action = None
    app.has_kicked_off = True
    app.evse_client_app = AsyncMock(is_released=False)
    app.evse_client_app.is_car_connected = AsyncMock(return_value=True)
    app.evse_client_app.try_get_new_soc_in_process = False
    app.electric_vehicle = MagicMock()
    app.electric_vehicle.soc = 10
    app.electric_vehicle.soc_kwh = 5.8
    return app


@pytest.mark.asyncio
async def test_refused_discharge_does_not_end_the_boost_to_min_soc(v2g):
    boost = AsyncMock()
    power = AsyncMock()
    handle_mode_change = v2g._V2Gliberty__handle_charge_mode_change

    with (
        patch("apps.v2g_liberty.main_app.get_local_now", return_value=TEST_NOW),
        patch("apps.v2g_liberty.main_app.set_oneshot_timer", AsyncMock()),
        patch.object(v2g, "_V2Gliberty__start_max_charge_now", boost),
        patch.object(v2g, "_V2Gliberty__set_charge_power", power),
        patch.object(v2g, "_V2Gliberty__clear_all_soc_chart_lines", AsyncMock()),
        patch.object(v2g, "_V2Gliberty__reset_no_new_schedule", AsyncMock()),
        patch.object(v2g, "set_records_in_chart", AsyncMock()),
    ):
        # SoC 10% < 17% in Automatic: the boost starts.
        await v2g.set_next_action()
        assert boost.await_count == 1

        # The user presses Max discharge. The refusal itself (set_next_action
        # in that mode switching back to Automatic) is not what is tested
        # here, so it is stubbed; its effect is the next handler call.
        v2g.mode = "Max discharge now"
        with patch.object(v2g, "set_next_action", AsyncMock()):
            await handle_mode_change(
                None, None, {"state": "Automatic"}, {"state": v2g.mode}, {}
            )

        # Back to Automatic: the manual mode is reset to 0 W ...
        v2g.mode = "Automatic"
        await handle_mode_change(
            None, None, {"state": "Max discharge now"}, {"state": v2g.mode}, {}
        )
        assert power.await_args.args[0]["charge_power"] == 0

    # ... and the boost must start again, because the battery is still
    # below its minimum. Before the fix it did not: the charger stayed at 0 W.
    assert boost.await_count == 2
    assert v2g.in_boost_to_reach_min_soc is True


async def _kick_off(v2g, activate):
    """A start-up: a SoC report before the kick-off, then the kick-off, which
    activates the driver with `activate`. Returns the order in which the
    driver was activated and the boost started."""
    order = []

    async def activate_and_note(*_args, **_kwargs):
        await activate()
        order.append("activate")

    async def boost_and_note(*_args, **_kwargs):
        order.append("boost")

    v2g.has_kicked_off = False
    v2g.evse_client_app.set_active = AsyncMock(side_effect=activate_and_note)
    with (
        patch("apps.v2g_liberty.main_app.get_local_now", return_value=TEST_NOW),
        patch("apps.v2g_liberty.main_app.set_oneshot_timer", AsyncMock()),
        patch.object(v2g, "_V2Gliberty__start_max_charge_now", boost_and_note),
        patch.object(v2g, "set_records_in_chart", AsyncMock()),
    ):
        # The SoC the charger reports while the app starts, before the kick-off.
        await v2g.set_next_action(v2g_args="significant_soc_change")
        assert order == []
        assert v2g.in_boost_to_reach_min_soc is False

        await v2g.kick_off_v2g_liberty(v2g_args="initialise")
    return order


@pytest.mark.asyncio
async def test_the_boost_waits_for_the_kick_off(v2g):
    async def activate():
        pass

    # Once, and only with the driver active.
    assert await _kick_off(v2g, activate) == ["activate", "boost"]
    assert v2g.in_boost_to_reach_min_soc is True


@pytest.mark.asyncio
async def test_a_soc_change_during_activation_starts_no_boost(v2g):
    """The kick-off counts as done only once the driver is active."""

    async def activate():
        # A SoC change that lands while the driver is being activated.
        await v2g.set_next_action(v2g_args="significant_soc_change")

    assert await _kick_off(v2g, activate) == ["activate", "boost"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["activation", "reading the charge mode"])
async def test_a_failed_kick_off_does_not_silence_the_app(v2g, failing):
    """The error goes to the log (v2g_app catches it); the app must still act
    on the next change, as before, instead of waiting for a kick-off that
    already happened."""
    v2g.has_kicked_off = False
    if failing == "activation":
        v2g.evse_client_app.set_active = AsyncMock(side_effect=RuntimeError("modbus"))
    else:
        v2g.hass.get_state = AsyncMock(side_effect=RuntimeError("websocket"))

    with pytest.raises(RuntimeError):
        await v2g.kick_off_v2g_liberty(v2g_args="initialise")

    assert v2g.has_kicked_off is True


BOOST_W = 3900  # CHARGER_MAX_CHARGE_POWER in the fixture
SENT_AGAIN = [0, BOOST_W]


@pytest.fixture
def at_rest(v2g):
    """The charger neither charges nor discharges, whatever it is sent."""
    v2g.evse_client_app.is_charging = AsyncMock(return_value=False)
    v2g.evse_client_app.is_discharging = AsyncMock(return_value=False)
    return v2g


async def _look(v2g, minutes, times=1):
    """set_next_action, `minutes` after the boost started (at 0), `times`
    at once."""
    with (
        patch(
            "apps.v2g_liberty.main_app.get_local_now",
            return_value=TEST_NOW + timedelta(minutes=minutes),
        ),
        patch("apps.v2g_liberty.main_app.set_oneshot_timer", AsyncMock()),
        patch.object(v2g, "set_records_in_chart", AsyncMock()),
    ):
        await asyncio.gather(
            *(v2g.set_next_action(v2g_args="test") for _ in range(times))
        )


def _sent(v2g):
    """The powers that reached the driver, in order."""
    return [
        call.kwargs["charge_power"]
        for call in v2g.evse_client_app.start_charge_with_power.await_args_list
    ]


@pytest.mark.asyncio
async def test_a_boost_that_does_not_run_is_sent_again(at_rest):
    await _look(at_rest, 0)
    assert _sent(at_rest) == [BOOST_W]

    await _look(at_rest, 5)

    # 0 W first, so the driver cannot skip the boost as a setpoint it holds.
    assert _sent(at_rest) == [BOOST_W, *SENT_AGAIN]
    assert at_rest.in_boost_to_reach_min_soc is True


@pytest.mark.asyncio
async def test_the_charger_gets_five_minutes_each_time(at_rest):
    await _look(at_rest, 0)
    await _look(at_rest, 4)
    assert _sent(at_rest) == [BOOST_W]

    await _look(at_rest, 5)
    await _look(at_rest, 9)
    assert _sent(at_rest) == [BOOST_W, *SENT_AGAIN]

    await _look(at_rest, 10)
    assert _sent(at_rest) == [BOOST_W, *SENT_AGAIN, *SENT_AGAIN]


@pytest.mark.asyncio
async def test_a_boost_that_runs_is_left_alone(at_rest):
    at_rest.evse_client_app.is_charging = AsyncMock(return_value=True)
    await _look(at_rest, 0)
    await _look(at_rest, 5)
    await _look(at_rest, 20)
    assert _sent(at_rest) == [BOOST_W]


@pytest.mark.asyncio
async def test_a_discharge_is_stopped_and_the_boost_follows(at_rest):
    """Sent again while the polled state still reads discharging, the boost
    would be stopped by the fail-safe in the same call."""
    await _look(at_rest, 0)
    at_rest.evse_client_app.is_discharging = AsyncMock(return_value=True)
    await _look(at_rest, 5)
    assert _sent(at_rest) == [BOOST_W, 0]  # the fail-safe

    at_rest.evse_client_app.is_discharging = AsyncMock(return_value=False)
    await _look(at_rest, 10)
    assert _sent(at_rest) == [BOOST_W, 0, *SENT_AGAIN]


@pytest.mark.asyncio
async def test_no_room_on_the_connection_is_no_reason_to_send_again(at_rest):
    """The fuse guard holds the charge at 0 W, so the charger rightly stands
    still; the fuse guard re-applies the boost itself once there is room."""
    at_rest.fuse_guard = MagicMock(charge_limit_w=0)
    at_rest.fuse_guard.clip = AsyncMock(
        side_effect=lambda power_w, source="": SimpleNamespace(allowed_w=0)
    )
    await _look(at_rest, 0)
    await _look(at_rest, 5)
    await _look(at_rest, 20)
    assert _sent(at_rest) == [0]


@pytest.mark.asyncio
async def test_concurrent_calls_send_it_again_once(at_rest):
    async def not_charging():
        await asyncio.sleep(0)  # reading the state can wait on the charger
        return False

    at_rest.evse_client_app.is_charging = AsyncMock(side_effect=not_charging)
    await _look(at_rest, 0)
    await _look(at_rest, 5, times=2)
    assert _sent(at_rest) == [BOOST_W, *SENT_AGAIN]


@pytest.mark.asyncio
async def test_zero_first_makes_the_quasar_write_the_boost_again(monkeypatch):
    """Why 0 W goes first. The Quasar driver skips a setpoint it believes it
    holds, so after a charger that stopped by itself the boost alone does not
    write it again; preceded by 0 W it does, after a 'start'."""
    monkeypatch.setattr(c, "CHARGER_MAX_CHARGE_POWER", BOOST_W)
    hass = MagicMock()
    for name in ("set_state", "run_every", "run_in", "get_state", "cancel_timer"):
        setattr(hass, name, AsyncMock())
    quasar = WallboxQuasar1Client(hass, MagicMock(), MagicMock())
    quasar._am_i_active = True
    quasar._clock = lambda: 1000.0
    quasar.is_car_connected = AsyncMock(return_value=True)
    quasar._recovery_probe = MagicMock(is_armed=False)
    quasar._take_control = AsyncMock()
    quasar._get_and_process_registers = AsyncMock()
    quasar._MCE_CHARGER_STATE.current_value = 4  # paused
    quasar.requested_charge_power = BOOST_W
    quasar._modbus_write = AsyncMock(
        return_value=SimpleNamespace(isError=lambda: False)
    )

    def writes():
        return [
            (call.kwargs["address"], call.kwargs["value"])
            for call in quasar._modbus_write.await_args_list
        ]

    action, setpoint = (
        quasar.SET_ACTION_REGISTER,
        quasar.CHARGER_SET_CHARGE_POWER_REGISTER,
    )
    start, stop = quasar.ACTIONS["start_charging"], quasar.ACTIONS["stop_charging"]

    await quasar.start_charge_with_power(BOOST_W, source="boost alone")
    assert writes() == [(action, start)]

    quasar._modbus_write.reset_mock()
    await quasar.start_charge_with_power(0, source="test")
    await quasar.start_charge_with_power(BOOST_W, source="test")
    assert writes() == [
        (action, stop),
        (setpoint, 0),
        (action, start),
        (setpoint, BOOST_W),
    ]


# ── Telling the user ──────────────────────────────────────────────────


@pytest.fixture
def stalled(at_rest):
    """at_rest, with the notifier's clear_notification as it is: not async,
    and a schedule request that brings nothing, for when the boost ends."""
    at_rest.notifier.clear_notification = MagicMock()
    at_rest.fm_client_app = MagicMock(fm_busy_getting_schedule=False)
    at_rest.fm_client_app.get_new_schedule = AsyncMock(return_value=None)
    return at_rest


def _told(v2g):
    """The tags of the notifications the user got, in order."""
    return [call.kwargs["tag"] for call in v2g.notifier.notify_user.await_args_list]


def _cleared(v2g):
    """The tags of the notifications that were cleared, in order."""
    return [
        call.kwargs["tag"] for call in v2g.notifier.clear_notification.call_args_list
    ]


@pytest.mark.asyncio
async def test_the_user_is_told_when_sending_it_again_does_not_help(stalled):
    await _look(stalled, 0)
    await _look(stalled, 5)  # sent again: a dropped command is caught here
    assert _told(stalled) == ["battery_too_low"]

    await _look(stalled, 10)  # sent again a second time: tell the user

    assert _told(stalled) == ["battery_too_low", "boost_not_running"]
    # "Charging until ..." is no longer true.
    assert _cleared(stalled) == ["battery_too_low"]
    notification = stalled.notifier.notify_user.await_args.kwargs
    assert "(10%)" in notification["message"] and "17%" in notification["message"]
    assert notification["send_to_all"] is True

    # Once: it stays while the charger does not charge.
    for minutes in (15, 20, 25):
        await _look(stalled, minutes)
    assert _told(stalled) == ["battery_too_low", "boost_not_running"]


@pytest.mark.asyncio
async def test_a_boost_that_gets_going_when_sent_again_tells_nothing(stalled):
    await _look(stalled, 0)
    await _look(stalled, 5)
    stalled.evse_client_app.is_charging = AsyncMock(return_value=True)
    for minutes in (10, 15, 20):
        await _look(stalled, minutes)

    assert _told(stalled) == ["battery_too_low"]
    # Nothing to clear either: a running boost does not reach the phones.
    assert _cleared(stalled) == []


@pytest.mark.asyncio
async def test_a_charger_that_charges_after_the_user_was_told_clears_it(stalled):
    for minutes in (0, 5, 10):
        await _look(stalled, minutes)
    assert _told(stalled) == ["battery_too_low", "boost_not_running"]

    stalled.evse_client_app.is_charging = AsyncMock(return_value=True)
    for minutes in (15, 20, 25):
        await _look(stalled, minutes)

    # Once, at the first check that finds it charging.
    assert _cleared(stalled) == ["battery_too_low", "boost_not_running"]


@pytest.mark.asyncio
async def test_a_charge_in_between_starts_the_count_again(stalled):
    await _look(stalled, 0)
    await _look(stalled, 5)  # 1
    stalled.evse_client_app.is_charging = AsyncMock(return_value=True)
    await _look(stalled, 10)  # charging: back to 0
    stalled.evse_client_app.is_charging = AsyncMock(return_value=False)
    await _look(stalled, 15)  # 1
    assert _told(stalled) == ["battery_too_low"]

    await _look(stalled, 20)  # 2
    assert _told(stalled) == ["battery_too_low", "boost_not_running"]


@pytest.mark.asyncio
async def test_a_new_boost_starts_the_count_again(stalled):
    await _look(stalled, 0)
    await _look(stalled, 5)  # 1
    stalled.electric_vehicle.soc = 17  # the minimum: this boost ends
    await _look(stalled, 6)
    stalled.electric_vehicle.soc = 16  # below it again: a new boost
    await _look(stalled, 7)
    await _look(stalled, 12)  # 1 for this boost, not 2

    assert _told(stalled) == ["battery_too_low", "battery_too_low"]


@pytest.mark.asyncio
async def test_no_room_on_the_connection_tells_nothing(stalled):
    """Standing still is right then; see the test above with the same name."""
    stalled.fuse_guard = MagicMock(charge_limit_w=0)
    stalled.fuse_guard.clip = AsyncMock(
        side_effect=lambda power_w, source="": SimpleNamespace(allowed_w=0)
    )
    for minutes in (0, 5, 10, 15, 30):
        await _look(stalled, minutes)

    assert _told(stalled) == ["battery_too_low"]


@pytest.mark.asyncio
async def test_reaching_the_minimum_clears_it(stalled):
    for minutes in (0, 5, 10):
        await _look(stalled, minutes)
    stalled.electric_vehicle.soc = 17
    await _look(stalled, 15)

    assert _cleared(stalled) == ["battery_too_low", "boost_not_running"]


@pytest.mark.asyncio
async def test_unplugging_clears_it(stalled):
    stalled._V2Gliberty__cancel_charging_timers = AsyncMock()
    stalled._V2Gliberty__clear_all_soc_chart_lines = AsyncMock()

    await stalled._V2Gliberty__handle_car_disconnect()

    assert "boost_not_running" in _cleared(stalled)


@pytest.mark.asyncio
@pytest.mark.parametrize("new_mode", ["Stop", "Max boost now", "Max discharge now"])
async def test_leaving_automatic_clears_it(stalled, new_mode):
    """The app stops trying, so "keeps trying" is no longer true; for instance
    when the user answers the notification by pressing Stop."""
    with (
        patch.object(stalled, "set_next_action", AsyncMock()),
        patch.object(stalled, "_V2Gliberty__clear_all_soc_chart_lines", AsyncMock()),
        patch.object(stalled, "_V2Gliberty__cancel_charging_timers", AsyncMock()),
        patch.object(stalled, "_V2Gliberty__reset_no_new_schedule", AsyncMock()),
    ):
        await stalled._V2Gliberty__handle_charge_mode_change(
            None, None, {"state": "Automatic"}, {"state": new_mode}, {}
        )

    assert _cleared(stalled) == ["boost_not_running"]


@pytest.mark.asyncio
async def test_disconnecting_the_charger_from_the_ui_clears_it(stalled):
    with patch.object(stalled, "_V2Gliberty__reset_no_new_schedule", AsyncMock()):
        await stalled._V2Gliberty__disconnect_charger()

    assert "boost_not_running" in _cleared(stalled)


@pytest.mark.asyncio
async def test_a_boost_ended_while_it_is_sent_again_tells_nothing(stalled):
    """A Stop or a disconnect while the boost is sent again ends it; "keeps
    trying" is then no longer true."""
    await _look(stalled, 0)
    await _look(stalled, 5)

    async def stop_meanwhile(*_args, **_kwargs):
        stalled.in_boost_to_reach_min_soc = False

    stalled.evse_client_app.start_charge_with_power = AsyncMock(
        side_effect=stop_meanwhile
    )
    await _look(stalled, 10)

    assert "boost_not_running" not in _told(stalled)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("in_boost", "cleared"),
    [(False, ["boost_not_running"]), (True, [])],
    ids=["restart", "settings save during a boost"],
)
async def test_the_kick_off_clears_a_notification_left_from_before(
    v2g, in_boost, cleared
):
    """After a restart no boost runs, so the notification is left over. A
    settings save during a boost kicks off too; then it may still be true."""
    v2g.notifier.clear_notification = MagicMock()
    v2g.in_boost_to_reach_min_soc = in_boost
    with patch.object(v2g, "set_next_action", AsyncMock()):
        await v2g.kick_off_v2g_liberty(v2g_args="initialise")
    assert _cleared(v2g) == cleared
