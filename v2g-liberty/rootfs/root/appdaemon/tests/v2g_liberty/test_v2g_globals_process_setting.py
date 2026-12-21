"""Processing a setting at start-up must not abort the app.

An exception while `kick_off_settings()` processes the settings aborts it, and
with it the whole app: no charger, no schedules, no charging.

A setting whose Home Assistant entity does not exist (yet): the add-on copies
its package to Home Assistant on every start but does not restart it, so the
boot right after an update that adds a helper runs without that entity.
`hass.get_state()` then returns None. The stored settings are all that is
really needed, so only what is read FROM the entity is skipped.

A stored number that cannot be converted, such as the "" an older electricity
contract dialog could store: the factory default replaces it.
"""

from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals

_SETTING = {
    "entity_name": "charger_type",
    "entity_type": "input_text",
    "value_type": "str",
    "factory_default": None,
}


@pytest.fixture
def log_mock():
    return Mock()


@pytest.fixture
def globals_instance(log_mock):
    instance = object.__new__(V2GLibertyGlobals)
    instance._V2GLibertyGlobals__log = log_mock
    instance.hass = MagicMock()
    instance.hass.get_state = AsyncMock(return_value=None)  # unknown entity
    instance.hass.set_state = AsyncMock()
    instance.v2g_settings = MagicMock()
    instance.v2g_settings.get = Mock(return_value="evtec-bidi-pro-10")
    instance.v2g_settings.store_setting = Mock()
    instance.notifier = MagicMock()
    # Class-level, so it carries over between tests: start each test clean.
    V2GLibertyGlobals._missing_entities = set()
    return instance


def _process(instance, setting=None):
    return instance._V2GLibertyGlobals__process_setting(setting or _SETTING)


@pytest.mark.asyncio
async def test_unknown_entity_returns_the_stored_value(globals_instance):
    """The regression: this used to raise and abort the whole initialisation."""
    assert await _process(globals_instance) == "evtec-bidi-pro-10"


@pytest.mark.asyncio
async def test_unknown_entity_is_reported_once(globals_instance, log_mock):
    await _process(globals_instance)
    await _process(globals_instance)

    warnings = [
        c
        for c in log_mock.call_args_list
        if c.kwargs.get("level") == "WARNING"
        and "input_text.charger_type" in str(c.args[0])
    ]
    assert len(warnings) == 1
    assert "Restart Home Assistant" in warnings[0].args[0]


@pytest.mark.asyncio
async def test_unknown_entity_without_stored_value_or_default(globals_instance):
    """No entity, nothing stored and no factory default: return empty, not raise."""
    globals_instance.v2g_settings.get = Mock(return_value=None)

    assert await _process(globals_instance) == ""
    globals_instance.v2g_settings.store_setting.assert_not_called()


@pytest.mark.asyncio
async def test_known_entity_still_reads_its_attributes(globals_instance, log_mock):
    """The normal path is untouched: mode and unit still come from the entity."""
    globals_instance.hass.get_state = AsyncMock(
        return_value={
            "state": "evtec-bidi-pro-10",
            "attributes": {"unit_of_measurement": "kWh"},
        }
    )
    globals_instance._V2GLibertyGlobals__write_setting_to_ha = AsyncMock()
    globals_instance._V2GLibertyGlobals__check_and_convert_value = AsyncMock(
        return_value=("evtec-bidi-pro-10", False)
    )

    assert await _process(globals_instance) == "evtec-bidi-pro-10"
    assert any("kWh." in str(c.args[0]) for c in log_mock.call_args_list)
    assert not any(c.kwargs.get("level") == "WARNING" for c in log_mock.call_args_list)


_VAT = V2GLibertyGlobals.SETTING_ENERGY_PRICE_VAT
_MARKUP = V2GLibertyGlobals.SETTING_ENERGY_PRICE_MARKUP_PER_KWH


def _known_number_entity(instance):
    instance.hass.get_state = AsyncMock(
        return_value={"state": "0.0", "attributes": {"friendly_name": "Some number"}}
    )


