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
    ChargerPhaseDetector._cancelled_id = None
    yield
    ChargerPhaseDetector._is_running = False
    ChargerPhaseDetector._running_id = None
    ChargerPhaseDetector._cancelled_id = None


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


def make_grid_state_mock(
    readings: list[dict], units: dict | None = None, mode: str = "Automatic"
) -> Mock:
    """Create a get_state mock that returns values from a readings list.

    Each dict in readings is one measurement cycle: "l1".."l3" the grid
    consumption per phase, "p1".."p3" the production (absent: "0"), as a
    meter reports them: both 0 or more. A cycle ends after its six value
    reads. Reads of the unit (``attribute=``) return ``units`` per entity,
    "W" by default, and the charge mode reads ``mode``; neither counts.
    """
    empty = {"l1": "0", "l2": "0", "l3": "0"}
    it = iter(readings)
    state = {"current": next(it, empty), "count": 0}
    units = units or {}

    async def fake_get_state(entity_id, attribute=None):
        if attribute == "unit_of_measurement":
            return units.get(entity_id, "W")
        if entity_id == "input_select.charge_mode":
            return mode
        kind = "p" if "_prod_" in entity_id else "l"
        val = state["current"].get(f"{kind}{entity_id[-1]}", "0")
        state["count"] += 1
        if state["count"] >= 6:
            state["current"] = next(it, empty)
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
    mock.is_active = False
    return mock


@pytest.fixture
def log_mock():
    return Mock()


@pytest.fixture
def consumption_entities():
    return [
        "sensor.grid_cons_l1",
        "sensor.grid_cons_l2",
        "sensor.grid_cons_l3",
    ]


@pytest.fixture
def production_entities():
    return [
        "sensor.grid_prod_l1",
        "sensor.grid_prod_l2",
        "sensor.grid_prod_l3",
    ]


@pytest.fixture
def make_detector(
    hass_mock, evse_mock, log_mock, consumption_entities, production_entities
):
    def make(charge_power_w=1380):
        return ChargerPhaseDetector(
            hass=hass_mock,
            evse_client=evse_mock,
            log=log_mock,
            consumption_entities=consumption_entities,
            production_entities=production_entities,
            charge_power_w=charge_power_w,
        )

    return make


@pytest.fixture
def detector(make_detector):
    return make_detector()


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
            consumption_entities=["sensor.l1"],
            production_entities=["sensor.p1"],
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
                {"l1": "0", "p1": "860", "l2": "290", "l3": "210"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == 1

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
                {"l1": "510", "l2": "0", "p2": "1100", "l3": "210"},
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
        assert "Could not read the grid power sensors" in result["error"]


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
                {"l1": "0", "p1": "860", "l2": "290", "l3": "210"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["charge_test_only"] is False
        assert ChargerPhaseDetector._is_running is False

    @pytest.mark.asyncio
    async def test_flag_is_cleared_when_the_run_raises(self, detector, evse_mock):
        evse_mock.set_active = AsyncMock(side_effect=RuntimeError("boom"))

        result = await detector.run()

        assert result["success"] is False
        assert ChargerPhaseDetector._is_running is False

    @pytest.mark.asyncio
    async def test_flag_is_released_when_preconditions_fail(self, detector, evse_mock):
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
        self, make_detector, hass_mock, evse_mock
    ):
        c.CHARGER_MAX_DISCHARGE_POWER = 7400
        detector = make_detector(4025)
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "500", "l2": "300", "l3": "200"},
                {"l1": "4500", "l2": "320", "l3": "195"},
                {"l1": "0", "p1": "3400", "l2": "290", "l3": "210"},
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
    def detector_4025(self, make_detector):
        return make_detector(4025)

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
                {"l1": "0", "p1": "800", "l2": "290", "l3": "210"},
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
                {"l1": "40", "l2": "0", "p2": "160", "l3": "0", "p3": "260"},
            ]
        )

        result = await detector_4025.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == [1, 2, 3]


