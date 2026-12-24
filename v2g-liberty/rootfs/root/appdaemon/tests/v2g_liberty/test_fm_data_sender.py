"""Unit tests for FMDataSender (T16).

Tests cover:
- Grouping contiguous intervals into blocks
- Power kW → MW conversion
- None values passed through correctly
- Send: success path with post_sensor_data calls + last_sent updated
- Send: FM failure → last_sent not advanced
- Send: no fm_client_app → skip
- Send: no unsent data → skip
- Send: recovery when last_sent_up_to is None
- DataStore: get_fm_last_sent / set_fm_last_sent roundtrip
- DataStore: get_intervals_since filters correctly
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from appdaemon.plugins.hass.hassapi import Hass

from apps.v2g_liberty import constants as c
from apps.v2g_liberty.fm_data_sender import FMDataSender, _len_to_iso_duration

# pylint: disable=C0116,W0621
# Pylint disabled for:
# C0116 - No docstring needed for pytest test functions
# W0621 - Fixture args shadow names (acceptable in pytest)

TEST_TZ = timezone(timedelta(hours=1))
TEST_NOW = datetime(2026, 2, 23, 3, 0, 0, tzinfo=TEST_TZ)


@pytest.fixture(autouse=True)
def _set_constants():
    """Set runtime constants that are normally initialised by V2GLibertyGlobals."""
    c.FM_ACCOUNT_POWER_SENSOR_ID = 101
    c.FM_ACCOUNT_SOC_SENSOR_ID = 102
    c.FM_ACCOUNT_AVAILABILITY_SENSOR_ID = 103
    c.FM_EMS_STATUS_SENSOR_ID = 104
    c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
    c.FM_GRID_PRODUCTION_SENSOR_IDS = {}
    c.FM_RESIDENTIAL_LOAD_SENSOR_IDS = {}
    c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID = None
    c.FM_AGGREGATE_PRODUCTION_SENSOR_ID = None


@pytest.fixture
def hass():
    mock_hass = AsyncMock(spec=Hass)
    mock_hass.log = MagicMock()
    mock_hass.run_every = AsyncMock()
    return mock_hass


@pytest.fixture
def fm_client():
    mock_client = AsyncMock()
    mock_client.post_sensor_data = AsyncMock(return_value=True)
    return mock_client


@pytest.fixture
def data_store():
    mock_store = MagicMock()
    # Default: charger has a timestamp, grid returns None (not configured)
    _last_sent = {}

    def fake_get(data_type="charger"):
        return _last_sent.get(data_type)

    def fake_set(timestamp, data_type="charger"):
        _last_sent[data_type] = timestamp

    mock_store.get_fm_last_sent = MagicMock(side_effect=fake_get)
    mock_store.set_fm_last_sent = MagicMock(side_effect=fake_set)
    mock_store.get_intervals_since = MagicMock(return_value=[])
    mock_store.get_grid_intervals_since = MagicMock(return_value=[])
    mock_store.get_pv_intervals_since = MagicMock(return_value=[])
    mock_store.get_meter_intervals_since = MagicMock(return_value=[])
    mock_store._last_sent = _last_sent
    return mock_store


@pytest.fixture
def sender(hass, fm_client, data_store):
    s = FMDataSender(hass)
    s.fm_client_app = fm_client
    s.data_store = data_store
    return s


def _make_interval(
    ts_str,
    energy_kwh=0.125,
    soc_pct=50.0,
    availability_pct=100.0,
    app_state="automatic",
):
    """Helper to create an interval dict."""
    return {
        "timestamp": ts_str,
        "energy_kwh": energy_kwh,
        "soc_pct": soc_pct,
        "availability_pct": availability_pct,
        "app_state": app_state,
    }


def _ts(hour, minute):
    """Create ISO timestamp string for 2026-02-22 at given hour:minute."""
    return datetime(2026, 2, 22, hour, minute, 0, tzinfo=TEST_TZ).isoformat()


# ──────────────────────────────────────────────────────────
# _len_to_iso_duration
# ──────────────────────────────────────────────────────────


class TestLenToIsoDuration:
    def test_single_interval(self):
        assert _len_to_iso_duration(1) == "PT0H5M"

    def test_twelve_intervals_one_hour(self):
        assert _len_to_iso_duration(12) == "PT1H0M"

    def test_288_intervals_full_day(self):
        assert _len_to_iso_duration(288) == "P1DT0H0M"

    def test_large_block_uses_day_notation(self):
        # 5313 intervals = 442h45m = 18d10h45m
        assert _len_to_iso_duration(5313) == "P18DT10H45M"

    def test_over_one_day_with_remainder(self):
        # 300 intervals = 25h = 1d1h
        assert _len_to_iso_duration(300) == "P1DT1H0M"

    def test_15_intervals(self):
        # 15 × 5 = 75 min = 1h15m
        assert _len_to_iso_duration(15) == "PT1H15M"


# ──────────────────────────────────────────────────────────
# _group_contiguous_blocks
# ──────────────────────────────────────────────────────────


class TestGroupContiguousBlocks:
    def test_empty_list(self, sender):
        assert sender._group_contiguous_blocks([]) == []

    def test_single_interval(self, sender):
        intervals = [_make_interval(_ts(10, 0))]
        blocks = sender._group_contiguous_blocks(intervals)
        assert len(blocks) == 1
        assert len(blocks[0]) == 1

    def test_contiguous_block(self, sender):
        intervals = [
            _make_interval(_ts(10, 0)),
            _make_interval(_ts(10, 5)),
            _make_interval(_ts(10, 10)),
        ]
        blocks = sender._group_contiguous_blocks(intervals)
        assert len(blocks) == 1
        assert len(blocks[0]) == 3

    def test_splits_at_max_block_size(self, sender):
        """Contiguous block is split at MAX_BLOCK_SIZE (288 = 24h)."""
        # Create 300 contiguous intervals (exceeds 288)
        intervals = [
            _make_interval(
                datetime(2026, 2, 22, 0, 0, 0, tzinfo=TEST_TZ)
                .__add__(timedelta(minutes=5 * i))
                .isoformat()
            )
            for i in range(300)
        ]
        blocks = sender._group_contiguous_blocks(intervals)
        assert len(blocks) == 2
        assert len(blocks[0]) == 288
        assert len(blocks[1]) == 12

    def test_gap_creates_two_blocks(self, sender):
        intervals = [
            _make_interval(_ts(10, 0)),
            _make_interval(_ts(10, 5)),
            # gap: 10:10 missing
            _make_interval(_ts(10, 15)),
            _make_interval(_ts(10, 20)),
        ]
        blocks = sender._group_contiguous_blocks(intervals)
        assert len(blocks) == 2
        assert len(blocks[0]) == 2
        assert len(blocks[1]) == 2

    def test_multiple_gaps(self, sender):
        intervals = [
            _make_interval(_ts(10, 0)),
            # gap
            _make_interval(_ts(10, 15)),
            # gap
            _make_interval(_ts(11, 0)),
        ]
        blocks = sender._group_contiguous_blocks(intervals)
        assert len(blocks) == 3
        assert all(len(b) == 1 for b in blocks)


# ──────────────────────────────────────────────────────────
# _send_charger_block
# ──────────────────────────────────────────────────────────


class TestSendBlock:
    @pytest.mark.asyncio
    async def test_sends_three_measurements(self, sender, fm_client):
        block = [
            _make_interval(
                _ts(10, 0), energy_kwh=0.167, soc_pct=60.0, availability_pct=80.0
            ),
            _make_interval(
                _ts(10, 5), energy_kwh=0.25, soc_pct=61.0, availability_pct=90.0
            ),
        ]
        result = await sender._send_charger_block(block)
        assert result is True
        assert fm_client.post_sensor_data.call_count == 4

    @pytest.mark.asyncio
    async def test_power_converted_to_mw(self, sender, fm_client):
        # energy_kwh=0.417 → power_kw = 0.417 × 12 = 5.004 → MW = 0.005004
        block = [_make_interval(_ts(10, 0), energy_kwh=0.417)]
        await sender._send_charger_block(block)

        # First call is power
        power_call = fm_client.post_sensor_data.call_args_list[0]
        power_values = power_call.kwargs["values"]
        # 0.417 × 60 / (5 × 1000) = 0.005004
        assert power_values == [round(0.417 * 60 / (5 * 1000), 5)]

    @pytest.mark.asyncio
    async def test_none_power_passed_through(self, sender, fm_client):
        block = [_make_interval(_ts(10, 0), energy_kwh=None)]
        await sender._send_charger_block(block)

        power_call = fm_client.post_sensor_data.call_args_list[0]
        assert power_call.kwargs["values"] == [None]

    @pytest.mark.asyncio
    async def test_none_soc_passed_through(self, sender, fm_client):
        block = [_make_interval(_ts(10, 0), soc_pct=None)]
        await sender._send_charger_block(block)

        soc_call = fm_client.post_sensor_data.call_args_list[1]
        assert soc_call.kwargs["values"] == [None]

    @pytest.mark.asyncio
    async def test_correct_sensor_ids(self, sender, fm_client):
        block = [_make_interval(_ts(10, 0))]
        await sender._send_charger_block(block)

        calls = fm_client.post_sensor_data.call_args_list
        assert calls[0].kwargs["sensor_id"] == 101  # power
        assert calls[1].kwargs["sensor_id"] == 102  # soc
        assert calls[2].kwargs["sensor_id"] == 103  # availability

    @pytest.mark.asyncio
    async def test_correct_start_and_duration(self, sender, fm_client):
        block = [
            _make_interval(_ts(10, 0)),
            _make_interval(_ts(10, 5)),
            _make_interval(_ts(10, 10)),
        ]
        await sender._send_charger_block(block)

        call = fm_client.post_sensor_data.call_args_list[0]
        assert call.kwargs["start"] == _ts(10, 0)
        assert call.kwargs["duration"] == "PT0H15M"

    @pytest.mark.asyncio
    async def test_power_failure_returns_false(self, sender, fm_client):
        fm_client.post_sensor_data = AsyncMock(return_value=False)
        block = [_make_interval(_ts(10, 0))]
        result = await sender._send_charger_block(block)
        assert result is False
        # Only one call made (power failed, didn't attempt soc/availability)
        assert fm_client.post_sensor_data.call_count == 1

    @pytest.mark.asyncio
    async def test_soc_failure_returns_false(self, sender, fm_client):
        fm_client.post_sensor_data = AsyncMock(
            side_effect=[True, False]  # power ok, soc fails
        )
        block = [_make_interval(_ts(10, 0))]
        result = await sender._send_charger_block(block)
        assert result is False
        assert fm_client.post_sensor_data.call_count == 2

    @pytest.mark.asyncio
    async def test_availability_failure_returns_false(self, sender, fm_client):
        fm_client.post_sensor_data = AsyncMock(
            side_effect=[True, True, False]  # power ok, soc ok, availability fails
        )
        block = [_make_interval(_ts(10, 0))]
        result = await sender._send_charger_block(block)
        assert result is False
        assert fm_client.post_sensor_data.call_count == 3


# ──────────────────────────────────────────────────────────
# EMS status in _send_charger_block
# ──────────────────────────────────────────────────────────


class TestEmsStatus:
    @pytest.mark.asyncio
    async def test_ems_status_sent_with_charger_block(self, sender, fm_client):
        """EMS status is posted as 4th measurement in charger block."""
        block = [
            _make_interval(_ts(10, 0), app_state="charge"),
            _make_interval(_ts(10, 5), app_state="discharge"),
        ]
        await sender._send_charger_block(block)

        # 4th call is EMS status
        ems_call = fm_client.post_sensor_data.call_args_list[3]
        assert ems_call.kwargs["sensor_id"] == 104
        assert ems_call.kwargs["values"] == [4, 5]  # charge=4, discharge=5
        assert ems_call.kwargs["uom"] == "dimensionless"

    @pytest.mark.asyncio
    async def test_ems_status_skipped_when_sensor_not_set(self, sender, fm_client):
        """EMS status is skipped when FM_EMS_STATUS_SENSOR_ID is not set."""
        c.FM_EMS_STATUS_SENSOR_ID = None
        block = [_make_interval(_ts(10, 0))]
        await sender._send_charger_block(block)

        # Only 3 calls: power, soc, availability (no EMS)
        assert fm_client.post_sensor_data.call_count == 3

    @pytest.mark.asyncio
    async def test_unknown_app_state_encoded_as_zero(self, sender, fm_client):
        """Unknown app_state values are encoded as 0."""
        block = [_make_interval(_ts(10, 0), app_state="some_future_state")]
        await sender._send_charger_block(block)

        ems_call = fm_client.post_sensor_data.call_args_list[3]
        assert ems_call.kwargs["values"] == [0]


# ──────────────────────────────────────────────────────────
# _send_unsent_data
# ──────────────────────────────────────────────────────────


class TestSendUnsentData:
    @pytest.mark.asyncio
    async def test_skip_when_no_fm_client(self, sender):
        sender.fm_client_app = None
        await sender._send_unsent_data()
        # Should not interact with data_store at all
        sender.data_store.get_fm_last_sent.assert_not_called()

    @pytest.mark.asyncio
    async def test_skip_when_no_data_store(self, sender):
        sender.data_store = None
        await sender._send_unsent_data()
        # Should not crash

    @pytest.mark.asyncio
    async def test_recovers_when_last_sent_is_none(self, sender, data_store):
        # charger has no last_sent → should recover
        await sender._send_charger_data()
        data_store.set_fm_last_sent.assert_called_once()

    @pytest.mark.asyncio
    async def test_skip_when_no_unsent_data(self, sender, data_store):
        data_store._last_sent["charger"] = _ts(10, 0)
        data_store.get_intervals_since.return_value = []
        await sender._send_charger_data()
        # set_fm_last_sent should not be called (no data to advance)
        data_store.set_fm_last_sent.assert_not_called()

    @pytest.mark.asyncio
    async def test_success_updates_last_sent(self, sender, data_store, fm_client):
        data_store._last_sent["charger"] = _ts(9, 55)
        data_store.get_intervals_since.return_value = [
            _make_interval(_ts(10, 0)),
            _make_interval(_ts(10, 5)),
        ]
        await sender._send_charger_data()

        data_store.set_fm_last_sent.assert_called_with(_ts(10, 5), "charger")
        assert fm_client.post_sensor_data.call_count == 4

    @pytest.mark.asyncio
    async def test_failure_does_not_update_last_sent(
        self, sender, data_store, fm_client
    ):
        data_store._last_sent["charger"] = _ts(9, 55)
        data_store.get_intervals_since.return_value = [
            _make_interval(_ts(10, 0)),
        ]
        fm_client.post_sensor_data = AsyncMock(return_value=False)

        await sender._send_charger_data()
        # Only the recovery call in _send_unsent_data, not advancement
        assert data_store._last_sent["charger"] == _ts(9, 55)

    @pytest.mark.asyncio
    async def test_multiple_blocks_sent_sequentially(
        self, sender, data_store, fm_client
    ):
        data_store._last_sent["charger"] = _ts(9, 55)
        data_store.get_intervals_since.return_value = [
            _make_interval(_ts(10, 0)),
            # gap
            _make_interval(_ts(10, 15)),
        ]
        await sender._send_charger_data()

        # 2 blocks × 3 calls = 6
        assert fm_client.post_sensor_data.call_count == 8
        assert data_store._last_sent["charger"] == _ts(10, 15)

    @pytest.mark.asyncio
    async def test_second_block_failure_stops_processing(
        self, sender, data_store, fm_client
    ):
        data_store._last_sent["charger"] = _ts(9, 55)
        data_store.get_intervals_since.return_value = [
            _make_interval(_ts(10, 0)),
            # gap
            _make_interval(_ts(10, 15)),
        ]
        # First block succeeds (4 calls), second block fails on power
        fm_client.post_sensor_data = AsyncMock(
            side_effect=[True, True, True, True, False]
        )

        await sender._send_charger_data()

        # last_sent advanced only for first block
        assert data_store._last_sent["charger"] == _ts(10, 0)


# ──────────────────────────────────────────────────────────
# Independent error isolation across the three send types
# (plan Fase 6 task 20)
# ──────────────────────────────────────────────────────────


class TestSendTypeIsolation:
    """An unexpected exception in one send-type should never block the
    others. _send_unsent_data wraps each call in try/except so charger,
    grid and pv each get an independent shot at posting their data.
    """

    @pytest.mark.asyncio
    async def test_charger_crash_does_not_block_grid_and_pv(self, sender):
        sender._send_charger_data = AsyncMock(side_effect=RuntimeError("boom"))
        sender._send_grid_data = AsyncMock()
        sender._send_pv_data = AsyncMock()

        await sender._send_unsent_data()

        sender._send_grid_data.assert_awaited_once()
        sender._send_pv_data.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_grid_crash_does_not_block_pv(self, sender):
        sender._send_charger_data = AsyncMock()
        sender._send_grid_data = AsyncMock(side_effect=RuntimeError("boom"))
        sender._send_pv_data = AsyncMock()

        await sender._send_unsent_data()

        sender._send_charger_data.assert_awaited_once()
        sender._send_pv_data.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_pv_crash_does_not_propagate(self, sender):
        sender._send_charger_data = AsyncMock()
        sender._send_grid_data = AsyncMock()
        sender._send_pv_data = AsyncMock(side_effect=RuntimeError("boom"))

        # Should not raise — that would crash the AppDaemon run_every loop.
        await sender._send_unsent_data()

        sender._send_charger_data.assert_awaited_once()
        sender._send_grid_data.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_all_three_crash_each_logged_no_propagation(self, sender, hass):
        sender._send_charger_data = AsyncMock(side_effect=RuntimeError("c"))
        sender._send_grid_data = AsyncMock(side_effect=RuntimeError("g"))
        sender._send_pv_data = AsyncMock(side_effect=RuntimeError("p"))

        await sender._send_unsent_data()  # must not raise

        # All three were attempted.
        sender._send_charger_data.assert_awaited_once()
        sender._send_grid_data.assert_awaited_once()
        sender._send_pv_data.assert_awaited_once()


# ──────────────────────────────────────────────────────────
# initialize
# ──────────────────────────────────────────────────────────


class TestInitialize:
    @pytest.mark.asyncio
    async def test_first_start_sets_last_sent_for_all_types(self, sender, data_store):
        # charger, grid, pv and meter have no last_sent → all four should be set
        await sender.initialize()

        assert data_store.set_fm_last_sent.call_count == 4

    @pytest.mark.asyncio
    async def test_existing_last_sent_not_overwritten(self, sender, data_store):
        data_store._last_sent["charger"] = _ts(10, 0)
        data_store._last_sent["grid"] = _ts(10, 0)
        data_store._last_sent["pv"] = _ts(10, 0)
        data_store._last_sent["meter"] = _ts(10, 0)
        await sender.initialize()

        data_store.set_fm_last_sent.assert_not_called()

    @pytest.mark.asyncio
    async def test_schedules_a_run_every_five_minutes(self, sender, hass):
        await sender.initialize()
        hass.run_every.assert_called_once()
        call_args = hass.run_every.call_args
        assert call_args.args[2] == 5 * 60  # interval in seconds
        assert call_args.args[1] > datetime.now(UTC)

    @pytest.mark.parametrize(
        "now, first",
        [
            # Shortly before a boundary: right after that boundary.
            (datetime(2026, 2, 23, 12, 4, 50, tzinfo=UTC), (12, 5, 20)),
            # Just after a boundary, the offset not yet passed: still this one.
            (datetime(2026, 2, 23, 12, 5, 5, tzinfo=UTC), (12, 5, 20)),
            # The offset is (nearly) upon us: the next boundary.
            (datetime(2026, 2, 23, 12, 5, 16, tzinfo=UTC), (12, 10, 20)),
            (datetime(2026, 2, 23, 12, 7, 30, tzinfo=UTC), (12, 10, 20)),
            # On the boundary itself.
            (datetime(2026, 2, 23, 12, 0, 0, tzinfo=UTC), (12, 0, 20)),
        ],
    )
    def test_first_run_follows_the_next_five_minute_boundary(self, now, first):
        """The data monitor concludes an interval on the boundary; the first
        send comes 20 s later so that it already includes that interval."""
        expected = now.replace(hour=first[0], minute=first[1], second=first[2])

        assert FMDataSender._first_run(now) == expected


class TestLogLevels:
    """A routine run adds eight log lines every five minutes; those go to
    DEBUG. A catch-up is worth seeing at INFO."""

    @pytest.mark.asyncio
    async def test_a_routine_run_logs_at_debug(self, sender, data_store, caplog):
        data_store._last_sent["charger"] = _ts(9, 55)
        data_store.get_intervals_since.return_value = [_make_interval(_ts(10, 0))]
        with caplog.at_level(logging.DEBUG):
            await sender._send_charger_data()

        levels = {r.levelno for r in caplog.records if "Charger" in r.message}
        assert levels == {logging.DEBUG}

    @pytest.mark.asyncio
    async def test_a_catch_up_logs_at_info(self, sender, data_store, caplog):
        data_store._last_sent["charger"] = _ts(9, 55)
        data_store.get_intervals_since.return_value = [
            _make_interval(_ts(10, 0)),
            _make_interval(_ts(10, 5)),
        ]
        with caplog.at_level(logging.DEBUG):
            await sender._send_charger_data()

        levels = {r.levelno for r in caplog.records if "Charger" in r.message}
        assert levels == {logging.INFO}

    @pytest.mark.asyncio
    async def test_a_skipped_run_is_not_a_warning(self, sender, caplog):
        sender._sending = True
        with caplog.at_level(logging.DEBUG):
            await sender._send_unsent_data()

        assert len(caplog.records) == 1
        assert caplog.records[0].levelno == logging.INFO
        assert "still running" in caplog.records[0].message


class TestOverlappingRuns:
    @pytest.mark.asyncio
    async def test_a_run_still_busy_is_not_joined_by_the_next(self, sender):
        """A long catch-up may outlast the five-minute interval; a second run
        would read the same unsent rows and post them twice."""
        release = asyncio.Event()

        async def slow_charger_send():
            await release.wait()

        sender._send_charger_data = AsyncMock(side_effect=slow_charger_send)
        sender._send_grid_data = AsyncMock()
        sender._send_pv_data = AsyncMock()
        sender._send_meter_data = AsyncMock()

        first = asyncio.create_task(sender._send_unsent_data())
        await asyncio.sleep(0)  # let the first run reach its await
        await sender._send_unsent_data()  # second run: must return at once
        assert sender._send_charger_data.await_count == 1
        assert sender._send_grid_data.await_count == 0

        release.set()
        await first
        assert sender._send_grid_data.await_count == 1
        assert sender._sending is False

    @pytest.mark.asyncio
    async def test_the_guard_is_released_when_the_run_is_cancelled(self, sender):
        """An app reload cancels a run that is still posting. CancelledError
        passes the per-type except, so only the finally resets the guard."""
        sender._send_charger_data = AsyncMock(side_effect=asyncio.CancelledError())
        sender._send_grid_data = AsyncMock()
        sender._send_pv_data = AsyncMock()
        sender._send_meter_data = AsyncMock()

        with pytest.raises(asyncio.CancelledError):
            await sender._send_unsent_data()

        assert sender._sending is False
        sender._send_grid_data.assert_not_awaited()


# ──────────────────────────────────────────────────────────
# Grid data sending
# ──────────────────────────────────────────────────────────


def _make_grid_row(
    ts_str, phase, consumption_kw=1.0, production_kw=0.0, residential_load_kw=None
):
    """Helper to create a grid_interval_log row dict."""
    return {
        "timestamp": ts_str,
        "phase": phase,
        "consumption_kw": consumption_kw,
        "production_kw": production_kw,
        "residential_load_kw": residential_load_kw,
    }


class TestSendGridData:
    @pytest.mark.asyncio
    async def test_skips_when_grid_not_configured(self, sender, data_store):
        """No grid sending when FM_GRID_CONSUMPTION_SENSOR_IDS is empty."""
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        await sender._send_grid_data()
        data_store.get_grid_intervals_since.assert_not_called()

    @pytest.mark.asyncio
    async def test_sends_1_phase_grid_data(self, sender, data_store, fm_client):
        """1-phase grid: 2 post_sensor_data calls (1 cons + 1 prod)."""
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {1: 501}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {1: 502}
        data_store._last_sent["grid"] = _ts(9, 55)
        data_store.get_grid_intervals_since.return_value = [
            _make_grid_row(_ts(10, 0), 1, 2.5, 0.1),
            _make_grid_row(_ts(10, 5), 1, 2.3, 0.2),
        ]

        await sender._send_grid_data()

        assert fm_client.post_sensor_data.call_count == 2
        # Consumption call
        cons_call = fm_client.post_sensor_data.call_args_list[0]
        assert cons_call.kwargs["sensor_id"] == 501
        assert cons_call.kwargs["values"] == [2.5, 2.3]
        assert cons_call.kwargs["uom"] == "kW"
        # Production call
        prod_call = fm_client.post_sensor_data.call_args_list[1]
        assert prod_call.kwargs["sensor_id"] == 502
        assert prod_call.kwargs["values"] == [0.1, 0.2]

    @pytest.mark.asyncio
    async def test_sends_3_phase_grid_data(self, sender, data_store, fm_client):
        """3-phase grid: 6 post_sensor_data calls (3 cons + 3 prod)."""
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {1: 501, 2: 503, 3: 505}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {1: 502, 2: 504, 3: 506}
        data_store._last_sent["grid"] = _ts(9, 55)
        data_store.get_grid_intervals_since.return_value = [
            _make_grid_row(_ts(10, 0), 1, 2.5, 0.1),
            _make_grid_row(_ts(10, 0), 2, 1.8, 0.0),
            _make_grid_row(_ts(10, 0), 3, 0.9, 0.5),
        ]

        await sender._send_grid_data()

        # 3 consumption + 3 production = 6
        assert fm_client.post_sensor_data.call_count == 6
        assert data_store._last_sent["grid"] == _ts(10, 0)

    @pytest.mark.asyncio
    async def test_sends_residential_load(self, sender, data_store, fm_client):
        """Residential load is posted per phase; a None value stays a gap."""
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {1: 501}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {1: 502}
        c.FM_RESIDENTIAL_LOAD_SENSOR_IDS = {1: 507}
        data_store._last_sent["grid"] = _ts(9, 55)
        data_store.get_grid_intervals_since.return_value = [
            _make_grid_row(_ts(10, 0), 1, 2.5, 0.1, 2.4),
            _make_grid_row(_ts(10, 5), 1, 2.3, 0.2, None),  # smart-null -> gap
        ]

        await sender._send_grid_data()

        # 1 consumption + 1 production + 1 residential = 3
        assert fm_client.post_sensor_data.call_count == 3
        resid_call = fm_client.post_sensor_data.call_args_list[2]
        assert resid_call.kwargs["sensor_id"] == 507
        assert resid_call.kwargs["values"] == [2.4, None]
        assert resid_call.kwargs["uom"] == "kW"

    @pytest.mark.asyncio
    async def test_sends_3_phase_grid_with_residential(
        self, sender, data_store, fm_client
    ):
        """3-phase grid with residential: 3 cons + 3 prod + 3 residential = 9."""
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {1: 501, 2: 503, 3: 505}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {1: 502, 2: 504, 3: 506}
        c.FM_RESIDENTIAL_LOAD_SENSOR_IDS = {1: 507, 2: 508, 3: 509}
        data_store._last_sent["grid"] = _ts(9, 55)
        data_store.get_grid_intervals_since.return_value = [
            _make_grid_row(_ts(10, 0), 1, 2.5, 0.1, 2.4),
            _make_grid_row(_ts(10, 0), 2, 1.8, 0.0, 1.8),
            _make_grid_row(_ts(10, 0), 3, 0.9, 0.5, 0.4),
        ]

        await sender._send_grid_data()

        assert fm_client.post_sensor_data.call_count == 9
        assert data_store._last_sent["grid"] == _ts(10, 0)

    @pytest.mark.asyncio
    async def test_grid_failure_does_not_advance(self, sender, data_store, fm_client):
        """Failed grid post does not advance last_sent."""
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {1: 501}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {1: 502}
        data_store._last_sent["grid"] = _ts(9, 55)
        data_store.get_grid_intervals_since.return_value = [
            _make_grid_row(_ts(10, 0), 1, 2.5, 0.1),
        ]
        fm_client.post_sensor_data = AsyncMock(return_value=False)

        await sender._send_grid_data()

        assert data_store._last_sent["grid"] == _ts(9, 55)

    @pytest.mark.asyncio
    async def test_grid_gap_creates_two_blocks(self, sender, data_store, fm_client):
        """Gap in timestamps creates two separate blocks."""
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {1: 501}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {1: 502}
        data_store._last_sent["grid"] = _ts(9, 55)
        data_store.get_grid_intervals_since.return_value = [
            _make_grid_row(_ts(10, 0), 1, 2.5, 0.1),
            # gap: 10:05 missing
            _make_grid_row(_ts(10, 10), 1, 2.3, 0.2),
        ]

        await sender._send_grid_data()

        # 2 blocks × 2 calls (1 cons + 1 prod) = 4
        assert fm_client.post_sensor_data.call_count == 4
        assert data_store._last_sent["grid"] == _ts(10, 10)


# ──────────────────────────────────────────────────────────
# Aggregate meter energy sending (plan Fase 4)
# ──────────────────────────────────────────────────────────


def _make_meter_row(ts_str, import_kwh=0.2, export_kwh=0.0):
    """Helper to create a meter_interval_log row dict (increments only)."""
    return {
        "timestamp": ts_str,
        "import_kwh": import_kwh,
        "export_kwh": export_kwh,
    }


class TestSendMeterData:
    @pytest.mark.asyncio
    async def test_skips_when_aggregate_sensors_not_provisioned(
        self, sender, data_store
    ):
        """No meter sending when the aggregate sensor ids are unset."""
        c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID = None
        c.FM_AGGREGATE_PRODUCTION_SENSOR_ID = None
        await sender._send_meter_data()
        data_store.get_meter_intervals_since.assert_not_called()

    @pytest.mark.asyncio
    async def test_sends_import_and_export_as_kwh(self, sender, data_store, fm_client):
        """Import → consumption sensor, export → production sensor, both kWh."""
        c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID = 667
        c.FM_AGGREGATE_PRODUCTION_SENSOR_ID = 668
        data_store._last_sent["meter"] = _ts(9, 55)
        data_store.get_meter_intervals_since.return_value = [
            _make_meter_row(_ts(10, 0), 0.20, 0.00),
            _make_meter_row(_ts(10, 5), 0.15, 0.05),
        ]

        await sender._send_meter_data()

        assert fm_client.post_sensor_data.call_count == 2
        cons_call = fm_client.post_sensor_data.call_args_list[0]
        assert cons_call.kwargs["sensor_id"] == 667
        assert cons_call.kwargs["values"] == [0.20, 0.15]
        assert cons_call.kwargs["uom"] == "kWh"
        assert cons_call.kwargs["start"] == _ts(10, 0)
        prod_call = fm_client.post_sensor_data.call_args_list[1]
        assert prod_call.kwargs["sensor_id"] == 668
        assert prod_call.kwargs["values"] == [0.00, 0.05]
        assert prod_call.kwargs["uom"] == "kWh"
        assert data_store._last_sent["meter"] == _ts(10, 5)

    @pytest.mark.asyncio
    async def test_meter_no_unsent_intervals(self, sender, data_store, fm_client):
        """Nothing to send → no posts, last_sent unchanged."""
        c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID = 667
        c.FM_AGGREGATE_PRODUCTION_SENSOR_ID = 668
        data_store._last_sent["meter"] = _ts(9, 55)
        data_store.get_meter_intervals_since.return_value = []

        await sender._send_meter_data()

        fm_client.post_sensor_data.assert_not_called()
        assert data_store._last_sent["meter"] == _ts(9, 55)

    @pytest.mark.asyncio
    async def test_meter_recovers_when_last_sent_none(
        self, sender, data_store, fm_client
    ):
        """No last_sent baseline → set to now and skip this run."""
        c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID = 667
        c.FM_AGGREGATE_PRODUCTION_SENSOR_ID = 668
        # No "meter" entry in _last_sent.

        await sender._send_meter_data()

        fm_client.post_sensor_data.assert_not_called()
        assert data_store._last_sent.get("meter") is not None

    @pytest.mark.asyncio
    async def test_meter_failure_does_not_advance(self, sender, data_store, fm_client):
        """A failed post keeps last_sent where it was for retry next run."""
        c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID = 667
        c.FM_AGGREGATE_PRODUCTION_SENSOR_ID = 668
        data_store._last_sent["meter"] = _ts(9, 55)
        data_store.get_meter_intervals_since.return_value = [
            _make_meter_row(_ts(10, 0), 0.20, 0.00),
        ]
        fm_client.post_sensor_data = AsyncMock(return_value=False)

        await sender._send_meter_data()

        assert data_store._last_sent["meter"] == _ts(9, 55)

    @pytest.mark.asyncio
    async def test_meter_gap_creates_two_blocks(self, sender, data_store, fm_client):
        """A gap in timestamps splits the send into two blocks."""
        c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID = 667
        c.FM_AGGREGATE_PRODUCTION_SENSOR_ID = 668
        data_store._last_sent["meter"] = _ts(9, 55)
        data_store.get_meter_intervals_since.return_value = [
            _make_meter_row(_ts(10, 0), 0.20, 0.00),
            # gap: 10:05 missing
            _make_meter_row(_ts(10, 10), 0.15, 0.05),
        ]

        await sender._send_meter_data()

        # 2 blocks × 2 calls (import + export) = 4
        assert fm_client.post_sensor_data.call_count == 4
        assert data_store._last_sent["meter"] == _ts(10, 10)


# ──────────────────────────────────────────────────────────
# PV data sending (plan Fase 6 task 19)
# ──────────────────────────────────────────────────────────


def _make_pv_row(ts_str, panel_id, power_kw=2.5):
    """Helper to create a pv_interval_log row dict."""
    return {
        "timestamp": ts_str,
        "panel_id": panel_id,
        "power_kw": power_kw,
    }


_PV_PANEL_1 = {"id": "sp_1", "fm_sensor_id": 601}
_PV_PANEL_2 = {"id": "sp_2", "fm_sensor_id": 602}


class TestSendPvData:
    @pytest.mark.asyncio
    async def test_skips_when_no_panels_with_sensor(self, sender, data_store):
        """SOLAR_PANELS empty (or no fm_sensor_id) → early return, no DB read."""
        c.SOLAR_PANELS = []
        await sender._send_pv_data()
        data_store.get_pv_intervals_since.assert_not_called()

    @pytest.mark.asyncio
    async def test_recovers_when_last_sent_is_none(self, sender, data_store):
        """First start: last_sent missing → set to now, no posts."""
        c.SOLAR_PANELS = [_PV_PANEL_1]
        # _last_sent["pv"] not set → get returns None
        await sender._send_pv_data()
        # Called once with current timestamp + "pv"
        last_call = data_store.set_fm_last_sent.call_args
        assert last_call.args[1] == "pv"

    @pytest.mark.asyncio
    async def test_skips_when_no_unsent_data(self, sender, data_store, fm_client):
        """No rows in pv_interval_log after last_sent → nothing to post."""
        c.SOLAR_PANELS = [_PV_PANEL_1]
        data_store._last_sent["pv"] = _ts(10, 0)
        data_store.get_pv_intervals_since.return_value = []

        await sender._send_pv_data()

        fm_client.post_sensor_data.assert_not_called()

    @pytest.mark.asyncio
    async def test_sends_single_panel_data(self, sender, data_store, fm_client):
        """1 panel, 2 intervals → 1 post with both values to that panel's sensor."""
        c.SOLAR_PANELS = [_PV_PANEL_1]
        data_store._last_sent["pv"] = _ts(9, 55)
        data_store.get_pv_intervals_since.return_value = [
            _make_pv_row(_ts(10, 0), "sp_1", 2.5),
            _make_pv_row(_ts(10, 5), "sp_1", 2.7),
        ]

        await sender._send_pv_data()

        assert fm_client.post_sensor_data.call_count == 1
        call = fm_client.post_sensor_data.call_args
        assert call.kwargs["sensor_id"] == 601
        assert call.kwargs["values"] == [2.5, 2.7]
        assert call.kwargs["uom"] == "kW"
        assert data_store._last_sent["pv"] == _ts(10, 5)

    @pytest.mark.asyncio
    async def test_sends_multiple_panels(self, sender, data_store, fm_client):
        """2 panels × 2 intervals → 2 posts (1 per panel) to distinct sensors."""
        c.SOLAR_PANELS = [_PV_PANEL_1, _PV_PANEL_2]
        data_store._last_sent["pv"] = _ts(9, 55)
        data_store.get_pv_intervals_since.return_value = [
            _make_pv_row(_ts(10, 0), "sp_1", 2.5),
            _make_pv_row(_ts(10, 0), "sp_2", 3.1),
            _make_pv_row(_ts(10, 5), "sp_1", 2.7),
            _make_pv_row(_ts(10, 5), "sp_2", 3.3),
        ]

        await sender._send_pv_data()

        assert fm_client.post_sensor_data.call_count == 2
        sensor_ids = {
            call.kwargs["sensor_id"]
            for call in fm_client.post_sensor_data.call_args_list
        }
        assert sensor_ids == {601, 602}
        assert data_store._last_sent["pv"] == _ts(10, 5)

    @pytest.mark.asyncio
    async def test_unknown_power_and_missing_row_are_gaps(
        self, sender, data_store, fm_client
    ):
        """A panel without a value is posted as a gap (None), never as 0."""
        c.SOLAR_PANELS = [_PV_PANEL_1, _PV_PANEL_2]
        data_store._last_sent["pv"] = _ts(9, 55)
        data_store.get_pv_intervals_since.return_value = [
            _make_pv_row(_ts(10, 0), "sp_1", None),
            _make_pv_row(_ts(10, 0), "sp_2", 3.1),
            _make_pv_row(_ts(10, 5), "sp_1", 2.7),
            # no row for sp_2 at 10:05
        ]

        await sender._send_pv_data()

        values = {
            call.kwargs["sensor_id"]: call.kwargs["values"]
            for call in fm_client.post_sensor_data.call_args_list
        }
        assert values == {601: [None, 2.7], 602: [3.1, None]}

    @pytest.mark.asyncio
    async def test_failure_does_not_advance_last_sent(
        self, sender, data_store, fm_client
    ):
        """post_sensor_data → False: last_sent stays where it was for retry."""
        c.SOLAR_PANELS = [_PV_PANEL_1]
        data_store._last_sent["pv"] = _ts(9, 55)
        data_store.get_pv_intervals_since.return_value = [
            _make_pv_row(_ts(10, 0), "sp_1", 2.5),
        ]
        fm_client.post_sensor_data = AsyncMock(return_value=False)

        await sender._send_pv_data()

        assert data_store._last_sent["pv"] == _ts(9, 55)

    @pytest.mark.asyncio
    async def test_gap_creates_two_blocks(self, sender, data_store, fm_client):
        """Time gap between intervals → split into separate blocks; last_sent
        advances per successful block.
        """
        c.SOLAR_PANELS = [_PV_PANEL_1]
        data_store._last_sent["pv"] = _ts(9, 55)
        data_store.get_pv_intervals_since.return_value = [
            _make_pv_row(_ts(10, 0), "sp_1", 2.5),
            # gap: 10:05 missing
            _make_pv_row(_ts(10, 10), "sp_1", 2.7),
        ]

        await sender._send_pv_data()

        # 2 blocks × 1 post each = 2
        assert fm_client.post_sensor_data.call_count == 2
        assert data_store._last_sent["pv"] == _ts(10, 10)


