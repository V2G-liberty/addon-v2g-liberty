"""Unit tests for DataMonitor DB write logic and app_state tracking (T12).

Tests cover:
- _derive_app_state: priority-based state derivation
- _update_app_state: duration tracking on state changes
- _conclude_app_state: winner selection and reset
- _pick_winning_state: priority + duration logic
- _write_interval_to_db: correct row written to DB
"""

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from appdaemon.plugins.hass.hassapi import Hass

from apps.v2g_liberty import constants as c
from apps.v2g_liberty.data_monitor import DataMonitor
from apps.v2g_liberty.event_bus import EventBus
from apps.v2g_liberty.grid_connection.power_tracker import PowerTracker

# pylint: disable=C0116,W0621
# Pylint disabled for:
# C0116 - No docstring needed for pytest test functions
# W0621 - Fixture args shadow names (acceptable in pytest)

TEST_TZ = timezone(timedelta(hours=1))
TEST_NOW = datetime(2026, 2, 22, 12, 0, 0, tzinfo=TEST_TZ)


@pytest.fixture(autouse=True)
def _set_constants():
    """Set runtime constants that are normally initialised by V2GLibertyGlobals."""
    c.EVENT_RESOLUTION = timedelta(minutes=c.FM_EVENT_RESOLUTION_IN_MINUTES)
    c.TZ = TEST_TZ
    # Deterministic defaults for the residential-load attribution; tests that
    # exercise phases/PV/charger override these explicitly.
    c.GRID_PHASES = 3
    c.SOLAR_PANELS = []
    c.CHARGER_CONNECTED_TO_PHASE = None
    c.METER_CONSUMPTION_REGISTERS = []
    c.METER_PRODUCTION_REGISTERS = []
    # No home location: the sun's elevation comes from sun.sun.
    c.HA_LATITUDE = None
    c.HA_LONGITUDE = None


@pytest.fixture
def hass():
    mock_hass = AsyncMock(spec=Hass)
    mock_hass.log = MagicMock()
    mock_hass.get_state = AsyncMock(return_value="Automatic")
    mock_hass.listen_state = AsyncMock()
    mock_hass.run_every = AsyncMock()
    mock_hass.call_service = AsyncMock()
    mock_hass.cancel_listen_state = AsyncMock()
    return mock_hass


@pytest.fixture
def event_bus():
    eb = MagicMock(spec=EventBus)
    eb.add_event_listener = MagicMock()
    return eb


@pytest.fixture
def evse_client():
    mock_evse = MagicMock()
    mock_evse.ERROR_STATES = [8, 9, 10]
    mock_evse.DISCONNECTED_STATES = [0, 1]
    mock_evse.is_available_for_automated_charging = MagicMock(return_value=True)
    return mock_evse


@pytest.fixture
def data_store():
    mock_store = MagicMock()
    mock_store.insert_interval = MagicMock()
    return mock_store


@pytest.fixture
def monitor(hass, event_bus, evse_client, data_store):
    """Create a DataMonitor with mocked dependencies, pre-initialised."""
    dm = DataMonitor(hass, event_bus)
    dm.evse_client_app = evse_client
    dm.data_store = data_store
    # Set up initial state as initialize() would
    dm._current_charger_state = None
    dm._current_charge_mode = "Automatic"
    dm._current_app_state = "automatic"
    dm._current_app_state_since = TEST_NOW
    dm._app_state_durations = {}
    dm.connected_car_soc = 60
    return dm


# =====================================================================
# _derive_app_state tests
# =====================================================================


class TestDeriveAppState:
    def test_error_state_highest_priority(self, monitor, evse_client):
        monitor._current_charger_state = 8  # In ERROR_STATES
        assert monitor._derive_app_state() == "error"

    def test_not_connected_state(self, monitor, evse_client):
        monitor._current_charger_state = 0  # In DISCONNECTED_STATES
        assert monitor._derive_app_state() == "not_connected"

    def test_max_boost_when_soc_below_minimum(self, monitor):
        monitor._current_charger_state = 5  # Connected, no error
        monitor.connected_car_soc = 10  # Below CAR_MIN_SOC_IN_PERCENT (20)
        assert monitor._derive_app_state() == "max_boost"

    def test_automatic_mode(self, monitor):
        monitor._current_charger_state = 5
        monitor._current_charge_mode = "Automatic"
        monitor.connected_car_soc = 60
        assert monitor._derive_app_state() == "automatic"

    def test_stop_mode_maps_to_pause(self, monitor):
        monitor._current_charger_state = 5
        monitor._current_charge_mode = "Stop"
        monitor.connected_car_soc = 60
        assert monitor._derive_app_state() == "pause"

    def test_max_boost_now_maps_to_charge(self, monitor):
        monitor._current_charger_state = 5
        monitor._current_charge_mode = "Max boost now"
        monitor.connected_car_soc = 60
        assert monitor._derive_app_state() == "charge"

    def test_max_discharge_now_maps_to_discharge(self, monitor):
        monitor._current_charger_state = 5
        monitor._current_charge_mode = "Max discharge now"
        monitor.connected_car_soc = 60
        assert monitor._derive_app_state() == "discharge"

    def test_unknown_charge_mode_returns_unknown(self, monitor):
        monitor._current_charger_state = 5
        monitor._current_charge_mode = "SomeInvalidMode"
        monitor.connected_car_soc = 60
        assert monitor._derive_app_state() == "unknown"

    def test_error_beats_not_connected(self, monitor):
        """Error has higher priority than not_connected."""
        monitor._current_charger_state = 8  # In both ERROR and tested
        monitor.evse_client_app.DISCONNECTED_STATES = [0, 1, 8]
        assert monitor._derive_app_state() == "error"

    def test_not_connected_beats_max_boost(self, monitor):
        """Not connected has higher priority than max_boost."""
        monitor._current_charger_state = 0  # DISCONNECTED
        monitor.connected_car_soc = 10  # Below minimum
        assert monitor._derive_app_state() == "not_connected"

    def test_max_boost_beats_charge_mode(self, monitor):
        """max_boost has higher priority than charge_mode-based states."""
        monitor._current_charger_state = 5
        monitor._current_charge_mode = "Stop"
        monitor.connected_car_soc = 10  # Below minimum
        assert monitor._derive_app_state() == "max_boost"

    def test_no_evse_client_skips_error_check(self, monitor):
        """When evse_client_app is None, error/disconnected checks are skipped."""
        monitor.evse_client_app = None
        monitor._current_charger_state = 8
        monitor._current_charge_mode = "Automatic"
        monitor.connected_car_soc = 60
        assert monitor._derive_app_state() == "automatic"

    def test_charger_state_none_skips_error_check(self, monitor):
        """When charger_state is None, error/disconnected checks are skipped."""
        monitor._current_charger_state = None
        monitor._current_charge_mode = "Automatic"
        monitor.connected_car_soc = 60
        assert monitor._derive_app_state() == "automatic"

    def test_soc_none_skips_max_boost(self, monitor):
        """When SoC is None, max_boost is not triggered."""
        monitor._current_charger_state = 5
        monitor.connected_car_soc = None
        monitor._current_charge_mode = "Automatic"
        assert monitor._derive_app_state() == "automatic"

    def test_soc_at_minimum_is_not_max_boost(self, monitor):
        """SoC equal to minimum should NOT trigger max_boost (only strictly below)."""
        monitor._current_charger_state = 5
        monitor.connected_car_soc = 20  # Equals CAR_MIN_SOC_IN_PERCENT
        monitor._current_charge_mode = "Automatic"
        assert monitor._derive_app_state() == "automatic"


# =====================================================================
# _update_app_state tests
# =====================================================================


class TestUpdateAppState:
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    def test_no_update_when_state_unchanged(self, mock_now, monitor):
        """If derived state equals current, no duration is recorded."""
        mock_now.return_value = TEST_NOW + timedelta(seconds=30)
        monitor._current_app_state = "automatic"
        monitor._current_charge_mode = "Automatic"
        monitor._current_charger_state = 5
        monitor.connected_car_soc = 60

        monitor._update_app_state()

        assert monitor._app_state_durations == {}
        assert monitor._current_app_state == "automatic"

    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    def test_records_duration_on_state_change(self, mock_now, monitor):
        mock_now.return_value = TEST_NOW + timedelta(seconds=120)
        monitor._current_app_state = "automatic"
        monitor._current_app_state_since = TEST_NOW
        monitor._current_charger_state = 5
        monitor._current_charge_mode = "Stop"
        monitor.connected_car_soc = 60

        monitor._update_app_state()

        assert "automatic" in monitor._app_state_durations
        assert monitor._app_state_durations["automatic"] == 120_000  # ms
        assert monitor._current_app_state == "pause"

    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    def test_accumulates_durations_for_same_state(self, mock_now, monitor):
        """If state returns to a previous state, durations accumulate."""
        # Start: automatic for 60s
        mock_now.return_value = TEST_NOW + timedelta(seconds=60)
        monitor._current_app_state = "automatic"
        monitor._current_app_state_since = TEST_NOW
        monitor._current_charger_state = 5
        monitor._current_charge_mode = "Stop"
        monitor.connected_car_soc = 60
        monitor._update_app_state()

        # Now: pause for 30s, then back to automatic
        mock_now.return_value = TEST_NOW + timedelta(seconds=90)
        monitor._current_charge_mode = "Automatic"
        monitor._update_app_state()

        # Then: automatic for 60s more, change to stop again
        mock_now.return_value = TEST_NOW + timedelta(seconds=150)
        monitor._current_charge_mode = "Stop"
        monitor._update_app_state()

        assert monitor._app_state_durations["automatic"] == 120_000  # 60s + 60s
        assert monitor._app_state_durations["pause"] == 30_000


# =====================================================================
# _pick_winning_state tests
# =====================================================================


