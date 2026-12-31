"""Saving another supplier shows its prices on the charger's FlexMeasures page."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty import v2g_globals
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals

_CHARGER_ASSET_ID = 7
_P = "_V2GLibertyGlobals__"


@pytest.fixture
def dashboard():
    """What FlexMeasures stores."""
    return {"sensors_to_show": [{"title": "Prices", "sensors": [58, 70]}, 5]}


@pytest.fixture
def client(dashboard):
    async def update_asset(asset_id, updates):
        dashboard.update(updates)

    mock = MagicMock()
    mock.get_asset = AsyncMock(side_effect=lambda *_, **__: dict(dashboard))
    mock.update_asset = AsyncMock(side_effect=update_asset)
    return mock


@pytest.fixture(autouse=True)
def sleep(monkeypatch):
    mock = AsyncMock()
    monkeypatch.setattr(v2g_globals.asyncio, "sleep", mock)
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
    setattr(instance, f"{_P}dashboard_lock", asyncio.Lock())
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
async def test_a_failure_does_not_block_the_save(instance, client, sleep, failing):
    getattr(client, failing).side_effect = ConnectionError("no answer")

    await _save(instance, "nl_zonneplan")

    instance.v2g_main_app.kick_off_v2g_liberty.assert_awaited_once()
    instance.fm_data_retrieve_client.initialize.assert_awaited_once()
    assert getattr(client, failing).await_count == 5
    assert sleep.await_count == 4
    assert _warnings(instance)[-1] == (
        "Could not show the new prices on the dashboard (attempt 5/5): no answer"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", ["get_asset", "update_asset"])
async def test_a_brief_outage_is_retried(instance, client, dashboard, failing):
    call = getattr(client, failing)
    works = call.side_effect
    outage = [ConnectionError("no answer")] * 2

    async def answer(*args, **kwargs):
        if outage:
            raise outage.pop()
        result = works(*args, **kwargs)
        return await result if asyncio.iscoroutine(result) else result

    call.side_effect = answer
    await _save(instance, "nl_zonneplan")

    assert dashboard["sensors_to_show"][0]["sensors"] == [1244, 1245]
    assert len(_warnings(instance)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("next_contract", ["nl_zonneplan", "nl_anwb_energie"])
async def test_saving_again_repairs_a_dashboard_left_behind(
    instance, client, dashboard, next_contract
):
    works = client.get_asset.side_effect
    client.get_asset.side_effect = ConnectionError("no answer")
    await _save(instance, "nl_zonneplan")
    client.get_asset.side_effect = works

    await _save(instance, next_contract)

    context = c.DEFAULT_UTILITY_CONTEXTS[next_contract]
    prices = [context["consumption-sensor"], context["production-sensor"]]
    assert dashboard["sensors_to_show"] == [{"title": "Prices", "sensors": prices}, 5]


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["retry", "update"])
async def test_another_switch_while_the_first_is_not_done(
    instance, client, dashboard, sleep, during
):
    """The first switch never overwrites the second one's prices."""
    second = []

    def switch():
        if not second:
            second.append(asyncio.ensure_future(_save(instance, "nl_anwb_energie")))

    works = client.update_asset.side_effect

    async def let_the_second_run():
        await asyncio.wait(second, timeout=0.05)

    async def update(asset_id, updates):
        if not second:
            if during == "retry":
                raise ConnectionError("no answer")
            switch()
            await let_the_second_run()
        await works(asset_id, updates)

    async def pause(_):
        switch()
        await let_the_second_run()

    client.update_asset.side_effect = update
    sleep.side_effect = pause
    await _save(instance, "nl_zonneplan")
    await asyncio.gather(*second)

    context = c.DEFAULT_UTILITY_CONTEXTS["nl_anwb_energie"]
    prices = [context["consumption-sensor"], context["production-sensor"]]
    assert dashboard["sensors_to_show"] == [{"title": "Prices", "sensors": prices}, 5]


@pytest.mark.asyncio
async def test_not_connected_does_not_block_the_save(instance):
    instance.fm_client_app.client = None

    await _save(instance, "nl_zonneplan")

    instance.fm_data_retrieve_client.initialize.assert_awaited_once()
    assert _warnings(instance)[-1] == (
        "Could not show the new prices on the dashboard (attempt 5/5): "
        "FlexMeasures is not connected"
    )
