"""The charger's phase reaches its FlexMeasures asset.

Solar panels have carried their phase as the `connected_to_phase` attribute
of their FlexMeasures asset from the start; the charger's phase stayed local,
used only to split the household load per phase. It is now written to the
charger asset too, as a list (a charger can take one phase or several; the
panels now use the same shape):
whenever the local setting changes, and after the grid connection is
provisioned at start-up or on a FlexMeasures reconnect, so an existing
install is brought in line without a save.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals

_DETECTOR = "apps.v2g_liberty.v2g_globals.ChargerPhaseDetector"


async def _let_background_tasks_run():
    for _ in range(3):
        await asyncio.sleep(0)


@pytest.fixture
def globals_instance(monkeypatch):
    monkeypatch.setattr(c, "CHARGER_CONNECTED_TO_PHASE", None)
    monkeypatch.setattr(c, "GRID_CONSUMPTION_ENTITIES", ["sensor.l1", "sensor.l2"])

    settings = MagicMock()
    settings.objects = {}
    settings.store_object = Mock(
        side_effect=lambda key, value: settings.objects.__setitem__(key, value)
    )
    settings.get_object = Mock(side_effect=lambda key: settings.objects.get(key))
    settings.store_setting = Mock()

    instance = object.__new__(V2GLibertyGlobals)
    instance._V2GLibertyGlobals__log = Mock()
    instance.hass = MagicMock()
    instance.hass.fire_event = Mock()
    instance.v2g_settings = settings
    instance.fm_client_app = MagicMock()
    instance.fm_client_app.set_asset_attributes = AsyncMock()
    # Handed to the (patched) detector.
    instance.evse_client_app = MagicMock(is_released=False)
    instance.event_bus = MagicMock()
    return instance


def _phase_signals(instance):
    return [
        call
        for call in instance.event_bus.emit_event.call_args_list
        if call.args == ("charger_phase_changed",)
    ]


def _written(instance):
    return [
        call.args[0]
        for call in instance.fm_client_app.set_asset_attributes.await_args_list
    ]


@pytest.mark.asyncio
async def test_a_detected_phase_is_only_proposed(globals_instance):
    """The dialog's Save stores it, and writes it to the charger asset, like
    everything else in that flow: a detection that ran on after the dialog
    was closed stored a phase nobody saved."""
    result = {
        "success": True,
        "connected_to_phase": [2],
        "error": None,
        "charge_test_only": False,
    }
    detector = MagicMock()
    detector.run = AsyncMock(return_value=result)
    with patch(_DETECTOR, return_value=detector) as detector_class:
        await globals_instance._V2GLibertyGlobals__detect_charger_phase(
            "event", {"run_id": "run-1"}, {}
        )
    await _let_background_tasks_run()

    # A cancel from the dialog names this run.
    assert detector_class.call_args.kwargs["run_id"] == "run-1"
    globals_instance.hass.fire_event.assert_called_once_with(
        "detect_charger_phase.result", **result
    )
    globals_instance.v2g_settings.store_object.assert_not_called()
    assert _written(globals_instance) == []
    assert _phase_signals(globals_instance) == []


@pytest.mark.asyncio
async def test_the_dialog_can_cancel_a_running_detection(globals_instance):
    with patch(_DETECTOR) as detector_class:
        await globals_instance._V2GLibertyGlobals__cancel_charger_phase_detection(
            "event", {"run_id": "run-1"}, {}
        )

    detector_class.request_cancel.assert_called_once_with("run-1")


@pytest.mark.asyncio
async def test_a_failed_detection_writes_nothing(globals_instance):
    detector = MagicMock()
    detector.run = AsyncMock(return_value={"success": False, "error": "no change"})
    with patch(_DETECTOR, return_value=detector):
        await globals_instance._V2GLibertyGlobals__detect_charger_phase("event", {}, {})
    await _let_background_tasks_run()

    assert _written(globals_instance) == []
    assert _phase_signals(globals_instance) == []


@pytest.mark.asyncio
async def test_the_detection_stays_within_one_phase_of_the_connection(
    globals_instance, monkeypatch
):
    """The detection commands the charger outside the fuse guard: a 7400 W
    charger on 3 x 25 A is tested at 70 % of one phase, not at 7400 W."""
    monkeypatch.setattr(c, "CHARGER_MAX_CHARGE_POWER", 7400)
    monkeypatch.setattr(c, "GRID_CAPACITY_PER_PHASE", 25)
    detector = MagicMock()
    detector.run = AsyncMock(return_value={"success": False, "error": "no change"})
    with patch(_DETECTOR, return_value=detector) as detector_class:
        await globals_instance._V2GLibertyGlobals__detect_charger_phase("event", {}, {})

    assert detector_class.call_args.kwargs["charge_power_w"] == 4025


@pytest.mark.asyncio
async def test_the_detection_reads_consumption_and_production(
    globals_instance, monkeypatch
):
    """A discharge shows on the production sensors, so the detector gets
    both lists."""
    monkeypatch.setattr(c, "GRID_CONSUMPTION_ENTITIES", ["c1", "c2", "c3"])
    monkeypatch.setattr(c, "GRID_PRODUCTION_ENTITIES", ["p1", "p2", "p3"])
    detector = MagicMock()
    detector.run = AsyncMock(return_value={"success": False, "error": "no change"})
    with patch(_DETECTOR, return_value=detector) as detector_class:
        await globals_instance._V2GLibertyGlobals__detect_charger_phase("event", {}, {})

    kwargs = detector_class.call_args.kwargs
    assert kwargs["consumption_entities"] == ["c1", "c2", "c3"]
    assert kwargs["production_entities"] == ["p1", "p2", "p3"]


@pytest.mark.asyncio
async def test_an_older_bare_phase_number_is_written_as_a_list(globals_instance):
    """Settings from before multi-phase chargers hold a bare number."""
    c.CHARGER_CONNECTED_TO_PHASE = 3

    await globals_instance._V2GLibertyGlobals__write_charger_phase_to_fm()

    assert _written(globals_instance) == [{"connected_to_phase": [3]}]


class TestAtStartUp:
    """__provision_grid_assets_best_effort runs at start-up and when
    FlexMeasures becomes reachable again."""

    @pytest.fixture
    def provisioning(self, globals_instance):
        globals_instance._grid_prov_in_flight = False
        globals_instance._FM_PROVISION_TIMEOUT = 5
        mock = AsyncMock()
        globals_instance._V2GLibertyGlobals__provision_grid_assets = mock
        return mock

    @pytest.mark.asyncio
    async def test_the_phase_is_written_after_provisioning(
        self, globals_instance, provisioning
    ):
        c.CHARGER_CONNECTED_TO_PHASE = [2]

        await globals_instance._V2GLibertyGlobals__provision_grid_assets_best_effort()

        provisioning.assert_awaited_once()
        assert _written(globals_instance) == [{"connected_to_phase": [2]}]

    @pytest.mark.asyncio
    async def test_nothing_is_written_when_provisioning_failed(
        self, globals_instance, provisioning
    ):
        provisioning.side_effect = RuntimeError("FlexMeasures is not connected.")

        await globals_instance._V2GLibertyGlobals__provision_grid_assets_best_effort()

        assert _written(globals_instance) == []
        assert globals_instance._grid_prov_in_flight is False

    @pytest.mark.asyncio
    async def test_nothing_is_written_without_a_grid_connection(
        self, globals_instance, provisioning
    ):
        """The phase only means something on a configured grid connection."""
        c.GRID_CONSUMPTION_ENTITIES = []

        await globals_instance._V2GLibertyGlobals__provision_grid_assets_best_effort()

        assert _written(globals_instance) == []


@pytest.mark.asyncio
async def test_no_detection_while_the_charger_is_released(globals_instance):
    """It commands the charger, so it would take control back unasked."""
    globals_instance.evse_client_app.is_released = True
    with patch(_DETECTOR) as detector_class:
        await globals_instance._V2GLibertyGlobals__detect_charger_phase("event", {}, {})

    detector_class.assert_not_called()
    call = globals_instance.hass.fire_event.call_args
    assert call.args == ("detect_charger_phase.result",)
    assert call.kwargs["success"] is False
    assert "Take over" in call.kwargs["error"]
