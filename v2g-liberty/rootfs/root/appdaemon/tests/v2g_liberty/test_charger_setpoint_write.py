"""A driver records a setpoint only once the charger has accepted it, and
writes a failed one again on every base poll.

The drivers skip a request for the power they already hold. If a failed
write were recorded anyway, every later request for that power would be
skipped too, and the charger would stay at the old power until a different
one was asked for; with a lowered fuse guard limit that is an overload. Nor
does the fuse guard ask again: its limit has not moved, so it sends no new
event. The driver therefore retries from its poll, until the write lands, a
newer request replaces it or the car is disconnected.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.chargers.evtec_bidipro import EVtecBiDiProClient
from apps.v2g_liberty.chargers.wallbox_quasar_1 import WallboxQuasar1Client

OK = SimpleNamespace(isError=lambda: False)
REFUSED = SimpleNamespace(isError=lambda: True)  # e.g. a pymodbus ExceptionResponse


def _hass():
    hass = MagicMock()
    for m in ("set_state", "run_every", "run_in", "get_state", "cancel_timer"):
        setattr(hass, m, AsyncMock())
    return hass


@pytest.fixture(autouse=True)
def _limits(monkeypatch):
    monkeypatch.setattr(c, "CHARGER_MAX_CHARGE_POWER", 7400)
    monkeypatch.setattr(c, "CHARGER_MAX_DISCHARGE_POWER", 7400)


@pytest.fixture
def quasar():
    e = WallboxQuasar1Client(_hass(), MagicMock(), MagicMock())
    e._am_i_active = True
    e._get_car_soc = AsyncMock(return_value=50)
    e._clock = lambda: 1000.0
    e.is_car_connected = AsyncMock(return_value=True)
    e._recovery_probe = MagicMock(is_armed=False)
    e._get_and_process_registers = AsyncMock()
    e.requested_charge_power = 4750
    return e


@pytest.fixture
def evtec():
    e = EVtecBiDiProClient(_hass(), MagicMock(), MagicMock())
    e._am_i_active = True
    e._clamp_to_charge_window = AsyncMock(side_effect=lambda power, _source: power)
    e._clock = lambda: 2000.0
    e.is_car_connected = AsyncMock(return_value=True)
    e._recovery_probe = MagicMock(is_armed=False)
    e._get_and_process_registers = AsyncMock()
    e._retry_car_id = AsyncMock()
    e._clear_refusal_if_resolved = MagicMock()
    e.requested_charge_power = 4750
    return e


@pytest.mark.asyncio
class TestQuasar:
    @pytest.mark.parametrize("failure", [None, REFUSED], ids=["not sent", "refused"])
    async def test_a_failed_write_is_not_recorded_and_is_written_again(
        self, quasar, failure
    ):
        quasar._modbus_write = AsyncMock(side_effect=[failure, OK])
        await quasar._set_charge_power(2250, source="fuse guard")
        assert quasar.requested_charge_power == 4750
        await quasar._set_charge_power(2250, source="fuse guard")
        assert quasar._modbus_write.await_count == 2
        assert quasar.requested_charge_power == 2250

    async def test_an_accepted_write_is_recorded_and_not_repeated(self, quasar):
        quasar._modbus_write = AsyncMock(return_value=OK)
        await quasar._set_charge_power(2250, source="fuse guard")
        await quasar._set_charge_power(2250, source="fuse guard")
        assert quasar._modbus_write.await_count == 1
        assert quasar.requested_charge_power == 2250


@pytest.mark.asyncio
class TestEVtec:
    async def test_a_failed_write_is_not_recorded_and_is_written_again(self, evtec):
        evtec._modbus_write_mbr = AsyncMock(side_effect=[False, True])
        await evtec._set_charge_power(2250, source="fuse guard")
        assert evtec.requested_charge_power == 4750
        await evtec._set_charge_power(2250, source="fuse guard")
        assert evtec._modbus_write_mbr.await_count == 2
        assert evtec.requested_charge_power == 2250

    async def test_an_accepted_write_is_recorded_and_not_repeated(self, evtec):
        evtec._modbus_write_mbr = AsyncMock(return_value=True)
        await evtec._set_charge_power(2250, source="fuse guard")
        await evtec._set_charge_power(2250, source="fuse guard")
        assert evtec._modbus_write_mbr.await_count == 1
        assert evtec.requested_charge_power == 2250

    async def test_a_stop_that_failed_is_written_again_by_stop_charging(self, evtec):
        # Stop: setpoint 0 (fails), suspend off; then stop_charging's own
        # 0 W request finds the setpoint unchanged and writes it again.
        evtec._modbus_write_mbr = AsyncMock(side_effect=[False, True, True])
        await evtec.stop_charging()
        writes = evtec._modbus_write_mbr.await_args_list
        assert [w.args[0] for w in writes] == [
            evtec._MBR_SET_CHARGE_POWER,
            evtec._MBR_SUSPEND_MODE,
            evtec._MBR_SET_CHARGE_POWER,
        ]
        assert [w.args[1] for w in writes] == [0, 0, 0]
        assert evtec.requested_charge_power == 0

    async def test_a_stop_that_reached_the_charger_is_not_written_twice(self, evtec):
        evtec._modbus_write_mbr = AsyncMock(return_value=True)
        await evtec.stop_charging()
        writes = evtec._modbus_write_mbr.await_args_list
        assert [w.args[0] for w in writes] == [
            evtec._MBR_SET_CHARGE_POWER,
            evtec._MBR_SUSPEND_MODE,
        ]
        assert evtec.requested_charge_power == 0


@pytest.mark.asyncio
class TestRetryOnPoll:
    async def test_the_quasar_poll_writes_a_failed_setpoint_again(self, quasar):
        quasar._modbus_write = AsyncMock(side_effect=[None, REFUSED, OK])
        await quasar._set_charge_power(2250, source="fuse guard")
        await quasar._base_polling({})  # refused again
        assert quasar._failed_setpoint == 2250
        await quasar._base_polling({})  # lands
        assert quasar.requested_charge_power == 2250
        assert quasar._failed_setpoint is None
        await quasar._base_polling({})  # nothing left to retry
        assert quasar._modbus_write.await_count == 3

    async def test_the_bidipro_poll_writes_a_failed_setpoint_again(self, evtec):
        evtec._modbus_write_mbr = AsyncMock(side_effect=[False, True])
        await evtec._set_charge_power(2250, source="fuse guard")
        await evtec._base_polling({})
        assert evtec.requested_charge_power == 2250
        assert evtec._failed_setpoint is None
        assert evtec._modbus_write_mbr.await_count == 2

    async def test_a_failed_bidipro_stop_is_retried_by_the_poll(self, evtec):
        evtec._modbus_write_mbr = AsyncMock(side_effect=[False, True, True])
        await evtec._set_charger_action("stop", reason="test")
        assert evtec._failed_setpoint == 0
        await evtec._base_polling({})
        assert evtec.requested_charge_power == 0
        assert evtec._failed_setpoint is None

    async def test_a_newer_request_replaces_the_failed_setpoint(self, quasar):
        # The limit went back up before the retry: the charger still holds
        # 4750 W, which is now what is asked, so 2250 W must not follow.
        quasar._modbus_write = AsyncMock(side_effect=[None, OK])
        await quasar._set_charge_power(2250, source="fuse guard")
        await quasar._set_charge_power(4750, source="fuse guard")
        assert quasar._failed_setpoint is None
        await quasar._base_polling({})
        assert quasar._modbus_write.await_count == 1
        assert quasar.requested_charge_power == 4750

    async def test_a_retry_gives_way_to_a_request_that_came_while_it_waited(
        self, quasar
    ):
        quasar._modbus_write = AsyncMock(side_effect=[None, OK])
        await quasar._set_charge_power(-2250, source="schedule")

        async def soc_while_a_newer_request_lands():
            quasar._failed_setpoint = None  # what a newer request does
            return 50

        quasar._get_car_soc = AsyncMock(side_effect=soc_while_a_newer_request_lands)
        await quasar._retry_failed_setpoint()
        assert quasar._modbus_write.await_count == 1

    async def test_a_charger_that_keeps_refusing_warns_once_per_series(self, quasar):
        # E.g. a Quasar with the wrong grid code refuses to discharge on
        # every poll (5 s): one WARNING, then DEBUG, and INFO when it lands.
        quasar._log = MagicMock()
        quasar._modbus_write = AsyncMock(side_effect=[REFUSED] * 4 + [OK])
        await quasar._set_charge_power(-2250, source="schedule")
        for _ in range(4):
            await quasar._base_polling({})
        assert quasar.requested_charge_power == -2250
        logged = [
            (call.kwargs.get("level", "INFO"), call.args[0])
            for call in quasar._log.mock_calls
        ]
        assert [level for level, _ in logged].count("WARNING") == 1
        assert (
            "INFO",
            "Charge power -2250 Watt set, after 4 failed writes.",
        ) in logged

    async def test_a_new_series_warns_again(self, evtec):
        # The failed setpoint is no longer asked for (the charger holds what
        # is): that series is over, so the next failure is news again.
        evtec._log = MagicMock()
        evtec._modbus_write_mbr = AsyncMock(return_value=False)
        await evtec._set_charge_power(2250, source="fuse guard")
        await evtec._set_charge_power(4750, source="fuse guard")  # held, skipped
        await evtec._set_charge_power(1000, source="schedule")
        warnings = [
            call
            for call in evtec._log.mock_calls
            if call.kwargs.get("level") == "WARNING"
        ]
        assert len(warnings) == 2

    async def test_a_failed_setpoint_is_dropped_when_the_car_is_gone(self, quasar):
        quasar._modbus_write = AsyncMock(side_effect=[None, OK])
        await quasar._set_charge_power(2250, source="fuse guard")
        quasar.is_car_connected = AsyncMock(return_value=False)
        await quasar._retry_failed_setpoint()
        assert quasar._failed_setpoint is None
        quasar.is_car_connected = AsyncMock(return_value=True)
        await quasar._retry_failed_setpoint()
        assert quasar._modbus_write.await_count == 1