class TestPickWinningState:
    def test_empty_durations_returns_unknown(self, monitor):
        monitor._app_state_durations = {}
        assert monitor._pick_winning_state() == "unknown"

    def test_single_state_wins(self, monitor):
        monitor._app_state_durations = {"automatic": 300_000}
        assert monitor._pick_winning_state() == "automatic"

    def test_higher_priority_wins_even_with_shorter_duration(self, monitor):
        """error (prio 1) beats automatic (prio 4) even if shorter."""
        monitor._app_state_durations = {
            "automatic": 250_000,
            "error": 50_000,
        }
        assert monitor._pick_winning_state() == "error"

    def test_same_priority_longest_duration_wins(self, monitor):
        """charge and pause both have prio 4: longest duration wins."""
        monitor._app_state_durations = {
            "charge": 100_000,
            "pause": 200_000,
        }
        assert monitor._pick_winning_state() == "pause"

    def test_not_connected_beats_max_boost(self, monitor):
        monitor._app_state_durations = {
            "not_connected": 10_000,
            "max_boost": 290_000,
        }
        assert monitor._pick_winning_state() == "not_connected"

    def test_equal_priority_equal_duration_picks_one(self, monitor):
        """When states share priority and duration, one should still be picked."""
        monitor._app_state_durations = {
            "charge": 150_000,
            "discharge": 150_000,
        }
        result = monitor._pick_winning_state()
        assert result in ("charge", "discharge")


# =====================================================================
# _conclude_app_state tests
# =====================================================================


class TestConcludeAppState:
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    def test_conclude_returns_winner_and_resets(self, mock_now, monitor):
        mock_now.return_value = TEST_NOW + timedelta(minutes=5)
        monitor._current_app_state = "automatic"
        monitor._current_app_state_since = TEST_NOW
        monitor._app_state_durations = {}

        result = monitor._conclude_app_state()

        assert result == "automatic"
        assert monitor._app_state_durations == {}
        assert monitor._current_app_state_since == TEST_NOW + timedelta(minutes=5)

    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    def test_conclude_includes_current_state_duration(self, mock_now, monitor):
        """The current running state's duration is included before picking winner."""
        mock_now.return_value = TEST_NOW + timedelta(minutes=5)
        monitor._current_app_state = "pause"
        monitor._current_app_state_since = TEST_NOW
        # error ran for 60s earlier in this interval
        monitor._app_state_durations = {"error": 60_000}

        result = monitor._conclude_app_state()

        # error (prio 1) beats pause (prio 4)
        assert result == "error"

    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    def test_conclude_when_only_current_state(self, mock_now, monitor):
        """If no state changes occurred, current state wins the full interval."""
        mock_now.return_value = TEST_NOW + timedelta(minutes=5)
        monitor._current_app_state = "not_connected"
        monitor._current_app_state_since = TEST_NOW
        monitor._app_state_durations = {}

        result = monitor._conclude_app_state()

        assert result == "not_connected"


# =====================================================================
# _write_interval_to_db tests
# =====================================================================


class TestWriteIntervalToDb:
    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_writes_correct_row(self, mock_now, monitor, data_store):
        """Interval data should be written to interval_log."""
        # Interval ends at 12:05, so start = 12:00
        mock_now.return_value = datetime(2026, 2, 22, 12, 5, 0, tzinfo=TEST_TZ)

        await monitor._write_interval_to_db(
            energy_kwh=0.291667,
            availability_pct=95.0,
            soc=75,
            app_state="automatic",
        )

        data_store.insert_interval.assert_called_once()
        call_kwargs = data_store.insert_interval.call_args[1]
        assert call_kwargs["timestamp"] == "2026-02-22T11:00:00+00:00"
        assert call_kwargs["energy_kwh"] == 0.291667
        assert call_kwargs["app_state"] == "automatic"
        assert call_kwargs["soc_pct"] == 75.0
        assert call_kwargs["availability_pct"] == 95.0

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_writes_null_soc_when_disconnected(
        self, mock_now, monitor, data_store
    ):
        """When car is disconnected, soc_pct should be NULL."""
        mock_now.return_value = datetime(2026, 2, 22, 12, 5, 0, tzinfo=TEST_TZ)

        await monitor._write_interval_to_db(
            energy_kwh=0.0,
            availability_pct=0.0,
            soc=None,
            app_state="not_connected",
        )

        call_kwargs = data_store.insert_interval.call_args[1]
        assert call_kwargs["soc_pct"] is None

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_no_write_when_data_store_is_none(self, mock_now, monitor):
        """When data_store is not set, nothing should happen."""
        mock_now.return_value = datetime(2026, 2, 22, 12, 5, 0, tzinfo=TEST_TZ)
        monitor.data_store = None

        # Should not raise
        await monitor._write_interval_to_db(
            energy_kwh=0.083,
            availability_pct=100.0,
            soc=60,
            app_state="automatic",
        )

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_handles_db_exception_gracefully(self, mock_now, monitor, data_store):
        """When DB write fails, it should log a warning, not crash."""
        mock_now.return_value = datetime(2026, 2, 22, 12, 5, 0, tzinfo=TEST_TZ)
        data_store.insert_interval.side_effect = Exception("DB locked")

        # Should not raise
        await monitor._write_interval_to_db(
            energy_kwh=0.083,
            availability_pct=100.0,
            soc=60,
            app_state="automatic",
        )

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_timestamp_calculation_correct(self, mock_now, monitor, data_store):
        """Timestamp should be the start of the 5-min interval, not the end."""
        # If now is 12:10:00, interval start should be 12:05:00
        mock_now.return_value = datetime(2026, 2, 22, 12, 10, 0, tzinfo=TEST_TZ)

        await monitor._write_interval_to_db(
            energy_kwh=0.0,
            availability_pct=100.0,
            soc=50,
            app_state="automatic",
        )

        call_kwargs = data_store.insert_interval.call_args[1]
        assert call_kwargs["timestamp"] == "2026-02-22T11:05:00+00:00"

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_writes_negative_power_for_discharge(
        self, mock_now, monitor, data_store
    ):
        """Negative power (discharge) should be written as-is."""
        mock_now.return_value = datetime(2026, 2, 22, 12, 5, 0, tzinfo=TEST_TZ)

        await monitor._write_interval_to_db(
            energy_kwh=-0.208333,
            availability_pct=100.0,
            soc=80,
            app_state="discharge",
        )

        call_kwargs = data_store.insert_interval.call_args[1]
        assert call_kwargs["energy_kwh"] == -0.208333


# =====================================================================
# _handle_calendar_change tests (T14)
# =====================================================================


class TestHandleCalendarChange:
    """Tests for reservation logging via calendar_change events."""

    def _make_event(
        self,
        start=None,
        end=None,
        target_soc_percent=80,
        dismissed=False,
    ):
        """Create a v2g_event dict matching the reservations_client format."""
        if start is None:
            start = datetime(2026, 2, 23, 8, 0, 0, tzinfo=TEST_TZ)
        if end is None:
            end = datetime(2026, 2, 23, 17, 0, 0, tzinfo=TEST_TZ)
        return {
            "start": start,
            "end": end,
            "summary": "Work",
            "description": "SoC: 80",
            "target_soc_percent": target_soc_percent,
            "hash_id": "abc123",
            "dismissed": dismissed,
        }

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_writes_reservation_to_db(self, mock_now, monitor, data_store):
        event = self._make_event()
        await monitor._handle_calendar_change(v2g_events=[event])

        data_store.insert_reservation.assert_called_once()
        call_kwargs = data_store.insert_reservation.call_args[1]
        assert call_kwargs["timestamp"].endswith("+00:00")  # UTC
        assert call_kwargs["start_timestamp"] == "2026-02-23T07:00:00+00:00"
        assert call_kwargs["end_timestamp"] == "2026-02-23T16:00:00+00:00"
        assert call_kwargs["target_soc_pct"] == 80.0

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_skips_uninitiated_events(self, mock_now, monitor, data_store):
        await monitor._handle_calendar_change(v2g_events=["un-initiated"])

        data_store.insert_reservation.assert_not_called()

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_skips_dismissed_events(self, mock_now, monitor, data_store):
        event = self._make_event(dismissed=True)
        await monitor._handle_calendar_change(v2g_events=[event])

        data_store.insert_reservation.assert_not_called()

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_no_write_when_data_store_is_none(self, mock_now, monitor):
        monitor.data_store = None
        event = self._make_event()

        # Should not raise
        await monitor._handle_calendar_change(v2g_events=[event])

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_no_write_when_v2g_events_is_none(
        self, mock_now, monitor, data_store
    ):
        await monitor._handle_calendar_change(v2g_events=None)

        data_store.insert_reservation.assert_not_called()

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_rounds_timestamps_to_5_minutes(self, mock_now, monitor, data_store):
        """Timestamps are rounded to nearest 5-min boundary."""
        event = self._make_event(
            start=datetime(2026, 2, 23, 8, 3, 0, tzinfo=TEST_TZ),
            end=datetime(2026, 2, 23, 17, 7, 0, tzinfo=TEST_TZ),
        )
        await monitor._handle_calendar_change(v2g_events=[event])

        call_kwargs = data_store.insert_reservation.call_args[1]
        assert call_kwargs["start_timestamp"] == "2026-02-23T07:05:00+00:00"
        assert call_kwargs["end_timestamp"] == "2026-02-23T16:05:00+00:00"

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_rounds_down_when_below_half(self, mock_now, monitor, data_store):
        """Timestamps round down when less than 2.5 min past a boundary."""
        event = self._make_event(
            start=datetime(2026, 2, 23, 8, 2, 0, tzinfo=TEST_TZ),
            end=datetime(2026, 2, 23, 17, 1, 0, tzinfo=TEST_TZ),
        )
        await monitor._handle_calendar_change(v2g_events=[event])

        call_kwargs = data_store.insert_reservation.call_args[1]
        assert call_kwargs["start_timestamp"] == "2026-02-23T07:00:00+00:00"
        assert call_kwargs["end_timestamp"] == "2026-02-23T16:00:00+00:00"

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_handles_none_target_soc(self, mock_now, monitor, data_store):
        event = self._make_event(target_soc_percent=None)
        await monitor._handle_calendar_change(v2g_events=[event])

        call_kwargs = data_store.insert_reservation.call_args[1]
        assert call_kwargs["target_soc_pct"] is None

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_processes_multiple_events(self, mock_now, monitor, data_store):
        events = [
            self._make_event(
                start=datetime(2026, 2, 23, 8, 0, 0, tzinfo=TEST_TZ),
                end=datetime(2026, 2, 23, 12, 0, 0, tzinfo=TEST_TZ),
                target_soc_percent=80,
            ),
            self._make_event(
                start=datetime(2026, 2, 24, 9, 0, 0, tzinfo=TEST_TZ),
                end=datetime(2026, 2, 24, 18, 0, 0, tzinfo=TEST_TZ),
                target_soc_percent=90,
            ),
        ]
        await monitor._handle_calendar_change(v2g_events=events)

        assert data_store.insert_reservation.call_count == 2

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_skips_dismissed_keeps_active(self, mock_now, monitor, data_store):
        """In a mixed list, dismissed events are skipped, active ones are written."""
        events = [
            self._make_event(dismissed=True),
            self._make_event(
                start=datetime(2026, 2, 24, 9, 0, 0, tzinfo=TEST_TZ),
                end=datetime(2026, 2, 24, 18, 0, 0, tzinfo=TEST_TZ),
                dismissed=False,
            ),
        ]
        await monitor._handle_calendar_change(v2g_events=events)

        assert data_store.insert_reservation.call_count == 1

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now", return_value=TEST_NOW)
    async def test_handles_db_exception_gracefully(
        self, mock_now, monitor, data_store, hass, caplog
    ):
        """DB exception should be caught and logged as WARNING."""
        import logging

        data_store.insert_reservation.side_effect = Exception("DB locked")
        event = self._make_event()

        # Should not raise
        with caplog.at_level(logging.WARNING):
            await monitor._handle_calendar_change(v2g_events=[event])

        assert "Failed to write reservation" in caplog.text


