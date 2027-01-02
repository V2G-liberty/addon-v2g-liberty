"""Unit test (pytest) for nissan_leaf_monitor module."""

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock
import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.chargers.wallbox_quasar_1 import WallboxQuasar1Client
from apps.v2g_liberty.event_bus import EventBus
from apps.v2g_liberty.nissan_leaf_monitor import NissanLeafMonitor


@pytest.fixture(autouse=True)
def min_soc(monkeypatch):
    monkeypatch.setattr(c, "CAR_MIN_SOC_IN_PERCENT", 20)


@pytest.fixture
def mock_hass():
    """Mock Home Assistant API."""
    hass = MagicMock()
    hass.log = MagicMock()
    hass.run_in = AsyncMock()
    return hass


@pytest.fixture
def mock_event_bus():
    return MagicMock()


@pytest.fixture
def mock_notifier():
    notifier = MagicMock()
    notifier.notify_user = AsyncMock()
    return notifier


@pytest.fixture
def nissan_leaf_monitor(mock_hass, mock_event_bus, mock_notifier):
    """Create NissanLeafMonitor with mocked hass.log already in place."""
    return NissanLeafMonitor(mock_hass, mock_event_bus, mock_notifier)


@pytest.mark.asyncio
async def test_handle_soc_change_skip(
    nissan_leaf_monitor, mock_hass, mock_event_bus, mock_notifier, caplog
):
    new_soc = 19
    old_soc = 21

    with caplog.at_level(logging.WARNING):
        await nissan_leaf_monitor._handle_soc_change(new_soc, old_soc)

    assert "SoC change jump" in caplog.text
    assert f"old_soc '{old_soc}'" in caplog.text
    assert f"new_soc '{new_soc}'" in caplog.text

    mock_notifier.notify_user.assert_called_once()
    notify_kwargs = mock_notifier.notify_user.call_args.kwargs
    assert notify_kwargs["tag"] == "soc_skipped"

    mock_event_bus.remove_event_listener.assert_called_once_with(
        "soc_change", nissan_leaf_monitor._handle_soc_change
    )
    nissan_leaf_monitor.hass.run_in.assert_called_once()


@pytest.mark.asyncio
async def test_handle_soc_change_invalid_soc(
    nissan_leaf_monitor, mock_hass, mock_event_bus, mock_notifier, caplog
):
    new_soc = None
    old_soc = "unknown"

    with caplog.at_level(logging.INFO):
        await nissan_leaf_monitor._handle_soc_change(new_soc, old_soc)

    assert "Aborting: new_soc" in caplog.text
    assert f"'{new_soc}'" in caplog.text
    assert f"'{old_soc}'" in caplog.text

    mock_notifier.notify_user.assert_not_called()
    mock_event_bus.remove_event_listener.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "min_soc_in_percent, old_soc, new_soc, warns",
    [
        (15, 16, 14, True),
        (15, 14, 16, True),
        (20, 24, 17, True),  # a BMS with bigger steps
        (20, 21, 20, False),  # limit not skipped
        (20, 25, 23, False),
    ],
)
async def test_a_jump_across_the_limit_warns(
    nissan_leaf_monitor,
    mock_notifier,
    mock_event_bus,
    monkeypatch,
    min_soc_in_percent,
    old_soc,
    new_soc,
    warns,
):
    monkeypatch.setattr(c, "CAR_MIN_SOC_IN_PERCENT", min_soc_in_percent)
    await nissan_leaf_monitor._handle_soc_change(new_soc, old_soc)
    assert mock_notifier.notify_user.call_count == int(warns)
    assert mock_event_bus.remove_event_listener.call_count == int(warns)


async def _jump(event_bus, old_soc, new_soc):
    event_bus.emit_event("soc_change", new_soc=new_soc, old_soc=old_soc)
    await asyncio.sleep(0.01)


