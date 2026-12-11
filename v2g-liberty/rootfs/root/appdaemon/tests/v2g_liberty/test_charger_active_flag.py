"""Whether the app drives the charger: the last of set_active and set_inactive
wins, and a command that arrives while it does not is refused out loud.

set_inactive used to lower the flag only after the stop, and set_active
raised it only after cancelling the recovery probe. A set_active that landed
during the stop (the user pressing Stop and Automatic in quick succession)
then ended inactive under Automatic, and a command still on its way during
the stop could land behind it. Both flags now change before the first await.

The refusal itself used to be logged as an ordinary line. Before the
kick-off and in Stop the app sends nothing, so a refusal means two parts of
the app disagree; it is a WARNING now.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from apps.v2g_liberty.chargers.evtec_bidipro import EVtecBiDiProClient
from apps.v2g_liberty.chargers.wallbox_quasar_1 import WallboxQuasar1Client


@pytest.fixture(
    params=[WallboxQuasar1Client, EVtecBiDiProClient], ids=["quasar", "evtec"]
)
def charger(request):
    evse = request.param(MagicMock(), MagicMock(), MagicMock())
    evse._log = MagicMock()
    evse._mb_client = MagicMock()
    evse._mb_client.is_initialised = True
    evse._recovery_probe = MagicMock()
    evse._recovery_probe.cancel = AsyncMock()
    # What set_active and set_inactive do besides the flag; not under test.
    evse._set_charger_control = AsyncMock()
    evse._get_car_soc = AsyncMock()
    evse._get_and_process_registers = AsyncMock()
    evse._handle_charger_error_state_change = AsyncMock()
    evse._set_poll_strategy = AsyncMock()
    evse._set_charger_action = AsyncMock()
    evse._set_charge_power = AsyncMock()
    evse.is_car_connected = AsyncMock(return_value=True)
    evse._am_i_active = True
    return evse


def _hold(mock: AsyncMock) -> asyncio.Event:
    """Make `mock` wait until the returned event is set."""
    release = asyncio.Event()

    async def wait(*_args, **_kwargs):
        await release.wait()

    mock.side_effect = wait
    return release


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_set_active_during_the_stop_ends_active(charger):
    release = _hold(charger._set_charger_action)
    stopping = asyncio.ensure_future(charger.set_inactive())
    await _settle()  # set_inactive now waits on the stop

    await charger.set_active()
    release.set()
    await stopping

    assert charger._am_i_active is True


@pytest.mark.asyncio
async def test_set_inactive_during_set_active_ends_inactive(charger):
    # Cancelling an armed recovery probe is the await before the flag.
    release = _hold(charger._recovery_probe.cancel)
    activating = asyncio.ensure_future(charger.set_active())
    await _settle()

    await charger.set_inactive()
    release.set()
    await activating

    assert charger._am_i_active is False


@pytest.mark.asyncio
async def test_a_command_during_the_stop_is_refused_out_loud(charger):
    release = _hold(charger._set_charger_action)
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

    # Only the stop's own 0 W reached the charger.
    powers = [
        call.kwargs["charge_power"]
        for call in charger._set_charge_power.await_args_list
    ]
    assert powers == [0]
    refusals = [
        call
        for call in charger._log.call_args_list
        if "a schedule in flight" in call.args[0]
    ]
    assert len(refusals) == 1
    assert refusals[0].kwargs.get("level") == "WARNING"