# =====================================================================
# _emit_today_totals tests (T33)
# =====================================================================


class TestEmitTodayTotals:
    """Tests for today's energy totals event emission."""

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_emits_today_totals_with_data(
        self, mock_now, monitor, data_store, event_bus
    ):
        """When data exists for today, emit the aggregated values."""
        mock_now.return_value = datetime(2026, 2, 22, 14, 0, 0, tzinfo=TEST_TZ)
        data_store.get_aggregated_data = MagicMock(
            return_value=[
                {
                    "period_start": "2026-02-22",
                    "availability_pct": 95.0,
                    "charge_kwh": 5.5,
                    "charge_cost": 1.23,
                    "discharge_kwh": 3.2,
                    "discharge_revenue": 0.89,
                    "net_kwh": 2.3,
                    "net_cost": 0.34,
                    "co2_kg": -5.0,
                }
            ]
        )

        await monitor._emit_today_totals()

        event_bus.emit_event.assert_called_with(
            "today_energy_update",
            charge_kwh=5.5,
            charge_cost=1.23,
            discharge_kwh=3.2,
            discharge_revenue=0.89,
        )

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_emits_zeros_when_no_data(
        self, mock_now, monitor, data_store, event_bus
    ):
        """When no data exists for today (e.g. just after midnight), emit zeros."""
        mock_now.return_value = datetime(2026, 2, 22, 0, 5, 0, tzinfo=TEST_TZ)
        data_store.get_aggregated_data = MagicMock(return_value=[])

        await monitor._emit_today_totals()

        event_bus.emit_event.assert_called_with(
            "today_energy_update",
            charge_kwh=0.0,
            charge_cost=0.0,
            discharge_kwh=0.0,
            discharge_revenue=0.0,
        )

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_queries_correct_date_range(
        self, mock_now, monitor, data_store, event_bus
    ):
        """Should query from today 00:00 to tomorrow 00:00."""
        mock_now.return_value = datetime(2026, 2, 22, 14, 30, 0, tzinfo=TEST_TZ)
        data_store.get_aggregated_data = MagicMock(return_value=[])

        await monitor._emit_today_totals()

        call_kwargs = data_store.get_aggregated_data.call_args
        start = call_kwargs[1]["start"]
        end = call_kwargs[1]["end"]
        granularity = call_kwargs[1]["granularity"]

        assert start == "2026-02-21T23:00:00+00:00"
        assert end == "2026-02-22T23:00:00+00:00"
        assert granularity == "days"

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_no_emit_when_data_store_is_none(self, mock_now, monitor, event_bus):
        """When data_store is not set, no event should be emitted."""
        mock_now.return_value = datetime(2026, 2, 22, 14, 0, 0, tzinfo=TEST_TZ)
        monitor.data_store = None

        await monitor._emit_today_totals()

        event_bus.emit_event.assert_not_called()

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_handles_db_exception_gracefully(
        self, mock_now, monitor, data_store, event_bus
    ):
        """DB exception should be caught gracefully, no event emitted."""
        mock_now.return_value = datetime(2026, 2, 22, 14, 0, 0, tzinfo=TEST_TZ)
        data_store.get_aggregated_data = MagicMock(side_effect=Exception("DB locked"))

        # Should not raise
        await monitor._emit_today_totals()

        event_bus.emit_event.assert_not_called()


# =====================================================================
# Grid monitoring tests
# =====================================================================


class TestGridMonitoringSetup:
    @pytest.mark.asyncio
    async def test_no_setup_when_not_configured(self, monitor, hass):
        """Grid listeners not registered when GRID_CONSUMPTION_ENTITIES is empty."""
        c.GRID_CONSUMPTION_ENTITIES = []
        c.GRID_PRODUCTION_ENTITIES = []
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}

        await monitor._setup_grid_listeners(TEST_NOW)

        assert monitor._grid_consumption_trackers == {}
        assert monitor._grid_production_trackers == {}

    @pytest.mark.asyncio
    async def test_setup_creates_trackers_and_listeners(self, monitor, hass):
        """Grid listeners registered for each configured entity."""
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_CONSUMPTION_ENTITIES = [
            "sensor.cons_l1",
            "sensor.cons_l2",
            "sensor.cons_l3",
        ]
        c.GRID_PRODUCTION_ENTITIES = [
            "sensor.prod_l1",
            "sensor.prod_l2",
            "sensor.prod_l3",
        ]

        await monitor._setup_grid_listeners(TEST_NOW)

        assert len(monitor._grid_consumption_trackers) == 3
        assert len(monitor._grid_production_trackers) == 3
        # 6 listen_state calls for grid (3 consumption + 3 production)
        # Plus any from fixture setup
        grid_listen_calls = [
            call
            for call in hass.listen_state.call_args_list
            if any("cons_l" in str(arg) or "prod_l" in str(arg) for arg in call.args)
        ]
        assert len(grid_listen_calls) == 6


class TestGridConsumptionHandler:
    @pytest.mark.asyncio
    async def test_handles_numeric_state_change(self, monitor):
        """Consumption handler updates the correct phase tracker."""
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = []
        await monitor._setup_grid_listeners(TEST_NOW)

        await monitor._handle_grid_consumption_change(
            "sensor.cons_l1", "state", "0", "1500", {"phase": 1}
        )

        tracker = monitor._grid_consumption_trackers[1]
        assert tracker._current_power == 1500.0

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_unknown_state_makes_the_power_unknown(self, mock_now, monitor):
        """Unknown/unavailable is a gap, not the last value held."""
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = []
        await monitor._setup_grid_listeners(TEST_NOW)

        mock_now.return_value = TEST_NOW
        await monitor._handle_grid_consumption_change(
            "sensor.cons_l1", "state", "0", "1500", {"phase": 1}
        )
        mock_now.return_value = TEST_NOW + timedelta(minutes=1)
        await monitor._handle_grid_consumption_change(
            "sensor.cons_l1", "state", "1500", "unknown", {"phase": 1}
        )

        tracker = monitor._grid_consumption_trackers[1]
        # The known minute only; the interval after it is a gap.
        assert tracker.conclude(TEST_NOW + timedelta(minutes=5)) == 1500.0
        assert tracker.conclude(TEST_NOW + timedelta(minutes=10)) is None


class TestGridNegativeWarning:
    """A negative grid reading warns once and raises a persistent notification."""

    @pytest.mark.asyncio
    async def test_negative_consumption_notifies(self, monitor, hass):
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = []
        await monitor._setup_grid_listeners(TEST_NOW)

        await monitor._handle_grid_consumption_change(
            "sensor.cons_l1", "state", "0", "-1200", {"phase": 1}
        )

        hass.call_service.assert_called_once()
        call = hass.call_service.call_args
        assert call.args[0] == "persistent_notification/create"
        assert call.kwargs["notification_id"] == "grid_sensor_negative"
        # The negative value is still recorded on the tracker (data unchanged).
        assert monitor._grid_consumption_trackers[1]._current_power == -1200.0

    @pytest.mark.asyncio
    async def test_warns_only_once_per_channel(self, monitor, hass):
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = []
        await monitor._setup_grid_listeners(TEST_NOW)

        for _ in range(3):
            await monitor._handle_grid_consumption_change(
                "sensor.cons_l1", "state", "0", "-1200", {"phase": 1}
            )

        assert hass.call_service.call_count == 1

    @pytest.mark.asyncio
    async def test_positive_value_does_not_notify(self, monitor, hass):
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = []
        await monitor._setup_grid_listeners(TEST_NOW)

        await monitor._handle_grid_consumption_change(
            "sensor.cons_l1", "state", "0", "1500", {"phase": 1}
        )

        hass.call_service.assert_not_called()


class TestGridSettingsChanged:
    """Grid listeners are re-registered live when grid settings change."""

    @pytest.mark.asyncio
    async def test_setup_stores_listener_handles(self, monitor):
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        monitor._grid_listener_handles = []
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = ["sensor.prod_l1"]

        await monitor._setup_grid_listeners(TEST_NOW)

        # One handle per registered listener (1 consumption + 1 production).
        assert len(monitor._grid_listener_handles) == 2

    @pytest.mark.asyncio
    async def test_settings_change_cancels_old_and_registers_new(self, monitor, hass):
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        monitor._grid_listener_handles = []
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = ["sensor.prod_l1"]
        await monitor._setup_grid_listeners(TEST_NOW)
        assert len(monitor._grid_listener_handles) == 2

        # Settings change to a 2-phase set of new entities.
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.new_cons_l1", "sensor.new_cons_l2"]
        c.GRID_PRODUCTION_ENTITIES = ["sensor.new_prod_l1", "sensor.new_prod_l2"]
        hass.listen_state.reset_mock()
        hass.cancel_listen_state.reset_mock()

        await monitor._on_grid_settings_changed()

        # Old two listeners cancelled, new four registered.
        assert hass.cancel_listen_state.call_count == 2
        assert hass.listen_state.call_count == 4
        assert len(monitor._grid_listener_handles) == 4

    @pytest.mark.asyncio
    async def test_settings_change_rearms_negative_warning(self, monitor):
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        monitor._grid_listener_handles = []
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = []
        await monitor._setup_grid_listeners(TEST_NOW)
        monitor._grid_negative_warned[("consumption", 1)] = True

        await monitor._on_grid_settings_changed()

        # The warned-flags are cleared so a newly configured wrong sensor warns.
        assert monitor._grid_negative_warned == {}