@pytest.mark.asyncio
async def test_warns_again_after_the_pause(mock_hass, mock_notifier):
    event_bus = EventBus(mock_hass)
    NissanLeafMonitor(mock_hass, event_bus, mock_notifier)

    await _jump(event_bus, 21, 19)
    await _jump(event_bus, 19, 21)
    assert mock_notifier.notify_user.call_count == 1

    callback, delay = mock_hass.run_in.call_args.args
    assert delay == 24 * 60 * 60
    await callback({})  # As AppDaemon does: with a dict.

    await _jump(event_bus, 21, 19)
    assert mock_notifier.notify_user.call_count == 2


@pytest.mark.asyncio
async def test_one_warning_while_the_first_is_being_sent(mock_hass, mock_notifier):
    event_bus = EventBus(mock_hass)
    NissanLeafMonitor(mock_hass, event_bus, mock_notifier)
    sent = asyncio.Event()

    async def slow(**_):
        await sent.wait()

    mock_notifier.notify_user.side_effect = slow

    await _jump(event_bus, 21, 19)
    await _jump(event_bus, 19, 21)
    sent.set()
    await asyncio.sleep(0.01)

    assert mock_notifier.notify_user.call_count == 1
    assert mock_hass.run_in.call_count == 1


@pytest.mark.asyncio
async def test_keeps_monitoring_after_an_exception(mock_hass, mock_notifier):
    """Not for a phone that cannot be reached: the notifier only logs that."""
    event_bus = EventBus(mock_hass)
    NissanLeafMonitor(mock_hass, event_bus, mock_notifier)
    mock_notifier.notify_user.side_effect = RuntimeError

    await _jump(event_bus, 21, 19)
    await _jump(event_bus, 19, 21)

    assert mock_notifier.notify_user.call_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("is_released", [False, True])
async def test_no_warning_after_a_trip(
    mock_hass, mock_notifier, monkeypatch, is_released
):
    """With the Quasar driver: the poll that sees the car leave still has its
    SoC, so the driver keeps the 91 % from before the trip. When the Wallbox
    app has control, the new SoC only comes after is_car_connected=True."""
    monkeypatch.setattr(c, "CAR_MIN_SOC_IN_PERCENT", 35)
    mock_hass.set_state = AsyncMock()
    event_bus = EventBus(mock_hass)
    NissanLeafMonitor(mock_hass, event_bus, mock_notifier)
    soc_changes = []
    event_bus.on("soc_change", lambda new_soc, old_soc: soc_changes.append(new_soc))

    quasar = WallboxQuasar1Client(mock_hass, event_bus, MagicMock())
    quasar._am_i_active = True
    quasar._is_released = is_released
    quasar._mb_client = MagicMock(is_initialised=True)
    for name in (
        "_set_charger_action",
        "_set_charge_power",
        "_set_poll_strategy",
        "_cancel_polling",
        "_take_control",
    ):
        setattr(quasar, name, AsyncMock())
    quasar.get_car_remaining_range = AsyncMock(return_value=100)
    quasar._is_charging_or_discharging = AsyncMock(return_value=True)

    async def poll(state, soc):
        quasar._force_get_register = AsyncMock(return_value=soc)
        quasar._modbus_read = AsyncMock(return_value=[state, soc])
        await quasar._get_and_process_registers(
            [quasar._MCE_CHARGER_STATE, quasar._MCE_CAR_SOC]
        )
        await asyncio.sleep(0.01)

    charging, no_car = 1, 0
    await poll(charging, 91)
    await poll(no_car, 91)
    await poll(no_car, 0)
    assert soc_changes[-1] == 91
    await poll(charging, 18)
    assert soc_changes[-1] == 18
    mock_notifier.notify_user.assert_not_called()

    monkeypatch.setattr(c, "CAR_MIN_SOC_IN_PERCENT", 17)
    await poll(charging, 16)
    mock_notifier.notify_user.assert_called_once()
