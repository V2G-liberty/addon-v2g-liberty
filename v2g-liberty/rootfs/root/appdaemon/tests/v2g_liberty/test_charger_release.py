"""Giving control of the Quasar to the Wallbox app, and taking it back.

Pause used to give control away. The charger then turns its autostart on, so
a car plugged in during Pause charged at full power beside an app that said
"Pause". Pause now keeps control, and giving it away is a separate step.
While released the app must not write at all: any write could stop the
user's charge or take control back unasked. These tests run the real driver
down to a fake Modbus client and look at what reached the registers.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from pymodbus.exceptions import ModbusException

from apps.dev_tools.charger_scenarios import (
    REG_SOC,
    REG_STATE,
    STATE_CHARGING,
    STATE_DISCONNECTED,
    STATE_PAUSED,
)
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.chargers.wallbox_quasar_1 import WallboxQuasar1Client
from apps.v2g_liberty.main_app import V2Gliberty

CONTROL, AUTOSTART, ACTION, SETPOINT = 81, 82, 257, 260
REMOTE, USER = 1, 0
START, STOP = 1, 2


class FakeQuasar:
    """Registers that behave as the charger does when control is given."""

    connected = True

    def __init__(self):
        self.store = {REG_STATE: STATE_PAUSED, CONTROL: USER, AUTOSTART: 1}
        self.writes = []
        self.dead_at = None  # the register whose write gets no answer
        self.lands_anyway = False  # ... but is carried out all the same
        self.refused = set()  # registers the charger refuses
        self.on_write = None

    async def connect(self):
        return True

    async def read_holding_registers(self, address, count=1, device_id=1):
        return SimpleNamespace(
            registers=[self.store.get(address + i, 0) for i in range(count)],
            isError=lambda: False,
        )

    async def write_register(self, address, value, device_id=1):
        self.writes.append((address, value))
        if address == self.dead_at:
            if self.lands_anyway:
                self.store[address] = value
            raise ModbusException("no answer")
        if address in self.refused:
            return SimpleNamespace(isError=lambda: True)
        self.store[address] = value
        if (address, value) == (CONTROL, USER):
            self.store[AUTOSTART] = 1
        # What happens in the app before the answer is back.
        if self.on_write is not None:
            await self.on_write(address, value)
        return SimpleNamespace(isError=lambda: False)

    def close(self):
        pass


@pytest.fixture
def quasar(monkeypatch):
    monkeypatch.setattr(c, "CHARGER_MAX_CHARGE_POWER", 7400)
    monkeypatch.setattr(c, "CHARGER_MAX_DISCHARGE_POWER", 7400)
    hass = MagicMock()
    for name in ("set_state", "run_every", "run_in", "get_state", "cancel_timer"):
        setattr(hass, name, AsyncMock())
    hass.timer_running = AsyncMock(return_value=False)
    evse = WallboxQuasar1Client(hass, MagicMock(), MagicMock())
    evse.v2g_main_app = AsyncMock()
    evse.modbus_exception_counter = 0
    evse.WAIT_AFTER_MODBUS_READ_IN_MS = 0
    evse.SETTLE_CONTROL_INTERVAL_SECONDS = 0
    evse.get_car_remaining_range = AsyncMock(return_value=100)
    evse.client = FakeQuasar()
    evse._mb_client._mbc = evse.client
    evse._MCE_CHARGER_STATE.current_value = STATE_PAUSED
    evse._am_i_active = True
    return evse


def _announced(evse) -> list:
    return [
        call.kwargs["is_released"]
        for call in evse.event_bus.emit_event.call_args_list
        if call.args == ("charger_control_change",)
    ]


@pytest_asyncio.fixture
async def released(quasar):
    assert await quasar.give_control() is None
    quasar.client.writes.clear()
    quasar.event_bus.emit_event.reset_mock()
    return quasar


# ── Pause ───────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_pause_stops_and_keeps_control(quasar):
    """Also at a start in Pause, with the charger still in the user's hands."""
    await quasar.set_inactive()

    store = quasar.client.store
    assert (store[CONTROL], store[AUTOSTART]) == (REMOTE, 0)
    assert (store[ACTION], store[SETPOINT]) == (STOP, 0)
    assert quasar.is_active is False
    assert quasar.is_released is False