class TestConcludeGridInterval:
    def test_conclude_stores_to_database(self, monitor, data_store):
        """Grid conclude writes avg power per phase to data store."""
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = ["sensor.prod_l1"]
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}

        from apps.v2g_liberty.grid_connection.power_tracker import PowerTracker

        t0 = TEST_NOW
        t1 = t0 + timedelta(minutes=5)

        cons_tracker = PowerTracker()
        cons_tracker.update(1500.0, t0)
        monitor._grid_consumption_trackers[1] = cons_tracker

        prod_tracker = PowerTracker()
        prod_tracker.update(0.0, t0)
        monitor._grid_production_trackers[1] = prod_tracker

        # No PV, no charger power: residential = consumption - production.
        monitor._conclude_grid_interval("2026-02-22T12:05:00+01:00", t1, 0.0, {})

        data_store.insert_grid_interval.assert_called_once_with(
            "2026-02-22T12:05:00+01:00", 1, 1500.0, 0.0, 1500.0
        )

    def test_conclude_skips_when_no_trackers(self, monitor, data_store):
        """No trackers → no database writes."""
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}

        monitor._conclude_grid_interval("2026-02-22T12:05:00+01:00", TEST_NOW, 0.0, {})

        data_store.insert_grid_interval.assert_not_called()


def _make_grid_trackers(monitor, cons_by_phase, prod_by_phase=None):
    """Set up per-phase grid trackers holding a constant power for the interval."""
    from apps.v2g_liberty.grid_connection.power_tracker import PowerTracker

    monitor._grid_consumption_trackers = {}
    monitor._grid_production_trackers = {}
    for phase, value in cons_by_phase.items():
        tracker = PowerTracker()
        tracker.update(value, TEST_NOW)
        monitor._grid_consumption_trackers[phase] = tracker
    for phase, value in (prod_by_phase or {}).items():
        tracker = PowerTracker()
        tracker.update(value, TEST_NOW)
        monitor._grid_production_trackers[phase] = tracker


class TestResidentialLoad:
    """Per-phase residential (net household) load: energy balance + smart-null."""

    # ── _residential_load (the energy-balance formula) ────────────────
    def test_energy_balance_formula(self, monitor):
        # consumption - production + solar - charger
        assert monitor._residential_load(2.0, 0.5, 1.0, 3.0) == -0.5

    def test_none_consumption_gives_none(self, monitor):
        assert monitor._residential_load(None, 0.0, 1.0, 0.0) is None

    def test_none_production_gives_none(self, monitor):
        assert monitor._residential_load(2.0, None, 0.0, 0.0) is None

    def test_none_pv_gives_none(self, monitor):
        assert monitor._residential_load(2.0, 0.0, None, 0.0) is None

    # ── _charger_by_phase ─────────────────────────────────────────────
    def test_charger_single_phase_grid_all_on_l1(self, monitor):
        c.GRID_PHASES = 1
        by_phase, unknown = monitor._charger_by_phase(3.0)
        assert by_phase == {1: 3.0}
        assert unknown is False

    def test_charger_three_phase_int(self, monitor):
        c.CHARGER_CONNECTED_TO_PHASE = 2
        by_phase, unknown = monitor._charger_by_phase(3.0)
        assert by_phase == {2: 3.0}
        assert unknown is False

    def test_charger_three_phase_list_splits_evenly(self, monitor):
        c.CHARGER_CONNECTED_TO_PHASE = [1, 2, 3]
        by_phase, unknown = monitor._charger_by_phase(3.0)
        assert by_phase == {1: 1.0, 2: 1.0, 3: 1.0}
        assert unknown is False

    def test_charger_unknown_phase_with_power_is_unknown(self, monitor):
        c.CHARGER_CONNECTED_TO_PHASE = None
        _, unknown = monitor._charger_by_phase(3.0)
        assert unknown is True

    def test_charger_unknown_phase_without_power_is_known(self, monitor):
        c.CHARGER_CONNECTED_TO_PHASE = None
        _, unknown = monitor._charger_by_phase(0.0)
        assert unknown is False

    # ── _pv_by_phase ──────────────────────────────────────────────────
    def test_pv_single_phase_grid_sums_on_l1(self, monitor):
        c.GRID_PHASES = 1
        c.SOLAR_PANELS = [{"id": "a"}, {"id": "b"}]
        by_phase, unknown = monitor._pv_by_phase({"a": 1.0, "b": 2.0})
        assert by_phase == {1: 3.0}
        assert unknown is False

    def test_pv_three_phase_panel_split_evenly(self, monitor):
        c.SOLAR_PANELS = [{"id": "a", "phases": 3}]
        by_phase, _ = monitor._pv_by_phase({"a": 3.0})
        assert by_phase == {1: 1.0, 2: 1.0, 3: 1.0}

    def test_pv_one_phase_panel_on_connected_phase(self, monitor):
        c.SOLAR_PANELS = [{"id": "a", "phases": 1, "connected_to_phase": 2}]
        by_phase, unknown = monitor._pv_by_phase({"a": 2.5})
        assert by_phase == {2: 2.5}
        assert unknown is False

    def test_pv_unknown_phase_with_power_is_unknown(self, monitor):
        c.SOLAR_PANELS = [{"id": "a", "phases": 1, "connected_to_phase": None}]
        _, unknown = monitor._pv_by_phase({"a": 2.5})
        assert unknown is True

    def test_pv_unknown_power_makes_its_phase_unknown(self, monitor):
        c.SOLAR_PANELS = [
            {"id": "a", "phases": 1, "connected_to_phase": 2},
            {"id": "b", "phases": 1, "connected_to_phase": 2},
            {"id": "c", "phases": 1, "connected_to_phase": 2},
        ]
        by_phase, unknown = monitor._pv_by_phase({"a": 1.0, "b": None, "c": 0.5})
        assert by_phase == {2: None}
        assert unknown is False

    def test_pv_unknown_power_on_a_three_phase_panel(self, monitor):
        c.SOLAR_PANELS = [{"id": "a", "phases": 3}]
        by_phase, _ = monitor._pv_by_phase({"a": None})
        assert by_phase == {1: None, 2: None, 3: None}

    def test_pv_unknown_power_and_unknown_phase_is_unknown(self, monitor):
        c.SOLAR_PANELS = [{"id": "a", "phases": 1, "connected_to_phase": None}]
        _, unknown = monitor._pv_by_phase({"a": None})
        assert unknown is True

    # ── End-to-end via _conclude_grid_interval ────────────────────────
    def test_conclude_computes_residential_per_phase(self, monitor, data_store):
        c.SOLAR_PANELS = [{"id": "a", "phases": 1, "connected_to_phase": 1}]
        c.CHARGER_CONNECTED_TO_PHASE = 2
        _make_grid_trackers(
            monitor,
            {1: 2.0, 2: 3.0, 3: 1.0},
            {1: 0.0, 2: 0.0, 3: 0.0},
        )
        t1 = TEST_NOW + timedelta(minutes=5)

        # Charger charging 1.5 kW on L2, PV producing 1.0 kW on L1.
        monitor._conclude_grid_interval("ts", t1, 1.5, {"a": 1.0})

        residential = {
            call.args[1]: call.args[4]
            for call in data_store.insert_grid_interval.call_args_list
        }
        assert residential[1] == 3.0  # 2.0 - 0 + 1.0(pv)
        assert residential[2] == 1.5  # 3.0 - 0 - 1.5(charger)
        assert residential[3] == 1.0  # 1.0 - 0

    def test_conclude_residential_null_when_charger_phase_unknown_and_charging(
        self, monitor, data_store
    ):
        c.SOLAR_PANELS = []
        c.CHARGER_CONNECTED_TO_PHASE = None
        _make_grid_trackers(monitor, {1: 2.0, 2: 2.0, 3: 2.0})
        t1 = TEST_NOW + timedelta(minutes=5)

        # Car is charging (2 kW) but the phase is unknown -> cannot attribute.
        monitor._conclude_grid_interval("ts", t1, 2.0, {})

        assert data_store.insert_grid_interval.call_count == 3
        for call in data_store.insert_grid_interval.call_args_list:
            assert call.args[4] is None

    def test_conclude_residential_computed_when_unknown_phase_but_idle(
        self, monitor, data_store
    ):
        c.SOLAR_PANELS = []
        c.CHARGER_CONNECTED_TO_PHASE = None
        _make_grid_trackers(monitor, {1: 2.0, 2: 2.0, 3: 2.0})
        t1 = TEST_NOW + timedelta(minutes=5)

        # Charger phase unknown but the car drew no power -> still computable.
        monitor._conclude_grid_interval("ts", t1, 0.0, {})

        residential = {
            call.args[1]: call.args[4]
            for call in data_store.insert_grid_interval.call_args_list
        }
        assert residential == {1: 2.0, 2: 2.0, 3: 2.0}

    def test_conclude_residential_null_on_the_phase_of_unknown_pv(
        self, monitor, data_store
    ):
        c.SOLAR_PANELS = [{"id": "a", "phases": 1, "connected_to_phase": 1}]
        _make_grid_trackers(
            monitor,
            {1: 2.0, 2: 3.0, 3: 1.0},
            {1: 0.0, 2: 0.0, 3: 0.0},
        )
        t1 = TEST_NOW + timedelta(minutes=5)

        # The panel on L1 gave no value: its PV is not 0, so neither is L1's
        # household load; the other phases are not affected.
        monitor._conclude_grid_interval("ts", t1, 0.0, {"a": None})

        residential = {
            call.args[1]: call.args[4]
            for call in data_store.insert_grid_interval.call_args_list
        }
        assert residential == {1: None, 2: 3.0, 3: 1.0}

    def test_production_that_never_gave_a_value_counts_as_none_in_the_load(
        self, monitor, data_store
    ):
        """A meter that only reports export while there is export, or an MQTT
        sensor without a retained message, took the house load of its phase
        away for good. The stored production stays unknown."""
        _make_grid_trackers(monitor, {1: 2.0})
        monitor._grid_production_trackers[1] = PowerTracker()  # never a value
        t1 = TEST_NOW + timedelta(minutes=5)

        monitor._conclude_grid_interval("ts", t1, 0.0, {})

        data_store.insert_grid_interval.assert_called_once_with("ts", 1, 2.0, None, 2.0)

    @pytest.mark.parametrize(
        "last_kw, residential",
        [
            (0.02, 1.996),  # about 0: the unknown four minutes count as 0
            (1.5, None),  # fed in: a failure, not 0
        ],
    )
    def test_production_gone_unknown_counts_as_none_only_after_about_0(
        self, monitor, data_store, last_kw, residential
    ):
        """Counting a failure during feed-in as 0 would make the house load
        kilowatts too high, and it would look right."""
        _make_grid_trackers(monitor, {1: 2.0}, {1: last_kw})
        monitor._grid_production_trackers[1].update(
            None, TEST_NOW + timedelta(minutes=1)
        )
        t1 = TEST_NOW + timedelta(minutes=5)

        monitor._conclude_grid_interval("ts", t1, 0.0, {})

        data_store.insert_grid_interval.assert_called_once_with(
            "ts", 1, 2.0, last_kw, residential
        )

    @pytest.mark.parametrize(
        "known_seconds, residential",
        [
            (10, None),  # the meter fails 10 s in, as the car starts
            (269, None),  # just under 90 %
            (270, -1.7),  # 90 %: known enough
        ],
    )
    def test_a_load_needs_its_consumption_for_most_of_the_interval(
        self, monitor, data_store, known_seconds, residential
    ):
        """A meter failing 10 s into an interval in which the car starts at
        3.7 kW gave a house load of -3.15 kW where it was 0.3 kW."""
        c.GRID_PHASES = 1
        _make_grid_trackers(monitor, {1: 2.0})
        monitor._grid_consumption_trackers[1].update(
            None, TEST_NOW + timedelta(seconds=known_seconds)
        )
        t1 = TEST_NOW + timedelta(minutes=5)

        monitor._conclude_grid_interval("ts", t1, 3.7, {})

        data_store.insert_grid_interval.assert_called_once_with(
            "ts", 1, 2.0, None, residential
        )


