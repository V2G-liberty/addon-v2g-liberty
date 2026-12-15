"""A driver skips a 'start' only after its own 'start', while the charger
reads (dis)charging; after its own 'stop' the 'start' goes out.

The drivers used to skip every 'start' while the state they last polled read
(dis)charging. Right after the driver's own 'stop' that state is a few
seconds old: the Quasar takes that long to follow a stop. The SoC reading
of the Quasar ends with such a stop, and a boost to the minimum SoC that
followed it at once was skipped as "already charging". The charger then
paused, and the app went on believing the boost ran.

A schedule still repeats its 'start' every few minutes; that repeat stays
unwritten, so the writes to the charger do not go up in normal operation.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from apps.v2g_liberty.chargers.evtec_bidipro import EVtecBiDiProClient
from apps.v2g_liberty.chargers.wallbox_quasar_1 import WallboxQuasar1Client


def _hass():
    hass = MagicMock()
    for m in ("set_state", "run_every", "run_in", "get_state", "cancel_timer"):
        setattr(hass, m, AsyncMock())
    return hass


def _action_of(charger, args, kwargs) -> str | None:
    """'start' or 'stop' for a write that sends that action, else None."""
    if isinstance(charger, WallboxQuasar1Client):
        if kwargs.get("address") != charger.SET_ACTION_REGISTER:
            return None
        if kwargs["value"] == charger.ACTIONS["start_charging"]:
            return "start"
        if kwargs["value"] == charger.ACTIONS["stop_charging"]:
            return "stop"
        return None
    mbr, value = args[0], args[1]
    if mbr is charger._MBR_SUSPEND_MODE and value == 1:
        return "start"
    if mbr is charger._MBR_SET_CHARGE_POWER and value == 0:
        return "stop"
    return None


@pytest.fixture(
    params=[WallboxQuasar1Client, EVtecBiDiProClient], ids=["quasar", "evtec"]
)
def charger(request):
    evse = request.param(_hass(), MagicMock(), MagicMock())
    evse._log = MagicMock()
    evse._am_i_active = True
    evse._clock = lambda: 1000.0
    evse.is_car_connected = AsyncMock(return_value=True)
    # What the state last polled says; a test sets it per step.
    evse.reads_running = False
    evse._is_charging_or_discharging = AsyncMock(side_effect=lambda: evse.reads_running)
    # The actions as they go out, in order; a write the test holds waits.
    evse.actions = []
    evse.holds = {}

    async def write(*args, **kwargs):
        action = _action_of(evse, args, kwargs)
        if action is not None:
            evse.actions.append(action)
            hold = evse.holds.get(action)
            if hold is not None:
                await hold.wait()
        return True

    if isinstance(evse, WallboxQuasar1Client):
        evse._modbus_write = AsyncMock(side_effect=write)
    else:
        evse._modbus_write_mbr = AsyncMock(side_effect=write)
    return evse


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_a_start_after_its_own_stop_goes_out_while_the_state_reads_charging(
    charger,
):
    charger.reads_running = True
    await charger._set_charger_action("stop", reason="the SoC reading")
    # The charger has not followed the stop yet: the state still reads charging.
    await charger._set_charger_action("start", reason="the boost")
    assert charger.actions == ["stop", "start"]


@pytest.mark.asyncio
async def test_a_repeated_start_while_charging_is_not_written_again(charger):
    await charger._set_charger_action("start", reason="the schedule")
    charger.reads_running = True
    await charger._set_charger_action("start", reason="the schedule, 5 min later")
    await charger._set_charger_action("start", reason="the schedule, 10 min later")
    assert charger.actions == ["start"]


@pytest.mark.asyncio
async def test_a_start_while_not_charging_goes_out_after_a_start(charger):
    # The charger stopped without being told (e.g. by the car): the state
    # says so, and the 'start' goes out again.
    await charger._set_charger_action("start", reason="the schedule")
    await charger._set_charger_action("start", reason="the schedule, 5 min later")
    assert charger.actions == ["start", "start"]


@pytest.mark.asyncio
async def test_the_first_start_goes_out_while_the_state_reads_charging(charger):
    # After a restart of the app the driver does not know what it last sent.
    charger.reads_running = True
    await charger._set_charger_action("start", reason="the schedule")
    assert charger.actions == ["start"]


@pytest.mark.asyncio
async def test_a_stop_sent_while_a_start_reads_the_state_counts(charger):
    await charger._set_charger_action("start", reason="the schedule")
    reading = asyncio.Event()

    async def held_read():
        await reading.wait()
        return True  # the stop below has not been followed yet

    charger._is_charging_or_discharging = AsyncMock(side_effect=held_read)
    starting = asyncio.ensure_future(
        charger._set_charger_action("start", reason="the boost")
    )
    await _settle()  # the start now waits on reading the state

    await charger._set_charger_action("stop", reason="the SoC reading")
    reading.set()
    await starting

    assert charger.actions == ["start", "stop", "start"]


@pytest.mark.asyncio
async def test_the_last_action_follows_the_order_the_writes_go_out(charger):
    release = asyncio.Event()
    charger.holds["start"] = release
    starting = asyncio.ensure_future(
        charger._set_charger_action("start", reason="the schedule")
    )
    await _settle()  # the start is on its way to the charger
    del charger.holds["start"]

    await charger._set_charger_action("stop", reason="the user")
    release.set()
    await starting

    # The stop went out last; the charger has not followed it yet.
    charger.reads_running = True
    await charger._set_charger_action("start", reason="the boost")
    assert charger.actions == ["start", "stop", "start"]


@pytest.mark.asyncio
async def test_quasar_a_boost_right_after_the_soc_reading_is_started():
    """Seen in production: the minimum SoC raised above the car's SoC, the
    car paused. The settings save reads the SoC (start at 1 W, read, stop),
    the first poll after it still reads charging, and the boost follows at
    once."""
    quasar = WallboxQuasar1Client(_hass(), MagicMock(), MagicMock())
    quasar._log = MagicMock()
    quasar._am_i_active = True
    quasar.is_car_connected = AsyncMock(return_value=True)
    for name in (
        "_cancel_polling",
        "_set_charger_control",
        "_set_charge_power",
        "_update_evse_entity",
        "_set_poll_strategy",
    ):
        setattr(quasar, name, AsyncMock())
    actions = []

    async def write(*args, **kwargs):
        action = _action_of(quasar, args, kwargs)
        if action is not None:
            actions.append(action)
        return True

    quasar._modbus_write = AsyncMock(side_effect=write)
    # Paused when the reading starts; after it the poll still reads charging.
    running = {"now": False}
    quasar._is_charging_or_discharging = AsyncMock(side_effect=lambda: running["now"])

    async def read_soc(**_kwargs):
        running["now"] = True  # the 1 W charge got going
        return 16

    quasar._force_get_register = AsyncMock(side_effect=read_soc)

    assert await quasar._get_car_soc(do_not_use_cache=True) == 16
    await quasar.start_charge_with_power(5435, source="__start_max_charge_now")

    assert actions == ["start", "stop", "start"]