@pytest.mark.asyncio
async def test_a_charger_that_comes_back_in_pause_is_taken(quasar):
    """The Pause pressed during the outage never reached it."""
    quasar._am_i_active = False
    await quasar._handle_charger_recovered()
    assert quasar.client.store[CONTROL] == REMOTE
    assert quasar.client.store[ACTION] == STOP


# ── Giving control ──────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_giving_control_stops_first(quasar):
    assert await quasar.give_control() is None

    assert quasar.client.writes == [(ACTION, STOP), (SETPOINT, 0), (CONTROL, USER)]
    assert quasar.is_released is True
    assert quasar.is_active is False
    assert _announced(quasar) == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize("dead_at", [ACTION, SETPOINT, CONTROL])
async def test_a_charger_that_does_not_answer_is_not_released(quasar, dead_at):
    quasar.client.dead_at = dead_at
    assert await quasar.give_control() == quasar.NO_RESPONSE
    assert quasar.is_released is False
    assert _announced(quasar) == []
    # Nothing goes out behind the write that failed.
    assert quasar.client.writes[-1][0] == dead_at


@pytest.mark.asyncio
async def test_a_refused_handover_is_not_a_release(quasar):
    quasar.client.refused = {CONTROL}
    assert await quasar.give_control() is not None
    assert quasar.is_released is False


@pytest.mark.asyncio
async def test_a_charger_in_error_can_still_be_given_away(quasar):
    quasar.client.refused = {ACTION, SETPOINT}
    assert await quasar.give_control() is None
    assert quasar.client.store[CONTROL] == USER


@pytest.mark.asyncio
async def test_a_command_on_its_way_does_not_land_behind_the_handover(quasar):
    """A command that is still taking control when the user gives it away."""
    given = []

    async def give_meanwhile(address, value):
        if (address, value) == (CONTROL, REMOTE):
            quasar.client.on_write = None
            given.append(await quasar.give_control())

    quasar.client.on_write = give_meanwhile
    quasar.client.store[AUTOSTART] = 1
    await quasar.start_charge_with_power(3900, source="a schedule in flight")

    assert given == [None]
    assert quasar.client.writes[-1] == (CONTROL, USER)


@pytest.mark.asyncio
@pytest.mark.parametrize("at", [(ACTION, STOP), (CONTROL, USER)])
async def test_a_set_active_during_the_handover_has_the_last_word(quasar, at):
    """An automation switches to Automatic while control is being given."""

    async def activate_meanwhile(address, value):
        if (address, value) == at:
            quasar.client.on_write = None
            await quasar._take_control()
            quasar._am_i_active = True
            quasar._is_released = False

    quasar.client.on_write = activate_meanwhile
    assert await quasar.give_control() == quasar.CHARGE_MODE_CHANGED
    assert quasar.is_released is False


@pytest.mark.asyncio
async def test_a_set_active_counts_also_when_the_charger_does_not_answer(quasar):
    async def no_answer(address, value, device_id=1):
        quasar._am_i_active = True
        raise ModbusException("no answer")

    quasar.client.write_register = no_answer
    assert await quasar.give_control() == quasar.CHARGE_MODE_CHANGED


# ── Released: read only ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_nothing_is_written_while_released(released):
    client = released.client
    released._failed_setpoint = 3900  # one that failed at the last moment

    await released._base_polling({})
    for state in (STATE_DISCONNECTED, STATE_PAUSED, STATE_DISCONNECTED, STATE_CHARGING):
        client.store[REG_STATE] = state
        await released._minimal_polling({})
    await released._base_polling({})
    await released.stop_charging()  # Unplug
    await released.set_inactive()  # what a settings save in Pause comes down to
    await released.complete_init()
    await released.start_charge_with_power(3900, source="test")

    assert client.writes == []
    assert released.is_released is True