# =====================================================================
# PV monitoring (plan Fase 3 tasks 13-17)
# =====================================================================


def _panel(panel_id: str, entity_id: str) -> dict:
    """Minimal solar panel dict — only fields the monitor reads."""
    return {"id": panel_id, "power_entity_id": entity_id}


class TestPvMonitoringSetup:
    @pytest.mark.asyncio
    async def test_no_setup_when_not_configured(self, monitor, hass):
        """PV listeners not registered when SOLAR_PANELS is empty."""
        c.SOLAR_PANELS = []
        monitor._pv_trackers = {}
        monitor._pv_scales = {}

        await monitor._setup_pv_listeners(TEST_NOW)

        assert monitor._pv_trackers == {}

    @pytest.mark.asyncio
    async def test_setup_creates_trackers_and_listeners(self, monitor, hass):
        """PV listeners registered for each configured panel."""
        c.SOLAR_PANELS = [
            _panel("sp_1", "sensor.pv_south"),
            _panel("sp_2", "sensor.pv_north"),
        ]
        monitor._pv_trackers = {}
        monitor._pv_scales = {}

        await monitor._setup_pv_listeners(TEST_NOW)

        assert set(monitor._pv_trackers.keys()) == {"sp_1", "sp_2"}
        pv_listen_calls = [
            call
            for call in hass.listen_state.call_args_list
            if any(
                "pv_south" in str(arg) or "pv_north" in str(arg) for arg in call.args
            )
        ]
        assert len(pv_listen_calls) == 2

    @pytest.mark.asyncio
    async def test_scale_cached_per_entity_unit(self, monitor, hass):
        """unit_of_measurement on the entity drives the scale factor:
        W → 0.001 (covers the bugfix from plan task 18)."""
        c.SOLAR_PANELS = [_panel("sp_1", "sensor.pv_south")]
        monitor._pv_trackers = {}
        monitor._pv_scales = {}
        hass.get_state.return_value = "W"

        await monitor._setup_pv_listeners(TEST_NOW)

        assert monitor._pv_scales["sp_1"] == pytest.approx(0.001)


class TestPvListenersFollowSavedPanels:
    """A panel saved or removed while running is picked up without a
    restart, as the grid sensors are."""

    T1 = TEST_NOW + timedelta(minutes=5)

    @pytest.fixture
    def pv_monitor(self, monitor):
        monitor._pv_trackers = {}
        monitor._pv_scales = {}
        monitor._pv_entities = {}
        monitor._pv_listener_handles = []
        monitor.hass.get_state = AsyncMock(
            side_effect=_states(
                {
                    "sensor.pv_south": "1000",
                    "sensor.pv_north": "2000",
                    "sun.sun": _sun(30.0),
                }
            )
        )
        return monitor

    @pytest.mark.asyncio
    async def test_initialise_listens_for_the_signal(
        self, monitor, event_bus, data_store
    ):
        data_store.get_last_meter_totals = MagicMock(return_value=(None, None))

        await monitor.initialize()

        event_bus.add_event_listener.assert_any_call(
            "solar_panels_changed", monitor._on_solar_panels_changed
        )

    @pytest.mark.asyncio
    async def test_setup_keeps_one_handle_per_panel(self, pv_monitor, hass):
        c.SOLAR_PANELS = [
            _panel("sp_1", "sensor.pv_south"),
            _panel("sp_2", "sensor.pv_north"),
        ]
        hass.listen_state.side_effect = ["h1", "h2"]

        await pv_monitor._setup_pv_listeners(TEST_NOW)

        assert pv_monitor._pv_listener_handles == ["h1", "h2"]

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_a_panel_added_while_running_is_recorded(
        self, mock_now, pv_monitor, data_store
    ):
        # It had no tracker until a restart, so the house load of its
        # phase was unknown until then.
        c.SOLAR_PANELS = [_panel("sp_1", "sensor.pv_south")]
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        c.SOLAR_PANELS = [
            _panel("sp_1", "sensor.pv_south"),
            _panel("sp_2", "sensor.pv_north"),
        ]
        mock_now.return_value = TEST_NOW
        await pv_monitor._on_solar_panels_changed()
        concluded = await pv_monitor._conclude_pv_interval("ts", self.T1)

        assert concluded == {"sp_1": 1.0, "sp_2": 2.0}

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_a_removed_panel_is_no_longer_recorded(
        self, mock_now, pv_monitor, hass, data_store
    ):
        c.SOLAR_PANELS = [
            _panel("sp_1", "sensor.pv_south"),
            _panel("sp_2", "sensor.pv_north"),
        ]
        hass.listen_state.side_effect = ["h1", "h2", "h3"]
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        c.SOLAR_PANELS = [_panel("sp_2", "sensor.pv_north")]
        mock_now.return_value = TEST_NOW
        await pv_monitor._on_solar_panels_changed()
        await pv_monitor._conclude_pv_interval("ts", self.T1)

        cancelled = [call.args[0] for call in hass.cancel_listen_state.call_args_list]
        assert cancelled == ["h1", "h2"]
        assert pv_monitor._pv_listener_handles == ["h3"]
        stored = [call.args for call in data_store.insert_pv_interval.call_args_list]
        assert stored == [("ts", "sp_2", 2.0)]

    @pytest.mark.asyncio
    async def test_a_changed_power_entity_is_listened_to(self, pv_monitor, hass):
        c.SOLAR_PANELS = [_panel("sp_1", "sensor.pv_south")]
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        c.SOLAR_PANELS = [_panel("sp_1", "sensor.pv_north")]
        hass.listen_state.reset_mock()
        await pv_monitor._on_solar_panels_changed()

        listened = [call.args[1] for call in hass.listen_state.call_args_list]
        assert listened == ["sensor.pv_north"]
        assert pv_monitor._pv_entities == {"sp_1": "sensor.pv_north"}

    @pytest.mark.asyncio
    async def test_a_tracker_added_during_a_conclusion_does_not_break_it(
        self, pv_monitor
    ):
        # With the sun low, a panel without a value makes the conclusion ask
        # HA whether its entity exists. A re-registration that is underway
        # can add a tracker in that moment.
        base = _states({"sensor.pv_south": "unavailable", "sun.sun": _sun(-10.0)})
        pv_monitor.hass.get_state = AsyncMock(side_effect=base)
        c.SOLAR_PANELS = [_panel("sp_1", "sensor.pv_south")]
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        async def get_state(entity_id, attribute=None, **kwargs):
            if entity_id == "sensor.pv_south" and attribute is None:
                pv_monitor._pv_trackers["sp_2"] = PowerTracker()
            return await base(entity_id, attribute=attribute, **kwargs)

        pv_monitor.hass.get_state = AsyncMock(side_effect=get_state)

        concluded = await pv_monitor._conclude_pv_interval("ts", self.T1)

        assert concluded == {"sp_1": 0.0}

    @pytest.mark.asyncio
    async def test_a_teardown_during_a_conclusion_keeps_the_night_at_0(
        self, pv_monitor
    ):
        # A panel concluded after the teardown still finds its entity, so
        # with the sun low it counts as off rather than as a gap.
        base = _states(
            {
                "sensor.pv_south": "unavailable",
                "sensor.pv_north": "unavailable",
                "sun.sun": _sun(-10.0),
            }
        )
        pv_monitor.hass.get_state = AsyncMock(side_effect=base)
        c.SOLAR_PANELS = [
            _panel("sp_1", "sensor.pv_south"),
            _panel("sp_2", "sensor.pv_north"),
        ]
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        async def get_state(entity_id, attribute=None, **kwargs):
            if entity_id == "sensor.pv_south" and attribute is None:
                pv_monitor._pv_entities = {}
            return await base(entity_id, attribute=attribute, **kwargs)

        pv_monitor.hass.get_state = AsyncMock(side_effect=get_state)

        concluded = await pv_monitor._conclude_pv_interval("ts", self.T1)

        assert concluded == {"sp_1": 0.0, "sp_2": 0.0}

    @pytest.mark.asyncio
    async def test_removing_the_last_panel_leaves_nothing_listening(
        self, pv_monitor, hass
    ):
        c.SOLAR_PANELS = [_panel("sp_1", "sensor.pv_south")]
        hass.listen_state.side_effect = ["h1"]
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        c.SOLAR_PANELS = []
        await pv_monitor._on_solar_panels_changed()

        hass.cancel_listen_state.assert_called_once_with("h1")
        assert pv_monitor._pv_trackers == {}
        assert pv_monitor._pv_listener_handles == []

    @pytest.mark.asyncio
    async def test_a_listener_that_cannot_be_cancelled_does_not_stop_the_rest(
        self, pv_monitor, hass
    ):
        c.SOLAR_PANELS = [
            _panel("sp_1", "sensor.pv_south"),
            _panel("sp_2", "sensor.pv_north"),
        ]
        hass.listen_state.side_effect = ["h1", "h2", "h3", "h4"]
        await pv_monitor._setup_pv_listeners(TEST_NOW)
        hass.cancel_listen_state.side_effect = [Exception("gone"), None]

        await pv_monitor._on_solar_panels_changed()

        assert hass.cancel_listen_state.call_count == 2
        assert pv_monitor._pv_listener_handles == ["h3", "h4"]


