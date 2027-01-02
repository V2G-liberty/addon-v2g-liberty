"""Module for local SQLite data storage."""

import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone

import pandas as pd
from appdaemon.plugins.hass.hassapi import Hass

from .log_wrapper import get_class_method_logger

# The numbering was reset in March 2026 (commit a73c0a4): it had climbed to 4
# during pre-release development and was set back to 1 for the first release
# (v0.8.0), after which it has climbed again (2, 3, ...). So a database
# reporting version 4 comes from that old, abandoned line and is in fact OLDER
# in content than version 1 -- not newer; and an old-line database at 3 predates
# the current line's 3 despite the matching number. Never trust the number
# alone: __validate_schema() checks the actual columns and catches any mismatch
# (old-line databases simply fail validation and the data features degrade).
CURRENT_SCHEMA_VERSION = 4

# The tables and columns the code requires, mirroring __create_tables(). Used by
# __validate_schema() to verify what is really in the database, because a version
# number cannot be trusted (see above) and CREATE TABLE IF NOT EXISTS silently
# skips tables that already exist with an outdated set of columns.
EXPECTED_SCHEMA = {
    "schema_version": {"version", "applied_at"},
    "interval_log": {
        "timestamp",
        "energy_kwh",
        "app_state",
        "soc_pct",
        "availability_pct",
        "is_repaired",
        "naive_power_w",
        "naive_soc_pct",
    },
    "price_log": {
        "timestamp",
        "consumption_price_kwh",
        "production_price_kwh",
        "price_rating",
    },
    "reservation_log": {
        "timestamp",
        "start_timestamp",
        "end_timestamp",
        "target_soc_pct",
    },
    "emission_log": {"timestamp", "emission_intensity_kg_mwh"},
    "fm_send_status": {"data_type", "last_sent_up_to"},
    "reference_price_log": {
        "month",
        "delivery_price_eur_kwh",
        "energy_tax_eur_kwh",
        "total_price_eur_kwh",
        "source",
        "fetched_at",
    },
    "grid_interval_log": {
        "timestamp",
        "phase",
        "consumption_kw",
        "production_kw",
        "residential_load_kw",
    },
    "pv_interval_log": {"timestamp", "panel_id", "power_kw"},
    "meter_interval_log": {
        "timestamp",
        "import_kwh",
        "export_kwh",
        "import_total_kwh",
        "export_total_kwh",
    },
}

PRICE_RATING_BINS = [0, 0.15, 0.35, 0.65, 0.85, 1.0]
PRICE_RATING_LABELS = ["very_low", "low", "average", "high", "very_high"]

VALID_GRANULARITIES = ("quarter_hours", "hours", "days", "weeks", "months", "years")

# Priority for app_state tiebreaking (lower number = higher priority).
_APP_STATE_PRIORITY = {
    "error": 1,
    "not_connected": 2,
    "max_boost": 3,
    "charge": 4,
    "discharge": 5,
    "pause": 6,
    "automatic": 7,
    "unknown": 8,
}


def calculate_price_ratings(prices_df: pd.DataFrame) -> pd.Series:
    """Calculate price ratings based on percentile position of consumption price.

    Uses pandas rank(pct=True) + pd.cut() to assign each price a rating
    based on its percentile position within the provided price window.

    Boundaries: [0, 0.15, 0.35, 0.65, 0.85, 1.0]
    Labels: very_low / low / average / high / very_high

    Args:
        prices_df: DataFrame with at least a 'consumption_price_kwh' column.

    Returns:
        Series[str] with price rating labels, same index as input.
    """
    if prices_df.empty:
        return pd.Series(dtype="object")

    pct_ranks = prices_df["consumption_price_kwh"].rank(pct=True)
    ratings = pd.cut(
        pct_ranks,
        bins=PRICE_RATING_BINS,
        labels=PRICE_RATING_LABELS,
        include_lowest=True,
    )
    return ratings.astype(str)


