"""Saving another supplier shows its prices on the charger's FlexMeasures page."""

from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals

_CHARGER_ASSET_ID = 7
_P = "_V2GLibertyGlobals__"


@pytest.fixture
def client():
    mock = MagicMock()
    mock.get_asset = AsyncMock(
        return_value={"sensors_to_show": [{"title": "Prices", "sensors": [58, 70]}, 5]}
    )
    mock.update_asset = AsyncMock()
    return mock


@pytest.fixture
def instance(client, monkeypatch):
    monkeypatch.setattr(c, "ELECTRICITY_PROVIDER", "nl_tibber")
    monkeypatch.setattr(c, "FM_PRICE_CONSUMPTION_SENSOR_ID", 58)
    monkeypatch.setattr(c, "FM_PRICE_PRODUCTION_SENSOR_ID", 70)
    instance = object.__new__(V2GLibertyGlobals)
    setattr(instance, f"{_P}log", Mock())
    setattr(instance, f"{_P}store_setting", Mock())
    instance.hass = MagicMock()
    instance.fm_client_app = MagicMock(
        client=client, _charger_asset_id=_CHARGER_ASSET_ID
    )
    instance.v2g_main_app = MagicMock(kick_off_v2g_liberty=AsyncMock())
    instance.fm_data_retrieve_client = MagicMock(initialize=AsyncMock())
    instance.use_vat_and_markup = False
    instance.energy_price_vat = 0
    instance.energy_price_markup_per_kwh = 0
    instance.energy_price_feed_in_payment_per_kwh = 0
    return instance


async def _save(instance, contract):
    async def initialise():
        context = c.DEFAULT_UTILITY_CONTEXTS[contract]
        c.FM_PRICE_CONSUMPTION_SENSOR_ID = context["consumption-sensor"]
        c.FM_PRICE_PRODUCTION_SENSOR_ID = context["production-sensor"]

    setattr(instance, f"{_P}initialise_electricity_contract_settings", initialise)
    save = getattr(instance, f"{_P}save_electricity_contract_settings")
    await save("event", {"contract": contract}, {})


def _warnings(instance):
    return [
        call.args[0]
        for call in getattr(instance, f"{_P}log").call_args_list
        if call.kwargs.get("level") == "WARNING"
    ]


@pytest.mark.asyncio
async def test_another_supplier_updates_the_dashboard(instance, client):
    await _save(instance, "nl_zonneplan")

    client.update_asset.assert_awaited_once_with(
        _CHARGER_ASSET_ID,
        {"sensors_to_show": [{"title": "Prices", "sensors": [1244, 1245]}, 5]},
    )


@pytest.mark.asyncio
async def test_the_same_supplier_leaves_flexmeasures_alone(instance, client):
    await _save(instance, "nl_tibber")

    client.get_asset.assert_not_awaited()
    client.update_asset.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["get_asset", "update_asset"])
async def test_a_failure_does_not_block_the_save(instance, client, failing):
    getattr(client, failing).side_effect = ConnectionError("no answer")

    await _save(instance, "nl_zonneplan")

    instance.v2g_main_app.kick_off_v2g_liberty.assert_awaited_once()
    instance.fm_data_retrieve_client.initialize.assert_awaited_once()
    assert _warnings(instance) == [
        "Could not show the new prices on the dashboard: no answer"
    ]


@pytest.mark.asyncio
async def test_not_connected_does_not_block_the_save(instance):
    instance.fm_client_app.client = None

    await _save(instance, "nl_zonneplan")

    instance.fm_data_retrieve_client.initialize.assert_awaited_once()
    assert _warnings(instance) == [
        "FlexMeasures is not connected, the dashboard keeps the old prices."
    ]
