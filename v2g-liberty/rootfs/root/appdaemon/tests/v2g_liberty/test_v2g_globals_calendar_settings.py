"""The calendar must never stop the start-up of the app.

kick_off_settings awaits the calendar's initialisation without a try of its
own, so anything the calendar raised ended the app's initialize(): no
kick-off, no schedules, no charging. The calendar client catches what it
knows; v2g_globals holds the last net.
"""

from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals


@pytest.mark.asyncio
async def test_a_calendar_that_raises_does_not_stop_the_start():
    instance = object.__new__(V2GLibertyGlobals)
    log = Mock()
    instance._V2GLibertyGlobals__log = log
    instance._V2GLibertyGlobals__process_setting = AsyncMock(
        side_effect=[True, "localIntegration", "calendar.car"]
    )
    instance.calendar_client = MagicMock()
    instance.calendar_client.initialise_calendar = AsyncMock(
        side_effect=KeyError("dtend")
    )

    await instance._V2GLibertyGlobals__initialise_calendar_settings()

    warnings = [c for c in log.call_args_list if c.kwargs.get("level") == "WARNING"]
    assert len(warnings) == 1
    assert "KeyError" in warnings[0].args[0]


@pytest.mark.asyncio
async def test_the_warning_tells_what_went_wrong_without_the_password():
    instance = object.__new__(V2GLibertyGlobals)
    log = Mock()
    instance._V2GLibertyGlobals__log = log
    instance._V2GLibertyGlobals__process_setting = AsyncMock(
        side_effect=[True, "localIntegration", "calendar.car"]
    )
    instance.calendar_client = MagicMock()
    instance.calendar_client.initialise_calendar = AsyncMock(
        side_effect=RuntimeError("https://me:secret@dav.example/ did not answer")
    )

    await instance._V2GLibertyGlobals__initialise_calendar_settings()

    (warning,) = [c for c in log.call_args_list if c.kwargs.get("level") == "WARNING"]
    assert "did not answer" in warning.args[0]
    assert "secret" not in warning.args[0]
