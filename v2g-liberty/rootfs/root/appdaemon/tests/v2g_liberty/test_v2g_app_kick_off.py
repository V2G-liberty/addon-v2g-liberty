"""The kick-off runs as a task of its own, after initialize().

Its first schedule request waits for FlexMeasures, half a minute or more.
While an app's initialize() runs, AppDaemon discards that app's timers and
events, so awaiting the kick-off there lost short timers and left the
settings cards without an answer for as long as the request took. As a task
it no longer holds up initialize(), and a failure must still be logged: in
initialize() it reached AppDaemon's log, in a task it would vanish.

The task must also be the last thing initialize() awaits. The kick-off stamps
sensor.last_reboot_at, on which the settings cards ask for their settings
again. While initialize() still awaited the versions after creating the task,
that stamp landed first, the cards' requests were discarded and after every
restart they said V2G Liberty could not be reached. The versions are now
handled in the task: to the log first, because the kick-off can wait minutes
for its first schedule, and to FlexMeasures after the kick-off.
"""

import ast
import inspect
import textwrap
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from apps.v2g_liberty.v2g_app import V2GLibertyApp


@pytest.fixture
def app():
    instance = object.__new__(V2GLibertyApp)
    instance.log = MagicMock()
    return instance


VERSIONS = ("1.2.3", "2026.5.0")


@pytest.fixture
def main_app():
    """Records the kick-off and the versions in the order they are called."""
    mock = MagicMock()
    mock.attach_mock(AsyncMock(return_value=VERSIONS), "log_versions")
    mock.attach_mock(AsyncMock(), "kick_off_v2g_liberty")
    mock.attach_mock(AsyncMock(), "write_versions_to_fm")
    return mock


@pytest.mark.asyncio
async def test_the_versions_are_logged_before_and_sent_after_the_kick_off(
    app, main_app
):
    await app._kick_off(main_app)

    assert main_app.mock_calls == [
        call.log_versions(),
        call.kick_off_v2g_liberty(v2g_args="initialise"),
        call.write_versions_to_fm(*VERSIONS),
    ]
    main_app.write_versions_to_fm.assert_awaited_once()
    app.log.assert_not_called()


@pytest.mark.asyncio
async def test_a_failing_kick_off_is_logged_not_lost(app, main_app):
    main_app.kick_off_v2g_liberty.side_effect = RuntimeError("no charger")

    await app._kick_off(main_app)  # does not raise

    app.log.assert_called_once()
    message = app.log.call_args.args[0]
    assert "Kick-off failed" in message
    assert "RuntimeError: no charger" in message
    assert app.log.call_args.kwargs["level"] == "ERROR"
    # The versions still go to FlexMeasures.
    main_app.write_versions_to_fm.assert_awaited_once_with(*VERSIONS)


@pytest.mark.asyncio
async def test_failing_to_log_the_versions_never_stops_the_kick_off(app, main_app):
    main_app.log_versions.side_effect = RuntimeError("no state")

    await app._kick_off(main_app)  # does not raise

    main_app.kick_off_v2g_liberty.assert_awaited_once_with(v2g_args="initialise")
    app.log.assert_called_once()
    message = app.log.call_args.args[0]
    assert "Logging the versions failed" in message
    assert "RuntimeError: no state" in message
    assert app.log.call_args.kwargs["level"] == "ERROR"
    main_app.write_versions_to_fm.assert_awaited_once_with("unknown", "unknown")


def test_the_kick_off_task_is_the_last_thing_initialize_awaits():
    source = textwrap.dedent(inspect.getsource(V2GLibertyApp.initialize))
    awaits = [
        node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Await)
    ]
    last = max(awaits, key=lambda node: (node.lineno, node.col_offset))

    assert ast.unparse(last) == "await self.create_task(self._kick_off(main_app))"
