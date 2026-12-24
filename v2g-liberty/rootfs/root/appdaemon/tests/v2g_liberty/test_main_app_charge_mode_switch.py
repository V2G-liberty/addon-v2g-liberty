"""Switching the charge mode in quick succession.

The driver's last call of set_active and set_inactive wins, but the two
handlers for the mode change overtook each other before they got there: the
Stop handler first waited for the chart and the schedule timers, while the
Automatic handler went almost straight to set_active. Stop followed at once
by Automatic so left the driver inactive under Automatic, refusing every
command of the schedule. The handlers now call the driver before their
first await.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from apps.v2g_liberty.main_app import V2Gliberty


def _app(mode_now: str) -> V2Gliberty:
    hass = AsyncMock()
    hass.log = MagicMock()
    hass.get_state = AsyncMock(return_value=mode_now)
    return V2Gliberty(hass=hass, event_bus=MagicMock(), notifier=MagicMock())


def _set_unavailable(app) -> bool:
    return any(
        call.args == ("sensor.current_scheduled_charging_power",)
        and call.kwargs.get("state") == "unavailable"
        for call in app.hass.set_state.await_args_list
    )


async def _a_while():
    await asyncio.sleep(0.01)


def _quiet(app):
    """Everything around the handler that is not under test."""
    return (
        patch.object(app, "set_next_action", AsyncMock()),
        patch.object(app, "_V2Gliberty__clear_all_soc_chart_lines", _a_while),
        patch.object(app, "_V2Gliberty__cancel_charging_timers", _a_while),
        patch.object(app, "_V2Gliberty__reset_no_new_schedule", AsyncMock()),
    )


@pytest.mark.asyncio
async def test_stop_then_automatic_leaves_the_driver_active():
    app = _app(mode_now="Automatic")
    calls = []
    app.evse_client_app = MagicMock()
    app.evse_client_app.set_inactive = AsyncMock(
        side_effect=lambda: calls.append("set_inactive")
    )
    app.evse_client_app.set_active = AsyncMock(
        side_effect=lambda: calls.append("set_active")
    )

    handle = app._V2Gliberty__handle_charge_mode_change
    p1, p2, p3, p4 = _quiet(app)
    with p1, p2, p3, p4:
        await asyncio.gather(
            handle(None, None, {"state": "Automatic"}, {"state": "Stop"}, {}),
            handle(None, None, {"state": "Stop"}, {"state": "Automatic"}, {}),
        )

    assert calls == ["set_inactive", "set_active"]
    # The Stop handler finishes last, under Automatic: the scheduled power
    # is no longer its to blank.
    assert not _set_unavailable(app)


@pytest.mark.asyncio
async def test_stop_blanks_the_scheduled_power():
    app = _app(mode_now="Stop")
    app.evse_client_app = MagicMock()
    app.evse_client_app.set_inactive = AsyncMock()
    handle = app._V2Gliberty__handle_charge_mode_change
    p1, p2, p3, p4 = _quiet(app)
    with p1, p2, p3, p4:
        await handle(None, None, {"state": "Automatic"}, {"state": "Stop"}, {})
    assert _set_unavailable(app)
