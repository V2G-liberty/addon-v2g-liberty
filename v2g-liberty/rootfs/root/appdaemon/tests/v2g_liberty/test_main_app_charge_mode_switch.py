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


@pytest.mark.asyncio
async def test_stop_then_automatic_leaves_the_driver_active():
    hass = AsyncMock()
    hass.log = MagicMock()
    app = V2Gliberty(hass=hass, event_bus=MagicMock(), notifier=MagicMock())
    calls = []
    app.evse_client_app = MagicMock()
    app.evse_client_app.set_inactive = AsyncMock(
        side_effect=lambda: calls.append("set_inactive")
    )
    app.evse_client_app.set_active = AsyncMock(
        side_effect=lambda: calls.append("set_active")
    )

    async def a_while():
        await asyncio.sleep(0.01)

    handle = app._V2Gliberty__handle_charge_mode_change
    with (
        patch.object(app, "set_next_action", AsyncMock()),
        patch.object(app, "_V2Gliberty__clear_all_soc_chart_lines", a_while),
        patch.object(app, "_V2Gliberty__cancel_charging_timers", a_while),
        patch.object(app, "_V2Gliberty__reset_no_new_schedule", AsyncMock()),
    ):
        await asyncio.gather(
            handle(None, None, {"state": "Automatic"}, {"state": "Stop"}, {}),
            handle(None, None, {"state": "Stop"}, {"state": "Automatic"}, {}),
        )

    assert calls == ["set_inactive", "set_active"]
