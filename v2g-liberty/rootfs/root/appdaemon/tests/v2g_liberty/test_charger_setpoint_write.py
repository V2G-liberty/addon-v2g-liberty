"""A driver records a setpoint only once the charger has accepted it.

The drivers skip a request for the power they already hold. If a failed
write were recorded anyway, every later request for that power would be
skipped too, and the charger would stay at the old power until a different
one was asked for; with a lowered fuse guard limit that is an overload.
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
    e.requested_charge_power = 4750
    return e


@pytest.fixture
def evtec():
    e = EVtecBiDiProClient(_hass(), MagicMock(), MagicMock())
    e._am_i_active = True
    e._clamp_to_charge_window = AsyncMock(side_effect=lambda power, _source: power)
    e._clock = lambda: 2000.0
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
