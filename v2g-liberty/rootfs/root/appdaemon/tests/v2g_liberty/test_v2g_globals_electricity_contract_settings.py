"""Unit tests for saving the electricity contract in V2GLibertyGlobals.

For the generic Dutch contract the save brings the VAT and the markup. Both are
checked before either is stored, and a refusal stores nothing: above all an
empty value must never land in the settings, because converting it fails at
every start. 0 is a valid value for both.
"""

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
import yaml
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals

_PACKAGE = (
    Path(__file__).parents[3]
    / "homeassistant"
    / "packages"
    / "v2g_liberty"
    / "v2g_liberty_package.yaml"
)
_RESULT = "save_electricity_contract_settings.result"
_VAT = "input_number.energy_price_vat"
_MARKUP = "input_number.energy_price_markup_per_kwh"
_FEED_IN = "input_number.energy_price_feed_in_payment_per_kwh"


@pytest.fixture
def hass_mock():
    mock = MagicMock()
    mock.fire_event = Mock()
    return mock


@pytest.fixture
def settings_manager_mock():
    mock = MagicMock()
    mock.store_setting = Mock()
    return mock


@pytest.fixture
def globals_instance(hass_mock, settings_manager_mock):
    """The save path only: the follow-up work of a save is mocked."""
    instance = object.__new__(V2GLibertyGlobals)
    instance._V2GLibertyGlobals__log = Mock()
    instance.hass = hass_mock
    instance.v2g_settings = settings_manager_mock
    instance.use_vat_and_markup = True
    instance.energy_price_vat = 0
    instance.energy_price_markup_per_kwh = 0
    instance.energy_price_feed_in_payment_per_kwh = 0
    instance._V2GLibertyGlobals__initialise_electricity_contract_settings = AsyncMock()
    instance.v2g_main_app = MagicMock()
    instance.v2g_main_app.kick_off_v2g_liberty = AsyncMock()
    instance.fm_data_retrieve_client = MagicMock()
    instance.fm_data_retrieve_client.initialize = AsyncMock()
    return instance


def _save(instance, **data):
    payload = {"contract": "nl_generic", "vat": 21, "markup": 15.5, **data}
    for key, value in list(payload.items()):
        if value is ...:
            del payload[key]
    return instance._V2GLibertyGlobals__save_electricity_contract_settings(
        "event", payload, {}
    )


def _stored(settings_manager_mock) -> dict:
    return {
        args[0]: args[1]
        for args, _ in settings_manager_mock.store_setting.call_args_list
    }


def _result(hass_mock) -> dict:
    calls = [
        kw for args, kw in hass_mock.fire_event.call_args_list if args[0] == _RESULT
    ]
    assert len(calls) == 1, hass_mock.fire_event.call_args_list
    return calls[0]


def test_limits_match_the_home_assistant_package():
    """The save refuses on the same limits the HA helpers have, so a value the
    entity accepts is never refused and vice versa."""
    with open(_PACKAGE, encoding="utf-8") as f:
        helpers = yaml.safe_load(f)["input_number"]

    for setting in (
        V2GLibertyGlobals.SETTING_ENERGY_PRICE_VAT,
        V2GLibertyGlobals.SETTING_ENERGY_PRICE_MARKUP_PER_KWH,
        V2GLibertyGlobals.SETTING_ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH,
    ):
        helper = helpers[setting["entity_name"]]
        assert (setting["min"], setting["max"]) == (helper["min"], helper["max"]), (
            setting["entity_name"]
        )


def test_every_dutch_supplier_in_the_list_has_price_sensors():
    """A supplier the dialog offers needs a price context, and a context
    needs an option in the list; otherwise a choice silently falls back to
    the generic contract's bare price, or a supplier can never be chosen."""
    with open(_PACKAGE, encoding="utf-8") as f:
        options = yaml.safe_load(f)["input_select"]["electricity_provider"]["options"]

    suppliers = {o for o in options if o.startswith("nl_") and o != "nl_generic"}
    contexts = {k for k in c.DEFAULT_UTILITY_CONTEXTS if k.startswith("nl_")}
    assert suppliers == contexts - {"nl_generic"}
    for supplier in suppliers:
        context = c.DEFAULT_UTILITY_CONTEXTS[supplier]
        assert context["consumption-sensor"] and context["production-sensor"]


@pytest.mark.asyncio
async def test_save_stores_both_values_as_numbers(
    globals_instance, settings_manager_mock, hass_mock
):
    await _save(globals_instance)

    stored = _stored(settings_manager_mock)
    assert stored[_VAT] == 21 and isinstance(stored[_VAT], int)
    assert stored[_MARKUP] == 15.5
    assert stored["input_select.electricity_provider"] == "nl_generic"
    assert _result(hass_mock) == {}
    globals_instance.v2g_main_app.kick_off_v2g_liberty.assert_awaited_once()