@pytest.mark.asyncio
async def test_plugging_in_while_released_is_no_charger_problem(released):
    """The Quasar gives no SoC until it charges. Waiting for one ended in the
    timeout that counts as a crashed charger."""
    released._force_get_register = AsyncMock()
    released.client.store[REG_STATE] = STATE_DISCONNECTED
    await released._minimal_polling({})
    released.client.store[REG_STATE] = STATE_PAUSED
    await released._minimal_polling({})

    released._force_get_register.assert_not_awaited()
    assert await released.get_car_soc() == "unavailable"

    # Once it charges, the poll picks the SoC up.
    released.client.store.update({REG_STATE: STATE_CHARGING, REG_SOC: 42})
    await released._base_polling({})
    assert await released.get_car_soc() == 42


@pytest.mark.asyncio
async def test_a_soc_reading_cut_short_by_the_release_is_no_charger_problem(released):
    released.MAX_CHARGER_ERROR_STATE_DURATION_IN_SECONDS = 0.25
    released._handle_un_recoverable_error = AsyncMock()
    assert await released._force_get_register(REG_SOC, 2, 97) is None
    released._handle_un_recoverable_error.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_soc_reading_cut_short_by_pause_is_no_charger_problem(quasar):
    """The charger stops charging, so it reports 0 % from there on."""
    quasar._handle_un_recoverable_error = AsyncMock()
    reading = asyncio.create_task(quasar._get_car_soc(do_not_use_cache=True))
    while (ACTION, START) not in quasar.client.writes:
        await asyncio.sleep(0)
    await quasar.set_inactive()

    # Well within the 60 s after which a reading without a value is a fault.
    assert await asyncio.wait_for(reading, timeout=5) == "unavailable"
    quasar._handle_un_recoverable_error.assert_not_awaited()
    assert quasar.client.store[ACTION] == STOP
    assert quasar.client.store[SETPOINT] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("is_active", [True, False])
async def test_a_soc_reading_that_fails_by_itself_is_a_charger_problem(
    quasar, is_active
):
    """Also in Pause: plugging in a car starts a reading there too."""
    quasar._am_i_active = is_active
    quasar.MAX_CHARGER_ERROR_STATE_DURATION_IN_SECONDS = 0.25
    quasar._handle_un_recoverable_error = AsyncMock()
    assert await quasar._force_get_register(REG_SOC, 2, 97) is None
    quasar._handle_un_recoverable_error.assert_awaited_once()


# ── Taking control back ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_taking_over_ends_in_pause(released):
    assert await released.take_control() is None

    store = released.client.store
    assert (store[CONTROL], store[AUTOSTART], store[ACTION]) == (REMOTE, 0, STOP)
    assert released.is_released is False
    assert released.is_active is False
    assert _announced(released) == [False]


@pytest.mark.asyncio
async def test_a_take_over_that_fails_leaves_it_released(released):
    released.client.dead_at = CONTROL
    assert await released.take_control() == released.NO_RESPONSE
    assert released.is_released is True
    assert _announced(released) == []


@pytest.mark.asyncio
async def test_another_charge_mode_takes_control_back(released):
    released._set_poll_strategy = AsyncMock()
    released._get_car_soc = AsyncMock(return_value=50)
    await released.set_active()
    assert released.client.store[CONTROL] == REMOTE
    assert released.is_released is False
    assert _announced(released) == [False]


@pytest.mark.asyncio
async def test_replacing_the_driver_ends_the_release(released):
    """Another charger type is chosen: the notification must not stay."""
    await released.shutdown()
    assert _announced(released) == [False]
    assert released.client.writes == []


# ── A write without an answer that lands all the same ───────────────────


def _answers_again(evse):
    evse.client.dead_at = None
    evse.client.writes.clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("poll", ["_minimal_polling", "_base_polling"])
async def test_a_failed_take_over_that_landed_is_given_back(released, poll):
    """Seen with a charger that froze: the app said "released", while the
    charger had taken the command after all and refused the Wallbox app."""
    released.client.dead_at = CONTROL
    released.client.lands_anyway = True
    assert await released.take_control() is not None
    assert released.client.store[CONTROL] == REMOTE

    _answers_again(released)
    await getattr(released, poll)({})
    assert released.client.writes == [(CONTROL, USER)]
    assert released.is_released is True

    # Once is enough.
    await getattr(released, poll)({})
    assert released.client.writes == [(CONTROL, USER)]