class TestNetPowerInTheTestsDirection:
    """The detection reads the net power per phase (consumption minus
    production, in W) and counts a change only in the direction of the test:
    up while charging, down while discharging."""

    @pytest.mark.asyncio
    async def test_the_charge_test_still_on_the_meter_does_not_confirm_a_discharge(
        self, detector, hass_mock
    ):
        """A meter updates every few seconds and a charger takes time to turn
        around, so the discharge test can read the charge test for a while.
        A charger that never discharges must not pass the check."""
        charging = {"l1": "1900", "l2": "320", "l3": "195"}
        hass_mock.get_state = make_grid_state_mock(
            [{"l1": "500", "l2": "300", "l3": "200"}] + [charging] * 60
        )

        result = await detector.run()

        assert result["success"] is False
        assert "Discharge test timed out" in result["error"]

    @pytest.mark.asyncio
    async def test_a_discharge_shows_on_the_production_sensor(
        self, detector, hass_mock
    ):
        """Discharging 1380 W against 300 W of house: consumption drops to 0
        (300 W less), production rises to 1080 W."""
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "300", "l2": "300", "l3": "200"},
                {"l1": "1680", "l2": "310", "l3": "195"},
                {"l1": "0", "p1": "1080", "l2": "290", "l3": "210"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == 1

    @pytest.mark.asyncio
    async def test_sensors_in_kw_are_read_in_w(
        self, detector, hass_mock, consumption_entities, production_entities
    ):
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "0.5", "l2": "0.3", "l3": "0.2"},
                {"l1": "1.9", "l2": "0.32", "l3": "0.195"},
                {"l1": "0", "p1": "0.86", "l2": "0.29", "l3": "0.21"},
            ],
            units={e: "kW" for e in consumption_entities + production_entities},
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == 1

    @pytest.mark.asyncio
    async def test_an_unknown_unit_is_read_as_w_with_a_warning(
        self, detector, hass_mock, log_mock, consumption_entities
    ):
        """A sensor without a known unit is read as W, and the log says so
        once per sensor, so a user can spot a misconfigured sensor."""
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "500", "l2": "300", "l3": "200"},
                {"l1": "1900", "l2": "320", "l3": "195"},
                {"l1": "0", "p1": "860", "l2": "290", "l3": "210"},
            ],
            units={consumption_entities[0]: None},
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == 1
        warnings = [
            call.args[0]
            for call in log_mock.call_args_list
            if "assuming W" in call.args[0]
        ]
        assert warnings == [
            f"Grid entity {consumption_entities[0]} reports unit 'None', assuming W."
        ]

    @pytest.mark.asyncio
    async def test_a_three_phase_charger_must_lower_every_phase_when_discharging(
        self, detector, hass_mock
    ):
        """The charge test rises on all phases; a discharge test that lowers
        only L1 while L2 and L3 rise does not confirm a 3-phase charger."""
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "500", "l2": "300", "l3": "200"},
                {"l1": "960", "l2": "760", "l3": "660"},
                {"l1": "0", "p1": "200", "l2": "600", "l3": "500"},
            ]
        )

        result = await detector.run()

        assert result["success"] is False
        assert "inconsistent" in result["error"].lower()

    @pytest.mark.asyncio
    async def test_a_kettle_on_another_phase_does_not_pass_for_the_discharge(
        self, detector, hass_mock
    ):
        """During the discharge test on L1 a kettle switches on on L2: L2
        rises more than L1 drops. The drop counts, not the largest change."""
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "500", "l2": "300", "l3": "200"},
                {"l1": "1900", "l2": "320", "l3": "195"},
                {"l1": "0", "p1": "360", "l2": "2300", "l3": "210"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == 1

    @pytest.mark.asyncio
    async def test_a_load_switching_off_elsewhere_does_not_pass_for_the_charge(
        self, detector, hass_mock
    ):
        """During the charge test on L3 a heater on L1 switches off: L1 drops
        more than L3 rises. The rise counts, not the largest change."""
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "2300", "l2": "300", "l3": "200"},
                {"l1": "300", "l2": "310", "l3": "1600"},
            ]
        )

        result = await detector.run()

        assert result["success"] is True
        assert result["connected_to_phase"] == 3

    @pytest.mark.asyncio
    async def test_production_sensors_are_required(
        self, hass_mock, evse_mock, log_mock, consumption_entities
    ):
        detector = ChargerPhaseDetector(
            hass=hass_mock,
            evse_client=evse_mock,
            log=log_mock,
            consumption_entities=consumption_entities,
            production_entities=["sensor.grid_prod_l1"],
            charge_power_w=1380,
        )

        result = await detector.run()

        assert result["success"] is False
        assert "production" in result["error"]