def _period_key(timestamp_str: str, granularity: str) -> str:
    """Compute the period bucket key for a given timestamp and granularity.

    Timestamps are stored in UTC; this function converts to local time
    (via ``c.TZ``) so that day/week/month boundaries align with the
    user's timezone.

    Args:
        timestamp_str: ISO 8601 timestamp string in UTC
            (e.g. "2026-02-21T11:05:00+00:00").
        granularity: One of "quarter_hours", "hours", "days", "weeks",
            "months", "years".

    Returns:
        Period key string in local time. Format depends on granularity:
        - quarter_hours/hours: ISO 8601 timestamp (e.g. "2026-02-21T12:00:00+01:00")
        - day: date string (e.g. "2026-02-21")
        - week: ISO week string (e.g. "2026-W08")
        - month: year-month string (e.g. "2026-02")
        - year: year string (e.g. "2026")
    """
    from . import constants as c

    dt = datetime.fromisoformat(timestamp_str).astimezone(c.TZ)
    if granularity == "quarter_hours":
        quarter_minute = (dt.minute // 15) * 15
        return dt.replace(minute=quarter_minute, second=0, microsecond=0).isoformat()
    if granularity == "hours":
        return dt.replace(minute=0, second=0, microsecond=0).isoformat()
    if granularity == "days":
        return dt.strftime("%Y-%m-%d")
    if granularity == "weeks":
        iso_year, iso_week, _ = dt.isocalendar()
        return f"{iso_year}-W{iso_week:02d}"
    if granularity == "months":
        return dt.strftime("%Y-%m")
    if granularity == "years":
        return dt.strftime("%Y")
    raise ValueError(f"Unknown granularity: {granularity}")


def _dominant_app_state(app_states: list[str]) -> str:
    """Find the dominant app_state using longest contiguous run logic.

    Identifies the longest contiguous run of the same state within the list.
    When runs tie in length, the state with higher priority wins
    (lower number in _APP_STATE_PRIORITY).

    Appends '+' suffix when multiple distinct states are present.

    Args:
        app_states: Ordered list of app_state values from consecutive intervals.

    Returns:
        Dominant state string, optionally with '+' suffix.
    """
    if not app_states:
        return "unknown"

    distinct_states = set(app_states)

    # Find all contiguous runs
    runs: list[tuple[str, int]] = []
    current_state = app_states[0]
    current_length = 1

    for state in app_states[1:]:
        if state == current_state:
            current_length += 1
        else:
            runs.append((current_state, current_length))
            current_state = state
            current_length = 1
    runs.append((current_state, current_length))

    # Find the longest run; tiebreaker: higher priority (lower number)
    best = max(
        runs,
        key=lambda r: (r[1], -_APP_STATE_PRIORITY.get(r[0], 99)),
    )
    dominant = best[0]

    if len(distinct_states) > 1:
        return dominant + "+"
    return dominant


def _dominant_price_rating(ratings: list) -> str | None:
    """Find the most frequent price_rating from a list.

    Args:
        ratings: List of price_rating values (may contain None).

    Returns:
        Most frequent non-None rating, or None if all are None.
    """
    valid = [r for r in ratings if r is not None]
    if not valid:
        return None
    counter = Counter(valid)
    return counter.most_common(1)[0][0]


_DT_HOURS = 5 / 60  # 5-minute interval in hours


def _calculate_savings(intervals: list[dict]) -> dict:
    """Calculate savings vs naive charging for a set of intervals.

    Returns a dict with savings_fixed_eur, savings_dynamic_eur, and
    soc_depletion_correction_eur. Returns None values when insufficient
    data is available (no naive_power_w or no prices).

    Savings = naive_cost - algorithm_cost + soc_depletion_correction.
    The SoC depletion correction compensates for any difference in
    battery state between naive and real charging at the period boundaries.
    """
    from . import constants as c

    # Collect per-interval costs for algorithm and naive scenarios.
    algo_cost_total = 0.0
    naive_cost_dynamic_total = 0.0
    naive_cost_fixed_total = 0.0
    has_naive = False
    has_dynamic_price = False
    has_fixed_price = False

    for i in intervals:
        energy = i["energy_kwh"]
        naive_power = i["naive_power_w"]
        cons_price = i["consumption_price_kwh"]
        ref_price = i["ref_price_kwh"]

        # Algorithm cost (actual energy × actual price).
        if energy is not None and cons_price is not None:
            if energy > 0:
                algo_cost_total += energy * cons_price
            elif energy < 0:
                prod_price = i["production_price_kwh"]
                if prod_price is not None:
                    algo_cost_total -= abs(energy) * prod_price

        if naive_power is None:
            continue
        has_naive = True

        # Naive energy in kWh for this interval.
        naive_kwh = (naive_power / 1000.0) * _DT_HOURS

        # Naive cost on dynamic tariff.
        if cons_price is not None:
            naive_cost_dynamic_total += naive_kwh * cons_price
            has_dynamic_price = True

        # Naive cost on fixed (CBS) tariff.
        if ref_price is not None:
            naive_cost_fixed_total += naive_kwh * ref_price
            has_fixed_price = True

    if not has_naive:
        return {
            "savings_fixed_eur": None,
            "savings_dynamic_eur": None,
        }

    # SoC depletion correction: compensate for difference in battery state.
    # Uses first/last valid SoC values for both real and naive.
    correction = 0.0
    real_socs = [i["soc_pct"] for i in intervals if i["soc_pct"] is not None]
    naive_socs = [
        i["naive_soc_pct"] for i in intervals if i["naive_soc_pct"] is not None
    ]
    if real_socs and naive_socs:
        real_delta = real_socs[-1] - real_socs[0]
        naive_delta = naive_socs[-1] - naive_socs[0]
        soc_diff = naive_delta - real_delta
        capacity = c.CAR_MAX_CAPACITY_IN_KWH
        # Average consumption price for valuation.
        cons_prices = [
            i["consumption_price_kwh"]
            for i in intervals
            if i["consumption_price_kwh"] is not None
        ]
        avg_price = sum(cons_prices) / len(cons_prices) if cons_prices else 0.0
        correction = (soc_diff / 100) * capacity * avg_price

    savings_dynamic = (
        round(naive_cost_dynamic_total - algo_cost_total + correction, 4)
        if has_dynamic_price
        else None
    )
    savings_fixed = (
        round(naive_cost_fixed_total - algo_cost_total + correction, 4)
        if has_fixed_price
        else None
    )

    return {
        "savings_fixed_eur": savings_fixed,
        "savings_dynamic_eur": savings_dynamic,
    }


class DataStore:
    """Local SQLite database for interval, price, and reservation data.

    Stores charging interval data, energy prices, and calendar reservations
    in a local SQLite database. Data is used for user-facing statistics and
    daily batch export to FlexMeasures.

    Database location: /data/v2g_liberty_data.db
    """

    DB_PATH = "/data/v2g_liberty_data.db"

    def __init__(self, hass: Hass):
        self.__log = get_class_method_logger(module_name="data_store")
        self.__connection: sqlite3.Connection | None = None
        self.__log("DataStore initialised (no DB connection yet).")

    @property
    def is_available(self) -> bool:
        """Whether the database connection is open and usable."""
        return self.__connection is not None

    async def initialise(self):
        """Open database, set PRAGMAs, create tables, and check schema version."""
        self.__log("Initialising DataStore.")
        try:
            self.__connection = sqlite3.connect(self.DB_PATH)
            self.__connection.row_factory = sqlite3.Row
            self.__set_pragmas()
            self.__create_tables()
            self.__check_schema_version()
            # Verify the outcome: the version number drives the migration but is
            # not proof that the database is usable.
            self.__validate_schema()
        except Exception:
            self.close()
            raise
        self.__log("DataStore initialised successfully.")

    def __set_pragmas(self):
        """Configure SQLite for flash-friendly operation."""
        cursor = self.__connection.cursor()
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.execute("PRAGMA synchronous = NORMAL")
        cursor.execute("PRAGMA temp_store = MEMORY")
        # Wait (instead of failing immediately with "database is locked") when
        # another connection holds the write lock. The data_repairer runs on its
        # own connection in a background thread; without a generous busy_timeout
        # the shared connection's default of 5s is too short and writes such as
        # upsert_emissions fail during a concurrent repair. 30s matches the
        # repairer's own connection timeout.
        cursor.execute("PRAGMA busy_timeout = 30000")
        cursor.close()

    def __create_tables(self):
        """Create all tables if they don't exist."""
        cursor = self.__connection.cursor()

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER NOT NULL,
                applied_at TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS interval_log (
                timestamp TEXT PRIMARY KEY,
                energy_kwh REAL,
                app_state TEXT NOT NULL,
                soc_pct REAL,
                availability_pct REAL,
                is_repaired INTEGER NOT NULL DEFAULT 0,
                naive_power_w REAL,
                naive_soc_pct REAL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS price_log (
                timestamp TEXT PRIMARY KEY,
                consumption_price_kwh REAL NOT NULL,
                production_price_kwh REAL NOT NULL,
                price_rating TEXT
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS reservation_log (
                timestamp TEXT NOT NULL,
                start_timestamp TEXT NOT NULL,
                end_timestamp TEXT NOT NULL,
                target_soc_pct REAL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS emission_log (
                timestamp TEXT PRIMARY KEY,
                emission_intensity_kg_mwh REAL NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS fm_send_status (
                data_type TEXT PRIMARY KEY,
                last_sent_up_to TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS reference_price_log (
                month TEXT PRIMARY KEY,
                delivery_price_eur_kwh REAL NOT NULL,
                energy_tax_eur_kwh REAL NOT NULL,
                total_price_eur_kwh REAL NOT NULL,
                source TEXT NOT NULL,
                fetched_at TEXT NOT NULL
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS grid_interval_log (
                timestamp TEXT NOT NULL,
                phase INTEGER NOT NULL,
                consumption_kw REAL,
                production_kw REAL,
                residential_load_kw REAL,
                PRIMARY KEY (timestamp, phase)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pv_interval_log (
                timestamp TEXT NOT NULL,
                panel_id TEXT NOT NULL,
                power_kw REAL,
                PRIMARY KEY (timestamp, panel_id)
            )
        """)

        cursor.execute("""
            CREATE TABLE IF NOT EXISTS meter_interval_log (
                timestamp TEXT NOT NULL PRIMARY KEY,
                import_kwh REAL,
                export_kwh REAL,
                import_total_kwh REAL,
                export_total_kwh REAL
            )
        """)

        self.__connection.commit()
        cursor.close()
        self.__log("All tables created/verified.")

    def __check_schema_version(self):
        """Check schema version and run migrations if needed."""
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT version FROM schema_version ORDER BY version DESC LIMIT 1"
        )
        row = cursor.fetchone()

        if row is None:
            # First start: insert initial version
            now = datetime.now(timezone.utc).isoformat()
            cursor.execute(
                "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
                (CURRENT_SCHEMA_VERSION, now),
            )
            self.__connection.commit()
            self.__log(
                f"Database created with schema version {CURRENT_SCHEMA_VERSION}."
            )
        else:
            current_version = row["version"]
            if current_version < CURRENT_SCHEMA_VERSION:
                self.__migrate(current_version, cursor)
            elif current_version > CURRENT_SCHEMA_VERSION:
                self.__log(
                    f"Database schema version {current_version} is newer than "
                    f"expected {CURRENT_SCHEMA_VERSION}. This may cause issues.",
                    level="WARNING",
                )
            else:
                self.__log(f"Database schema version {current_version} is up to date.")

    def __validate_schema(self):
        """Verify the database contains every table and column the code needs.

        A version number cannot be trusted: it may have been reset (see the note
        at CURRENT_SCHEMA_VERSION), left unbumped when columns were added, or a
        migration may have been skipped or interrupted. This checks the actual
        table structure with PRAGMA table_info and raises if anything the code
        requires is missing, so v2g_app can disable data features and prompt the
        user for a database reset instead of crashing later on a missing column.

        Extra tables or columns are not an error: a database from a newer version
        must remain usable on older code.
        """
        cursor = self.__connection.cursor()
        problems = []
        for table, expected_columns in EXPECTED_SCHEMA.items():
            cursor.execute(f"PRAGMA table_info({table})")
            rows = cursor.fetchall()
            if not rows:
                problems.append(f"missing table '{table}'")
                continue
            present_columns = {row["name"] for row in rows}
            missing_columns = expected_columns - present_columns
            if missing_columns:
                columns = ", ".join(sorted(missing_columns))
                problems.append(f"table '{table}' is missing column(s): {columns}")
        cursor.close()

        if problems:
            summary = "; ".join(problems)
            self.__log(
                f"Database schema is incompatible with this version: {summary}.",
                level="ERROR",
            )
            raise RuntimeError(f"Incompatible database schema: {summary}")

        self.__log("Database schema validated.")

    def __migrate(self, from_version: int, cursor):
        """Run schema migrations from from_version to CURRENT_SCHEMA_VERSION."""
        self.__log(
            f"Migrating database from version {from_version} to {CURRENT_SCHEMA_VERSION}."
        )

        if from_version < 2:
            # v2: add grid_interval_log + pv_interval_log tables and rebuild
            # fm_send_status with data_type column.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS grid_interval_log (
                    timestamp TEXT NOT NULL,
                    phase INTEGER NOT NULL,
                    consumption_kw REAL,
                    production_kw REAL,
                    PRIMARY KEY (timestamp, phase)
                )
            """)

            cursor.execute("""
                CREATE TABLE IF NOT EXISTS pv_interval_log (
                    timestamp TEXT NOT NULL,
                    panel_id TEXT NOT NULL,
                    power_kw REAL,
                    PRIMARY KEY (timestamp, panel_id)
                )
            """)

            # Migrate fm_send_status: add data_type column, preserve charger data
            cursor.execute("SELECT last_sent_up_to FROM fm_send_status LIMIT 1")
            existing = cursor.fetchone()
            cursor.execute("DROP TABLE fm_send_status")
            cursor.execute("""
                CREATE TABLE fm_send_status (
                    data_type TEXT PRIMARY KEY,
                    last_sent_up_to TEXT NOT NULL
                )
            """)
            if existing:
                cursor.execute(
                    "INSERT INTO fm_send_status (data_type, last_sent_up_to) "
                    "VALUES (?, ?)",
                    ("charger", existing["last_sent_up_to"]),
                )

            self.__log(
                "Migration v1→v2: created grid_interval_log and "
                "pv_interval_log, rebuilt fm_send_status with data_type column."
            )

        if from_version < 3:
            # v3: add per-phase residential (net household) load to
            # grid_interval_log. __create_tables() runs before this migration, so
            # a v1 database (which had no grid_interval_log) already got the
            # five-column table; only a v2 database still has the four-column
            # table. Guard the ALTER on the column being absent so it is
            # idempotent in both cases.
            grid_columns = {
                row[1] for row in cursor.execute("PRAGMA table_info(grid_interval_log)")
            }
            if "residential_load_kw" not in grid_columns:
                cursor.execute(
                    "ALTER TABLE grid_interval_log ADD COLUMN residential_load_kw REAL"
                )
                self.__log(
                    "Migration v2→v3: added residential_load_kw to grid_interval_log."
                )
            else:
                self.__log(
                    "Migration v2→v3: residential_load_kw already present, skipped."
                )

        if from_version < 4:
            # v4: add meter_interval_log for the aggregate import/export energy
            # derived from the cumulative meter registers. __create_tables()
            # (IF NOT EXISTS) already made it on fresh databases; this covers an
            # existing v3 database.
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS meter_interval_log (
                    timestamp TEXT NOT NULL PRIMARY KEY,
                    import_kwh REAL,
                    export_kwh REAL,
                    import_total_kwh REAL,
                    export_total_kwh REAL
                )
            """)
            self.__log("Migration v3→v4: created meter_interval_log.")

        # Update schema version
        now = datetime.now(timezone.utc).isoformat()
        cursor.execute(
            "INSERT INTO schema_version (version, applied_at) VALUES (?, ?)",
            (CURRENT_SCHEMA_VERSION, now),
        )
        self.__connection.commit()
        self.__log(f"Database migrated to version {CURRENT_SCHEMA_VERSION}.")

        cursor.close()

    @property
    def connection(self) -> sqlite3.Connection | None:
        """Provide read access to the database connection for advanced queries."""
        return self.__connection

    def insert_interval(
        self,
        timestamp: str,
        energy_kwh: float,
        app_state: str,
        soc_pct: float | None,
        availability_pct: float | None,
        is_repaired: bool = False,
    ) -> None:
        """Insert a single interval row into interval_log."""
        if not self.is_available:
            return
        cursor = self.__connection.cursor()
        cursor.execute(
            "INSERT OR REPLACE INTO interval_log "
            "(timestamp, energy_kwh, app_state, soc_pct, "
            "availability_pct, is_repaired) VALUES (?, ?, ?, ?, ?, ?)",
            (
                timestamp,
                energy_kwh,
                app_state,
                soc_pct,
                availability_pct,
                int(is_repaired),
            ),
        )
        self.__connection.commit()
        cursor.close()

    def has_any_intervals(self) -> bool:
        """Return True if interval_log has at least one reviewed row.

        Rows pending review (is_repaired=2) from the historical importer
        are excluded so the UI doesn't show unreviewed data.
        """
        if not self.is_available:
            return False
        cursor = self.__connection.cursor()
        cursor.execute("SELECT 1 FROM interval_log WHERE is_repaired < 2 LIMIT 1")
        result = cursor.fetchone()
        cursor.close()
        return result is not None

    def bulk_insert_or_ignore_intervals(self, rows: list[dict]) -> int:
        """Insert multiple interval rows, skipping timestamps that already exist.

        Returns the number of newly inserted rows.
        """
        if not self.is_available:
            return 0
        cursor = self.__connection.cursor()
        cursor.executemany(
            "INSERT OR IGNORE INTO interval_log "
            "(timestamp, energy_kwh, app_state, soc_pct, availability_pct, "
            "is_repaired) "
            "VALUES (:timestamp, :energy_kwh, :app_state, :soc_pct, "
            ":availability_pct, :is_repaired)",
            rows,
        )
        inserted = cursor.rowcount
        self.__connection.commit()
        cursor.close()
        return inserted

    def delete_historical_intervals(self) -> int:
        """Delete interval_log rows written by the historical importer.

        The historical importer marks its rows with app_state='unknown'.
        Call this before a re-import to remove stale entries so that
        re-imported rows (with the correct local-timezone timestamps) are
        inserted cleanly rather than shadowed by old UTC-format duplicates.

        Returns the number of rows deleted.
        """
        if not self.is_available:
            return 0
        cursor = self.__connection.cursor()
        cursor.execute("DELETE FROM interval_log WHERE app_state = 'unknown'")
        deleted = cursor.rowcount
        self.__connection.commit()
        cursor.close()
        return deleted

    def upsert_prices(
        self, rows: list[tuple], recalculate_ratings: bool = True
    ) -> None:
        """Insert or replace price rows in price_log.

        Each row is a tuple:
        (timestamp, consumption_price_kwh, production_price_kwh, price_rating).
        Uses INSERT OR REPLACE for UPSERT behaviour
        (forecast → definitive price overwrites).

        When recalculate_ratings is True (default), recalculates price_rating
        for the affected 24h window (6h back, 18h forward).
        """
        if not self.is_available:
            return
        cursor = self.__connection.cursor()
        cursor.executemany(
            "INSERT OR REPLACE INTO price_log "
            "(timestamp, consumption_price_kwh, production_price_kwh, "
            "price_rating) VALUES (?, ?, ?, ?)",
            rows,
        )
        self.__connection.commit()
        cursor.close()

        if recalculate_ratings and rows:
            self.__recalculate_ratings_for_window(rows)

        self.__log(f"Upserted {len(rows)} price row(s).")

    def __recalculate_ratings_for_window(self, rows: list[tuple]) -> None:
        """Recalculate price_rating for the 24h window around upserted rows.

        Window: 6h before earliest upserted timestamp to 18h after latest.
        """
        timestamps = [datetime.fromisoformat(row[0]) for row in rows]
        window_start = (min(timestamps) - timedelta(hours=6)).isoformat()
        window_end = (max(timestamps) + timedelta(hours=18)).isoformat()

        prices_df = self.get_prices_in_window(window_start, window_end)
        if prices_df.empty:
            return

        ratings = calculate_price_ratings(prices_df)

        cursor = self.__connection.cursor()
        updates = list(zip(ratings, prices_df["timestamp"]))
        cursor.executemany(
            "UPDATE price_log SET price_rating = ? WHERE timestamp = ?",
            updates,
        )
        self.__connection.commit()
        cursor.close()

    def upsert_emissions(self, rows: list[tuple]) -> None:
        """Insert or replace emission rows in emission_log.

        Each row is a tuple: (timestamp, emission_intensity_kg_mwh).
        Uses INSERT OR REPLACE for UPSERT behaviour.
        """
        if not self.is_available:
            return
        cursor = self.__connection.cursor()
        cursor.executemany(
            "INSERT OR REPLACE INTO emission_log "
            "(timestamp, emission_intensity_kg_mwh) VALUES (?, ?)",
            rows,
        )
        self.__connection.commit()
        cursor.close()
        self.__log(f"Upserted {len(rows)} emission row(s).")

    def upsert_reference_prices(
        self,
        rows: list[tuple[str, float, float, str, str]],
    ) -> None:
        """Insert or replace reference price rows in reference_price_log.

        Each row is a tuple:
            (month, delivery_price_eur_kwh, energy_tax_eur_kwh, source, fetched_at)

        The total_price_eur_kwh is computed as the sum of the two components.
        Uses INSERT OR REPLACE for UPSERT behaviour.
        """
        if not self.is_available:
            return
        enriched = [
            (month, delivery, tax, round(delivery + tax, 6), source, fetched_at)
            for month, delivery, tax, source, fetched_at in rows
        ]
        cursor = self.__connection.cursor()
        cursor.executemany(
            "INSERT OR REPLACE INTO reference_price_log "
            "(month, delivery_price_eur_kwh, energy_tax_eur_kwh, "
            "total_price_eur_kwh, source, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            enriched,
        )
        self.__connection.commit()
        cursor.close()
        self.__log(f"Upserted {len(rows)} reference price row(s).")

    def get_reference_price(self, month: str) -> float | None:
        """Return the total reference price (€/kWh) for the given month (YYYY-MM).

        Falls back to the most recent known price if the requested month is
        not available. Returns None if no reference prices are stored at all.
        """
        if not self.is_available:
            return None
        cursor = self.__connection.cursor()

        # Exact match first.
        cursor.execute(
            "SELECT total_price_eur_kwh FROM reference_price_log WHERE month = ?",
            (month,),
        )
        row = cursor.fetchone()
        if row:
            cursor.close()
            return row["total_price_eur_kwh"]

        # Fallback: most recent price on or before the requested month.
        cursor.execute(
            "SELECT total_price_eur_kwh FROM reference_price_log "
            "WHERE month <= ? ORDER BY month DESC LIMIT 1",
            (month,),
        )
        row = cursor.fetchone()
        cursor.close()
        if row:
            self.__log(
                f"Reference price for {month} not found -- "
                f"using most recent available price as fallback.",
                level="WARNING",
            )
            return row["total_price_eur_kwh"]

        return None

    def update_naive_charging(
        self,
        rows: list[tuple[float, float, str]],
    ) -> None:
        """Update naive charging columns for existing interval_log rows.

        Each row is a tuple: (naive_power_w, naive_soc_pct, timestamp).
        Only updates rows that already exist (no insert).
        """
        if not self.is_available or not rows:
            return
        cursor = self.__connection.cursor()
        cursor.executemany(
            "UPDATE interval_log SET naive_power_w = ?, naive_soc_pct = ? "
            "WHERE timestamp = ?",
            rows,
        )
        self.__connection.commit()
        updated = cursor.rowcount
        cursor.close()
        self.__log(f"Updated {updated} naive charging row(s).", level="DEBUG")

    def get_last_naive_soc(self) -> float | None:
        """Return the most recent naive_soc_pct value, or None if unavailable."""
        if not self.is_available:
            return None
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT naive_soc_pct FROM interval_log "
            "WHERE naive_soc_pct IS NOT NULL "
            "ORDER BY timestamp DESC LIMIT 1"
        )
        row = cursor.fetchone()
        cursor.close()
        return row["naive_soc_pct"] if row else None

    def get_charge_power_factor(self, min_intervals: int = 100) -> float:
        """Calculate the average charge power as a fraction of max charger power.

        Analyses historical charging intervals (excluding low-power intervals
        below 500W) to determine how much of the configured max charge power
        is typically delivered. Returns 0.82 (typical default) if insufficient
        data is available.

        Used by the naive charging simulator for realistic power estimation.
        """
        if not self.is_available:
            return 0.82
        from . import constants as c

        max_power = c.CHARGER_MAX_CHARGE_POWER
        if max_power <= 0:
            return 0.82

        threshold_kwh = 500 / 12000  # 500W in kWh per 5-min interval
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT COUNT(*) AS cnt, AVG(energy_kwh * 12 * 1000) AS avg_w "
            "FROM interval_log "
            "WHERE energy_kwh > ? AND is_repaired < 2",
            (threshold_kwh,),
        )
        row = cursor.fetchone()
        cursor.close()

        if row["cnt"] < min_intervals or row["avg_w"] is None:
            return 0.82

        factor = row["avg_w"] / max_power
        # Clamp to reasonable range (0.5 – 1.0).
        return max(0.5, min(1.0, round(factor, 3)))

    def insert_reservation(
        self,
        timestamp: str,
        start_timestamp: str,
        end_timestamp: str,
        target_soc_pct: float | None = None,
    ) -> None:
        """Insert a reservation snapshot into reservation_log."""
        if not self.is_available:
            return
        cursor = self.__connection.cursor()
        cursor.execute(
            "INSERT INTO reservation_log "
            "(timestamp, start_timestamp, end_timestamp, target_soc_pct) "
            "VALUES (?, ?, ?, ?)",
            (timestamp, start_timestamp, end_timestamp, target_soc_pct),
        )
        self.__connection.commit()
        cursor.close()

    def get_price_at(self, timestamp: str) -> tuple[float, float, str | None] | None:
        """Look up the price and rating for a specific timestamp.

        Returns (consumption_price_kwh, production_price_kwh, price_rating)
        or None if no price exists for the given timestamp.
        """
        if not self.is_available:
            return None
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT consumption_price_kwh, production_price_kwh, price_rating "
            "FROM price_log WHERE timestamp = ?",
            (timestamp,),
        )
        row = cursor.fetchone()
        cursor.close()
        if row is None:
            return None
        return (
            row["consumption_price_kwh"],
            row["production_price_kwh"],
            row["price_rating"],
        )

    def get_prices_in_window(self, start: str, end: str):
        """Retrieve prices within a time window as a pandas DataFrame.

        Returns DataFrame with columns: timestamp, consumption_price_kwh,
        production_price_kwh, price_rating. Used for price_rating
        (re)calculation over a 24-hour window.
        """
        if not self.is_available:
            return pd.DataFrame()
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT timestamp, consumption_price_kwh, production_price_kwh, "
            "price_rating FROM price_log "
            "WHERE timestamp >= ? AND timestamp <= ? "
            "ORDER BY timestamp",
            (start, end),
        )
        rows = cursor.fetchall()
        cursor.close()

        if not rows:
            return pd.DataFrame(
                columns=[
                    "timestamp",
                    "consumption_price_kwh",
                    "production_price_kwh",
                    "price_rating",
                ]
            )

        return pd.DataFrame(
            [dict(row) for row in rows],
        )

    def get_fm_last_sent(self, data_type: str = "charger") -> str | None:
        """Get the timestamp up to which data has been sent to FlexMeasures.

        Args:
            data_type: One of "charger", "grid", "pv".

        Returns the ISO 8601 timestamp, or None if no data has been sent yet.
        """
        if not self.is_available:
            return None
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT last_sent_up_to FROM fm_send_status WHERE data_type = ?",
            (data_type,),
        )
        row = cursor.fetchone()
        cursor.close()
        if row is None:
            return None
        return row["last_sent_up_to"]

    def set_fm_last_sent(self, timestamp: str, data_type: str = "charger") -> None:
        """Update the timestamp up to which data has been sent to FlexMeasures.

        Uses INSERT OR REPLACE for atomic upsert.

        Args:
            timestamp: ISO 8601 timestamp.
            data_type: One of "charger", "grid", "pv".
        """
        if not self.is_available:
            return
        cursor = self.__connection.cursor()
        cursor.execute(
            "INSERT OR REPLACE INTO fm_send_status (data_type, last_sent_up_to) "
            "VALUES (?, ?)",
            (data_type, timestamp),
        )
        self.__connection.commit()
        cursor.close()

    def get_intervals_since(self, since: str) -> list[dict]:
        """Retrieve interval_log rows after the given timestamp.

        Returns a list of dicts with keys: timestamp, energy_kwh,
        soc_pct, availability_pct, app_state. Ordered by timestamp ascending.
        """
        if not self.is_available:
            return []
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT timestamp, energy_kwh, soc_pct, availability_pct, app_state "
            "FROM interval_log "
            "WHERE timestamp > ? AND is_repaired < 2 "
            "ORDER BY timestamp",
            (since,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return [dict(row) for row in rows]

    # ── Grid interval log ─────────────────────────────────────────────

    def insert_grid_interval(
        self,
        timestamp: str,
        phase: int,
        consumption_kw: float | None,
        production_kw: float | None,
        residential_load_kw: float | None = None,
    ):
        """Insert a grid monitoring interval for a single phase."""
        if not self.is_available:
            return
        cursor = self.__connection.cursor()
        cursor.execute(
            "INSERT OR REPLACE INTO grid_interval_log "
            "(timestamp, phase, consumption_kw, production_kw, residential_load_kw) "
            "VALUES (?, ?, ?, ?, ?)",
            (timestamp, phase, consumption_kw, production_kw, residential_load_kw),
        )
        self.__connection.commit()
        cursor.close()

    def get_grid_intervals_since(self, since: str) -> list[dict]:
        """Retrieve grid_interval_log rows after the given timestamp.

        Returns a list of dicts with keys: timestamp, phase, consumption_kw,
        production_kw, residential_load_kw. Ordered by timestamp, phase.
        """
        if not self.is_available:
            return []
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT timestamp, phase, consumption_kw, production_kw, "
            "residential_load_kw "
            "FROM grid_interval_log "
            "WHERE timestamp > ? "
            "ORDER BY timestamp, phase",
            (since,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return [dict(row) for row in rows]

    # ── Meter interval log (aggregate import/export energy) ───────────

    def insert_meter_interval(
        self,
        timestamp: str,
        import_kwh: float | None,
        export_kwh: float | None,
        import_total_kwh: float | None,
        export_total_kwh: float | None,
    ):
        """Insert one interval of aggregate meter energy.

        ``import_kwh`` / ``export_kwh`` are the per-interval increments (sent to
        FM); ``import_total_kwh`` / ``export_total_kwh`` are the cumulative
        register totals at this boundary, kept as the delta baseline so a
        restart does not lose or double-count energy.
        """
        if not self.is_available:
            return
        cursor = self.__connection.cursor()
        cursor.execute(
            "INSERT OR REPLACE INTO meter_interval_log "
            "(timestamp, import_kwh, export_kwh, import_total_kwh, export_total_kwh) "
            "VALUES (?, ?, ?, ?, ?)",
            (timestamp, import_kwh, export_kwh, import_total_kwh, export_total_kwh),
        )
        self.__connection.commit()
        cursor.close()

    def get_meter_intervals_since(self, since: str) -> list[dict]:
        """Retrieve meter_interval_log rows after the given timestamp.

        Returns dicts with keys: timestamp, import_kwh, export_kwh (the
        cumulative totals are baseline-only). Ordered by timestamp.
        """
        if not self.is_available:
            return []
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT timestamp, import_kwh, export_kwh "
            "FROM meter_interval_log "
            "WHERE timestamp > ? "
            "ORDER BY timestamp",
            (since,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return [dict(row) for row in rows]

    def get_last_meter_totals(self) -> tuple:
        """Return the most recent non-null cumulative (import, export) totals.

        Used as the delta baseline after a restart. Each side is taken from the
        latest row where it is present (they can differ if one register was
        momentarily unavailable). Returns ``(None, None)`` when unknown.
        """
        if not self.is_available:
            return (None, None)
        cursor = self.__connection.cursor()

        def _latest(column: str):
            # column is a hard-coded literal, never user input.
            cursor.execute(
                f"SELECT {column} FROM meter_interval_log "
                f"WHERE {column} IS NOT NULL ORDER BY timestamp DESC LIMIT 1"
            )
            row = cursor.fetchone()
            return row[0] if row else None

        result = (_latest("import_total_kwh"), _latest("export_total_kwh"))
        cursor.close()
        return result

    def forget_meter_totals(self, direction: str):
        """Clear the cumulative totals of "import" or "export", because its
        registers changed. The totals only serve as the delta baseline; the
        energy per interval stays."""
        if not self.is_available:
            return
        column = {"import": "import_total_kwh", "export": "export_total_kwh"}[direction]
        cursor = self.__connection.cursor()
        cursor.execute(
            f"UPDATE meter_interval_log SET {column} = NULL WHERE {column} IS NOT NULL"
        )
        self.__connection.commit()
        cursor.close()

    # ── PV interval log ───────────────────────────────────────────────

    def insert_pv_interval(
        self,
        timestamp: str,
        panel_id: str,
        power_kw: float | None,
    ):
        """Insert a PV monitoring interval for a single panel."""
        if not self.is_available:
            return
        cursor = self.__connection.cursor()
        cursor.execute(
            "INSERT OR REPLACE INTO pv_interval_log "
            "(timestamp, panel_id, power_kw) "
            "VALUES (?, ?, ?)",
            (timestamp, panel_id, power_kw),
        )
        self.__connection.commit()
        cursor.close()

    def get_pv_intervals_since(self, since: str) -> list[dict]:
        """Retrieve pv_interval_log rows after the given timestamp.

        Returns a list of dicts with keys: timestamp, panel_id, power_kw.
        Ordered by timestamp, panel_id.
        """
        if not self.is_available:
            return []
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT timestamp, panel_id, power_kw "
            "FROM pv_interval_log "
            "WHERE timestamp > ? "
            "ORDER BY timestamp, panel_id",
            (since,),
        )
        rows = cursor.fetchall()
        cursor.close()
        return [dict(row) for row in rows]

    def get_aggregated_data(self, start: str, end: str, granularity: str) -> list[dict]:
        """Get aggregated data for a time range at the specified granularity.

        Fetches raw interval data with joined prices and emissions, then
        aggregates per period bucket. The return format depends on granularity:

        - quarter_hours (15-min): period_start, app_state, consumption_price,
          production_price, price_rating, soc_pct, energy_wh,
          charge_cost, discharge_revenue
        - hours: period_start, app_state, avg_price, price_rating,
          charge_wh, charge_cost, discharge_wh, discharge_revenue, soc_pct
        - days/weeks/months/years: period_start, availability_pct, charge_kwh,
          charge_cost, discharge_kwh, discharge_revenue, net_kwh, net_cost,
          co2_kg

        Args:
            start: ISO 8601 timestamp, inclusive lower bound.
            end: ISO 8601 timestamp, exclusive upper bound.
            granularity: One of "quarter_hours", "hours", "days", "weeks",
                "months", "years".

        Returns:
            List of dicts, one per period, ordered by period_start.
        """
        if not self.is_available:
            return []
        if granularity not in VALID_GRANULARITIES:
            raise ValueError(
                f"Invalid granularity '{granularity}'. "
                f"Must be one of {VALID_GRANULARITIES}."
            )

        raw = self.__fetch_intervals_with_joins(start, end)
        if not raw:
            return []

        # Group intervals by period bucket
        buckets: dict[str, list[dict]] = {}
        for row in raw:
            key = _period_key(row["timestamp"], granularity)
            buckets.setdefault(key, []).append(row)

        # Aggregate each bucket
        results = []
        for period_start in sorted(buckets):
            intervals = buckets[period_start]
            if granularity == "quarter_hours":
                results.append(self.__aggregate_quarter(period_start, intervals))
            elif granularity == "hours":
                results.append(self.__aggregate_hour(period_start, intervals))
            else:
                results.append(self.__aggregate_period(period_start, intervals))

        return results

    def get_first_available(self) -> str | None:
        """Return the period_start of the oldest row in interval_log.

        Returns the earliest timestamp converted to local time, or None
        if the table is empty. Rows with is_repaired >= 2 are excluded.
        """
        if not self.is_available:
            return None
        from . import constants as c

        cursor = self.__connection.cursor()
        cursor.execute("SELECT MIN(timestamp) FROM interval_log WHERE is_repaired < 2")
        row = cursor.fetchone()
        cursor.close()
        if row is None or row[0] is None:
            return None
        return datetime.fromisoformat(row[0]).astimezone(c.TZ).isoformat()

    def __fetch_intervals_with_joins(self, start: str, end: str) -> list[dict]:
        """Fetch intervals with joined price, emission, and reference price data."""
        cursor = self.__connection.cursor()
        cursor.execute(
            "SELECT i.timestamp, i.energy_kwh, i.app_state, "
            "i.soc_pct, i.availability_pct, i.is_repaired, "
            "i.naive_power_w, i.naive_soc_pct, "
            "p.consumption_price_kwh, p.production_price_kwh, p.price_rating, "
            "e.emission_intensity_kg_mwh, "
            "r.total_price_eur_kwh AS ref_price_kwh "
            "FROM interval_log i "
            "LEFT JOIN price_log p ON i.timestamp = p.timestamp "
            "LEFT JOIN emission_log e ON i.timestamp = e.timestamp "
            "LEFT JOIN reference_price_log r ON r.month = ("
            "  SELECT month FROM reference_price_log "
            "  WHERE month <= strftime('%Y-%m', i.timestamp) "
            "  ORDER BY month DESC LIMIT 1) "
            "WHERE i.timestamp >= ? AND i.timestamp < ? "
            "AND i.is_repaired < 2 "
            "ORDER BY i.timestamp",
            (start, end),
        )
        rows = cursor.fetchall()
        cursor.close()
        return [dict(row) for row in rows]

    @staticmethod
    def __aggregate_quarter(period_start: str, intervals: list[dict]) -> dict:
        """Aggregate intervals for a 15-min quarter period."""
        app_states = [i["app_state"] for i in intervals]
        has_repaired = any(i["is_repaired"] == 1 for i in intervals)

        # Net energy (skip None — no measurement available)
        energy_kwh = sum(
            i["energy_kwh"] for i in intervals if i["energy_kwh"] is not None
        )
        energy_wh = round(energy_kwh * 1000)

        # Average prices (non-null only)
        cons_prices = [
            i["consumption_price_kwh"]
            for i in intervals
            if i["consumption_price_kwh"] is not None
        ]
        prod_prices = [
            i["production_price_kwh"]
            for i in intervals
            if i["production_price_kwh"] is not None
        ]
        consumption_price = sum(cons_prices) / len(cons_prices) if cons_prices else None
        production_price = sum(prod_prices) / len(prod_prices) if prod_prices else None

        # Price rating — most frequent
        ratings = [i["price_rating"] for i in intervals]

        # SoC — last non-null value in the period
        soc_values = [i["soc_pct"] for i in intervals if i["soc_pct"] is not None]
        soc_pct = soc_values[-1] if soc_values else None

        # Financial: charge cost and discharge revenue
        charge_cost = sum(
            i["energy_kwh"] * i["consumption_price_kwh"]
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] > 0
            and i["consumption_price_kwh"] is not None
        )
        discharge_revenue = sum(
            abs(i["energy_kwh"]) * i["production_price_kwh"]
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] < 0
            and i["production_price_kwh"] is not None
        )

        # CO2: energy_kwh × emission_intensity_kg_mwh / 1000 → kg
        charge_co2_kg = sum(
            i["energy_kwh"] * i["emission_intensity_kg_mwh"] / 1000
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] > 0
            and i["emission_intensity_kg_mwh"] is not None
        )
        discharge_co2_kg = sum(
            abs(i["energy_kwh"]) * i["emission_intensity_kg_mwh"] / 1000
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] < 0
            and i["emission_intensity_kg_mwh"] is not None
        )
        co2_kg = charge_co2_kg - discharge_co2_kg

        return {
            "period_start": period_start,
            "app_state": _dominant_app_state(app_states),
            "consumption_price": (
                round(consumption_price, 5) if consumption_price is not None else None
            ),
            "production_price": (
                round(production_price, 5) if production_price is not None else None
            ),
            "price_rating": _dominant_price_rating(ratings),
            "soc_pct": soc_pct,
            "energy_wh": energy_wh,
            "charge_cost": round(charge_cost, 4),
            "discharge_revenue": round(discharge_revenue, 4),
            "charge_co2_kg": round(charge_co2_kg, 1),
            "discharge_co2_kg": round(discharge_co2_kg, 1),
            "co2_kg": round(co2_kg, 1),
            "has_repaired": has_repaired,
            **_calculate_savings(intervals),
        }

    @staticmethod
    def __aggregate_hour(period_start: str, intervals: list[dict]) -> dict:
        """Aggregate intervals for a 1-hour period."""
        app_states = [i["app_state"] for i in intervals]
        has_repaired = any(i["is_repaired"] == 1 for i in intervals)

        # Charge/discharge split (skip None — no measurement available)
        charge_kwh = sum(
            i["energy_kwh"]
            for i in intervals
            if i["energy_kwh"] is not None and i["energy_kwh"] > 0
        )
        discharge_kwh = sum(
            abs(i["energy_kwh"])
            for i in intervals
            if i["energy_kwh"] is not None and i["energy_kwh"] < 0
        )

        charge_cost = sum(
            i["energy_kwh"] * i["consumption_price_kwh"]
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] > 0
            and i["consumption_price_kwh"] is not None
        )
        discharge_revenue = sum(
            abs(i["energy_kwh"]) * i["production_price_kwh"]
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] < 0
            and i["production_price_kwh"] is not None
        )

        # Weighted average price
        total_kwh = charge_kwh + discharge_kwh
        if total_kwh > 0:
            avg_price = (charge_cost + discharge_revenue) / total_kwh
        else:
            # No energy flow — simple average of available consumption prices
            cons = [
                i["consumption_price_kwh"]
                for i in intervals
                if i["consumption_price_kwh"] is not None
            ]
            avg_price = sum(cons) / len(cons) if cons else None

        # Price rating — most frequent
        ratings = [i["price_rating"] for i in intervals]

        # SoC — last non-null value
        soc_values = [i["soc_pct"] for i in intervals if i["soc_pct"] is not None]
        soc_pct = soc_values[-1] if soc_values else None

        # CO2: energy_kwh × emission_intensity_kg_mwh / 1000 → kg
        charge_co2_kg = sum(
            i["energy_kwh"] * i["emission_intensity_kg_mwh"] / 1000
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] > 0
            and i["emission_intensity_kg_mwh"] is not None
        )
        discharge_co2_kg = sum(
            abs(i["energy_kwh"]) * i["emission_intensity_kg_mwh"] / 1000
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] < 0
            and i["emission_intensity_kg_mwh"] is not None
        )
        co2_kg = charge_co2_kg - discharge_co2_kg

        charge_duration_min = sum(
            5 for i in intervals if i["energy_kwh"] is not None and i["energy_kwh"] > 0
        )
        discharge_duration_min = sum(
            5 for i in intervals if i["energy_kwh"] is not None and i["energy_kwh"] < 0
        )

        return {
            "period_start": period_start,
            "app_state": _dominant_app_state(app_states),
            "avg_price": (round(avg_price, 5) if avg_price is not None else None),
            "price_rating": _dominant_price_rating(ratings),
            "charge_wh": round(charge_kwh * 1000),
            "charge_cost": round(charge_cost, 4),
            "charge_co2_kg": round(charge_co2_kg, 1),
            "charge_duration_min": charge_duration_min,
            "discharge_wh": round(discharge_kwh * 1000),
            "discharge_revenue": round(discharge_revenue, 4),
            "discharge_co2_kg": round(discharge_co2_kg, 1),
            "discharge_duration_min": discharge_duration_min,
            "soc_pct": soc_pct,
            "co2_kg": round(co2_kg, 1),
            "has_repaired": has_repaired,
            **_calculate_savings(intervals),
        }

    @staticmethod
    def __aggregate_period(period_start: str, intervals: list[dict]) -> dict:
        """Aggregate intervals for day/week/month/year periods."""
        has_repaired = any(i["is_repaired"] == 1 for i in intervals)

        # Availability — average across intervals with known values
        availability_values = [
            i["availability_pct"]
            for i in intervals
            if i["availability_pct"] is not None
        ]
        avg_availability = (
            sum(availability_values) / len(availability_values)
            if availability_values
            else None
        )

        # Charge/discharge split (skip None — no measurement available)
        charge_kwh = sum(
            i["energy_kwh"]
            for i in intervals
            if i["energy_kwh"] is not None and i["energy_kwh"] > 0
        )
        discharge_kwh = sum(
            abs(i["energy_kwh"])
            for i in intervals
            if i["energy_kwh"] is not None and i["energy_kwh"] < 0
        )

        charge_cost = sum(
            i["energy_kwh"] * i["consumption_price_kwh"]
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] > 0
            and i["consumption_price_kwh"] is not None
        )
        discharge_revenue = sum(
            abs(i["energy_kwh"]) * i["production_price_kwh"]
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] < 0
            and i["production_price_kwh"] is not None
        )

        net_kwh = charge_kwh - discharge_kwh
        net_cost = charge_cost - discharge_revenue

        # CO2: energy_kwh × emission_intensity_kg_mwh / 1000 → kg
        charge_co2_kg = sum(
            i["energy_kwh"] * i["emission_intensity_kg_mwh"] / 1000
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] > 0
            and i["emission_intensity_kg_mwh"] is not None
        )
        discharge_co2_kg = sum(
            abs(i["energy_kwh"]) * i["emission_intensity_kg_mwh"] / 1000
            for i in intervals
            if i["energy_kwh"] is not None
            and i["energy_kwh"] < 0
            and i["emission_intensity_kg_mwh"] is not None
        )
        co2_kg = charge_co2_kg - discharge_co2_kg

        charge_duration_min = sum(
            5 for i in intervals if i["energy_kwh"] is not None and i["energy_kwh"] > 0
        )
        discharge_duration_min = sum(
            5 for i in intervals if i["energy_kwh"] is not None and i["energy_kwh"] < 0
        )

        return {
            "period_start": period_start,
            "availability_pct": (
                round(avg_availability, 1) if avg_availability is not None else None
            ),
            "charge_kwh": round(charge_kwh, 2),
            "charge_cost": round(charge_cost, 4),
            "charge_co2_kg": round(charge_co2_kg, 1),
            "charge_duration_min": charge_duration_min,
            "discharge_kwh": round(discharge_kwh, 2),
            "discharge_revenue": round(discharge_revenue, 4),
            "discharge_co2_kg": round(discharge_co2_kg, 1),
            "discharge_duration_min": discharge_duration_min,
            "net_kwh": round(net_kwh, 2),
            "net_cost": round(net_cost, 4),
            "co2_kg": round(co2_kg, 1),
            "has_repaired": has_repaired,
            **_calculate_savings(intervals),
        }

    def close(self):
        """Close the database connection."""
        if self.__connection:
            self.__connection.close()
            self.__connection = None
            self.__log("Database connection closed.")

    @staticmethod
    def delete_database() -> bool:
        """Delete the database file from disk. Returns True if deleted."""
        import os

        if os.path.exists(DataStore.DB_PATH):
            os.remove(DataStore.DB_PATH)
            return True
        return False
