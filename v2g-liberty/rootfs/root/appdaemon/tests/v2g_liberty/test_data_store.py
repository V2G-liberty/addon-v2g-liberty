"""Unit test (pytest) for data_store module."""

import logging
import sqlite3
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock

import pytest
from appdaemon.plugins.hass.hassapi import Hass

import pandas as pd

from apps.v2g_liberty.data_store import (
    CURRENT_SCHEMA_VERSION,
    DataStore,
    calculate_price_ratings,
)

# pylint: disable=C0116,W0621
# Pylint disabled for:
# C0116 - No docstring needed for pytest test functions
# W0621 - Fixture args shadow names (acceptable in pytest)

# Fixed timezone for deterministic tests
TEST_TZ = timezone(timedelta(hours=1))
TEST_NOW = datetime(2026, 2, 21, 12, 0, 0, tzinfo=TEST_TZ)


@pytest.fixture
def hass():
    return AsyncMock(spec=Hass)


@pytest.fixture
def data_store(hass, tmp_path):
    """Create a DataStore using an in-memory or temp directory database."""
    store = DataStore(hass)
    # Override DB_PATH to use temp directory for test isolation
    store.DB_PATH = str(tmp_path / "test_v2g_liberty_data.db")
    return store


class TestInitialisation:
    @pytest.mark.asyncio
    async def test_initialise_creates_database(self, data_store):
        await data_store.initialise()
        assert data_store.connection is not None

    @pytest.mark.asyncio
    async def test_initialise_sets_wal_journal_mode(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("PRAGMA journal_mode")
        mode = cursor.fetchone()[0]
        cursor.close()
        assert mode == "wal"

    @pytest.mark.asyncio
    async def test_initialise_sets_synchronous_normal(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("PRAGMA synchronous")
        # NORMAL = 1
        value = cursor.fetchone()[0]
        cursor.close()
        assert value == 1

    @pytest.mark.asyncio
    async def test_initialise_sets_temp_store_memory(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("PRAGMA temp_store")
        # MEMORY = 2
        value = cursor.fetchone()[0]
        cursor.close()
        assert value == 2


class TestTableCreation:
    @pytest.mark.asyncio
    async def test_all_five_tables_created(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
        tables = [row[0] for row in cursor.fetchall()]
        cursor.close()
        assert "schema_version" in tables
        assert "interval_log" in tables
        assert "price_log" in tables
        assert "emission_log" in tables
        assert "reservation_log" in tables
        assert "reference_price_log" in tables

    @pytest.mark.asyncio
    async def test_interval_log_columns(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("PRAGMA table_info(interval_log)")
        columns = {row[1]: row[2] for row in cursor.fetchall()}
        cursor.close()
        assert columns["timestamp"] == "TEXT"
        assert "power_kw" not in columns
        assert columns["energy_kwh"] == "REAL"
        assert columns["app_state"] == "TEXT"
        assert columns["soc_pct"] == "REAL"
        assert columns["availability_pct"] == "REAL"
        assert "consumption_price_kwh" not in columns
        assert "production_price_kwh" not in columns
        assert "price_rating" not in columns

    @pytest.mark.asyncio
    async def test_price_log_columns(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("PRAGMA table_info(price_log)")
        columns = {row[1]: row[2] for row in cursor.fetchall()}
        cursor.close()
        assert columns["timestamp"] == "TEXT"
        assert columns["consumption_price_kwh"] == "REAL"
        assert columns["production_price_kwh"] == "REAL"
        assert columns["price_rating"] == "TEXT"

    @pytest.mark.asyncio
    async def test_emission_log_columns(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("PRAGMA table_info(emission_log)")
        columns = {row[1]: row[2] for row in cursor.fetchall()}
        cursor.close()
        assert columns["timestamp"] == "TEXT"
        assert columns["emission_intensity_kg_mwh"] == "REAL"

    @pytest.mark.asyncio
    async def test_emission_log_has_primary_key_on_timestamp(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("PRAGMA table_info(emission_log)")
        pk_columns = [row[1] for row in cursor.fetchall() if row[5] == 1]
        cursor.close()
        assert pk_columns == ["timestamp"]

    @pytest.mark.asyncio
    async def test_reservation_log_columns(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("PRAGMA table_info(reservation_log)")
        columns = {row[1]: row[2] for row in cursor.fetchall()}
        cursor.close()
        assert columns["timestamp"] == "TEXT"
        assert columns["start_timestamp"] == "TEXT"
        assert columns["end_timestamp"] == "TEXT"
        assert columns["target_soc_pct"] == "REAL"

    @pytest.mark.asyncio
    async def test_interval_log_has_primary_key_on_timestamp(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("PRAGMA table_info(interval_log)")
        # Column index 5 is the 'pk' flag (1 = primary key)
        pk_columns = [row[1] for row in cursor.fetchall() if row[5] == 1]
        cursor.close()
        assert pk_columns == ["timestamp"]

    @pytest.mark.asyncio
    async def test_price_log_has_primary_key_on_timestamp(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("PRAGMA table_info(price_log)")
        pk_columns = [row[1] for row in cursor.fetchall() if row[5] == 1]
        cursor.close()
        assert pk_columns == ["timestamp"]


class TestSchemaVersion:
    @pytest.mark.asyncio
    async def test_first_start_inserts_version_1(self, data_store):
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT version, applied_at FROM schema_version")
        row = cursor.fetchone()
        cursor.close()
        assert row is not None
        assert row[0] == CURRENT_SCHEMA_VERSION
        assert row[1].endswith("+00:00")  # Stored as UTC

    @pytest.mark.asyncio
    async def test_second_start_does_not_duplicate_version(self, data_store):
        await data_store.initialise()
        # Close and reinitialise to simulate restart
        data_store.close()
        await data_store.initialise()
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT COUNT(*) FROM schema_version")
        count = cursor.fetchone()[0]
        cursor.close()
        # Should still be exactly one row
        assert count == 1

    @pytest.mark.asyncio
    async def test_second_start_logs_up_to_date(self, data_store, hass, caplog):
        await data_store.initialise()
        data_store.close()
        with caplog.at_level(logging.INFO):
            await data_store.initialise()
        assert "up to date" in caplog.text

    @pytest.mark.asyncio
    async def test_newer_version_logs_warning(self, data_store, hass, caplog):
        await data_store.initialise()
        # Manually bump version to simulate a downgrade scenario
        cursor = data_store.connection.cursor()
        cursor.execute(
            "UPDATE schema_version SET version = ?",
            (CURRENT_SCHEMA_VERSION + 1,),
        )
        data_store.connection.commit()
        cursor.close()
        # Reinitialise
        data_store.close()
        with caplog.at_level(logging.WARNING):
            await data_store.initialise()
        assert "newer than expected" in caplog.text

    @pytest.mark.asyncio
    async def test_fresh_database_passes_validation(self, data_store, caplog):
        """A freshly created database validates cleanly.

        Also guards against EXPECTED_SCHEMA drifting out of sync with
        __create_tables(): if a column were listed as expected but never created,
        this would fail.
        """
        with caplog.at_level(logging.INFO):
            await data_store.initialise()
        assert data_store.is_available
        assert "schema validated" in caplog.text.lower()

    @pytest.mark.asyncio
    async def test_incompatible_schema_raises_and_disables(
        self, data_store, hass, caplog
    ):
        """Ronald's scenario: a pre-existing DB from the old, reset numbering.

        Version reads 4 (from the abandoned numbering) but interval_log lacks
        the naive_* columns and fm_send_status lacks data_type. initialise()
        must raise and leave the store unavailable so v2g_app can degrade
        gracefully instead of crashing later on a missing column.
        """
        con = sqlite3.connect(data_store.DB_PATH)
        con.execute(
            "CREATE TABLE schema_version "
            "(version INTEGER NOT NULL, applied_at TEXT NOT NULL)"
        )
        con.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (4, '2026-01-01')"
        )
        # interval_log without naive_power_w / naive_soc_pct
        con.execute(
            "CREATE TABLE interval_log ("
            "timestamp TEXT PRIMARY KEY, energy_kwh REAL, app_state TEXT NOT NULL, "
            "soc_pct REAL, availability_pct REAL, "
            "is_repaired INTEGER NOT NULL DEFAULT 0)"
        )
        # fm_send_status without data_type
        con.execute("CREATE TABLE fm_send_status (last_sent_up_to TEXT NOT NULL)")
        con.commit()
        con.close()

        with caplog.at_level(logging.ERROR):
            with pytest.raises(RuntimeError):
                await data_store.initialise()

        assert not data_store.is_available
        assert "naive_power_w" in caplog.text
        assert "data_type" in caplog.text

    @pytest.mark.asyncio
    async def test_migrated_v1_database_validates_clean(self, data_store):
        """A genuine v1 database migrates to v2 and then validates cleanly."""
        con = sqlite3.connect(data_store.DB_PATH)
        con.execute(
            "CREATE TABLE schema_version "
            "(version INTEGER NOT NULL, applied_at TEXT NOT NULL)"
        )
        con.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (1, '2026-01-01')"
        )
        # v0.8.0 interval_log already had the naive columns.
        con.execute(
            "CREATE TABLE interval_log ("
            "timestamp TEXT PRIMARY KEY, energy_kwh REAL, app_state TEXT NOT NULL, "
            "soc_pct REAL, availability_pct REAL, "
            "is_repaired INTEGER NOT NULL DEFAULT 0, "
            "naive_power_w REAL, naive_soc_pct REAL)"
        )
        # v1 fm_send_status: single column, migrated to add data_type.
        con.execute("CREATE TABLE fm_send_status (last_sent_up_to TEXT NOT NULL)")
        con.commit()
        con.close()

        await data_store.initialise()

        assert data_store.is_available

    @pytest.mark.asyncio
    async def test_migrated_v2_database_gets_v3_and_v4_changes(self, data_store):
        """A v2 database migrates all the way to v4 in one go, gaining both the
        residential_load_kw column (v3) and the meter_interval_log table (v4)."""
        # Build a valid current DB, then make it look like a real v2: drop
        # everything added since v2 and set the version back to 2.
        await data_store.initialise()
        data_store.connection.execute(
            "ALTER TABLE grid_interval_log DROP COLUMN residential_load_kw"
        )
        data_store.connection.execute("DROP TABLE meter_interval_log")
        data_store.connection.execute("DELETE FROM schema_version")
        data_store.connection.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (2, '2026-05-13')"
        )
        data_store.connection.commit()
        data_store.close()

        # Reinitialise: migrate v2 -> v4 (both intermediate steps) and validate.
        await data_store.initialise()

        assert data_store.is_available
        cols = {
            row[1]
            for row in data_store.connection.execute(
                "PRAGMA table_info(grid_interval_log)"
            )
        }
        assert "residential_load_kw" in cols  # v3 migration
        tables = {
            row[0]
            for row in data_store.connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "meter_interval_log" in tables  # v4 migration
        version = data_store.connection.execute(
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()[0]
        assert version == CURRENT_SCHEMA_VERSION

    @pytest.mark.asyncio
    async def test_migrated_v3_database_gets_meter_interval_log(self, data_store):
        """A v3 database migrates to v4, gaining meter_interval_log."""
        # Build a valid current DB, then make it look like v3: drop the new
        # table and set the version back to 3.
        await data_store.initialise()
        data_store.connection.execute("DROP TABLE meter_interval_log")
        data_store.connection.execute("DELETE FROM schema_version")
        data_store.connection.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (3, '2026-07-01')"
        )
        data_store.connection.commit()
        data_store.close()

        # Reinitialise: migrate v3 -> v4 and validate cleanly.
        await data_store.initialise()

        assert data_store.is_available
        tables = {
            row[0]
            for row in data_store.connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "meter_interval_log" in tables
        version = data_store.connection.execute(
            "SELECT MAX(version) FROM schema_version"
        ).fetchone()[0]
        assert version == CURRENT_SCHEMA_VERSION

    @pytest.mark.asyncio
    async def test_unknown_extra_column_is_allowed(self, data_store):
        """A newer database with an unknown extra column stays usable."""
        await data_store.initialise()
        data_store.connection.execute(
            "ALTER TABLE interval_log ADD COLUMN future_field TEXT"
        )
        data_store.connection.commit()
        data_store.close()

        # Reinitialising must not raise on the unrecognised column.
        await data_store.initialise()
        assert data_store.is_available

    @pytest.mark.asyncio
    async def test_tables_preserved_after_reinitialise(self, data_store):
        """Verify that CREATE TABLE IF NOT EXISTS does not drop existing data."""
        await data_store.initialise()
        # Insert a test row into price_log
        cursor = data_store.connection.cursor()
        cursor.execute(
            "INSERT INTO price_log (timestamp, consumption_price_kwh, "
            "production_price_kwh, price_rating) VALUES (?, ?, ?, ?)",
            ("2026-02-21T12:00:00+01:00", 0.25, 0.10, "average"),
        )
        data_store.connection.commit()
        cursor.close()
        # Reinitialise
        data_store.close()
        await data_store.initialise()
        # Verify data is still there
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT COUNT(*) FROM price_log")
        count = cursor.fetchone()[0]
        cursor.close()
        assert count == 1


class TestClose:
    @pytest.mark.asyncio
    async def test_close_sets_connection_to_none(self, data_store):
        await data_store.initialise()
        data_store.close()
        assert data_store.connection is None

    @pytest.mark.asyncio
    async def test_close_without_initialise_does_not_error(self, data_store):
        # Should not raise
        data_store.close()
        assert data_store.connection is None

    @pytest.mark.asyncio
    async def test_double_close_does_not_error(self, data_store):
        await data_store.initialise()
        data_store.close()
        # Second close should not raise
        data_store.close()
        assert data_store.connection is None


class TestUnavailableDegradation:
    """When the store is unavailable, read methods return neutral values.

    This is what lets the whole app keep running after initialise() fails on an
    incompatible schema, instead of crashing on a query.
    """

    def test_get_fm_last_sent_returns_none_when_unavailable(self, data_store):
        # Never initialised, so no connection.
        assert not data_store.is_available
        assert data_store.get_fm_last_sent("charger") is None

    @pytest.mark.asyncio
    async def test_get_fm_last_sent_returns_none_after_close(self, data_store):
        await data_store.initialise()
        data_store.close()
        assert data_store.get_fm_last_sent("charger") is None


class TestInsertInterval:
    @pytest.mark.asyncio
    async def test_insert_interval_stores_all_fields(self, data_store):
        await data_store.initialise()
        data_store.insert_interval(
            timestamp="2026-02-21T12:00:00+01:00",
            energy_kwh=0.292,
            app_state="automatic",
            soc_pct=55.0,
            availability_pct=100.0,
        )
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT * FROM interval_log")
        row = cursor.fetchone()
        cursor.close()
        assert row["timestamp"] == "2026-02-21T12:00:00+01:00"
        assert row["energy_kwh"] == 0.292
        assert row["app_state"] == "automatic"
        assert row["soc_pct"] == 55.0
        assert row["availability_pct"] == 100.0

    @pytest.mark.asyncio
    async def test_insert_interval_nullable_fields(self, data_store):
        await data_store.initialise()
        data_store.insert_interval(
            timestamp="2026-02-21T12:00:00+01:00",
            energy_kwh=0.0,
            app_state="not_connected",
            soc_pct=None,
            availability_pct=0.0,
        )
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT * FROM interval_log")
        row = cursor.fetchone()
        cursor.close()
        assert row["soc_pct"] is None

    @pytest.mark.asyncio
    async def test_insert_interval_duplicate_timestamp_replaces(self, data_store):
        """A second insert on the same timestamp replaces the earlier row (INSERT OR REPLACE)."""
        await data_store.initialise()
        data_store.insert_interval(
            timestamp="2026-02-21T12:00:00+01:00",
            energy_kwh=0.083,
            app_state="automatic",
            soc_pct=50.0,
            availability_pct=100.0,
        )
        # Second insert with different values — must succeed and overwrite.
        data_store.insert_interval(
            timestamp="2026-02-21T12:00:00+01:00",
            energy_kwh=0.167,
            app_state="charge",
            soc_pct=51.0,
            availability_pct=100.0,
        )
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT energy_kwh, app_state FROM interval_log")
        rows = cursor.fetchall()
        cursor.close()
        assert len(rows) == 1  # only one row; original was replaced
        assert rows[0]["energy_kwh"] == pytest.approx(0.167)
        assert rows[0]["app_state"] == "charge"


class TestUpsertPrices:
    @pytest.mark.asyncio
    async def test_upsert_prices_inserts_rows(self, data_store):
        await data_store.initialise()
        rows = [
            ("2026-02-21T12:00:00+01:00", 0.25, 0.10, "average"),
            ("2026-02-21T12:05:00+01:00", 0.26, 0.11, "average"),
            ("2026-02-21T12:10:00+01:00", 0.30, 0.15, "high"),
        ]
        data_store.upsert_prices(rows)
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT COUNT(*) FROM price_log")
        count = cursor.fetchone()[0]
        cursor.close()
        assert count == 3

    @pytest.mark.asyncio
    async def test_upsert_prices_overwrites_existing(self, data_store):
        """Verify UPSERT: forecast price is overwritten by definitive price."""
        await data_store.initialise()
        # Insert forecast
        data_store.upsert_prices(
            [
                ("2026-02-21T12:00:00+01:00", 0.25, 0.10, "average"),
            ],
            recalculate_ratings=False,
        )
        # Overwrite with definitive
        data_store.upsert_prices(
            [
                ("2026-02-21T12:00:00+01:00", 0.28, 0.12, "high"),
            ],
            recalculate_ratings=False,
        )
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT * FROM price_log")
        row = cursor.fetchone()
        cursor.close()
        assert row["consumption_price_kwh"] == 0.28
        assert row["production_price_kwh"] == 0.12
        assert row["price_rating"] == "high"
        # Should still be exactly one row
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT COUNT(*) FROM price_log")
        count = cursor.fetchone()[0]
        cursor.close()
        assert count == 1

    @pytest.mark.asyncio
    async def test_upsert_prices_with_null_rating(self, data_store):
        await data_store.initialise()
        data_store.upsert_prices(
            [
                ("2026-02-21T12:00:00+01:00", 0.25, 0.10, None),
            ],
            recalculate_ratings=False,
        )
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT price_rating FROM price_log")
        row = cursor.fetchone()
        cursor.close()
        assert row["price_rating"] is None

    @pytest.mark.asyncio
    async def test_upsert_prices_logs_count(self, data_store, hass, caplog):
        await data_store.initialise()
        with caplog.at_level(logging.INFO):
            data_store.upsert_prices(
                [
                    ("2026-02-21T12:00:00+01:00", 0.25, 0.10, None),
                    ("2026-02-21T12:05:00+01:00", 0.26, 0.11, None),
                ]
            )
        assert "2 price row(s)" in caplog.text


class TestInsertReservation:
    @pytest.mark.asyncio
    async def test_insert_reservation_stores_all_fields(self, data_store):
        await data_store.initialise()
        data_store.insert_reservation(
            timestamp="2026-02-21T12:00:00+01:00",
            start_timestamp="2026-02-22T08:00:00+01:00",
            end_timestamp="2026-02-22T17:00:00+01:00",
            target_soc_pct=90.0,
        )
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT * FROM reservation_log")
        row = cursor.fetchone()
        cursor.close()
        assert row["timestamp"] == "2026-02-21T12:00:00+01:00"
        assert row["start_timestamp"] == "2026-02-22T08:00:00+01:00"
        assert row["end_timestamp"] == "2026-02-22T17:00:00+01:00"
        assert row["target_soc_pct"] == 90.0

    @pytest.mark.asyncio
    async def test_insert_reservation_nullable_soc(self, data_store):
        await data_store.initialise()
        data_store.insert_reservation(
            timestamp="2026-02-21T12:00:00+01:00",
            start_timestamp="2026-02-22T08:00:00+01:00",
            end_timestamp="2026-02-22T17:00:00+01:00",
        )
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT target_soc_pct FROM reservation_log")
        row = cursor.fetchone()
        cursor.close()
        assert row["target_soc_pct"] is None


class TestGetPriceAt:
    @pytest.mark.asyncio
    async def test_get_price_at_existing(self, data_store):
        await data_store.initialise()
        data_store.upsert_prices(
            [
                ("2026-02-21T12:00:00+01:00", 0.25, 0.10, "low"),
            ],
            recalculate_ratings=False,
        )
        result = data_store.get_price_at("2026-02-21T12:00:00+01:00")
        assert result == (0.25, 0.10, "low")

    @pytest.mark.asyncio
    async def test_get_price_at_missing(self, data_store):
        await data_store.initialise()
        result = data_store.get_price_at("2026-02-21T12:00:00+01:00")
        assert result is None

    @pytest.mark.asyncio
    async def test_get_price_at_null_rating(self, data_store):
        await data_store.initialise()
        data_store.upsert_prices(
            [
                ("2026-02-21T12:00:00+01:00", 0.25, 0.10, None),
            ],
            recalculate_ratings=False,
        )
        result = data_store.get_price_at("2026-02-21T12:00:00+01:00")
        assert result == (0.25, 0.10, None)


class TestGetPricesInWindow:
    @pytest.mark.asyncio
    async def test_empty_window(self, data_store):
        await data_store.initialise()
        df = data_store.get_prices_in_window(
            "2026-02-21T12:00:00+01:00", "2026-02-21T13:00:00+01:00"
        )
        assert len(df) == 0
        assert list(df.columns) == [
            "timestamp",
            "consumption_price_kwh",
            "production_price_kwh",
            "price_rating",
        ]

    @pytest.mark.asyncio
    async def test_window_returns_matching_rows(self, data_store):
        await data_store.initialise()
        data_store.upsert_prices(
            [
                ("2026-02-21T11:55:00+01:00", 0.20, 0.08, "very_low"),
                ("2026-02-21T12:00:00+01:00", 0.25, 0.10, "average"),
                ("2026-02-21T12:05:00+01:00", 0.26, 0.11, "average"),
                ("2026-02-21T12:10:00+01:00", 0.30, 0.15, "high"),
                ("2026-02-21T12:15:00+01:00", 0.35, 0.20, "very_high"),
            ]
        )
        df = data_store.get_prices_in_window(
            "2026-02-21T12:00:00+01:00", "2026-02-21T12:10:00+01:00"
        )
        assert len(df) == 3
        assert df.iloc[0]["timestamp"] == "2026-02-21T12:00:00+01:00"
        assert df.iloc[2]["timestamp"] == "2026-02-21T12:10:00+01:00"

    @pytest.mark.asyncio
    async def test_window_returns_ordered_by_timestamp(self, data_store):
        await data_store.initialise()
        # Insert out of order
        data_store.upsert_prices(
            [
                ("2026-02-21T12:10:00+01:00", 0.30, 0.15, None),
                ("2026-02-21T12:00:00+01:00", 0.25, 0.10, None),
                ("2026-02-21T12:05:00+01:00", 0.26, 0.11, None),
            ]
        )
        df = data_store.get_prices_in_window(
            "2026-02-21T12:00:00+01:00", "2026-02-21T12:10:00+01:00"
        )
        timestamps = df["timestamp"].tolist()
        assert timestamps == [
            "2026-02-21T12:00:00+01:00",
            "2026-02-21T12:05:00+01:00",
            "2026-02-21T12:10:00+01:00",
        ]

    @pytest.mark.asyncio
    async def test_window_dataframe_has_correct_dtypes(self, data_store):
        await data_store.initialise()
        data_store.upsert_prices(
            [
                ("2026-02-21T12:00:00+01:00", 0.25, 0.10, "low"),
            ],
            recalculate_ratings=False,
        )
        df = data_store.get_prices_in_window(
            "2026-02-21T12:00:00+01:00", "2026-02-21T12:00:00+01:00"
        )
        assert len(df) == 1
        assert df.iloc[0]["consumption_price_kwh"] == 0.25
        assert df.iloc[0]["production_price_kwh"] == 0.10
        assert df.iloc[0]["price_rating"] == "low"


class TestCalculatePriceRatings:
    def test_empty_dataframe(self):
        df = pd.DataFrame(columns=["consumption_price_kwh"])
        result = calculate_price_ratings(df)
        assert len(result) == 0

    def test_twenty_distinct_prices(self):
        """With 20 distinct prices, verify exact rating distribution.

        rank(pct=True) for 20 items gives [0.05, 0.10, ..., 1.0].
        Expected: 3 very_low, 4 low, 6 average, 4 high, 3 very_high.
        """
        prices = [i * 0.01 for i in range(1, 21)]
        df = pd.DataFrame({"consumption_price_kwh": prices})
        result = calculate_price_ratings(df)
        assert list(result[:3]) == ["very_low"] * 3
        assert list(result[3:7]) == ["low"] * 4
        assert list(result[7:13]) == ["average"] * 6
        assert list(result[13:17]) == ["high"] * 4
        assert list(result[17:20]) == ["very_high"] * 3

    def test_all_equal_prices(self):
        """With 20 equal prices, all get 'average' (pct rank ~0.525)."""
        df = pd.DataFrame({"consumption_price_kwh": [0.25] * 20})
        result = calculate_price_ratings(df)
        assert all(r == "average" for r in result)

    def test_single_price(self):
        """A single price gets 'very_high' (rank 1.0)."""
        df = pd.DataFrame({"consumption_price_kwh": [0.25]})
        result = calculate_price_ratings(df)
        assert result.iloc[0] == "very_high"

    def test_two_prices(self):
        """With two distinct prices: lowest gets 'average', highest 'very_high'."""
        df = pd.DataFrame({"consumption_price_kwh": [0.10, 0.30]})
        result = calculate_price_ratings(df)
        # rank(pct=True): [0.5, 1.0] → average, very_high
        assert result.iloc[0] == "average"
        assert result.iloc[1] == "very_high"


class TestUpsertPricesRecalculation:
    @pytest.mark.asyncio
    async def test_upsert_recalculates_ratings_in_db(self, data_store):
        """After upserting with recalculate_ratings=True, DB has calculated ratings."""
        await data_store.initialise()
        # 20 distinct prices → predictable rating distribution
        base = datetime(2026, 2, 21, 12, 0, tzinfo=timezone(timedelta(hours=1)))
        rows = [
            (
                (base + timedelta(minutes=5 * i)).isoformat(),
                0.01 * (i + 1),
                0.005 * (i + 1),
                None,
            )
            for i in range(20)
        ]
        data_store.upsert_prices(rows)

        # Verify ratings in DB
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT price_rating FROM price_log ORDER BY timestamp")
        db_ratings = [row["price_rating"] for row in cursor.fetchall()]
        cursor.close()

        assert db_ratings[:3] == ["very_low"] * 3
        assert db_ratings[3:7] == ["low"] * 4
        assert db_ratings[7:13] == ["average"] * 6
        assert db_ratings[13:17] == ["high"] * 4
        assert db_ratings[17:20] == ["very_high"] * 3

    @pytest.mark.asyncio
    async def test_recalculate_false_preserves_input_rating(self, data_store):
        """With recalculate_ratings=False, input ratings are preserved as-is."""
        await data_store.initialise()
        data_store.upsert_prices(
            [
                ("2026-02-21T12:00:00+01:00", 0.25, 0.10, None),
                ("2026-02-21T12:05:00+01:00", 0.30, 0.15, "custom"),
            ],
            recalculate_ratings=False,
        )
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT price_rating FROM price_log ORDER BY timestamp")
        ratings = [row["price_rating"] for row in cursor.fetchall()]
        cursor.close()
        assert ratings == [None, "custom"]

    @pytest.mark.asyncio
    async def test_overwrite_triggers_recalculation(self, data_store):
        """When forecast is replaced by definitive, ratings are recalculated."""
        await data_store.initialise()
        base = datetime(2026, 2, 21, 12, 0, tzinfo=timezone(timedelta(hours=1)))
        # Insert 3 forecast prices: all equal → all "average"
        forecast_rows = [
            ((base + timedelta(minutes=5 * i)).isoformat(), 0.25, 0.10, None)
            for i in range(3)
        ]
        data_store.upsert_prices(forecast_rows)

        cursor = data_store.connection.cursor()
        cursor.execute("SELECT price_rating FROM price_log ORDER BY timestamp")
        before = [row["price_rating"] for row in cursor.fetchall()]
        cursor.close()
        # 3 equal prices with rank ~0.667 → all "high"
        # (pct rank for 3 equal = 2/3 = 0.667, falls in (0.65, 0.85])
        assert all(r == "high" for r in before)

        # Overwrite middle price with a much lower value
        data_store.upsert_prices(
            [((base + timedelta(minutes=5)).isoformat(), 0.05, 0.02, None)]
        )

        cursor = data_store.connection.cursor()
        cursor.execute("SELECT price_rating FROM price_log ORDER BY timestamp")
        after = [row["price_rating"] for row in cursor.fetchall()]
        cursor.close()
        # Prices by timestamp: 0.25, 0.05, 0.25
        # Ranks (pct): 0.25→0.833, 0.05→0.333, 0.25→0.833
        assert after[0] == "high"  # 0.25: rank 0.833 → (0.65, 0.85]
        assert after[1] == "low"  # 0.05: rank 0.333 → (0.15, 0.35]
        assert after[2] == "high"  # 0.25: rank 0.833 → (0.65, 0.85]
        # Key: the overwritten price now has a different rating than before


class TestUpsertEmissions:
    @pytest.mark.asyncio
    async def test_upsert_emissions_inserts_rows(self, data_store):
        await data_store.initialise()
        rows = [
            ("2026-02-21T12:00:00+01:00", 350.5),
            ("2026-02-21T12:05:00+01:00", 348.2),
            ("2026-02-21T12:10:00+01:00", 345.0),
        ]
        data_store.upsert_emissions(rows)
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT COUNT(*) FROM emission_log")
        count = cursor.fetchone()[0]
        cursor.close()
        assert count == 3

    @pytest.mark.asyncio
    async def test_upsert_emissions_stores_correct_values(self, data_store):
        await data_store.initialise()
        data_store.upsert_emissions([("2026-02-21T12:00:00+01:00", 350.5)])
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT * FROM emission_log")
        row = cursor.fetchone()
        cursor.close()
        assert row["timestamp"] == "2026-02-21T12:00:00+01:00"
        assert row["emission_intensity_kg_mwh"] == 350.5

    @pytest.mark.asyncio
    async def test_upsert_emissions_overwrites_existing(self, data_store):
        await data_store.initialise()
        data_store.upsert_emissions([("2026-02-21T12:00:00+01:00", 350.5)])
        data_store.upsert_emissions([("2026-02-21T12:00:00+01:00", 360.0)])
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT * FROM emission_log")
        row = cursor.fetchone()
        cursor.close()
        assert row["emission_intensity_kg_mwh"] == 360.0
        cursor = data_store.connection.cursor()
        cursor.execute("SELECT COUNT(*) FROM emission_log")
        count = cursor.fetchone()[0]
        cursor.close()
        assert count == 1

    @pytest.mark.asyncio
    async def test_upsert_emissions_logs_count(self, data_store, hass, caplog):
        await data_store.initialise()
        with caplog.at_level(logging.INFO):
            data_store.upsert_emissions(
                [
                    ("2026-02-21T12:00:00+01:00", 350.5),
                    ("2026-02-21T12:05:00+01:00", 348.2),
                ]
            )
        assert "2 emission row(s)" in caplog.text


class TestUpsertReferencePrices:
    # Helper: insert a single reference price row.
    def _insert(self, store, month, delivery=0.10, tax=0.15, source="cbs"):
        store.upsert_reference_prices(
            [(month, delivery, tax, source, "2026-03-01T00:00:00+00:00")]
        )

    @pytest.mark.asyncio
    async def test_upsert_inserts_row(self, data_store):
        await data_store.initialise()
        self._insert(data_store, "2026-01")
        cursor = data_store._DataStore__connection.cursor()
        cursor.execute("SELECT COUNT(*) FROM reference_price_log")
        assert cursor.fetchone()[0] == 1

    @pytest.mark.asyncio
    async def test_upsert_stores_correct_components(self, data_store):
        await data_store.initialise()
        self._insert(data_store, "2026-01", delivery=0.12, tax=0.18)
        cursor = data_store._DataStore__connection.cursor()
        cursor.execute("SELECT * FROM reference_price_log WHERE month = '2026-01'")
        row = dict(cursor.fetchone())
        assert row["delivery_price_eur_kwh"] == pytest.approx(0.12)
        assert row["energy_tax_eur_kwh"] == pytest.approx(0.18)
        assert row["total_price_eur_kwh"] == pytest.approx(0.30)

    @pytest.mark.asyncio
    async def test_upsert_computes_total_as_sum(self, data_store):
        await data_store.initialise()
        self._insert(data_store, "2026-02", delivery=0.09, tax=0.14)
        cursor = data_store._DataStore__connection.cursor()
        cursor.execute(
            "SELECT total_price_eur_kwh FROM reference_price_log WHERE month = '2026-02'"
        )
        assert cursor.fetchone()[0] == pytest.approx(0.23)

    @pytest.mark.asyncio
    async def test_upsert_overwrites_existing_month(self, data_store):
        await data_store.initialise()
        self._insert(data_store, "2026-01", delivery=0.10, tax=0.15)
        self._insert(data_store, "2026-01", delivery=0.11, tax=0.16)
        cursor = data_store._DataStore__connection.cursor()
        cursor.execute(
            "SELECT COUNT(*) FROM reference_price_log WHERE month = '2026-01'"
        )
        assert cursor.fetchone()[0] == 1
        cursor.execute(
            "SELECT total_price_eur_kwh FROM reference_price_log WHERE month = '2026-01'"
        )
        assert cursor.fetchone()[0] == pytest.approx(0.27)

    @pytest.mark.asyncio
    async def test_upsert_multiple_months(self, data_store):
        await data_store.initialise()
        data_store.upsert_reference_prices(
            [
                ("2026-01", 0.10, 0.15, "cbs", "2026-03-01T00:00:00+00:00"),
                ("2026-02", 0.11, 0.16, "cbs", "2026-03-01T00:00:00+00:00"),
                ("2026-03", 0.12, 0.17, "cbs", "2026-03-01T00:00:00+00:00"),
            ]
        )
        cursor = data_store._DataStore__connection.cursor()
        cursor.execute("SELECT COUNT(*) FROM reference_price_log")
        assert cursor.fetchone()[0] == 3

    @pytest.mark.asyncio
    async def test_upsert_logs_count(self, data_store, hass, caplog):
        await data_store.initialise()
        with caplog.at_level(logging.INFO):
            data_store.upsert_reference_prices(
                [
                    ("2026-01", 0.10, 0.15, "cbs", "2026-03-01T00:00:00+00:00"),
                    ("2026-02", 0.11, 0.16, "cbs", "2026-03-01T00:00:00+00:00"),
                ]
            )
        assert "2 reference price row(s)" in caplog.text


class TestGetReferencePrice:
    def _insert(self, store, month, delivery=0.10, tax=0.15, source="cbs"):
        store.upsert_reference_prices(
            [(month, delivery, tax, source, "2026-03-01T00:00:00+00:00")]
        )

    @pytest.mark.asyncio
    async def test_exact_month_match(self, data_store):
        await data_store.initialise()
        self._insert(data_store, "2026-01", delivery=0.12, tax=0.18)
        price = data_store.get_reference_price("2026-01")
        assert price == pytest.approx(0.30)

    @pytest.mark.asyncio
    async def test_fallback_to_most_recent_earlier_month(self, data_store):
        await data_store.initialise()
        self._insert(data_store, "2026-01", delivery=0.10, tax=0.15)
        self._insert(data_store, "2026-02", delivery=0.11, tax=0.16)
        # Request a future month not yet in DB.
        price = data_store.get_reference_price("2026-06")
        assert price == pytest.approx(0.27)  # 2026-02 is latest ≤ 2026-06

    @pytest.mark.asyncio
    async def test_fallback_logs_warning(self, data_store, hass, caplog):
        await data_store.initialise()
        self._insert(data_store, "2026-01")
        with caplog.at_level(logging.WARNING):
            data_store.get_reference_price("2026-06")
        assert "fallback" in caplog.text

    @pytest.mark.asyncio
    async def test_returns_none_when_no_data(self, data_store):
        await data_store.initialise()
        assert data_store.get_reference_price("2026-01") is None

    @pytest.mark.asyncio
    async def test_returns_none_when_only_future_data(self, data_store):
        # Only future months stored — request an older month → no fallback possible.
        await data_store.initialise()
        self._insert(data_store, "2026-06")
        assert data_store.get_reference_price("2026-01") is None


class TestGridIntervalLog:
    @pytest.mark.asyncio
    async def test_insert_and_retrieve(self, data_store):
        await data_store.initialise()

        data_store.insert_grid_interval("2026-05-01T12:00:00+02:00", 1, 1.5, 0.0)
        data_store.insert_grid_interval("2026-05-01T12:00:00+02:00", 2, 0.8, 0.1)
        data_store.insert_grid_interval("2026-05-01T12:00:00+02:00", 3, 0.3, 0.0)

        rows = data_store.get_grid_intervals_since("2026-05-01T11:00:00+02:00")
        assert len(rows) == 3
        assert rows[0]["phase"] == 1
        assert rows[0]["consumption_kw"] == 1.5
        assert rows[0]["production_kw"] == 0.0
        assert rows[1]["phase"] == 2
        assert rows[2]["phase"] == 3

    @pytest.mark.asyncio
    async def test_insert_and_retrieve_residential_load(self, data_store):
        await data_store.initialise()

        data_store.insert_grid_interval("2026-05-01T12:00:00+02:00", 1, 1.5, 0.0, 0.9)

        rows = data_store.get_grid_intervals_since("2026-05-01T11:00:00+02:00")
        assert len(rows) == 1
        assert rows[0]["residential_load_kw"] == 0.9

    @pytest.mark.asyncio
    async def test_residential_load_defaults_to_none(self, data_store):
        await data_store.initialise()

        # Not passing residential_load_kw leaves it NULL.
        data_store.insert_grid_interval("2026-05-01T12:00:00+02:00", 1, 1.5, 0.0)

        rows = data_store.get_grid_intervals_since("2026-05-01T11:00:00+02:00")
        assert len(rows) == 1
        assert rows[0]["residential_load_kw"] is None

    @pytest.mark.asyncio
    async def test_retrieve_filters_by_timestamp(self, data_store):
        await data_store.initialise()

        data_store.insert_grid_interval("2026-05-01T12:00:00+02:00", 1, 1.0, 0.0)
        data_store.insert_grid_interval("2026-05-01T12:05:00+02:00", 1, 2.0, 0.0)

        rows = data_store.get_grid_intervals_since("2026-05-01T12:00:00+02:00")
        assert len(rows) == 1
        assert rows[0]["consumption_kw"] == 2.0

    @pytest.mark.asyncio
    async def test_upsert_overwrites(self, data_store):
        await data_store.initialise()

        data_store.insert_grid_interval("2026-05-01T12:00:00+02:00", 1, 1.0, 0.0)
        data_store.insert_grid_interval("2026-05-01T12:00:00+02:00", 1, 9.9, 0.5)

        rows = data_store.get_grid_intervals_since("2026-05-01T11:00:00+02:00")
        assert len(rows) == 1
        assert rows[0]["consumption_kw"] == 9.9
        assert rows[0]["production_kw"] == 0.5

    @pytest.mark.asyncio
    async def test_retrieve_empty(self, data_store):
        await data_store.initialise()

        rows = data_store.get_grid_intervals_since("2026-05-01T12:00:00+02:00")
        assert rows == []

    @pytest.mark.asyncio
    async def test_none_values(self, data_store):
        await data_store.initialise()

        data_store.insert_grid_interval("2026-05-01T12:00:00+02:00", 1, None, None)

        rows = data_store.get_grid_intervals_since("2026-05-01T11:00:00+02:00")
        assert len(rows) == 1
        assert rows[0]["consumption_kw"] is None
        assert rows[0]["production_kw"] is None


class TestPvIntervalLog:
    @pytest.mark.asyncio
    async def test_insert_and_retrieve(self, data_store):
        await data_store.initialise()

        data_store.insert_pv_interval("2026-05-01T12:00:00+02:00", "sp_1", 2.4)
        data_store.insert_pv_interval("2026-05-01T12:00:00+02:00", "sp_2", 1.1)
        data_store.insert_pv_interval("2026-05-01T12:05:00+02:00", "sp_1", 2.6)

        rows = data_store.get_pv_intervals_since("2026-05-01T11:00:00+02:00")
        assert len(rows) == 3
        assert rows[0] == {
            "timestamp": "2026-05-01T12:00:00+02:00",
            "panel_id": "sp_1",
            "power_kw": 2.4,
        }
        assert rows[1]["panel_id"] == "sp_2"
        assert rows[2]["timestamp"] == "2026-05-01T12:05:00+02:00"

    @pytest.mark.asyncio
    async def test_retrieve_filters_by_timestamp(self, data_store):
        await data_store.initialise()

        data_store.insert_pv_interval("2026-05-01T12:00:00+02:00", "sp_1", 1.0)
        data_store.insert_pv_interval("2026-05-01T12:05:00+02:00", "sp_1", 2.0)

        rows = data_store.get_pv_intervals_since("2026-05-01T12:00:00+02:00")
        assert len(rows) == 1
        assert rows[0]["power_kw"] == 2.0

    @pytest.mark.asyncio
    async def test_upsert_overwrites(self, data_store):
        await data_store.initialise()

        data_store.insert_pv_interval("2026-05-01T12:00:00+02:00", "sp_1", 1.0)
        data_store.insert_pv_interval("2026-05-01T12:00:00+02:00", "sp_1", 9.9)

        rows = data_store.get_pv_intervals_since("2026-05-01T11:00:00+02:00")
        assert len(rows) == 1
        assert rows[0]["power_kw"] == 9.9

    @pytest.mark.asyncio
    async def test_retrieve_empty(self, data_store):
        await data_store.initialise()

        rows = data_store.get_pv_intervals_since("2026-05-01T12:00:00+02:00")
        assert rows == []

    @pytest.mark.asyncio
    async def test_none_power(self, data_store):
        await data_store.initialise()

        data_store.insert_pv_interval("2026-05-01T12:00:00+02:00", "sp_1", None)

        rows = data_store.get_pv_intervals_since("2026-05-01T11:00:00+02:00")
        assert len(rows) == 1
        assert rows[0]["power_kw"] is None


class TestMeterIntervalLog:
    @pytest.mark.asyncio
    async def test_insert_and_retrieve(self, data_store):
        await data_store.initialise()

        data_store.insert_meter_interval(
            "2026-05-01T12:00:00+02:00", 0.25, 0.0, 18441.05, 5000.0
        )
        rows = data_store.get_meter_intervals_since("2026-05-01T11:00:00+02:00")
        assert len(rows) == 1
        assert rows[0]["import_kwh"] == 0.25
        assert rows[0]["export_kwh"] == 0.0
        # Cumulative totals are baseline-only, not returned by get_since.
        assert "import_total_kwh" not in rows[0]

    @pytest.mark.asyncio
    async def test_get_last_totals_returns_latest_non_null(self, data_store):
        await data_store.initialise()

        data_store.insert_meter_interval(
            "2026-05-01T12:00:00+02:00", 0.25, 0.0, 18441.05, 5000.0
        )
        # Later row where the import register was unavailable (total None):
        # get_last_meter_totals falls back to the last known import total.
        data_store.insert_meter_interval(
            "2026-05-01T12:05:00+02:00", None, 0.1, None, 5000.1
        )
        assert data_store.get_last_meter_totals() == (18441.05, 5000.1)

    @pytest.mark.asyncio
    async def test_forget_totals_of_one_direction(self, data_store):
        """Every row, or an older total would become the baseline."""
        await data_store.initialise()
        for minute, total in (("00", 5000.0), ("05", 5000.1)):
            data_store.insert_meter_interval(
                f"2026-05-01T12:{minute}:00+02:00", 0.25, 0.1, 18441.0, total
            )

        data_store.forget_meter_totals("export")

        assert data_store.get_last_meter_totals() == (18441.0, None)
        rows = data_store.get_meter_intervals_since("2026-05-01T11:00:00+02:00")
        assert [(r["import_kwh"], r["export_kwh"]) for r in rows] == [(0.25, 0.1)] * 2

    @pytest.mark.asyncio
    async def test_get_last_totals_empty(self, data_store):
        await data_store.initialise()
        assert data_store.get_last_meter_totals() == (None, None)

    @pytest.mark.asyncio
    async def test_retrieve_filters_by_timestamp(self, data_store):
        await data_store.initialise()
        data_store.insert_meter_interval(
            "2026-05-01T10:00:00+02:00", 0.1, 0.0, 1.0, 0.0
        )
        data_store.insert_meter_interval(
            "2026-05-01T12:00:00+02:00", 0.2, 0.0, 1.2, 0.0
        )
        rows = data_store.get_meter_intervals_since("2026-05-01T11:00:00+02:00")
        assert len(rows) == 1
        assert rows[0]["timestamp"] == "2026-05-01T12:00:00+02:00"


class TestSchemaMigration:
    @pytest.mark.asyncio
    async def test_schema_version_is_current(self, data_store):
        await data_store.initialise()

        cursor = data_store.connection.cursor()
        cursor.execute(
            "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
        )
        row = cursor.fetchone()
        assert row["version"] == CURRENT_SCHEMA_VERSION