class TestPvPowerHandler:
    @pytest.mark.asyncio
    async def test_handles_numeric_state_with_scale(self, monitor, hass):
        """Handler multiplies the raw value by the cached scale (W → kW)."""
        c.SOLAR_PANELS = [_panel("sp_1", "sensor.pv_south")]
        monitor._pv_trackers = {}
        monitor._pv_scales = {}
        hass.get_state.return_value = "W"
        await monitor._setup_pv_listeners(TEST_NOW)

        await monitor._handle_pv_power_change(
            "sensor.pv_south", "state", "0", "2500", {"panel_id": "sp_1"}
        )

        # 2500 W × 0.001 = 2.5 kW
        assert monitor._pv_trackers["sp_1"]._current_power == pytest.approx(2.5)

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_unknown_state_makes_the_power_unknown(self, mock_now, monitor, hass):
        """Unknown/unavailable is a gap, not the last value held."""
        c.SOLAR_PANELS = [_panel("sp_1", "sensor.pv_south")]
        monitor._pv_trackers = {}
        monitor._pv_scales = {}
        hass.get_state.return_value = "W"
        await monitor._setup_pv_listeners(TEST_NOW)

        mock_now.return_value = TEST_NOW
        await monitor._handle_pv_power_change(
            "sensor.pv_south", "state", "0", "2500", {"panel_id": "sp_1"}
        )
        mock_now.return_value = TEST_NOW + timedelta(minutes=1)
        await monitor._handle_pv_power_change(
            "sensor.pv_south", "state", "2500", "unknown", {"panel_id": "sp_1"}
        )

        tracker = monitor._pv_trackers["sp_1"]
        assert tracker.conclude(TEST_NOW + timedelta(minutes=5)) == 2.5
        assert tracker.conclude(TEST_NOW + timedelta(minutes=10)) is None


class TestConcludePvInterval:
    @pytest.mark.asyncio
    async def test_conclude_stores_to_database(self, monitor, data_store):
        """Each panel's averaged tracker is forwarded to insert_pv_interval."""
        from apps.v2g_liberty.grid_connection.power_tracker import PowerTracker

        t0 = TEST_NOW
        t1 = t0 + timedelta(minutes=5)

        tracker_a = PowerTracker()
        tracker_a.update(2.5, t0)
        tracker_b = PowerTracker()
        tracker_b.update(3.1, t0)
        monitor._pv_trackers = {"sp_1": tracker_a, "sp_2": tracker_b}

        await monitor._conclude_pv_interval("2026-02-22T12:05:00+01:00", t1)

        assert data_store.insert_pv_interval.call_count == 2
        data_store.insert_pv_interval.assert_any_call(
            "2026-02-22T12:05:00+01:00", "sp_1", 2.5
        )
        data_store.insert_pv_interval.assert_any_call(
            "2026-02-22T12:05:00+01:00", "sp_2", 3.1
        )

    @pytest.mark.asyncio
    async def test_conclude_skips_when_no_trackers(self, monitor, data_store):
        """No PV trackers → no insert calls (e.g. installations without panels)."""
        monitor._pv_trackers = {}

        await monitor._conclude_pv_interval("2026-02-22T12:05:00+01:00", TEST_NOW)

        data_store.insert_pv_interval.assert_not_called()


def _states(mapping):
    """A get_state side effect. A mapping value is an entity's state, and
    the entity then reports in W, or its full state as a dict. An entity
    that is not in the mapping does not exist."""

    async def get_state(entity_id, attribute=None, **_):
        full = mapping.get(entity_id)
        if full is None:
            return None
        if not isinstance(full, dict):
            full = {"state": full, "attributes": {"unit_of_measurement": "W"}}
        if attribute == "all":
            return full
        if attribute is not None:
            return full["attributes"].get(attribute)
        return full["state"]

    return get_state


def _sun(elevation: float) -> dict:
    """The full state of sun.sun at a solar elevation in degrees."""
    state = "above_horizon" if elevation > -0.833 else "below_horizon"
    return {"state": state, "attributes": {"elevation": elevation}}


class TestPvGap:
    """A PV entity that does not exist, or gives no value, is a gap rather
    than 0 W or the last value held; with the sun low an inverter that is
    there but gives no value is off, and produces nothing."""

    T1 = TEST_NOW + timedelta(minutes=5)

    @pytest.fixture
    def pv_monitor(self, monitor):
        c.SOLAR_PANELS = [_panel("sp_1", "sensor.pv")]
        monitor._pv_trackers = {}
        monitor._pv_scales = {}
        monitor._pv_entities = {}
        return monitor

    @staticmethod
    def _stored(data_store):
        return [call.args for call in data_store.insert_pv_interval.call_args_list]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("elevation", [30.0, -10.0])
    async def test_a_missing_entity_is_a_gap_day_and_night(
        self, pv_monitor, data_store, elevation
    ):
        # An entity that no longer existed was posted as 0 W for a month.
        pv_monitor.hass.get_state = AsyncMock(
            side_effect=_states({"sun.sun": _sun(elevation)})
        )
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        await pv_monitor._conclude_pv_interval("ts", self.T1)

        assert self._stored(data_store) == [("ts", "sp_1", None)]

    @pytest.mark.asyncio
    async def test_a_value_that_holds_counts_from_the_start(
        self, pv_monitor, data_store
    ):
        """Seeded from the current state: it need not change to count."""
        pv_monitor.hass.get_state = AsyncMock(
            side_effect=_states({"sensor.pv": "1200", "sun.sun": _sun(30.0)})
        )
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        await pv_monitor._conclude_pv_interval("ts", self.T1)

        assert self._stored(data_store) == [("ts", "sp_1", 1.2)]

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_unavailable_by_day_is_a_gap(self, mock_now, pv_monitor, data_store):
        states = {"sensor.pv": "2000", "sun.sun": _sun(30.0)}
        pv_monitor.hass.get_state = AsyncMock(side_effect=_states(states))
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        mock_now.return_value = TEST_NOW + timedelta(minutes=1)
        states["sensor.pv"] = "unavailable"
        await pv_monitor._handle_pv_power_change(
            "sensor.pv", "state", "2000", "unavailable", {"panel_id": "sp_1"}
        )
        await pv_monitor._conclude_pv_interval("ts1", self.T1)
        await pv_monitor._conclude_pv_interval("ts2", self.T1 + timedelta(minutes=5))

        assert self._stored(data_store) == [
            ("ts1", "sp_1", 2.0),  # the known minute
            ("ts2", "sp_1", None),  # not the 2 kW held
        ]

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_a_panel_known_for_a_minute_gives_no_load(
        self, mock_now, pv_monitor, data_store
    ):
        """The minute is stored, but it does not stand for the interval."""
        states = {"sensor.pv": "2000", "sun.sun": _sun(30.0)}
        pv_monitor.hass.get_state = AsyncMock(side_effect=_states(states))
        await pv_monitor._setup_pv_listeners(TEST_NOW)
        mock_now.return_value = TEST_NOW + timedelta(minutes=1)
        await pv_monitor._handle_pv_power_change(
            "sensor.pv", "state", "2000", "unavailable", {"panel_id": "sp_1"}
        )

        for_the_load = await pv_monitor._conclude_pv_interval("ts", self.T1)

        assert for_the_load == {"sp_1": None}
        assert self._stored(data_store) == [("ts", "sp_1", 2.0)]

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_with_the_sun_low_the_unknown_part_counts_as_off(
        self, mock_now, pv_monitor, data_store
    ):
        states = {"sensor.pv": "50", "sun.sun": _sun(-10.0)}
        pv_monitor.hass.get_state = AsyncMock(side_effect=_states(states))
        await pv_monitor._setup_pv_listeners(TEST_NOW)
        mock_now.return_value = TEST_NOW + timedelta(minutes=1)
        states["sensor.pv"] = "unavailable"
        await pv_monitor._handle_pv_power_change(
            "sensor.pv", "state", "50", "unavailable", {"panel_id": "sp_1"}
        )

        for_the_load = await pv_monitor._conclude_pv_interval("ts", self.T1)

        # 50 W for one minute and off for four: 10 W.
        assert for_the_load == {"sp_1": 0.01}
        assert self._stored(data_store) == [("ts", "sp_1", 0.01)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "elevation, stored",
        [
            (-10.0, 0.0),  # night
            (2.0, 0.0),  # just after sunrise or before sunset: asleep
            (3.0, None),  # high enough to produce: a gap
            (30.0, None),
        ],
    )
    async def test_unavailable_counts_as_off_only_with_the_sun_low(
        self, pv_monitor, data_store, elevation, stored
    ):
        """Many inverters sleep from before sunset until after sunrise. A gap
        then would be filled in by interpolation, and a fault could no longer
        be told apart from the dark."""
        pv_monitor.hass.get_state = AsyncMock(
            side_effect=_states(
                {"sensor.pv": "unavailable", "sun.sun": _sun(elevation)}
            )
        )
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        await pv_monitor._conclude_pv_interval("ts", self.T1)

        assert self._stored(data_store) == [("ts", "sp_1", stored)]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "sun_state, stored", [("below_horizon", 0.0), ("above_horizon", None)]
    )
    async def test_without_an_elevation_the_sun_state_decides(
        self, pv_monitor, data_store, sun_state, stored
    ):
        pv_monitor.hass.get_state = AsyncMock(
            side_effect=_states({"sensor.pv": "unavailable", "sun.sun": sun_state})
        )
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        await pv_monitor._conclude_pv_interval("ts", self.T1)

        assert self._stored(data_store) == [("ts", "sp_1", stored)]

    @pytest.mark.asyncio
    async def test_without_the_sun_entity_every_interval_is_day(
        self, pv_monitor, data_store
    ):
        pv_monitor.hass.get_state = AsyncMock(
            side_effect=_states({"sensor.pv": "unavailable"})
        )
        await pv_monitor._setup_pv_listeners(TEST_NOW)

        await pv_monitor._conclude_pv_interval("ts", self.T1)

        assert self._stored(data_store) == [("ts", "sp_1", None)]