THREE_PHASE_SWING = [
    {"l1": "500", "l2": "300", "l3": "200"},
    # Solar on three phases drops away as the test starts: all three rise.
    {"l1": "1000", "l2": "800", "l3": "700"},
]


class TestTheChargersNumberOfPhases:
    """A symmetric swing of three-phase solar during the test made a
    single-phase charger look three-phase; the fuse guard then allowed three
    times the tightest phase's room, all of it on one phase."""

    @pytest.mark.asyncio
    async def test_a_three_phase_result_for_a_single_phase_charger_is_refused(
        self, detector, hass_mock, evse_mock
    ):
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        evse_mock.PHASES = 1
        hass_mock.get_state = make_grid_state_mock(THREE_PHASE_SWING)

        result = await detector.run()

        assert result["success"] is False
        assert result["connected_to_phase"] is None
        assert "found 3 phases, but this charger uses 1" in result["error"]

    @pytest.mark.asyncio
    async def test_a_driver_that_does_not_say_is_not_checked(
        self, detector, hass_mock, evse_mock
    ):
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        evse_mock.PHASES = None
        hass_mock.get_state = make_grid_state_mock(THREE_PHASE_SWING)

        result = await detector.run()

        assert result["connected_to_phase"] == [1, 2, 3]

    @pytest.mark.asyncio
    async def test_a_single_phase_result_for_a_single_phase_charger_stands(
        self, detector, hass_mock, evse_mock
    ):
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        evse_mock.PHASES = 1
        hass_mock.get_state = make_grid_state_mock(
            [{"l1": "500", "l2": "300", "l3": "200"}, {"l1": "1900"}]
        )

        result = await detector.run()

        assert result["connected_to_phase"] == 1

    def test_the_quasar_says_it_is_single_phase(self):
        from apps.v2g_liberty.chargers.evtec_bidipro import EVtecBiDiProClient
        from apps.v2g_liberty.chargers.wallbox_quasar_1 import WallboxQuasar1Client

        assert WallboxQuasar1Client.PHASES == 1
        assert EVtecBiDiProClient.PHASES is None


class TestRestBeforeTheBaseline:
    """Taken 5 s after Stop while the car still (dis)charged, the baseline
    hid the test's own change: a timeout that blamed the car or the charger,
    again on a retry."""

    @staticmethod
    def _charger_reports(monkeypatch, evse_mock, powers: dict):
        """The power the charger reports, changed at the given poll numbers."""
        polls = []

        async def sleep(seconds):
            polls.append(seconds)
            if len(polls) in powers:
                evse_mock.reported_charge_power = powers[len(polls)]

        monkeypatch.setattr(charger_phase_detector.asyncio, "sleep", sleep)

    @pytest.fixture
    def one_phase(self, hass_mock):
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = make_grid_state_mock(
            [{"l1": "500", "l2": "300", "l3": "200"}, {"l1": "1900"}]
        )

    @pytest.mark.asyncio
    async def test_the_meter_gets_its_settle_time_after_the_charger_reports_0_w(
        self, detector, evse_mock, log_mock, monkeypatch, one_phase
    ):
        evse_mock.reported_charge_power = 3000
        self._charger_reports(monkeypatch, evse_mock, {3: 0})

        result = await detector.run()

        assert result["connected_to_phase"] == 1
        messages = [call.args[0] for call in log_mock.call_args_list]
        assert "Charger and meter at rest after 13 s." in messages

    @pytest.mark.asyncio
    async def test_power_that_comes_back_starts_the_settle_time_again(
        self, detector, evse_mock, log_mock, monkeypatch, one_phase
    ):
        evse_mock.reported_charge_power = 0
        self._charger_reports(monkeypatch, evse_mock, {5: 2000, 7: 0})

        await detector.run()

        messages = [call.args[0] for call in log_mock.call_args_list]
        assert "Charger and meter at rest after 17 s." in messages

    @pytest.mark.asyncio
    async def test_a_charger_that_keeps_its_power_is_waited_for_a_minute_at_most(
        self, detector, evse_mock, log_mock, one_phase
    ):
        evse_mock.reported_charge_power = 1500

        result = await detector.run()

        assert result["connected_to_phase"] == 1
        warnings = [
            call.args[0]
            for call in log_mock.call_args_list
            if call.kwargs.get("level") == "WARNING"
        ]
        assert any("not seen at rest after 60 s" in w for w in warnings)


