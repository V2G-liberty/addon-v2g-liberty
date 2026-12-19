"""FlexMeasures not reachable when the app starts.

A failed initialisation returned before the FlexMeasures sensors were read,
so their ids stayed 0, and nothing initialised again: every schedule request
failed until the app was restarted by hand. A power cut is the typical case:
the router comes up later than the Home Assistant host.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals

P = "_V2GLibertyGlobals__"
COMMUNICATION_ERROR = "Communication error. Wrong URL?"


@pytest.fixture
def instance(monkeypatch):
    monkeypatch.setattr(c, "FM_BASE_URL", "https://fm.example", raising=False)
    obj = object.__new__(V2GLibertyGlobals)
    setattr(obj, P + "log", Mock())
    obj.hass = AsyncMock()
    obj.hass.run_every.return_value = "retry-timer"
    obj.hass.timer_running.return_value = True
    obj.fm_client_app = MagicMock()
    obj.fm_client_app.initialise_and_test_fm_client = AsyncMock(
        return_value=COMMUNICATION_ERROR
    )
    obj.fm_client_app.set_fm_connection_status = AsyncMock()
    obj.fm_client_app.get_fm_sensors_by_asset_name = AsyncMock(return_value=[])
    obj.v2g_main_app = MagicMock()
    obj.v2g_main_app.set_next_action = AsyncMock()
    setattr(obj, P + "process_setting", AsyncMock(return_value=True))
    setattr(obj, P + "process_fm_sensors", AsyncMock())
    setattr(obj, P + "set_fm_optimisation_context", AsyncMock())
    setattr(obj, P + "set_fm_user_id", Mock())
    setattr(obj, P + "discover_source_id_and_import", AsyncMock())
    setattr(obj, P + "provision_grid_assets_best_effort", AsyncMock())
    return obj


async def initialise(obj):
    result = await getattr(obj, P + "initialise_fm_client_settings")()
    await asyncio.sleep(0)
    return result


def warnings(obj):
    log = getattr(obj, P + "log")
    return [x.args[0] for x in log.call_args_list if x.kwargs.get("level") == "WARNING"]


@pytest.mark.asyncio
async def test_a_start_without_flexmeasures_is_tried_again(instance):
    assert await initialise(instance) is False

    getattr(instance, P + "process_fm_sensors").assert_not_awaited()
    assert instance.hass.run_every.await_args.args[1:] == ("now", 60)
    assert "Trying again in 60 s" in warnings(instance)[-1]

    # FlexMeasures is back when the timer fires.
    instance.fm_client_app.initialise_and_test_fm_client.return_value = (
        "Successfully connected"
    )
    retry = instance.hass.run_every.await_args.args[0]
    await retry({})

    getattr(instance, P + "process_fm_sensors").assert_awaited_once()
    # Asks for a schedule now, not at the next 15-minute check.
    instance.v2g_main_app.set_next_action.assert_awaited_once_with(
        v2g_args="fm_client_initialised"
    )
    assert instance.hass.run_every.await_count == 1


@pytest.mark.asyncio
async def test_a_discarded_first_try_is_caught_by_the_next_tick(instance):
    """AppDaemon discards timer callbacks that fire while initialize() still
    runs. A one-shot retry lost that way left the app as before the fix, so
    the retry timer recurs until a try replaces it."""
    await initialise(instance)

    instance.hass.run_in.assert_not_awaited()
    # First tick after the wait, then again every wait.
    assert instance.hass.run_every.await_args.args[1:] == ("now", 60)


@pytest.mark.asyncio
async def test_the_wait_doubles_up_to_fifteen_minutes(instance):
    delays = []
    for _ in range(6):
        await initialise(instance)
        delays.append(instance.hass.run_every.await_args.args[2])

    assert delays == [60, 120, 240, 480, 900, 900]


@pytest.mark.asyncio
async def test_the_wait_starts_again_after_a_success(instance):
    await initialise(instance)
    await initialise(instance)
    instance.fm_client_app.initialise_and_test_fm_client.return_value = (
        "Successfully connected"
    )
    await initialise(instance)
    instance.fm_client_app.initialise_and_test_fm_client.return_value = (
        COMMUNICATION_ERROR
    )
    await initialise(instance)

    assert instance.hass.run_every.await_args.args[2] == 60


@pytest.mark.asyncio
async def test_wrong_credentials_are_not_tried_again(instance):
    # Trying again does not help, and a login with a wrong password every
    # few minutes is not what a server wants to see.
    instance.fm_client_app.initialise_and_test_fm_client.return_value = ValueError(
        "User password does not match"
    )

    assert await initialise(instance) is False

    instance.hass.run_every.assert_not_awaited()
    instance.fm_client_app.set_fm_connection_status.assert_awaited_once()


@pytest.mark.asyncio
async def test_an_unforeseen_error_does_not_stop_the_start(instance):
    instance.fm_client_app.initialise_and_test_fm_client.side_effect = RuntimeError(
        "boom"
    )

    assert await initialise(instance) is False

    assert instance.hass.run_every.await_args.args[2] == 60
    assert "RuntimeError: boom" in warnings(instance)[-1]


@pytest.mark.asyncio
async def test_saving_the_settings_replaces_a_waiting_retry(instance):
    await initialise(instance)
    assert instance._fm_start_retry_timer == "retry-timer"
    instance.fm_client_app.initialise_and_test_fm_client.return_value = (
        "Successfully connected"
    )

    await initialise(instance)  # as the save of the schedule settings does

    instance.hass.cancel_timer.assert_awaited_once_with("retry-timer", silent=True)
    assert instance._fm_start_retry_timer == ""