@pytest.mark.asyncio
async def test_a_failed_handover_that_landed_is_taken_back(quasar):
    """Or a car plugged in during Pause would start at full power."""
    quasar.client.dead_at = CONTROL
    quasar.client.lands_anyway = True
    assert await quasar.give_control() is not None
    assert quasar.client.store[CONTROL] == USER

    _answers_again(quasar)
    await quasar._base_polling({})
    store = quasar.client.store
    assert (store[CONTROL], store[AUTOSTART], store[ACTION]) == (REMOTE, 0, STOP)
    quasar.client.writes.clear()
    await quasar._base_polling({})
    assert quasar.client.writes == []


@pytest.mark.asyncio
async def test_a_pause_that_did_not_arrive_is_repeated(quasar):
    quasar.client.dead_at = CONTROL
    await quasar.set_inactive()
    _answers_again(quasar)
    await quasar._base_polling({})
    assert quasar.client.store[CONTROL] == REMOTE


@pytest.mark.asyncio
@pytest.mark.parametrize("poll", ["_minimal_polling", "_base_polling"])
@pytest.mark.parametrize("why", ["no answer", "refused"])
async def test_autostart_that_stayed_on_is_turned_off(quasar, why, poll):
    """The charger took control but not "autostart off": a car plugged in
    during Pause would still charge by itself."""
    if why == "refused":
        quasar.client.refused = {AUTOSTART}
    else:
        quasar.client.dead_at = AUTOSTART
    await quasar.set_inactive()
    assert quasar.client.store[CONTROL] == REMOTE
    assert quasar.client.store[AUTOSTART] == 1

    quasar.client.refused = set()
    _answers_again(quasar)
    await getattr(quasar, poll)({})
    assert quasar.client.store[AUTOSTART] == 0
    quasar.client.writes.clear()
    await getattr(quasar, poll)({})
    assert quasar.client.writes == []


@pytest.mark.asyncio
@pytest.mark.parametrize("register", [CONTROL, AUTOSTART])
async def test_a_charger_that_keeps_refusing_is_not_flooded(quasar, register):
    quasar.SETTLE_CONTROL_INTERVAL_SECONDS = 15
    quasar.client.refused = {register}
    await quasar.set_inactive()

    def attempts():
        return [address for address, _ in quasar.client.writes].count(register)

    quasar.client.writes.clear()
    with patch(
        "apps.v2g_liberty.chargers.wallbox_quasar_1.time.monotonic"
    ) as monotonic:
        for now, expected in ((100, 1), (105, 1), (114, 1), (115, 2), (120, 2)):
            monotonic.return_value = now
            await quasar._base_polling({})
            assert attempts() == expected, now


@pytest.mark.asyncio
async def test_it_is_not_settled_before_the_charger_answers(released):
    released.client.dead_at = CONTROL
    await released.take_control()
    _answers_again(released)

    released.client.read_holding_registers = AsyncMock(
        side_effect=ModbusException("no answer")
    )
    await released._base_polling({})
    assert released.client.writes == []


@pytest.mark.asyncio
async def test_a_settling_that_fails_is_tried_again(released):
    released.client.dead_at = CONTROL
    await released.take_control()
    await released._base_polling({})
    _answers_again(released)
    await released._base_polling({})
    assert released.client.writes == [(CONTROL, USER)]


@pytest.mark.asyncio
async def test_a_take_over_during_the_settling_has_the_last_word(released):
    released.client.dead_at = CONTROL
    await released.take_control()
    _answers_again(released)

    async def take_meanwhile(address, value):
        if (address, value) == (CONTROL, USER):
            released.client.on_write = None
            await released.take_control()

    released.client.on_write = take_meanwhile
    await released._base_polling({})
    await released._base_polling({})
    assert released.is_released is False
    assert released.client.store[CONTROL] == REMOTE
    assert released.client.store[ACTION] == STOP


# ── Who had control at the start ────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer, had_control", [([USER], True), ([REMOTE], False), ([], False)]
)
async def test_the_start_reads_who_had_control(quasar, answer, had_control):
    """Without writing: the reading must come before the app takes control."""
    quasar._mb_client.initialise = AsyncMock(return_value=True)
    quasar._mb_client.terminate = MagicMock()
    quasar._force_get_register = AsyncMock(return_value=7400)
    quasar.client.read_holding_registers = AsyncMock(
        return_value=SimpleNamespace(registers=answer)
    )
    assert await quasar.initialise_charger() == (True, 7400)
    assert quasar.client.read_holding_registers.await_args.kwargs["address"] == CONTROL
    assert quasar.user_had_control_at_start is had_control
    assert quasar.client.writes == []