class TestTheStopReachesTheDriverFirst:
    """main_app makes the driver inactive when the Stop reaches it, after the
    service call. Activated before that, the detector was undone by it, and
    the charger refused the test's power."""

    @pytest.mark.asyncio
    async def test_the_driver_is_activated_only_once_the_stop_made_it_inactive(
        self, detector, hass_mock, evse_mock, monkeypatch
    ):
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = make_grid_state_mock(
            [{"l1": "500", "l2": "300", "l3": "200"}, {"l1": "1900"}]
        )
        evse_mock.is_active = True
        polls = []

        async def sleep(seconds):
            polls.append(seconds)
            if len(polls) == 2:
                evse_mock.is_active = False  # main_app's late set_inactive

        monkeypatch.setattr(charger_phase_detector.asyncio, "sleep", sleep)
        active_when_activated = []
        evse_mock.set_active = AsyncMock(
            side_effect=lambda: active_when_activated.append(evse_mock.is_active)
        )

        result = await detector.run()

        assert result["connected_to_phase"] == 1
        assert active_when_activated == [False]

    @pytest.mark.asyncio
    async def test_a_driver_that_stays_active_is_waited_for_10_s_at_most(
        self, detector, hass_mock, evse_mock, log_mock
    ):
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = make_grid_state_mock(
            [{"l1": "500", "l2": "300", "l3": "200"}, {"l1": "1900"}]
        )
        evse_mock.is_active = True

        result = await detector.run()

        assert result["connected_to_phase"] == 1
        warnings = [
            call.args[0]
            for call in log_mock.call_args_list
            if call.kwargs.get("level") == "WARNING"
        ]
        assert any("not made inactive 10 s after Stop" in w for w in warnings)

    @pytest.mark.asyncio
    async def test_from_stop_nothing_is_waited_for(
        self, detector, hass_mock, evse_mock, log_mock
    ):
        """The mode does not change, so no set_inactive is on its way."""
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        hass_mock.get_state = make_grid_state_mock(
            [{"l1": "500", "l2": "300", "l3": "200"}, {"l1": "1900"}], mode="Stop"
        )
        evse_mock.is_active = True

        result = await detector.run()

        assert result["connected_to_phase"] == 1
        messages = [call.args[0] for call in log_mock.call_args_list]
        assert not any("not made inactive" in m for m in messages)


class TestTheCarsSoc:
    @pytest.mark.asyncio
    async def test_an_almost_full_car_is_refused_before_the_test_power(
        self, detector, hass_mock, evse_mock
    ):
        evse_mock.get_car_soc = AsyncMock(return_value=98)
        hass_mock.get_state = make_grid_state_mock([])

        result = await detector.run()

        assert result["success"] is False
        assert "almost full (98 %)" in result["error"]
        evse_mock.start_charge_with_power.assert_not_awaited()
        # The mode is back.
        assert hass_mock.call_service.await_args.kwargs["option"] == "Automatic"

    @pytest.mark.asyncio
    async def test_the_soc_is_read_after_the_stop(self, detector, hass_mock, evse_mock):
        """With nothing cached the Quasar reads the SoC by charging briefly:
        not while Automatic is still on."""
        stopped_when_read = []
        evse_mock.get_car_soc = AsyncMock(
            side_effect=lambda: (
                stopped_when_read.append(hass_mock.call_service.await_count) or 98
            )
        )

        await detector.run()

        assert stopped_when_read == [1]

    @pytest.mark.asyncio
    async def test_at_the_minimum_soc_the_charge_test_decides(
        self, detector, hass_mock, evse_mock, log_mock
    ):
        """The driver would discharge at 0 W, and the user was told to check
        the car and the charger."""
        evse_mock.get_car_soc = AsyncMock(return_value=c.CAR_MIN_SOC_IN_PERCENT)
        hass_mock.get_state = make_grid_state_mock(
            [{"l1": "500", "l2": "300", "l3": "200"}, {"l1": "1900"}]
        )

        result = await detector.run()

        assert result["connected_to_phase"] == 1
        powers = [
            call.kwargs["charge_power"]
            for call in evse_mock.start_charge_with_power.await_args_list
        ]
        assert powers == [1380]
        messages = [call.args[0] for call in log_mock.call_args_list]
        assert any("rests on the charge test only" in m for m in messages)
        assert result["charge_test_only"] is True

    @pytest.mark.asyncio
    async def test_a_test_that_timed_out_names_the_soc_and_what_can_hide_it(
        self, detector, hass_mock, evse_mock
    ):
        c.CHARGER_MAX_DISCHARGE_POWER = 0
        evse_mock.get_car_soc = AsyncMock(return_value=79)
        hass_mock.get_state = AsyncMock(return_value="500")

        result = await detector.run()

        assert "The car was at 79 %." in result["error"]
        assert "own charge limit" in result["error"]
        assert "home battery" in result["error"]
        assert "choose the phase by hand" in result["error"]