@pytest.mark.asyncio
async def test_zero_is_accepted_for_both(globals_instance, settings_manager_mock):
    await _save(globals_instance, vat=0, markup=0)

    stored = _stored(settings_manager_mock)
    assert (stored[_VAT], stored[_MARKUP]) == (0, 0)


@pytest.mark.asyncio
async def test_numbers_as_text_are_accepted(globals_instance, settings_manager_mock):
    """What a dialog from before this check sent."""
    await _save(globals_instance, vat="21", markup="15.5")

    stored = _stored(settings_manager_mock)
    assert (stored[_VAT], stored[_MARKUP]) == (21, 15.5)


@pytest.mark.asyncio
async def test_boundary_values_are_accepted(globals_instance, settings_manager_mock):
    await _save(globals_instance, vat=50, markup=200)

    stored = _stored(settings_manager_mock)
    assert (stored[_VAT], stored[_MARKUP]) == (50, 200)


@pytest.mark.parametrize(
    "overrides, fragment",
    [
        ({"vat": ""}, "VAT must be a whole number between 0 and 50"),
        ({"vat": ...}, "VAT must be a whole number between 0 and 50"),
        ({"vat": None}, "VAT must be a whole number between 0 and 50"),
        ({"vat": "abc"}, "VAT must be a whole number between 0 and 50"),
        ({"vat": -1}, "VAT must be a whole number between 0 and 50"),
        ({"vat": 51}, "VAT must be a whole number between 0 and 50"),
        ({"vat": 21.5}, "VAT must be a whole number between 0 and 50"),
        ({"vat": "nan"}, "VAT must be a whole number between 0 and 50"),
        ({"vat": True}, "VAT must be a whole number between 0 and 50"),
        ({"markup": ""}, "Purchase costs must be a number between 0 and 200"),
        ({"markup": ...}, "Purchase costs must be a number between 0 and 200"),
        ({"markup": "15,5"}, "Purchase costs must be a number between 0 and 200"),
        ({"markup": -0.1}, "Purchase costs must be a number between 0 and 200"),
        ({"markup": 200.5}, "Purchase costs must be a number between 0 and 200"),
        ({"markup": "inf"}, "Purchase costs must be a number between 0 and 200"),
        ({"markup": False}, "Purchase costs must be a number between 0 and 200"),
    ],
)
@pytest.mark.asyncio
async def test_save_refuses_and_stores_nothing(
    globals_instance, settings_manager_mock, hass_mock, overrides, fragment
):
    await _save(globals_instance, **overrides)

    assert fragment in _result(hass_mock)["error"]
    settings_manager_mock.store_setting.assert_not_called()
    globals_instance._V2GLibertyGlobals__initialise_electricity_contract_settings.assert_not_awaited()
    globals_instance.v2g_main_app.kick_off_v2g_liberty.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_feed_in_fee_is_stored_as_a_negative_number(
    globals_instance, settings_manager_mock, hass_mock
):
    await _save(globals_instance, feedInPayment="-2.53")

    stored = _stored(settings_manager_mock)
    assert stored[_FEED_IN] == -2.53
    assert _result(hass_mock) == {}
    init = globals_instance.fm_data_retrieve_client.initialize.await_args.kwargs
    assert "feed_in_payment_per_kwh" in init


@pytest.mark.asyncio
async def test_without_a_feed_in_payment_the_stored_one_stays(
    globals_instance, settings_manager_mock
):
    """A dialog from before the setting does not send it: no refusal, and the
    stored value is left alone."""
    await _save(globals_instance)

    stored = _stored(settings_manager_mock)
    assert _FEED_IN not in stored
    assert stored[_MARKUP] == 15.5


@pytest.mark.parametrize("value", [-10.5, 10.5, "", None, "abc"])
@pytest.mark.asyncio
async def test_a_wrong_feed_in_payment_refuses_and_stores_nothing(
    globals_instance, settings_manager_mock, hass_mock, value
):
    await _save(globals_instance, feedInPayment=value)

    assert (
        "Feed-in payment must be a number between -10 and 10"
        in (_result(hass_mock)["error"])
    )
    settings_manager_mock.store_setting.assert_not_called()


@pytest.mark.asyncio
async def test_other_contracts_need_no_vat_or_markup(
    globals_instance, settings_manager_mock, hass_mock
):
    await _save(globals_instance, contract="nl_anwb_energie", vat=..., markup=...)

    stored = _stored(settings_manager_mock)
    assert stored["input_select.electricity_provider"] == "nl_anwb_energie"
    assert _VAT not in stored and _MARKUP not in stored
    assert _result(hass_mock) == {}