@pytest.mark.parametrize(
    "setting, stored",
    [
        (_VAT, ""),
        (_MARKUP, ""),
        (_MARKUP, "abc"),
        (_VAT, "inf"),  # int(float("inf")) raises OverflowError, not ValueError
        (_MARKUP, []),  # TypeError
        # Clamping made an inf markup the maximum of 200 ct/kWh; nan passed
        # every comparison. Both are unreadable, like "".
        (_MARKUP, "inf"),
        (_MARKUP, float("nan")),
    ],
)
@pytest.mark.asyncio
async def test_unconvertible_stored_number_gets_the_factory_default(
    globals_instance, log_mock, setting, stored
):
    """The regression: this used to raise at every start."""
    _known_number_entity(globals_instance)
    globals_instance.v2g_settings.get = Mock(return_value=stored)
    entity_id = f"{setting['entity_type']}.{setting['entity_name']}"

    assert await _process(globals_instance, setting) == 0
    # Stored in its place, so the next start finds a valid value.
    globals_instance.v2g_settings.store_setting.assert_called_once_with(entity_id, 0)
    warnings = [
        c
        for c in log_mock.call_args_list
        if c.kwargs.get("level") == "WARNING" and entity_id in str(c.args[0])
    ]
    assert len(warnings) == 1
    # The user hears it too, under the name they know from the settings.
    memo = globals_instance.notifier.post_sticky_memo
    memo.assert_called_once()
    assert memo.call_args.kwargs["memo_id"] == f"auto_adjusted_setting_{entity_id}"
    assert "'Some number'" in memo.call_args.kwargs["message"]
    assert "is now 0." in memo.call_args.kwargs["message"]


@pytest.mark.asyncio
async def test_valid_stored_number_is_kept(globals_instance, log_mock):
    _known_number_entity(globals_instance)
    globals_instance.v2g_settings.get = Mock(return_value="21")

    assert await _process(globals_instance, _VAT) == 21
    globals_instance.v2g_settings.store_setting.assert_not_called()
    assert not any(c.kwargs.get("level") == "WARNING" for c in log_mock.call_args_list)
    globals_instance.notifier.post_sticky_memo.assert_not_called()


@pytest.mark.parametrize(
    "setting, stored, expected",
    [(_VAT, -3, 0), (_MARKUP, "-2.5", 0.0), (_MARKUP, 250, 200.0)],
    ids=["negative-vat", "negative-markup", "markup-above-max"],
)
@pytest.mark.asyncio
async def test_a_stored_value_outside_the_limits_is_clamped_and_stored(
    globals_instance, setting, stored, expected
):
    """A minimum of 0 was skipped (`if min_value:`), so a negative value, as
    the dialog of 0.9.1 accepted, passed. A clamped value was not stored, so
    its memo came back at every start."""
    _known_number_entity(globals_instance)
    globals_instance.v2g_settings.get = Mock(return_value=stored)
    entity_id = f"{setting['entity_type']}.{setting['entity_name']}"

    assert await _process(globals_instance, setting) == expected
    globals_instance.v2g_settings.store_setting.assert_called_once_with(
        entity_id, expected
    )
    globals_instance.notifier.post_sticky_memo.assert_called_once()


def _logged(log_mock) -> str:
    return "\n".join(str(call.args[0]) for call in log_mock.call_args_list)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "setting",
    [
        V2GLibertyGlobals.SETTING_CALENDAR_ACCOUNT_PASSWORD,
        V2GLibertyGlobals.SETTING_FM_ACCOUNT_PASSWORD,
    ],
)
async def test_a_password_stays_out_of_the_log_without_its_entity(
    globals_instance, log_mock, setting
):
    """Without the entity there is no "password" mode to go on: recovery mode
    or a broken configuration, the kind of start after which a user sends
    the log."""
    globals_instance.v2g_settings.get = Mock(return_value="s3cret")

    assert await _process(globals_instance, setting) == "s3cret"
    assert "s3cret" not in _logged(log_mock)
    assert "********" in _logged(log_mock)


@pytest.mark.asyncio
async def test_a_calendar_url_is_logged_without_its_credentials(
    globals_instance, log_mock
):
    url = "https://me:s3cret@cal.example/dav"
    globals_instance.v2g_settings.get = Mock(return_value=url)

    await _process(
        globals_instance, V2GLibertyGlobals.SETTING_CALENDAR_ACCOUNT_INIT_URL
    )

    assert "s3cret" not in _logged(log_mock)
    assert "https://***@cal.example/dav" in _logged(log_mock)
