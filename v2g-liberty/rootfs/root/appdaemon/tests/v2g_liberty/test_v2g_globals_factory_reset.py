"""The reset dialog waits for an answer from the app, so that it can tell a
reset from an app that is not running."""

from unittest.mock import AsyncMock, Mock

import pytest
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals


@pytest.fixture
def calls():
    return Mock()


@pytest.fixture
def globals_instance(calls):
    instance = object.__new__(V2GLibertyGlobals)
    instance._V2GLibertyGlobals__log = Mock()
    instance.v2g_settings = calls.settings
    instance.hass = calls.hass
    calls.hass.call_service = AsyncMock()
    return instance


@pytest.mark.asyncio
async def test_answers_after_the_reset_and_before_the_restart(globals_instance, calls):
    await globals_instance._V2GLibertyGlobals__reset_to_factory_defaults()

    assert [(name, args) for name, args, _ in calls.mock_calls] == [
        ("settings.reset", ()),
        ("hass.fire_event", ("reset_to_factory_defaults.result",)),
        ("hass.call_service", ("homeassistant/restart",)),
    ]


@pytest.mark.asyncio
async def test_a_failed_reset_gives_no_answer_and_no_restart(globals_instance, calls):
    calls.settings.reset.side_effect = OSError("disk full")

    with pytest.raises(OSError):
        await globals_instance._V2GLibertyGlobals__reset_to_factory_defaults()

    calls.hass.fire_event.assert_not_called()
    calls.hass.call_service.assert_not_called()
