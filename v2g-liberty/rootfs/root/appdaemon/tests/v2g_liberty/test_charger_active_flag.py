"""Whether the app drives the charger: the last of set_active and set_inactive
has the last word, and a command that arrives while it does not is refused
out loud.

set_inactive used to lower the flag only after the stop, and set_active
raised it only after cancelling the recovery probe. A set_active that landed
during the stop (the user pressing Stop and Automatic in quick succession)
then ended inactive under Automatic, and a command still on its way during
the stop could land behind it. Both flags now change before the first await.

The flag alone is not enough: the rest of a call that was overtaken still
reached the charger, after the commands of the call that overtook it. A stop
overtaken by a set_active then left the charger at 0 W (and the Quasar back
in the user's control) under an app that believed it was driving it. Each
call now checks after an await whether it still holds, before it writes
again. These tests follow the writes, not only the flag.

The refusal itself used to be logged as an ordinary line. Before the
kick-off and in Stop the app sends nothing, so a refusal means two parts of
the app disagree; it is a WARNING now.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from apps.v2g_liberty.chargers.evtec_bidipro import EVtecBiDiProClient
from apps.v2g_liberty.chargers.wallbox_quasar_1 import WallboxQuasar1Client


def _recorder(evse, kind: str, key: str) -> AsyncMock:
    """A write that is noted as "kind:value" when it goes out, and waits
    there if the test holds it."""

    async def write(*args, **kwargs):
        value = args[0] if args else kwargs[key]
        evse.writes.append(f"{kind}:{value}")
        hold = evse.holds.get(f"{kind}:{value}")
        if hold is not None:
            await hold.wait()

    return AsyncMock(side_effect=write)


@pytest.fixture(
    params=[WallboxQuasar1Client, EVtecBiDiProClient], ids=["quasar", "evtec"]
)
def charger(request):
    evse = request.param(MagicMock(), MagicMock(), MagicMock())
    evse.writes = []
    evse.holds = {}
    evse._log = MagicMock()
    evse._mb_client = MagicMock()
    evse._mb_client.is_initialised = True
    evse._recovery_probe = MagicMock()
    evse._recovery_probe.cancel = AsyncMock()
    evse._set_charger_control = _recorder(evse, "control", "take_or_give_control")
    evse._set_charger_action = _recorder(evse, "action", "action")
    evse._set_charge_power = _recorder(evse, "power", "charge_power")
    # Reading the SoC writes too: a short charge session.
    evse._get_car_soc = _recorder(evse, "soc", "do_not_use_cache")
    # Reads only; not under test.
    evse._get_and_process_registers = AsyncMock()
    evse._handle_charger_error_state_change = AsyncMock()
    evse._set_poll_strategy = AsyncMock()
    evse.is_car_connected = AsyncMock(return_value=True)
    evse._am_i_active = True
    return evse


def _quasar_only(charger, *writes) -> list:
    """Writes that only the Quasar makes: it takes and gives control."""
    return list(writes) if isinstance(charger, WallboxQuasar1Client) else []


def _hold_at(charger, write: str) -> asyncio.Event:
    release = asyncio.Event()
    charger.holds[write] = release
    return release


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("held_at", ["action:stop", "power:0"])
async def test_a_set_active_during_the_stop_has_the_last_word(charger, held_at):
    release = _hold_at(charger, held_at)
    stopping = asyncio.ensure_future(charger.set_inactive())
    await _settle()  # set_inactive now waits on that write

    await charger.set_active()
    await charger.start_charge_with_power(3900, source="the schedule")
    release.set()
    await stopping

    assert charger._am_i_active is True
    # Nothing of the stop lands behind the schedule: no 0 W after the 3900 W,
    # and the Quasar stays in the app's control.
    stop_so_far = ["action:stop", "power:0"][: 1 + (held_at == "power:0")]
    take = _quasar_only(charger, "control:take")
    assert charger.writes == [
        *stop_so_far,
        *take,
        "soc:True",
        *take,
        "action:start",
        "power:3900",
    ]


@pytest.mark.asyncio
async def test_a_set_inactive_during_set_active_has_the_last_word(charger):
    # Cancelling an armed recovery probe is set_active's first await.
    release = asyncio.Event()

    async def cancel():
        await release.wait()

    charger._recovery_probe.cancel = AsyncMock(side_effect=cancel)
    activating = asyncio.ensure_future(charger.set_active())
    await _settle()

    await charger.set_inactive()
    release.set()
    await activating

    assert charger._am_i_active is False
    # Nothing of set_active lands behind the stop: no SoC reading and, for
    # the Quasar, no taking control back from the user.
    assert charger.writes == [
        "action:stop",
        "power:0",
        *_quasar_only(charger, "control:give"),
    ]


@pytest.mark.asyncio
async def test_a_set_inactive_while_the_quasar_takes_control_has_the_last_word(
    charger,
):
    if not isinstance(charger, WallboxQuasar1Client):
        pytest.skip("only the Quasar takes control")
    release = _hold_at(charger, "control:take")
    activating = asyncio.ensure_future(charger.set_active())
    await _settle()

    await charger.set_inactive()
    release.set()
    await activating

    assert charger._am_i_active is False
    assert charger.writes == ["control:take", "action:stop", "power:0", "control:give"]


@pytest.mark.asyncio
async def test_a_command_during_the_stop_is_refused_out_loud(charger):
    release = _hold_at(charger, "action:stop")
    stopping = asyncio.ensure_future(charger.set_inactive())
    await _settle()

    # A command let through would wait behind the held stop: bounded, so the
    # test fails instead of hanging.
    command = asyncio.ensure_future(
        charger.start_charge_with_power(3900, source="a schedule in flight")
    )
    await _settle()
    assert command.done(), "the command was not refused"
    release.set()
    await stopping

    assert "power:3900" not in charger.writes
    refusals = [
        call
        for call in charger._log.call_args_list
        if "a schedule in flight" in call.args[0]
    ]
    assert len(refusals) == 1
    assert refusals[0].kwargs.get("level") == "WARNING"


@pytest.mark.asyncio
async def test_a_command_past_the_check_does_not_land_behind_a_stop(charger):
    """A command that passed the check waits for the car's connection (and
    the Quasar's taking control); a set_inactive landing then must have the
    last word. The 'start' and the setpoint used to follow the stop."""
    release = asyncio.Event()

    async def connected():
        await release.wait()
        return True

    charger.is_car_connected = AsyncMock(side_effect=connected)
    command = asyncio.ensure_future(
        charger.start_charge_with_power(3900, source="a schedule in flight")
    )
    await _settle()  # past the check, waiting for the connection

    stopping = asyncio.ensure_future(charger.set_inactive())
    await _settle()
    release.set()
    await asyncio.gather(command, stopping)

    assert charger._am_i_active is False
    assert charger.writes == [
        "action:stop",
        "power:0",
        *_quasar_only(charger, "control:give"),
    ]


@pytest.fixture(
    params=[WallboxQuasar1Client, EVtecBiDiProClient], ids=["quasar", "evtec"]
)
def real_writes(request):
    """A driver whose own _set_charger_action and _set_charge_power run, down
    to the Modbus write."""
    evse = request.param(MagicMock(), MagicMock(), MagicMock())
    evse._log = MagicMock()
    evse.is_car_connected = AsyncMock(return_value=True)
    evse._is_charging_or_discharging = AsyncMock(return_value=False)
    evse._clamp_to_charge_window = AsyncMock(side_effect=lambda power, _source: power)
    evse._modbus_write = AsyncMock(return_value=MagicMock(isError=lambda: False))
    evse._modbus_write_mbr = AsyncMock(return_value=True)
    evse.requested_charge_power = None
    evse._am_i_active = False
    return evse


def _written(evse) -> int:
    return evse._modbus_write.await_count + evse._modbus_write_mbr.await_count


@pytest.mark.asyncio
async def test_a_start_and_a_setpoint_from_a_command_are_not_written_while_inactive(
    real_writes,
):
    """The last check, just before they go out: the driver may have been made
    inactive while they waited for their reads."""
    await real_writes._set_charger_action("start", only_while_active=True)
    await real_writes._set_charge_power(3900, source="test", only_while_active=True)
    assert _written(real_writes) == 0


@pytest.mark.asyncio
async def test_the_drivers_own_start_still_goes_out_while_inactive(real_writes):
    """The Quasar reads the SoC with a short charge, also in Stop: its own
    'start' and setpoint are not commands from the app."""
    await real_writes._set_charger_action("start")
    await real_writes._set_charge_power(1, skip_min_soc_check=True, source="get soc")
    assert _written(real_writes) == 2


@pytest.mark.asyncio
async def test_the_driver_forgets_its_setpoint_at_a_stop(charger):
    """A set_active that takes over before the 0 W goes out must still get
    its setpoint written: the driver would otherwise skip a setpoint it
    believes the charger holds (the Quasar resuming with a 'start' only, the
    EVtec after a stop whose write of 0 W failed)."""
    charger.requested_charge_power = 3900
    release = _hold_at(charger, "action:stop")
    stopping = asyncio.ensure_future(charger.set_inactive())
    await _settle()
    assert charger.requested_charge_power is None
    release.set()
    await stopping


@pytest.mark.asyncio
async def test_a_power_report_after_a_stop_is_no_deviation(charger):
    """Between the stop and the next setpoint that lands, nothing is
    requested: a power report then has nothing to deviate from, and must not
    trip over the forgotten setpoint."""
    charger.requested_charge_power = None
    charger._is_power_deviating = False
    await charger._handle_charge_power_change(new_power=4400)
    assert charger._is_power_deviating is False


@pytest.mark.asyncio
async def test_the_driver_remembers_the_state_it_announced(charger):
    """The charge history starts from it after a restart: the state is
    announced only when it changes."""
    error_state = charger.ERROR_STATES[0]
    await charger._handle_charger_state_change(
        new_charger_state=error_state,
        old_charger_state=charger.AVAILABILITY_STATES[0],
    )
    assert charger.reported_charger_state == error_state


@pytest.mark.asyncio
async def test_the_driver_remembers_the_power_the_charger_reported(charger):
    """The phase detection waits for 0 W before it measures the meter."""
    charger.requested_charge_power = None
    await charger._handle_charge_power_change(new_power=4400)
    assert charger.reported_charge_power == 4400
    await charger._handle_charge_power_change(new_power="unavailable")
    assert charger.reported_charge_power == 0


@pytest.mark.asyncio
async def test_the_driver_says_whether_it_is_active(charger):
    """The phase detection waits for the Stop to make it inactive."""
    await charger.set_inactive()
    assert charger.is_active is False
    await charger.set_active()
    assert charger.is_active is True