class TestGridGap:
    @pytest.mark.asyncio
    async def test_a_missing_entity_is_a_gap(self, monitor, data_store):
        """No consumption of 0 kW, and no household load built on it."""
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_PHASES = 1
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = ["sensor.prod_l1"]
        monitor.hass.get_state = AsyncMock(side_effect=_states({"sensor.prod_l1": "0"}))
        await monitor._setup_grid_listeners(TEST_NOW)

        monitor._conclude_grid_interval("ts", TEST_NOW + timedelta(minutes=5), 0.0, {})

        data_store.insert_grid_interval.assert_called_once_with(
            "ts", 1, None, 0.0, None
        )


def _reg_states(mapping):
    """Build a get_state side_effect returning full-state dicts per entity."""

    async def _side_effect(entity_id, attribute=None):
        return mapping.get(entity_id)

    return _side_effect


def _reg(value, unit="kWh"):
    return {"state": value, "attributes": {"unit_of_measurement": unit}}


class TestMeterEnergy:
    @pytest.mark.asyncio
    async def test_read_register_sum_sums_tariffs(self, monitor):
        monitor.hass.get_state = AsyncMock(
            side_effect=_reg_states(
                {"sensor.imp_t1": _reg("1200.0"), "sensor.imp_t2": _reg("800.5")}
            )
        )
        total = await monitor._read_register_sum(["sensor.imp_t1", "sensor.imp_t2"])
        assert total == 2000.5

    @pytest.mark.asyncio
    async def test_read_register_sum_normalises_wh(self, monitor):
        monitor.hass.get_state = AsyncMock(
            side_effect=_reg_states({"sensor.imp": _reg("5000", unit="Wh")})
        )
        assert await monitor._read_register_sum(["sensor.imp"]) == 5.0

    @pytest.mark.asyncio
    async def test_read_register_sum_none_on_unavailable(self, monitor):
        monitor.hass.get_state = AsyncMock(
            side_effect=_reg_states(
                {"sensor.imp_t1": _reg("1200.0"), "sensor.imp_t2": _reg("unavailable")}
            )
        )
        # One tariff register unavailable → whole interval skipped.
        assert (
            await monitor._read_register_sum(["sensor.imp_t1", "sensor.imp_t2"]) is None
        )

    @pytest.mark.asyncio
    async def test_conclude_stores_delta_and_advances_baseline(
        self, monitor, data_store
    ):
        c.METER_CONSUMPTION_REGISTERS = ["sensor.imp"]
        c.METER_PRODUCTION_REGISTERS = ["sensor.exp"]
        monitor._meter_import_baseline = 100.0
        monitor._meter_export_baseline = 50.0
        monitor.hass.get_state = AsyncMock(
            side_effect=_reg_states(
                {"sensor.imp": _reg("100.25"), "sensor.exp": _reg("50.0")}
            )
        )

        await monitor._conclude_meter_interval("2026-05-01T12:00:00+02:00")

        data_store.insert_meter_interval.assert_called_once_with(
            "2026-05-01T12:00:00+02:00", 0.25, 0.0, 100.25, 50.0
        )
        assert monitor._meter_import_baseline == 100.25
        assert monitor._meter_export_baseline == 50.0

    @pytest.mark.asyncio
    async def test_conclude_skips_when_not_configured(self, monitor, data_store):
        await monitor._conclude_meter_interval("2026-05-01T12:00:00+02:00")
        data_store.insert_meter_interval.assert_not_called()

    @pytest.mark.asyncio
    async def test_conclude_first_interval_has_no_delta(self, monitor, data_store):
        c.METER_CONSUMPTION_REGISTERS = ["sensor.imp"]
        monitor._meter_import_baseline = None
        monitor.hass.get_state = AsyncMock(
            side_effect=_reg_states({"sensor.imp": _reg("100.0")})
        )

        await monitor._conclude_meter_interval("2026-05-01T12:00:00+02:00")

        # Delta None (no baseline yet), but totals stored and baseline set.
        data_store.insert_meter_interval.assert_called_once_with(
            "2026-05-01T12:00:00+02:00", None, None, 100.0, None
        )
        assert monitor._meter_import_baseline == 100.0

    @pytest.mark.asyncio
    async def test_conclude_reset_rebaselines(self, monitor, data_store):
        c.METER_CONSUMPTION_REGISTERS = ["sensor.imp"]
        monitor._meter_import_baseline = 18000.0  # meter replaced → drops
        monitor.hass.get_state = AsyncMock(
            side_effect=_reg_states({"sensor.imp": _reg("5.0")})
        )

        await monitor._conclude_meter_interval("2026-05-01T12:00:00+02:00")

        args = data_store.insert_meter_interval.call_args[0]
        assert args[1] is None  # import delta skipped on reset
        assert monitor._meter_import_baseline == 5.0  # re-baselined


class TestMeterRegistersChanged:
    """The reading of an added or replaced register is not energy of the
    interval in which the setting changed."""

    @pytest.fixture
    def metered(self, monitor):
        """Two intervals' worth of history: import 100 kWh, export 1200 kWh."""
        c.METER_CONSUMPTION_REGISTERS = ["sensor.imp"]
        c.METER_PRODUCTION_REGISTERS = ["sensor.exp_t1"]
        self.readings = {
            "sensor.imp": _reg("100.0"),
            "sensor.exp_t1": _reg("1200.0"),
            "sensor.exp_t2": _reg("800.0"),
            "sensor.exp_other": _reg("9000.0"),
        }
        monitor.hass.get_state = AsyncMock(side_effect=_reg_states(self.readings))
        monitor._meter_import_baseline = 100.0
        monitor._meter_export_baseline = 1200.0
        monitor._meter_registers = monitor._configured_meter_registers()
        return monitor

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "registers, total",
        [
            (["sensor.exp_t1", "sensor.exp_t2"], 2000.0),
            (["sensor.exp_other"], 9000.0),
        ],
        ids=["added", "replaced"],
    )
    @pytest.mark.parametrize("event_first", [True, False])
    async def test_no_peak_and_normal_after_that(
        self, metered, data_store, registers, total, event_first
    ):
        """Also when the interval ends before the event: the constants change
        while the save still waits for FlexMeasures."""
        c.METER_PRODUCTION_REGISTERS = registers
        self.readings["sensor.imp"] = _reg("100.5")
        if event_first:
            await metered._on_grid_settings_changed()

        await metered._conclude_meter_interval("t1")
        if not event_first:
            await metered._on_grid_settings_changed()
        self.readings[registers[0]] = _reg(
            str(float(self.readings[registers[0]]["state"]) + 0.25)
        )
        await metered._conclude_meter_interval("t2")

        assert [call.args for call in data_store.insert_meter_interval.mock_calls] == [
            ("t1", 0.5, None, 100.5, total),
            ("t2", 0.0, 0.25, 100.5, total + 0.25),
        ]
        data_store.forget_meter_totals.assert_called_once_with("export")

    @pytest.mark.asyncio
    async def test_forgotten_in_the_database_before_the_next_interval(
        self, metered, data_store
    ):
        """A restart reads the baseline back from there. So also when renewing
        the listeners fails."""
        c.METER_PRODUCTION_REGISTERS = ["sensor.exp_t1", "sensor.exp_t2"]
        metered._teardown_grid_listeners = AsyncMock(side_effect=RuntimeError)
        with pytest.raises(RuntimeError):
            await metered._on_grid_settings_changed()
        data_store.forget_meter_totals.assert_called_once_with("export")

    @pytest.mark.asyncio
    async def test_other_grid_settings_lose_no_interval(self, metered, data_store):
        c.GRID_CAPACITY_PER_PHASE = 35
        self.readings["sensor.exp_t1"] = _reg("1200.5")
        await metered._on_grid_settings_changed()

        await metered._conclude_meter_interval("t1")

        data_store.insert_meter_interval.assert_called_once_with(
            "t1", 0.0, 0.5, 100.0, 1200.5
        )
        data_store.forget_meter_totals.assert_not_called()

    @pytest.mark.asyncio
    async def test_the_order_of_the_registers_does_not_matter(
        self, metered, data_store
    ):
        c.METER_PRODUCTION_REGISTERS = ["sensor.exp_t1", "sensor.exp_t2"]
        metered._meter_registers = metered._configured_meter_registers()
        c.METER_PRODUCTION_REGISTERS = ["sensor.exp_t2", "sensor.exp_t1"]
        await metered._on_grid_settings_changed()
        data_store.forget_meter_totals.assert_not_called()

    @pytest.mark.asyncio
    async def test_changed_while_the_registers_are_read(self, metered, data_store):
        """The sum of the old registers does not become the new baseline."""

        async def changes(entity_id, attribute=None):
            if entity_id == "sensor.exp_t1":
                c.METER_PRODUCTION_REGISTERS = ["sensor.exp_t1", "sensor.exp_t2"]
            return self.readings[entity_id]

        metered.hass.get_state = AsyncMock(side_effect=changes)
        await metered._conclude_meter_interval("t1")
        data_store.insert_meter_interval.assert_not_called()

        await metered._conclude_meter_interval("t2")
        data_store.insert_meter_interval.assert_called_once_with(
            "t2", 0.0, None, 100.0, 2000.0
        )