# ── The main app ────────────────────────────────────────────────────────


@pytest.fixture
def app():
    hass = AsyncMock()
    hass.fire_event = MagicMock()
    main_app = V2Gliberty(hass=hass, event_bus=MagicMock(), notifier=MagicMock())
    main_app.charger_control_lock = asyncio.Lock()
    main_app.evse_client_app = MagicMock(
        CAN_GIVE_CONTROL=True,
        CHARGE_MODE_CHANGED=WallboxQuasar1Client.CHARGE_MODE_CHANGED,
        is_released=False,
        try_get_new_soc_in_process=False,
        give_control=AsyncMock(return_value=None),
        take_control=AsyncMock(return_value=None),
        set_inactive=AsyncMock(),
        stop_charging=AsyncMock(),
    )
    return main_app


def _busy(app) -> list:
    return [
        call.kwargs["is_busy"]
        for call in app.event_bus.emit_event.call_args_list
        if call.args == ("charger_handover_busy_change",)
    ]


def _give(app):
    return app._V2Gliberty__give_charger_control("event", {}, {})


@pytest.mark.asyncio
async def test_giving_control_ends_in_pause(app):
    app.charge_mode_before_charger_problem = "Automatic"
    await _give(app)

    app.hass.turn_on.assert_awaited_once_with("input_boolean.chargemodeoff")
    app.hass.fire_event.assert_called_once_with(
        "give_charger_control.result", success=True, error=None
    )
    app.evse_client_app.set_inactive.assert_not_awaited()
    # A charger that recovers must not resume Automatic, and so take control.
    assert app.charge_mode_before_charger_problem is None


