"""The callbacks that get credentials from a dialog keep them out of the log.

AppDaemon reports a callback that raises with its arguments: the dialog's
data, password included. The four callbacks log only the type and the masked
message, and still answer the dialog.
"""

import logging
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals

_PASSWORD = "s3cret-pw"
_FAILURE = RuntimeError(f"cannot reach https://me:{_PASSWORD}@cal.example/dav")


@pytest.fixture
def instance():
    instance = object.__new__(V2GLibertyGlobals)
    instance._V2GLibertyGlobals__log = Mock()
    instance.hass = MagicMock()
    instance.hass.fire_event = Mock()
    instance._V2GLibertyGlobals__store_setting = Mock(side_effect=_FAILURE)
    instance.calendar_client = MagicMock()
    instance.calendar_client.test_caldav_connection = Mock(side_effect=_FAILURE)
    instance.fm_client_app = MagicMock()
    return instance


_CALLBACKS = [
    (
        "save_calendar_settings",
        {"source": "remoteCaldav", "url": "u", "username": "me", "password": _PASSWORD},
        {"error": "The settings could not be saved. Please try again."},
    ),
    (
        "save_schedule_settings",
        {"username": "me", "password": _PASSWORD},
        {"error": "The settings could not be saved. Please try again."},
    ),
    (
        "test_caldav_connection",
        {"url": "u", "username": "me", "password": _PASSWORD},
        {"msg": "Failed to connect", "calendars": None},
    ),
    (
        # The test lacks useOtherServer: a KeyError before the FM call.
        "test_schedule_connection",
        {"username": "me", "password": _PASSWORD},
        {"msg": "Failed to connect", "assets": None},
    ),
]


@pytest.mark.asyncio
@pytest.mark.parametrize("name, data, failure", _CALLBACKS)
async def test_a_failing_callback_logs_no_credentials_and_answers(
    instance, caplog, name, data, failure
):
    caplog.set_level(logging.INFO)
    callback = getattr(instance, f"_V2GLibertyGlobals__{name}")

    await callback("event", dict(data), {})

    instance.hass.fire_event.assert_called_with(f"{name}.result", **failure)
    assert _PASSWORD not in caplog.text
    assert "failed:" in caplog.text


@pytest.mark.asyncio
async def test_the_masked_message_is_logged(instance, caplog):
    caplog.set_level(logging.INFO)

    await instance._V2GLibertyGlobals__test_caldav_connection(
        "event", {"url": "u", "username": "me", "password": _PASSWORD}, {}
    )

    assert "RuntimeError: cannot reach https://***@cal.example/dav" in caplog.text


@pytest.mark.asyncio
async def test_a_failed_fm_connection_test_logs_no_credentials(instance):
    """The FM test catches its own failure; its message may repeat a URL."""
    instance.fm_client_app.test_fm_connection = AsyncMock(side_effect=_FAILURE)

    await instance._V2GLibertyGlobals__test_schedule_connection(
        "event",
        {"username": "me", "password": _PASSWORD, "useOtherServer": True, "host": "h"},
        {},
    )

    logged = str(instance._V2GLibertyGlobals__log.call_args_list)
    assert _PASSWORD not in logged
    instance.hass.fire_event.assert_called_once_with(
        "test_schedule_connection.result", msg="Failed to connect", assets=None
    )
