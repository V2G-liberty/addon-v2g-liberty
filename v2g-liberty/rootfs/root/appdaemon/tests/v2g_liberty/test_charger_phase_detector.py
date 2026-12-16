"""Unit tests for ChargerPhaseDetector."""

from unittest.mock import AsyncMock, Mock, patch
import pytest

from apps.v2g_liberty.grid_connection import charger_phase_detector
from apps.v2g_liberty.grid_connection.charger_phase_detector import (
    ChargerPhaseDetector,
    detection_power_w,
)
from apps.v2g_liberty import constants as c


@pytest.fixture(autouse=True)
def _reset_single_flight():
    """The guard lives on the class, so a leaked flag would poison every
    following test."""
    ChargerPhaseDetector._is_running = False
    yield
    ChargerPhaseDetector._is_running = False


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """Patch asyncio.sleep so tests run instantly."""
    monkeypatch.setattr(charger_phase_detector.asyncio, "sleep", AsyncMock())


@pytest.fixture(autouse=True)
def _set_discharge_power():
    """Default to bidirectional charger. Tests can override."""
    original = c.CHARGER_MAX_DISCHARGE_POWER
    c.CHARGER_MAX_DISCHARGE_POWER = 1380
    yield
    c.CHARGER_MAX_DISCHARGE_POWER = original


def make_grid_state_mock(readings: list[dict]) -> Mock:
    """Create a get_state mock that returns values from a readings list.

    Each dict in readings represents one measurement cycle (3 get_state calls,
    one per entity). The dict is consumed after all 3 entities have been read.

    Keys: "l1", "l2", "l3" → matched by entity_id substring.
    """
    it = iter(readings)
    state = {"current": next(it, {"l1": "0", "l2": "0", "l3": "0"}), "count": 0}

    async def fake_get_state(entity_id):
        if "l1" in entity_id:
            val = state["current"]["l1"]
        elif "l2" in entity_id:
            val = state["current"]["l2"]
        else:
            val = state["current"]["l3"]
        state["count"] += 1
        if state["count"] >= 3:
            state["current"] = next(it, {"l1": "0", "l2": "0", "l3": "0"})
            state["count"] = 0
        return val

    return AsyncMock(side_effect=fake_get_state)


@pytest.fixture
def hass_mock():
    mock = Mock()
    mock.fire_event = Mock()
    mock.get_state = AsyncMock(return_value="500")
    mock.call_service = AsyncMock()
    return mock


@pytest.fixture
def evse_mock():
    mock = AsyncMock()
    mock.is_car_connected = AsyncMock(return_value=True)
    mock.start_charge_with_power = AsyncMock()
    mock.stop_charging = AsyncMock()
    return mock


@pytest.fixture
def log_mock():
    return Mock()


@pytest.fixture
def grid_entities():
    return [
        "sensor.grid_cons_l1",
        "sensor.grid_cons_l2",
        "sensor.grid_cons_l3",
    ]


@pytest.fixture
def detector(hass_mock, evse_mock, log_mock, grid_entities):
    return ChargerPhaseDetector(
        hass=hass_mock,
        evse_client=evse_mock,
        log=log_mock,
        grid_entities=grid_entities,
        charge_power_w=1380,
    )


class TestPreconditions:
    @pytest.mark.asyncio
    async def test_no_car_connected(self, detector, evse_mock):
        """Detection fails if no car is connected."""
        evse_mock.is_car_connected.return_value = False

        result = await detector.run()

        assert result["success"] is False
        assert "No car connected" in result["error"]

    @pytest.mark.asyncio
    async def test_wrong_entity_count(self, hass_mock, evse_mock, log_mock):
        """Detection fails if not exactly 3 grid entities."""
        detector = ChargerPhaseDetector(
            hass=hass_mock,
            evse_client=evse_mock,
            log=log_mock,
            grid_entities=["sensor.l1"],
            charge_power_w=1380,
        )

        result = await detector.run()

        assert result["success"] is False
        assert "Expected 3" in result["error"]