@pytest.mark.asyncio
async def test_a_failed_handover_takes_control_back_in_pause(app):
    app.evse_client_app.give_control.return_value = "no_response"
    await _give(app)

    app.hass.turn_on.assert_awaited_once_with("input_boolean.chargemodeoff")
    app.hass.fire_event.assert_called_once_with(
        "give_charger_control.result",
        success=False,
        error="no_response",
    )
    app.evse_client_app.set_inactive.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_charge_mode_chosen_during_the_handover_stands(app):
    error = app.evse_client_app.CHARGE_MODE_CHANGED
    app.evse_client_app.give_control.return_value = error
    await _give(app)

    app.hass.turn_on.assert_not_awaited()
    app.evse_client_app.set_inactive.assert_not_awaited()
    app.hass.fire_event.assert_called_once_with(
        "give_charger_control.result", success=False, error=error
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("why", ["no handover", "phase detection", "soc reading"])
async def test_a_refusal_changes_nothing(app, monkeypatch, why):
    monkeypatch.setattr(app, "SOC_READING_MAX_WAIT_IN_SECONDS", 0)
    app.evse_client_app.CAN_GIVE_CONTROL = why != "no handover"
    app.evse_client_app.try_get_new_soc_in_process = why == "soc reading"
    with patch(
        "apps.v2g_liberty.main_app.ChargerPhaseDetector.is_running",
        return_value=why == "phase detection",
    ):
        await _give(app)

    app.evse_client_app.give_control.assert_not_awaited()
    app.hass.turn_on.assert_not_awaited()
    assert app.hass.fire_event.call_args.kwargs["success"] is False
    assert _busy(app)[-1] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("is_replaced", [False, True])
async def test_giving_control_waits_for_a_soc_reading(app, monkeypatch, is_replaced):
    """The reading starts and stops the charger, so it has to finish first. A
    save of the settings replaces the driver meanwhile: the new one counts."""
    old = app.evse_client_app
    old.try_get_new_soc_in_process = True
    new = MagicMock(
        CAN_GIVE_CONTROL=True,
        try_get_new_soc_in_process=False,
        give_control=AsyncMock(return_value=None),
    )
    sleeps = []

    async def sleep(seconds):
        old.give_control.assert_not_awaited()
        assert _busy(app) == [True]
        sleeps.append(seconds)
        if len(sleeps) == 3:
            if is_replaced:
                app.evse_client_app = new
            else:
                old.try_get_new_soc_in_process = False

    monkeypatch.setattr("apps.v2g_liberty.main_app.asyncio.sleep", sleep)
    await _give(app)

    assert len(sleeps) == 3
    app.evse_client_app.give_control.assert_awaited_once()
    app.hass.fire_event.assert_called_once_with(
        "give_charger_control.result", success=True, error=None
    )
    assert _busy(app)[-1] is False


@pytest.mark.asyncio
async def test_unplug_does_nothing_while_released(app):
    app.evse_client_app.is_released = True
    app.notifier.notify_user = AsyncMock()
    await app._V2Gliberty__disconnect_charger()
    app.evse_client_app.stop_charging.assert_not_awaited()
    app.notifier.notify_user.assert_not_awaited()


def test_the_notification_stands_for_as_long_as_the_release(app):
    handle = app._V2Gliberty__handle_charger_control_change
    handle(is_released=True)
    memo_id = app.notifier.post_sticky_memo.call_args.kwargs["memo_id"]
    assert memo_id == app.CHARGER_RELEASED_MEMO_ID
    app.notifier.dismiss_sticky_memo.reset_mock()
    handle(is_released=False)
    app.notifier.dismiss_sticky_memo.assert_called_once_with(memo_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_the_ui_knows_that_a_handover_is_busy(app, fails):
    """Also after an error: the charge modes must not stay blocked."""
    app.evse_client_app.is_released = True
    for method, handler in (
        (app.evse_client_app.give_control, "_V2Gliberty__give_charger_control"),
        (app.evse_client_app.take_control, "_V2Gliberty__take_charger_control"),
    ):
        app.event_bus.emit_event.reset_mock()
        if fails:
            method.side_effect = RuntimeError("unexpected")
            with pytest.raises(RuntimeError):
                await getattr(app, handler)("event", {}, {})
        else:
            await getattr(app, handler)("event", {}, {})
        assert _busy(app) == [True, False]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mode, source, had_control, is_told",
    [
        ("Stop", "initialise", True, True),
        ("Stop", "initialise", False, False),
        ("Stop", None, True, False),  # a settings save
        ("Automatic", "initialise", True, False),
    ],
)
async def test_a_start_in_pause_tells_that_control_was_taken(
    app, mode, source, had_control, is_told
):
    app.hass.get_state = AsyncMock(return_value=mode)
    app.evse_client_app.set_active = AsyncMock()
    app.evse_client_app.user_had_control_at_start = had_control
    app.in_boost_to_reach_min_soc = False
    app.set_next_action = AsyncMock()
    with patch("apps.v2g_liberty.main_app.get_local_now"):
        await app.kick_off_v2g_liberty(v2g_args=source)
    assert app.notifier.post_sticky_memo.called is is_told


def test_giving_control_again_removes_the_notice_of_the_start(app):
    app._V2Gliberty__handle_charger_control_change(is_released=True)
    app.notifier.dismiss_sticky_memo.assert_called_once_with(
        app.CONTROL_TAKEN_BACK_MEMO_ID
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "old, new, is_removed",
    [("Stop", "Automatic", True), ("Automatic", "Stop", False)],
)
async def test_the_notice_of_the_start_ends_with_pause(app, old, new, is_removed):
    """It says that V2G Liberty is in Pause."""
    app.evse_client_app.set_active = AsyncMock()
    app.set_next_action = AsyncMock()
    app.set_records_in_chart = AsyncMock()
    app._V2Gliberty__cancel_charging_timers = AsyncMock()
    app._V2Gliberty__reset_no_new_schedule = AsyncMock()
    app.hass.get_state = AsyncMock(return_value=new)
    await app._V2Gliberty__handle_charge_mode_change(
        "input_select.charge_mode", "all", {"state": old}, {"state": new}, {}
    )
    removed = [c.args or c.kwargs for c in app.notifier.dismiss_sticky_memo.mock_calls]
    assert ((app.CONTROL_TAKEN_BACK_MEMO_ID,) in removed) is is_removed