# ──────────────────────────────────────────────────────────
# DataStore integration (fm_send_status table)
# ──────────────────────────────────────────────────────────


class TestDataStoreFmSendStatus:
    """Tests for the DataStore fm_send_status methods using a real SQLite DB."""

    @pytest.fixture
    def real_data_store(self, tmp_path):
        from apps.v2g_liberty.data_store import DataStore

        mock_hass = AsyncMock(spec=Hass)
        store = DataStore(mock_hass)
        store.DB_PATH = str(tmp_path / "test_v2g_liberty_data.db")
        return store

    @pytest.mark.asyncio
    async def test_get_fm_last_sent_returns_none_initially(self, real_data_store):
        await real_data_store.initialise()
        assert real_data_store.get_fm_last_sent() is None

    @pytest.mark.asyncio
    async def test_set_and_get_fm_last_sent(self, real_data_store):
        await real_data_store.initialise()
        real_data_store.set_fm_last_sent(_ts(10, 0))
        assert real_data_store.get_fm_last_sent() == _ts(10, 0)

    @pytest.mark.asyncio
    async def test_set_fm_last_sent_updates_existing(self, real_data_store):
        await real_data_store.initialise()
        real_data_store.set_fm_last_sent(_ts(10, 0))
        real_data_store.set_fm_last_sent(_ts(12, 0))
        assert real_data_store.get_fm_last_sent() == _ts(12, 0)

    @pytest.mark.asyncio
    async def test_independent_data_types(self, real_data_store):
        """Each data_type has its own independent last_sent timestamp."""
        await real_data_store.initialise()
        real_data_store.set_fm_last_sent(_ts(10, 0), data_type="charger")
        real_data_store.set_fm_last_sent(_ts(11, 0), data_type="grid")
        real_data_store.set_fm_last_sent(_ts(12, 0), data_type="pv")

        assert real_data_store.get_fm_last_sent("charger") == _ts(10, 0)
        assert real_data_store.get_fm_last_sent("grid") == _ts(11, 0)
        assert real_data_store.get_fm_last_sent("pv") == _ts(12, 0)

    @pytest.mark.asyncio
    async def test_unknown_data_type_returns_none(self, real_data_store):
        """Querying a data_type that was never set returns None."""
        await real_data_store.initialise()
        real_data_store.set_fm_last_sent(_ts(10, 0), data_type="charger")
        assert real_data_store.get_fm_last_sent("grid") is None

    @pytest.mark.asyncio
    async def test_update_one_type_does_not_affect_others(self, real_data_store):
        """Updating one data_type does not change others."""
        await real_data_store.initialise()
        real_data_store.set_fm_last_sent(_ts(10, 0), data_type="charger")
        real_data_store.set_fm_last_sent(_ts(10, 0), data_type="grid")

        real_data_store.set_fm_last_sent(_ts(12, 0), data_type="charger")

        assert real_data_store.get_fm_last_sent("charger") == _ts(12, 0)
        assert real_data_store.get_fm_last_sent("grid") == _ts(10, 0)

    @pytest.mark.asyncio
    async def test_schema_migration_v1_to_v2(self, tmp_path):
        """Migrating from v1 preserves existing charger send status."""
        import sqlite3

        db_path = str(tmp_path / "migrate_test.db")

        # Create a v1 database manually (old fm_send_status without data_type)
        con = sqlite3.connect(db_path)
        con.execute(
            "CREATE TABLE schema_version "
            "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        con.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (1, '2026-01-01')"
        )
        con.execute("CREATE TABLE fm_send_status (last_sent_up_to TEXT NOT NULL)")
        con.execute(
            "INSERT INTO fm_send_status (last_sent_up_to) VALUES (?)",
            (_ts(9, 30),),
        )
        con.commit()
        con.close()

        # Now open with DataStore — should migrate to v2
        from apps.v2g_liberty.data_store import DataStore

        mock_hass = AsyncMock(spec=Hass)
        store = DataStore(mock_hass)
        store.DB_PATH = db_path
        await store.initialise()

        # Charger data should be preserved
        assert store.get_fm_last_sent("charger") == _ts(9, 30)
        # Grid and PV should be None (not yet set)
        assert store.get_fm_last_sent("grid") is None
        assert store.get_fm_last_sent("pv") is None

    @pytest.mark.asyncio
    async def test_get_intervals_since_returns_matching_rows(self, real_data_store):
        await real_data_store.initialise()
        real_data_store.insert_interval(
            timestamp=_ts(10, 0),
            energy_kwh=0.125,
            app_state="automatic",
            soc_pct=50.0,
            availability_pct=100.0,
        )
        real_data_store.insert_interval(
            timestamp=_ts(10, 5),
            energy_kwh=0.167,
            app_state="automatic",
            soc_pct=51.0,
            availability_pct=100.0,
        )

        # Query since 09:55 → should return both
        rows = real_data_store.get_intervals_since(_ts(9, 55))
        assert len(rows) == 2
        assert rows[0]["timestamp"] == _ts(10, 0)
        assert rows[0]["energy_kwh"] == 0.125

    @pytest.mark.asyncio
    async def test_get_intervals_since_excludes_older_rows(self, real_data_store):
        await real_data_store.initialise()
        real_data_store.insert_interval(
            timestamp=_ts(10, 0),
            energy_kwh=0.125,
            app_state="automatic",
            soc_pct=50.0,
            availability_pct=100.0,
        )
        real_data_store.insert_interval(
            timestamp=_ts(10, 5),
            energy_kwh=0.167,
            app_state="automatic",
            soc_pct=51.0,
            availability_pct=100.0,
        )

        # Query since 10:00 → should only return 10:05
        rows = real_data_store.get_intervals_since(_ts(10, 0))
        assert len(rows) == 1
        assert rows[0]["timestamp"] == _ts(10, 5)

    @pytest.mark.asyncio
    async def test_get_intervals_since_returns_only_needed_columns(
        self, real_data_store
    ):
        await real_data_store.initialise()
        real_data_store.insert_interval(
            timestamp=_ts(10, 0),
            energy_kwh=0.125,
            app_state="automatic",
            soc_pct=50.0,
            availability_pct=100.0,
        )

        rows = real_data_store.get_intervals_since(_ts(9, 55))
        assert len(rows) == 1
        row = rows[0]
        assert set(row.keys()) == {
            "timestamp",
            "energy_kwh",
            "soc_pct",
            "availability_pct",
            "app_state",
        }

    @pytest.mark.asyncio
    async def test_get_intervals_since_none_soc(self, real_data_store):
        await real_data_store.initialise()
        real_data_store.insert_interval(
            timestamp=_ts(10, 0),
            energy_kwh=0.0,
            app_state="not_connected",
            soc_pct=None,
            availability_pct=0.0,
        )

        rows = real_data_store.get_intervals_since(_ts(9, 55))
        assert rows[0]["soc_pct"] is None