class TestGridPowerSample:
    """Each grid listener publishes the signed net power of its phase, so
    the fuse guard sees every meter sample without a second set of
    listeners."""

    @pytest.fixture
    def grid_monitor(self, monitor, hass):
        hass.get_state = AsyncMock(return_value="W")  # the entities' unit
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1", "sensor.cons_l2"]
        c.GRID_PRODUCTION_ENTITIES = ["sensor.prod_l1", "sensor.prod_l2"]
        return monitor

    @staticmethod
    def _samples(monitor):
        return [
            call.kwargs
            for call in monitor.event_bus.emit_event.call_args_list
            if call.args and call.args[0] == "grid_power_sample"
        ]

    @pytest.mark.asyncio
    async def test_consumption_minus_production_in_watt(self, grid_monitor):
        await grid_monitor._setup_grid_listeners(TEST_NOW)

        await grid_monitor._handle_grid_consumption_change(
            "sensor.cons_l1", "state", "0", "1500", {"phase": 1}
        )
        await grid_monitor._handle_grid_production_change(
            "sensor.prod_l1", "state", "0", "300", {"phase": 1}
        )

        assert self._samples(grid_monitor) == [
            {"phase": 1, "net_power_w": 1500},
            {"phase": 1, "net_power_w": 1200},
        ]

    @pytest.mark.asyncio
    async def test_export_is_negative_and_phases_are_kept_apart(self, grid_monitor):
        await grid_monitor._setup_grid_listeners(TEST_NOW)

        await grid_monitor._handle_grid_production_change(
            "sensor.prod_l2", "state", "0", "2000", {"phase": 2}
        )

        assert self._samples(grid_monitor) == [{"phase": 2, "net_power_w": -2000}]

    @pytest.mark.asyncio
    async def test_an_unreadable_state_publishes_nothing(self, grid_monitor):
        await grid_monitor._setup_grid_listeners(TEST_NOW)

        await grid_monitor._handle_grid_consumption_change(
            "sensor.cons_l1", "state", "0", "unavailable", {"phase": 1}
        )

        assert self._samples(grid_monitor) == []


class TestGridSeed:
    """The listeners only fire on a change; a phase that never changes, such
    as the charger's own phase while it idles, would otherwise never be
    sampled and the engines downstream would wait for it forever."""

    @pytest.mark.asyncio
    async def test_a_first_sample_per_phase_comes_from_the_current_states(
        self, monitor, hass
    ):
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1", "sensor.cons_l2"]
        c.GRID_PRODUCTION_ENTITIES = ["sensor.prod_l1", "sensor.prod_l2"]
        states = {
            "sensor.cons_l1": "1500",
            "sensor.prod_l1": "300",
            "sensor.cons_l2": "0",
            "sensor.prod_l2": "unavailable",
        }

        async def get_state(entity_id, attribute=None, **_):
            if attribute == "unit_of_measurement":
                return "W"
            return states.get(entity_id)

        hass.get_state = AsyncMock(side_effect=get_state)
        await monitor._setup_grid_listeners(TEST_NOW)

        samples = [
            call.kwargs
            for call in monitor.event_bus.emit_event.call_args_list
            if call.args and call.args[0] == "grid_power_sample"
        ]
        assert samples == [
            {"phase": 1, "net_power_w": 1200},
            {"phase": 2, "net_power_w": 0},
        ]


class TestLatePowerScale:
    """A grid or PV entity that does not exist yet when the listeners are set
    up (an emulator, a slow integration) must not be read as kW for the rest
    of the session: its unit is decided at its first value."""

    @pytest.fixture
    def late_hass(self, hass):
        present = {"exists": False}

        async def get_state(entity_id, attribute=None, **_):
            if entity_id.startswith("sensor."):
                if not present["exists"]:
                    return None
                return "W" if attribute == "unit_of_measurement" else "1500"
            return "Automatic"

        hass.get_state = AsyncMock(side_effect=get_state)
        hass.present = present
        return hass

    @pytest.mark.asyncio
    async def test_grid_unit_is_read_at_the_first_value(self, monitor, late_hass):
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = []
        await monitor._setup_grid_listeners(TEST_NOW)
        assert monitor._grid_consumption_scales[1] is None

        late_hass.present["exists"] = True
        await monitor._handle_grid_consumption_change(
            "sensor.cons_l1", "state", "0", "1500", {"phase": 1}
        )

        assert monitor._grid_consumption_scales[1] == 0.001
        assert monitor._grid_consumption_trackers[1].current_power == 1.5

    @pytest.mark.asyncio
    async def test_pv_unit_is_read_at_the_first_value(self, monitor, late_hass):
        monitor._pv_trackers = {}
        c.SOLAR_PANELS = [{"id": "sp_1", "power_entity_id": "sensor.pv_1"}]
        await monitor._setup_pv_listeners(TEST_NOW)
        assert monitor._pv_scales["sp_1"] is None

        late_hass.present["exists"] = True
        await monitor._handle_pv_power_change(
            "sensor.pv_1", "state", "0", "2000", {"panel_id": "sp_1"}
        )

        assert monitor._pv_scales["sp_1"] == 0.001
        assert monitor._pv_trackers["sp_1"].current_power == 2.0

    @pytest.mark.asyncio
    async def test_an_existing_entity_without_a_unit_still_counts_as_kw(
        self, monitor, hass
    ):
        hass.get_state = AsyncMock(return_value="3")  # a state, no unit
        monitor._grid_consumption_trackers = {}
        monitor._grid_production_trackers = {}
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        c.GRID_PRODUCTION_ENTITIES = []

        await monitor._setup_grid_listeners(TEST_NOW)

        assert monitor._grid_consumption_scales[1] == 1.0


class TestSunFromTheHomeLocation:
    """The sun's elevation is worked out from the home location; sun.sun is
    only the fallback. Without default_config there is no sun.sun, and every
    night was a gap."""

    AMSTERDAM = (52.37, 4.90)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "hour, low", [(12, False), (2, True)], ids=["noon", "night"]
    )
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_the_location_decides_not_sun_sun(self, mock_now, monitor, hour, low):
        c.HA_LATITUDE, c.HA_LONGITUDE = self.AMSTERDAM
        mock_now.return_value = TEST_NOW.replace(hour=hour)
        # sun.sun says the opposite, or is not there at all.
        monitor.hass.get_state = AsyncMock(
            side_effect=_states({"sun.sun": _sun(30.0 if low else -10.0)})
        )

        assert await monitor._sun_is_low() is low

    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_a_location_never_set_falls_back_to_sun_sun(self, mock_now, monitor):
        c.HA_LATITUDE, c.HA_LONGITUDE = 0.0, 0.0
        mock_now.return_value = TEST_NOW.replace(hour=2)
        monitor.hass.get_state = AsyncMock(side_effect=_states({"sun.sun": _sun(30.0)}))

        assert await monitor._sun_is_low() is False


class TestChargerPowerPerInterval:
    @pytest.mark.asyncio
    @patch("apps.v2g_liberty.data_monitor.get_local_now")
    async def test_the_time_before_a_change_counts_at_the_power_before_it(
        self, mock_now, monitor
    ):
        """240 s at 0 W and then 60 s at 3700 W was stored as 3700 W: the house
        load 2.96 kW too low, and the same in the charged energy and the power
        sent to FlexMeasures."""
        monitor.current_power = 0
        monitor.current_power_since = TEST_NOW
        monitor.period_power_x_duration = 0
        monitor.power_period_duration = 0

        mock_now.return_value = TEST_NOW + timedelta(seconds=240)
        await monitor._process_power_change(3700)
        mock_now.return_value = TEST_NOW + timedelta(seconds=300)
        await monitor._process_power_change(monitor.current_power)  # concluding

        average = monitor.period_power_x_duration / monitor.power_period_duration
        assert average == 740

    @pytest.mark.asyncio
    async def test_a_restart_while_charging_starts_from_the_reported_power(
        self, monitor, evse_client, data_store
    ):
        """The driver's first report comes with its first poll, before the
        monitor is initialised; it counted 0 W until the power changed."""
        data_store.get_last_meter_totals = MagicMock(return_value=(None, None))
        evse_client.reported_charge_power = 4200

        await monitor.initialize()

        assert monitor.current_power == 4200

    @pytest.mark.asyncio
    async def test_without_a_report_yet_the_power_starts_at_0(
        self, monitor, evse_client, data_store
    ):
        data_store.get_last_meter_totals = MagicMock(return_value=(None, None))
        evse_client.reported_charge_power = None

        await monitor.initialize()

        assert monitor.current_power == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("reported_state", "app_state"),
        [(0, "not_connected"), (8, "error"), (None, "automatic")],
    )
    async def test_a_restart_starts_from_the_reported_charger_state(
        self, monitor, evse_client, data_store, reported_state, app_state
    ):
        """Without it, a restart with no car connected, or with the charger
        in error, recorded "automatic" until the state changed."""
        data_store.get_last_meter_totals = MagicMock(return_value=(None, None))
        evse_client.reported_charge_power = None
        evse_client.reported_charger_state = reported_state

        await monitor.initialize()

        assert monitor._current_charger_state == reported_state
        assert monitor._current_app_state == app_state


class TestPanelsChangedOneAtATime:
    @pytest.mark.asyncio
    async def test_two_changes_at_once_clear_and_register_one_after_the_other(
        self, monitor
    ):
        """Interleaved, a run could leave a listener that is never cancelled."""
        steps = []

        async def teardown():
            steps.append("clear")
            await asyncio.sleep(0)
            steps.append("cleared")

        async def setup(local_now):
            steps.append("register")
            await asyncio.sleep(0)
            steps.append("registered")

        monitor._teardown_pv_listeners = teardown
        monitor._setup_pv_listeners = setup

        await asyncio.gather(
            monitor._on_solar_panels_changed(), monitor._on_solar_panels_changed()
        )

        assert steps == ["clear", "cleared", "register", "registered"] * 2