class TestSinglePhaseDetection:
    @pytest.mark.asyncio
    async def test_charger_on_l1(self, detector, hass_mock):
        """Detects charger on L1 when only L1 shows significant delta."""
        hass_mock.get_state = make_grid_state_mock(
            [
                # Baseline (instant snapshot)
                {"l1": "500", "l2": "300", "l3": "200"},
                # Charge test: L1 jumps, detected on first poll
                {"l1": "1900", "l2": "320", "l3": "195"},
                # Discharge test: L1 drops, detected on first poll
                {"l1": "-860", "l2": "290", "l3": "210"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == 1
        assert result["detected_at"] is not None

    @pytest.mark.asyncio
    async def test_charger_on_l3(self, detector, hass_mock):
        """Detects charger on L3 (unidirectional, no discharge test)."""
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = make_grid_state_mock(
            [
                # Baseline
                {"l1": "500", "l2": "300", "l3": "200"},
                # Charge test: L3 jumps
                {"l1": "520", "l2": "310", "l3": "1600"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == 3

    @pytest.mark.asyncio
    async def test_ramp_up_detected_after_multiple_polls(self, detector, hass_mock):
        """Charger ramps up slowly — result found after a few polls."""
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = make_grid_state_mock(
            [
                # Baseline
                {"l1": "500", "l2": "300", "l3": "200"},
                # Poll 1: charger ramping up, not yet clear
                {"l1": "600", "l2": "310", "l3": "205"},
                # Poll 2: still ramping
                {"l1": "800", "l2": "305", "l3": "195"},
                # Poll 3: clear result
                {"l1": "1900", "l2": "310", "l3": "200"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == 1


class TestThreePhaseDetection:
    @pytest.mark.asyncio
    async def test_three_phase_charger(self, detector, hass_mock):
        """Detects 3-phase charger when all phases show ~460W delta."""
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = make_grid_state_mock(
            [
                # Baseline
                {"l1": "500", "l2": "300", "l3": "200"},
                # Charge test: all phases jump by ~460W (1380/3)
                {"l1": "960", "l2": "760", "l3": "660"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == [1, 2, 3]


class TestFailureCases:
    @pytest.mark.asyncio
    async def test_no_significant_delta(self, detector, hass_mock):
        """Detection fails when no phase reaches 50% threshold."""
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        # All readings are the same — no delta
        hass_mock.get_state = AsyncMock(return_value="500")

        result = await detector.run()

        assert result["success"] is False
        assert "timed out" in result["error"]

    @pytest.mark.asyncio
    async def test_inconsistent_charge_discharge(self, detector, hass_mock):
        """Detection fails when charge and discharge point to different phases."""
        hass_mock.get_state = make_grid_state_mock(
            [
                # Baseline
                {"l1": "500", "l2": "300", "l3": "200"},
                # Charge test: L1 jumps
                {"l1": "1900", "l2": "310", "l3": "195"},
                # Discharge test: L2 drops (inconsistent!)
                {"l1": "510", "l2": "-1100", "l3": "210"},
            ]
        )

        result = await detector.run()

        assert result["success"] is False
        assert (
            "inconsistent" in result["error"].lower() or "points to" in result["error"]
        )

    @pytest.mark.asyncio
    async def test_grid_entity_unavailable(self, detector, hass_mock):
        """Detection fails if a grid entity returns unavailable."""
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = AsyncMock(return_value="unavailable")

        result = await detector.run()

        assert result["success"] is False
        assert "Could not read" in result["error"]


class TestChargerSafety:
    @pytest.mark.asyncio
    async def test_charger_stopped_on_error(self, detector, hass_mock, evse_mock):
        """Charger is stopped if an error occurs during detection."""
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        # First call returns charge_mode, subsequent calls raise
        call_count = 0

        async def get_state_with_error(entity_id):
            nonlocal call_count
            call_count += 1
            if call_count <= 1:
                return "Automatic"  # charge_mode read succeeds
            raise Exception("HA down")

        hass_mock.get_state = AsyncMock(side_effect=get_state_with_error)

        result = await detector.run()

        assert result["success"] is False

    @pytest.mark.asyncio
    async def test_charger_stopped_after_charge_test(
        self, detector, hass_mock, evse_mock
    ):
        """Charger is stopped after each test step."""
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = AsyncMock(return_value="500")

        await detector.run()

        # stop_charging called at least once (after charge test)
        evse_mock.stop_charging.assert_called()


class TestProgressEvents:
    @pytest.mark.asyncio
    async def test_progress_events_fired(self, detector, hass_mock):
        """Progress events are fired for each step."""
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = AsyncMock(return_value="500")

        await detector.run()

        progress_calls = [
            call
            for call in hass_mock.fire_event.call_args_list
            if call.args[0] == "charger_phase_detection.progress"
        ]
        steps = [call.kwargs["step"] for call in progress_calls]
        assert "baseline" in steps
        assert "charge_test" in steps


class TestSingleFlight:
    """A detection pauses the charge mode and restores it afterwards. A second,
    concurrent run would read "Stop" as the mode to restore -- leaving a charger
    that does nothing -- and both runs would measure each other's power."""

    @pytest.mark.asyncio
    async def test_second_run_is_refused_while_one_is_running(
        self, detector, hass_mock
    ):
        ChargerPhaseDetector._is_running = True

        result = await detector.run()

        assert result["success"] is False
        assert "already running" in result["error"]
        # Nothing was touched: no charge mode change, no charger commands.
        hass_mock.call_service.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_flag_is_cleared_after_a_successful_run(self, detector, hass_mock):
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "500", "l2": "300", "l3": "200"},
                {"l1": "1900", "l2": "320", "l3": "195"},
                {"l1": "-860", "l2": "290", "l3": "210"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        assert ChargerPhaseDetector._is_running is False

    @pytest.mark.asyncio
    async def test_flag_is_cleared_when_the_run_raises(self, detector, evse_mock):
        evse_mock.set_active = AsyncMock(side_effect=RuntimeError("boom"))

        result = await detector.run()

        assert result["success"] is False
        assert ChargerPhaseDetector._is_running is False

    @pytest.mark.asyncio
    async def test_flag_is_not_claimed_when_preconditions_fail(
        self, detector, evse_mock
    ):
        """A refused run must not block the next attempt."""
        evse_mock.is_car_connected.return_value = False

        await detector.run()

        assert ChargerPhaseDetector._is_running is False


class TestDetectionPower:
    """The detector commands the charger outside the fuse guard, so the test
    power is bounded the way the guard bounds a charger it cannot see the
    house for: at most 70 % of one phase."""

    def test_one_phase_of_25_a_bounds_a_7400_w_charger(self):
        assert detection_power_w(7400, 25) == 4025

    def test_one_phase_of_25_a_bounds_a_4800_w_charger(self):
        assert detection_power_w(4800, 25) == 4025

    def test_a_maximum_under_the_bound_is_kept(self):
        assert detection_power_w(4800, 35) == 4800

    @pytest.mark.parametrize("capacity", [0, None])
    def test_without_a_known_capacity_the_maximum_counts(self, capacity):
        assert detection_power_w(7400, capacity) == 7400

    @pytest.mark.asyncio
    async def test_the_detector_commands_its_power_in_both_directions(
        self, hass_mock, evse_mock, log_mock, grid_entities
    ):
        c.CHARGER_MAX_DISCHARGE_POWER = 7400
        detector = ChargerPhaseDetector(
            hass=hass_mock,
            evse_client=evse_mock,
            log=log_mock,
            grid_entities=grid_entities,
            charge_power_w=4025,
        )
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "500", "l2": "300", "l3": "200"},
                {"l1": "4500", "l2": "320", "l3": "195"},
                {"l1": "-3400", "l2": "290", "l3": "210"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        commanded = [
            call.kwargs["charge_power"]
            for call in evse_mock.start_charge_with_power.await_args_list
        ]
        assert commanded == [4025, -4025]


class TestDischargePower:
    """The discharge test never exceeds the configured maximum discharge power,
    and its thresholds follow the power it actually discharges at."""

    @pytest.fixture
    def detector_4025(self, hass_mock, evse_mock, log_mock, grid_entities):
        return ChargerPhaseDetector(
            hass=hass_mock,
            evse_client=evse_mock,
            log=log_mock,
            grid_entities=grid_entities,
            charge_power_w=4025,
        )

    @pytest.mark.asyncio
    async def test_a_lower_discharge_maximum_bounds_the_discharge_test(
        self, detector_4025, hass_mock, evse_mock
    ):
        c.CHARGER_MAX_DISCHARGE_POWER = 1380
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "500", "l2": "300", "l3": "200"},
                {"l1": "4500", "l2": "320", "l3": "195"},
                # 1300 W less on L1: clear for 1380 W, not for 4025 W.
                {"l1": "-800", "l2": "290", "l3": "210"},
            ]
        )

        result = await detector_4025.run()

        commanded = [
            call.kwargs["charge_power"]
            for call in evse_mock.start_charge_with_power.await_args_list
        ]
        assert commanded == [4025, -1380]
        assert result["success"] is True
        assert result["connected_to_phase"] == 1

    @pytest.mark.asyncio
    async def test_a_three_phase_discharge_is_judged_by_its_own_power(
        self, detector_4025, hass_mock
    ):
        c.CHARGER_MAX_DISCHARGE_POWER = 1380
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "500", "l2": "300", "l3": "200"},
                # About 1340 W more on each phase for the 4025 W charge test.
                {"l1": "1842", "l2": "1642", "l3": "1542"},
                # 460 W less on each phase for the 1380 W discharge test.
                {"l1": "40", "l2": "-160", "l3": "-260"},
            ]
        )

        result = await detector_4025.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == [1, 2, 3]