class TestCancel:
    """Closing the dialog, going back or saving another choice cancels a
    running detection: it ran on and stored a phase nobody saved."""

    @pytest.mark.asyncio
    async def test_a_cancel_during_the_charge_test_stops_and_restores(
        self, detector, hass_mock, evse_mock, monkeypatch
    ):
        hass_mock.get_state = make_grid_state_mock(
            [{"l1": "500", "l2": "300", "l3": "200"}]
        )

        async def sleep(seconds):
            if evse_mock.start_charge_with_power.await_count:
                assert ChargerPhaseDetector.request_cancel() is True

        monkeypatch.setattr(charger_phase_detector.asyncio, "sleep", sleep)

        result = await detector.run()

        assert result["success"] is False
        assert result["error"] == "Detection cancelled."
        assert evse_mock.start_charge_with_power.await_count == 1
        evse_mock.stop_charging.assert_awaited()
        assert hass_mock.call_service.await_args.kwargs["option"] == "Automatic"
        assert ChargerPhaseDetector._is_running is False
        assert ChargerPhaseDetector._running_id is None

    @pytest.mark.asyncio
    async def test_a_cancel_with_nothing_running_does_not_stop_the_next_run(
        self, detector, hass_mock
    ):
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "500", "l2": "300", "l3": "200"},
                {"l1": "1900", "l2": "320", "l3": "195"},
                {"l1": "0", "p1": "860", "l2": "290", "l3": "210"},
            ]
        )

        assert ChargerPhaseDetector.request_cancel() is False
        result = await detector.run()

        assert result["success"] is True

    @pytest.mark.asyncio
    async def test_a_cancel_that_overtakes_the_start_still_counts(
        self, hass_mock, evse_mock, consumption_entities, production_entities
    ):
        """Closed right after Start, the dialog's cancel can arrive before
        the run is claimed: the detection then ran on with nobody watching."""
        assert ChargerPhaseDetector.request_cancel("run-1") is False
        detector = ChargerPhaseDetector(
            hass=hass_mock,
            evse_client=evse_mock,
            log=Mock(),
            consumption_entities=consumption_entities,
            production_entities=production_entities,
            charge_power_w=1380,
            run_id="run-1",
        )

        result = await detector.run()

        assert result["error"] == "Detection cancelled."
        hass_mock.call_service.assert_not_awaited()
        assert ChargerPhaseDetector._is_running is False

    @pytest.mark.asyncio
    async def test_a_cancel_for_an_earlier_run_does_not_stop_this_one(
        self, hass_mock, evse_mock, consumption_entities, production_entities
    ):
        hass_mock.get_state = make_grid_state_mock(
            [
                {"l1": "500", "l2": "300", "l3": "200"},
                {"l1": "1900", "l2": "320", "l3": "195"},
                {"l1": "0", "p1": "860", "l2": "290", "l3": "210"},
            ]
        )
        ChargerPhaseDetector.request_cancel("run-1")
        detector = ChargerPhaseDetector(
            hass=hass_mock,
            evse_client=evse_mock,
            log=Mock(),
            consumption_entities=consumption_entities,
            production_entities=production_entities,
            charge_power_w=1380,
            run_id="run-2",
        )

        result = await detector.run()

        assert result["success"] is True

    @pytest.mark.asyncio
    async def test_a_cancel_during_the_preconditions_leaves_the_mode_alone(
        self, detector, hass_mock, evse_mock
    ):
        async def connected():
            ChargerPhaseDetector.request_cancel()
            return True

        evse_mock.is_car_connected = AsyncMock(side_effect=connected)

        result = await detector.run()

        assert result["error"] == "Detection cancelled."
        hass_mock.call_service.assert_not_awaited()
