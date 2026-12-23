"""Unit tests for grid connection and charger phase settings in V2GLibertyGlobals."""

import asyncio
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals


@pytest.fixture
def log_mock():
    return Mock()


@pytest.fixture
def settings_manager_mock():
    mock = Mock()
    store = {}

    def fake_store_object(key, data):
        store[key] = data

    def fake_get_object(key):
        return store.get(key, None)

    mock.store_object = Mock(side_effect=fake_store_object)
    mock.get_object = Mock(side_effect=fake_get_object)
    return mock


@pytest.fixture
def hass_mock():
    mock = Mock()
    mock.fire_event = Mock()
    mock.listen_state = Mock(return_value="listen_handle")
    mock.run_in = Mock(return_value="timer_handle")
    mock.cancel_listen_state = Mock()
    mock.cancel_timer = Mock()
    return mock


@pytest.fixture
def fm_client_mock():
    """Mock FM client app — defaults to not connected (client=None)."""
    mock = MagicMock()
    mock.client = None
    mock.set_asset_attributes = AsyncMock()
    return mock


@pytest.fixture
def globals_instance(log_mock, settings_manager_mock, hass_mock, fm_client_mock):
    """Create a V2GLibertyGlobals instance with mocked dependencies."""
    instance = object.__new__(V2GLibertyGlobals)
    # Use the name-mangled attribute for the private __log method
    instance._V2GLibertyGlobals__log = log_mock
    instance.v2g_settings = settings_manager_mock
    instance.hass = hass_mock
    instance.fm_client_app = fm_client_mock
    instance.event_bus = MagicMock()
    # Provisioning rebuilds the flex-context; that has its own tests.
    instance._V2GLibertyGlobals__set_fm_optimisation_context = AsyncMock()
    return instance


class TestInitialiseGridConnectionSettings:
    def test_no_config_sets_defaults(self, globals_instance, settings_manager_mock):
        """When no grid connection is configured, constants get default values."""
        # Store is empty → get_object returns None

        globals_instance._V2GLibertyGlobals__initialise_grid_connection_settings()

        assert c.GRID_PHASES == 3
        assert c.GRID_CAPACITY_PER_PHASE == 25
        assert c.GRID_CONSUMPTION_ENTITIES == []
        assert c.GRID_PRODUCTION_ENTITIES == []

    def test_loads_existing_config(self, globals_instance, settings_manager_mock):
        """When grid connection is configured, constants are set from stored data."""
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 1,
                "capacity_per_phase": 40,
                "consumption_entities": ["sensor.grid_consumption_l1"],
                "production_entities": ["sensor.grid_production_l1"],
            },
        )

        globals_instance._V2GLibertyGlobals__initialise_grid_connection_settings()

        assert c.GRID_PHASES == 1
        assert c.GRID_CAPACITY_PER_PHASE == 40
        assert c.GRID_CONSUMPTION_ENTITIES == ["sensor.grid_consumption_l1"]
        assert c.GRID_PRODUCTION_ENTITIES == ["sensor.grid_production_l1"]

    def test_loads_3_phase_config(self, globals_instance, settings_manager_mock):
        """3-phase config loads all three entities per list."""
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": [
                    "sensor.grid_cons_l1",
                    "sensor.grid_cons_l2",
                    "sensor.grid_cons_l3",
                ],
                "production_entities": [
                    "sensor.grid_prod_l1",
                    "sensor.grid_prod_l2",
                    "sensor.grid_prod_l3",
                ],
            },
        )

        globals_instance._V2GLibertyGlobals__initialise_grid_connection_settings()

        assert c.GRID_PHASES == 3
        assert len(c.GRID_CONSUMPTION_ENTITIES) == 3
        assert len(c.GRID_PRODUCTION_ENTITIES) == 3

    def test_partial_config_uses_defaults(
        self, globals_instance, settings_manager_mock
    ):
        """Missing fields in stored config fall back to defaults."""
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 1,
                "consumption_entities": ["sensor.grid_consumption_l1"],
                "production_entities": ["sensor.grid_production_l1"],
            },
        )

        globals_instance._V2GLibertyGlobals__initialise_grid_connection_settings()

        assert c.GRID_PHASES == 1
        # capacity_per_phase missing → default
        assert c.GRID_CAPACITY_PER_PHASE == 25


class TestSaveGridConnectionSettings:
    @pytest.mark.asyncio
    async def test_save_valid_1_phase(
        self, globals_with_fm, settings_manager_mock, hass_mock
    ):
        """Valid 1-phase config is stored and constants are set (FM connected)."""
        data = {
            "phases": 1,
            "capacity_per_phase": 40,
            "consumption_entities": ["sensor.grid_cons_l1"],
            "production_entities": ["sensor.grid_prod_l1"],
        }

        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event", data, {}
        )

        # grid_connection stored + charger_phase cleared (new config, no previous).
        # Energy registers default to empty when the save omits them.
        expected = {**data, "consumption_registers": [], "production_registers": []}
        assert (
            ("grid_connection", expected),
        ) in settings_manager_mock.store_object.call_args_list
        hass_mock.fire_event.assert_called_with("save_grid_connection_settings.result")
        assert c.GRID_PHASES == 1

    @pytest.mark.asyncio
    async def test_save_valid_3_phase(
        self, globals_with_fm, settings_manager_mock, hass_mock
    ):
        """Valid 3-phase config is stored (FM connected)."""
        data = {
            "phases": 3,
            "capacity_per_phase": 25,
            "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
            "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
        }

        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event", data, {}
        )

        # grid_connection stored (+ charger_phase cleared since no previous config).
        # Energy registers default to empty when the save omits them.
        expected = {**data, "consumption_registers": [], "production_registers": []}
        assert (
            ("grid_connection", expected),
        ) in settings_manager_mock.store_object.call_args_list
        assert c.GRID_PHASES == 3

    @pytest.mark.asyncio
    async def test_save_emits_grid_settings_changed(self, globals_with_fm):
        """A successful save signals data_monitor to re-register listeners."""
        data = {
            "phases": 1,
            "capacity_per_phase": 40,
            "consumption_entities": ["sensor.grid_cons_l1"],
            "production_entities": ["sensor.grid_prod_l1"],
        }

        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event", data, {}
        )

        globals_with_fm.event_bus.emit_event.assert_called_once_with(
            "grid_settings_changed"
        )

    @pytest.mark.asyncio
    async def test_save_invalid_phases(
        self, globals_instance, settings_manager_mock, hass_mock
    ):
        """Invalid phases value is rejected."""
        data = {
            "phases": 2,
            "capacity_per_phase": 25,
            "consumption_entities": ["sensor.l1", "sensor.l2"],
            "production_entities": ["sensor.p1", "sensor.p2"],
        }

        await globals_instance._V2GLibertyGlobals__save_grid_connection_settings(
            "event", data, {}
        )

        settings_manager_mock.store_object.assert_not_called()
        hass_mock.fire_event.assert_called_with(
            "save_grid_connection_settings.result",
            error="phases must be 1 or 3",
        )

    @pytest.mark.asyncio
    async def test_save_invalid_capacity(
        self, globals_instance, settings_manager_mock, hass_mock
    ):
        """Zero or negative capacity is rejected."""
        data = {
            "phases": 1,
            "capacity_per_phase": 0,
            "consumption_entities": ["sensor.l1"],
            "production_entities": ["sensor.p1"],
        }

        await globals_instance._V2GLibertyGlobals__save_grid_connection_settings(
            "event", data, {}
        )

        settings_manager_mock.store_object.assert_not_called()
        hass_mock.fire_event.assert_called_with(
            "save_grid_connection_settings.result",
            error="capacity_per_phase must be a positive number",
        )

    @pytest.mark.asyncio
    async def test_save_entity_count_mismatch(
        self, globals_instance, settings_manager_mock, hass_mock
    ):
        """Entity list length must match phase count."""
        data = {
            "phases": 3,
            "capacity_per_phase": 25,
            "consumption_entities": ["sensor.l1"],  # only 1 instead of 3
            "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
        }

        await globals_instance._V2GLibertyGlobals__save_grid_connection_settings(
            "event", data, {}
        )

        settings_manager_mock.store_object.assert_not_called()
        hass_mock.fire_event.assert_called_with(
            "save_grid_connection_settings.result",
            error="Expected 3 entity/entities per list",
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "consumption, production",
        [
            # A signed sensor for consumption and production cancels out.
            (
                ["sensor.l1", "sensor.l2", "sensor.l3"],
                ["sensor.p1", "sensor.l2", "sensor.p3"],
            ),
            # One sensor for two phases hides the other phase.
            (
                ["sensor.l1", "sensor.l2", "sensor.l2"],
                ["sensor.p1", "sensor.p2", "sensor.p3"],
            ),
        ],
        ids=["in-both-lists", "for-two-phases"],
    )
    async def test_save_refuses_a_sensor_chosen_twice(
        self,
        globals_instance,
        settings_manager_mock,
        hass_mock,
        consumption,
        production,
    ):
        """A sensor chosen twice hides a phase or a direction from the fuse
        guard. The dialog shows the error as-is, so it names the sensor and
        says what to do instead."""
        data = {
            "phases": 3,
            "capacity_per_phase": 25,
            "consumption_entities": consumption,
            "production_entities": production,
        }

        await globals_instance._V2GLibertyGlobals__save_grid_connection_settings(
            "event", data, {}
        )

        settings_manager_mock.store_object.assert_not_called()
        (event,), kwargs = hass_mock.fire_event.call_args
        assert event == "save_grid_connection_settings.result"
        assert "sensor.l2" in kwargs["error"]
        assert "template sensors" in kwargs["error"]
        assert "Load balancing" in kwargs["error"]


class TestSaveGridConnectionBlocking:
    """FM provisioning is blocking: on FM failure nothing is persisted, the
    c.GRID_* constants are left unchanged, and the UI gets an fm_error."""

    @staticmethod
    def _payload():
        return {
            "phases": 1,
            "capacity_per_phase": 25,
            "consumption_entities": ["sensor.l1"],
            "production_entities": ["sensor.p1"],
        }

    @staticmethod
    def _snapshot():
        return (
            c.GRID_PHASES,
            c.GRID_CAPACITY_PER_PHASE,
            c.GRID_CONSUMPTION_ENTITIES,
            c.GRID_PRODUCTION_ENTITIES,
        )

    @staticmethod
    def _seed_constants():
        c.GRID_PHASES = 3
        c.GRID_CAPACITY_PER_PHASE = 99
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.keep"]
        c.GRID_PRODUCTION_ENTITIES = ["sensor.keep2"]

    @staticmethod
    def _assert_fm_error(hass_mock):
        args, kwargs = hass_mock.fire_event.call_args
        assert args[0] == "save_grid_connection_settings.result"
        assert kwargs.get("fm_error")

    @pytest.mark.asyncio
    async def test_fm_not_connected_blocks_save(
        self, globals_instance, settings_manager_mock, hass_mock
    ):
        """FM disconnected → fm_error, no persist, constants unchanged."""
        self._seed_constants()
        before = self._snapshot()

        await globals_instance._V2GLibertyGlobals__save_grid_connection_settings(
            "event", self._payload(), {}
        )

        settings_manager_mock.store_object.assert_not_called()
        assert self._snapshot() == before
        self._assert_fm_error(hass_mock)

    @pytest.mark.asyncio
    async def test_ensure_asset_exception_blocks_save(
        self, globals_with_fm, fm_client_connected, settings_manager_mock, hass_mock
    ):
        """ensure_asset exception → fm_error, no persist, constants unchanged."""
        self._seed_constants()
        before = self._snapshot()
        fm_client_connected.ensure_asset.side_effect = Exception("boom")

        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event", self._payload(), {}
        )

        settings_manager_mock.store_object.assert_not_called()
        assert self._snapshot() == before
        self._assert_fm_error(hass_mock)
        # No re-registration signal on the FM-error (blocked) path.
        globals_with_fm.event_bus.emit_event.assert_not_called()

    @pytest.mark.asyncio
    async def test_ensure_sensor_exception_blocks_save(
        self, globals_with_fm, fm_client_connected, settings_manager_mock, hass_mock
    ):
        """ensure_sensor exception → fm_error, no persist, constants unchanged."""
        self._seed_constants()
        before = self._snapshot()
        fm_client_connected.ensure_sensor.side_effect = Exception("sensor boom")

        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event", self._payload(), {}
        )

        settings_manager_mock.store_object.assert_not_called()
        assert self._snapshot() == before
        self._assert_fm_error(hass_mock)


class TestSaveGridClearsChargerPhase:
    @pytest.mark.asyncio
    async def test_clears_phase_when_phases_change(
        self, globals_with_fm, settings_manager_mock, hass_mock
    ):
        """Changing from 1 to 3 phases clears charger connected_to_phase."""
        # Pre-existing 1-phase config with detected charger phase
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 1,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1"],
                "production_entities": ["sensor.p1"],
            },
        )
        settings_manager_mock.store_object(
            "charger_phase", {"connected_to_phase": 1, "detected_at": "2026-04-29"}
        )
        globals_with_fm._V2GLibertyGlobals__initialise_charger_phase_settings()
        assert c.CHARGER_CONNECTED_TO_PHASE == 1

        # Save with 3 phases
        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
                "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
            },
            {},
        )

        assert c.CHARGER_CONNECTED_TO_PHASE is None
        # ... and FlexMeasures hears it too, in the background.
        for _ in range(3):
            await asyncio.sleep(0)
        globals_with_fm.fm_client_app.set_asset_attributes.assert_awaited_once_with(
            {"connected_to_phase": None}
        )

    @pytest.mark.asyncio
    async def test_clears_phase_when_entities_change(
        self, globals_with_fm, settings_manager_mock, hass_mock
    ):
        """Changing consumption entities clears charger connected_to_phase."""
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.old1", "sensor.old2", "sensor.old3"],
                "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
            },
        )
        settings_manager_mock.store_object(
            "charger_phase", {"connected_to_phase": 2, "detected_at": "2026-04-29"}
        )
        globals_with_fm._V2GLibertyGlobals__initialise_charger_phase_settings()

        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.new1", "sensor.new2", "sensor.new3"],
                "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
            },
            {},
        )

        assert c.CHARGER_CONNECTED_TO_PHASE is None

    @pytest.mark.asyncio
    async def test_keeps_phase_when_only_capacity_changes(
        self, globals_with_fm, settings_manager_mock, hass_mock
    ):
        """Changing only capacity_per_phase does NOT clear charger phase."""
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
                "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
            },
        )
        settings_manager_mock.store_object(
            "charger_phase", {"connected_to_phase": 2, "detected_at": "2026-04-29"}
        )
        globals_with_fm._V2GLibertyGlobals__initialise_charger_phase_settings()

        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event",
            {
                "phases": 3,
                "capacity_per_phase": 35,  # only this changed
                "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
                "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
            },
            {},
        )

        # Saved, so the phase was kept, not left alone by a refused save.
        stored = settings_manager_mock.get_object("grid_connection")
        assert stored["capacity_per_phase"] == 35
        assert c.CHARGER_CONNECTED_TO_PHASE == 2

    @pytest.mark.asyncio
    async def test_keeps_phase_when_only_production_changes(
        self, globals_with_fm, settings_manager_mock, hass_mock
    ):
        """Other production sensors alone do NOT clear the charger phase:
        detection reads only the consumption sensors. Here a production
        entry that held the consumption sensor of L1 is set right."""
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
                "production_entities": ["sensor.l1", "sensor.p2", "sensor.p3"],
            },
        )
        settings_manager_mock.store_object(
            "charger_phase", {"connected_to_phase": 2, "detected_at": "2026-04-29"}
        )
        globals_with_fm._V2GLibertyGlobals__initialise_charger_phase_settings()

        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
                "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
            },
            {},
        )

        stored = settings_manager_mock.get_object("grid_connection")
        assert stored["production_entities"] == ["sensor.p1", "sensor.p2", "sensor.p3"]
        assert c.CHARGER_CONNECTED_TO_PHASE == 2
        assert settings_manager_mock.get_object("charger_phase") == {
            "connected_to_phase": 2,
            "detected_at": "2026-04-29",
        }
        # Nor is a cleared phase written to FlexMeasures in the background.
        for _ in range(3):
            await asyncio.sleep(0)
        globals_with_fm.fm_client_app.set_asset_attributes.assert_not_awaited()


class TestGetGridConnectionSettings:
    @pytest.mark.asyncio
    async def test_get_returns_stored_config(
        self, globals_instance, settings_manager_mock, hass_mock
    ):
        """When config exists, it is returned via result event."""
        stored = {
            "phases": 1,
            "capacity_per_phase": 40,
            "consumption_entities": ["sensor.l1"],
            "production_entities": ["sensor.p1"],
        }
        # Pre-populate the fake store via store_object
        settings_manager_mock.store_object("grid_connection", stored)

        await globals_instance._V2GLibertyGlobals__get_grid_connection_settings(
            "event", {}, {}
        )

        hass_mock.fire_event.assert_called_with(
            "get_grid_connection_settings.result",
            phases=1,
            capacity_per_phase=40,
            configured=True,
            consumption_entities=["sensor.l1"],
            production_entities=["sensor.p1"],
        )

    @pytest.mark.asyncio
    async def test_get_returns_defaults_when_not_configured(
        self, globals_instance, settings_manager_mock, hass_mock
    ):
        """When no config exists, defaults are returned."""
        # Store is empty by default → get_object returns None

        await globals_instance._V2GLibertyGlobals__get_grid_connection_settings(
            "event", {}, {}
        )

        hass_mock.fire_event.assert_called_with(
            "get_grid_connection_settings.result",
            phases=3,
            capacity_per_phase=25,
            consumption_entities=[],
            production_entities=[],
            consumption_registers=[],
            production_registers=[],
            configured=False,
        )


# ── Charger phase settings tests ─────────────────────────────────────


class TestInitialiseChargerPhaseSettings:
    def test_no_config_sets_none(self, globals_instance):
        """When not configured, CHARGER_CONNECTED_TO_PHASE is None."""
        globals_instance._V2GLibertyGlobals__initialise_charger_phase_settings()

        assert c.CHARGER_CONNECTED_TO_PHASE is None

    def test_loads_existing_phase(self, globals_instance, settings_manager_mock):
        """Stored phase value is loaded into constant."""
        settings_manager_mock.store_object("charger_phase", {"connected_to_phase": 2})

        globals_instance._V2GLibertyGlobals__initialise_charger_phase_settings()

        assert c.CHARGER_CONNECTED_TO_PHASE == 2


class TestChargerPhaseValidation:
    def test_not_required_when_1_phase(self, globals_instance, settings_manager_mock):
        """Phase selection is not required for 1-phase grid."""
        # Set up 1-phase grid
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 1,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1"],
                "production_entities": ["sensor.p1"],
            },
        )
        globals_instance._V2GLibertyGlobals__initialise_grid_connection_settings()

        assert globals_instance.charger_phase_is_required() is False
        assert globals_instance.charger_phase_is_valid() is True

    def test_required_when_3_phase(self, globals_instance, settings_manager_mock):
        """Phase selection is required for 3-phase grid."""
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
                "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
            },
        )
        globals_instance._V2GLibertyGlobals__initialise_grid_connection_settings()

        assert globals_instance.charger_phase_is_required() is True

    def test_invalid_when_3_phase_and_no_phase_set(
        self, globals_instance, settings_manager_mock
    ):
        """3-phase grid without charger phase configured is invalid."""
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
                "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
            },
        )
        globals_instance._V2GLibertyGlobals__initialise_grid_connection_settings()
        # charger_phase not set → None
        c.CHARGER_CONNECTED_TO_PHASE = None

        assert globals_instance.charger_phase_is_valid() is False

    def test_valid_when_3_phase_and_phase_set(
        self, globals_instance, settings_manager_mock
    ):
        """3-phase grid with charger phase configured is valid."""
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
                "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
            },
        )
        globals_instance._V2GLibertyGlobals__initialise_grid_connection_settings()
        settings_manager_mock.store_object("charger_phase", {"connected_to_phase": 2})
        globals_instance._V2GLibertyGlobals__initialise_charger_phase_settings()

        assert globals_instance.charger_phase_is_valid() is True


class TestGetChargerPhase:
    @pytest.mark.asyncio
    async def test_get_returns_stored_phase_with_validation(
        self, globals_instance, settings_manager_mock, hass_mock
    ):
        """Response includes stored phase, required, and valid flags."""
        # Set up 3-phase grid
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 3,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
                "production_entities": ["sensor.p1", "sensor.p2", "sensor.p3"],
            },
        )
        globals_instance._V2GLibertyGlobals__initialise_grid_connection_settings()
        # Set charger phase
        settings_manager_mock.store_object("charger_phase", {"connected_to_phase": 1})
        globals_instance._V2GLibertyGlobals__initialise_charger_phase_settings()

        await globals_instance._V2GLibertyGlobals__get_charger_phase("event", {}, {})

        hass_mock.fire_event.assert_called_with(
            "get_charger_phase.result",
            connected_to_phase=1,
            required=True,
            valid=True,
        )

    @pytest.mark.asyncio
    async def test_get_returns_not_required_for_1_phase(
        self, globals_instance, settings_manager_mock, hass_mock
    ):
        """For 1-phase grid, required is False and valid is True."""
        settings_manager_mock.store_object(
            "grid_connection",
            {
                "phases": 1,
                "capacity_per_phase": 25,
                "consumption_entities": ["sensor.l1"],
                "production_entities": ["sensor.p1"],
            },
        )
        globals_instance._V2GLibertyGlobals__initialise_grid_connection_settings()

        await globals_instance._V2GLibertyGlobals__get_charger_phase("event", {}, {})

        hass_mock.fire_event.assert_called_with(
            "get_charger_phase.result",
            connected_to_phase=None,
            required=False,
            valid=True,
        )


# ── Grid entity validation tests ─────────────────────────────────────


class TestTestGridEntities:
    @pytest.mark.asyncio
    async def test_no_entities_returns_error(self, globals_instance, hass_mock):
        """Empty entity lists return an error immediately."""
        await globals_instance._V2GLibertyGlobals__test_grid_entities(
            "event", {"consumption_entities": [], "production_entities": []}, {}
        )

        hass_mock.fire_event.assert_called_with(
            "test_grid_entities.result",
            success=False,
            error="No entities to test",
            results={},
        )
        hass_mock.listen_state.assert_not_called()

    @pytest.mark.asyncio
    async def test_registers_listeners_and_timeout(self, globals_instance, hass_mock):
        """Listeners are registered for all entities, plus a timeout."""
        data = {
            "consumption_entities": ["sensor.cons_l1"],
            "production_entities": ["sensor.prod_l1"],
        }

        await globals_instance._V2GLibertyGlobals__test_grid_entities("event", data, {})

        assert hass_mock.listen_state.call_count == 2
        hass_mock.run_in.assert_called_once()
        # Timeout should be 30 seconds
        timeout_seconds = hass_mock.run_in.call_args[0][1]
        assert timeout_seconds == 30

    @pytest.mark.asyncio
    async def test_all_entities_respond_finishes_early(
        self, globals_instance, hass_mock
    ):
        """When all entities respond, the test finishes before timeout."""
        # Capture the listen_state callbacks
        callbacks = {}

        def fake_listen_state(callback, entity):
            callbacks[entity] = callback
            return f"handle_{entity}"

        hass_mock.listen_state = Mock(side_effect=fake_listen_state)

        data = {
            "consumption_entities": ["sensor.cons_l1"],
            "production_entities": ["sensor.prod_l1"],
        }

        await globals_instance._V2GLibertyGlobals__test_grid_entities("event", data, {})

        # Simulate both entities responding with numeric values
        callbacks["sensor.cons_l1"]("sensor.cons_l1", "state", "0", "850", {})
        callbacks["sensor.prod_l1"]("sensor.prod_l1", "state", "0", "120", {})

        # Should have fired progress events + result
        fire_calls = [call.args[0] for call in hass_mock.fire_event.call_args_list]
        assert "test_grid_entities.progress" in fire_calls
        assert "test_grid_entities.result" in fire_calls

        # Result should be success
        result_call = [
            call
            for call in hass_mock.fire_event.call_args_list
            if call.args[0] == "test_grid_entities.result"
        ][0]
        assert result_call.kwargs["success"] is True
        assert result_call.kwargs["failed"] == []

    @pytest.mark.asyncio
    async def test_timeout_reports_failed_entities(self, globals_instance, hass_mock):
        """When timeout fires, unresponsive entities are reported as failed."""
        callbacks = {}

        def fake_listen_state(callback, entity):
            callbacks[entity] = callback
            return f"handle_{entity}"

        hass_mock.listen_state = Mock(side_effect=fake_listen_state)

        data = {
            "consumption_entities": ["sensor.cons_l1", "sensor.cons_l2"],
            "production_entities": [],
        }

        await globals_instance._V2GLibertyGlobals__test_grid_entities("event", data, {})

        # Only one entity responds
        callbacks["sensor.cons_l1"]("sensor.cons_l1", "state", "0", "850", {})

        # Simulate timeout firing
        timeout_callback = hass_mock.run_in.call_args[0][0]
        timeout_kwargs = hass_mock.run_in.call_args[1]
        timeout_callback(timeout_kwargs)

        # Result should report cons_l2 as failed
        result_call = [
            call
            for call in hass_mock.fire_event.call_args_list
            if call.args[0] == "test_grid_entities.result"
        ][0]
        assert result_call.kwargs["success"] is False
        assert "sensor.cons_l2" in result_call.kwargs["failed"]

    @pytest.mark.asyncio
    async def test_ignores_non_numeric_state(self, globals_instance, hass_mock):
        """Non-numeric state values (unknown, unavailable) are ignored."""
        callbacks = {}

        def fake_listen_state(callback, entity):
            callbacks[entity] = callback
            return f"handle_{entity}"

        hass_mock.listen_state = Mock(side_effect=fake_listen_state)

        data = {
            "consumption_entities": ["sensor.cons_l1"],
            "production_entities": [],
        }

        await globals_instance._V2GLibertyGlobals__test_grid_entities("event", data, {})

        # Send non-numeric values — should be ignored
        callbacks["sensor.cons_l1"]("sensor.cons_l1", "state", "0", "unknown", {})
        callbacks["sensor.cons_l1"]("sensor.cons_l1", "state", "0", "unavailable", {})

        # No progress event should have been fired
        progress_calls = [
            call
            for call in hass_mock.fire_event.call_args_list
            if call.args[0] == "test_grid_entities.progress"
        ]
        assert len(progress_calls) == 0

    @pytest.mark.asyncio
    async def test_finish_only_fires_once(self, globals_instance, hass_mock):
        """The result event is only fired once, even if timeout fires after completion."""
        callbacks = {}

        def fake_listen_state(callback, entity):
            callbacks[entity] = callback
            return f"handle_{entity}"

        hass_mock.listen_state = Mock(side_effect=fake_listen_state)

        data = {
            "consumption_entities": ["sensor.cons_l1"],
            "production_entities": [],
        }

        await globals_instance._V2GLibertyGlobals__test_grid_entities("event", data, {})

        # Entity responds → finishes early
        callbacks["sensor.cons_l1"]("sensor.cons_l1", "state", "0", "850", {})

        # Simulate timeout also firing (race condition)
        timeout_callback = hass_mock.run_in.call_args[0][0]
        timeout_kwargs = hass_mock.run_in.call_args[1]
        timeout_callback(timeout_kwargs)

        # Result should only have been fired once
        result_calls = [
            c_
            for c_ in hass_mock.fire_event.call_args_list
            if c_.args[0] == "test_grid_entities.result"
        ]
        assert len(result_calls) == 1


# ── FM grid asset provisioning tests ─────────────────────────────────


@pytest.fixture
def fm_client_connected():
    """Mock FM client app that is connected with async methods."""
    mock = MagicMock()
    mock.client = MagicMock()  # Not None → FM is connected
    mock._asset_id = 99  # Existing charger asset
    mock.ensure_asset = AsyncMock(return_value=500)
    mock.ensure_sensor = AsyncMock(side_effect=lambda **kw: hash(kw["name"]) % 10000)
    mock.client.update_asset = AsyncMock()
    mock.set_asset_attributes = AsyncMock()
    return mock


@pytest.fixture
def globals_with_fm(log_mock, settings_manager_mock, hass_mock, fm_client_connected):
    """V2GLibertyGlobals instance with a connected FM client."""
    instance = object.__new__(V2GLibertyGlobals)
    instance._V2GLibertyGlobals__log = log_mock
    instance.v2g_settings = settings_manager_mock
    instance.hass = hass_mock
    instance.fm_client_app = fm_client_connected
    instance.event_bus = MagicMock()
    # Provisioning rebuilds the flex-context; that has its own tests.
    instance._V2GLibertyGlobals__set_fm_optimisation_context = AsyncMock()
    return instance


class TestProvisionGridAssets:
    """Tests for __provision_grid_assets() — task 16."""

    @pytest.mark.asyncio
    async def test_skips_when_grid_not_configured(
        self, globals_with_fm, fm_client_connected
    ):
        """Provisioning is skipped when no grid entities are configured."""
        c.GRID_CONSUMPTION_ENTITIES = []

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()

        fm_client_connected.ensure_asset.assert_not_called()
        fm_client_connected.ensure_sensor.assert_not_called()

    @pytest.mark.asyncio
    async def test_raises_when_fm_not_connected(self, globals_instance):
        """Provisioning raises (no silent skip) when FM client is not connected,
        so the save handler can surface it as fm_error."""
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.cons_l1"]
        # globals_instance has fm_client_app.client = None

        with pytest.raises(RuntimeError, match="not connected"):
            await globals_instance._V2GLibertyGlobals__provision_grid_assets()

        globals_instance.fm_client_app.ensure_asset.assert_not_called()

    @pytest.mark.asyncio
    async def test_full_provisioning_3_phase(
        self, globals_with_fm, fm_client_connected
    ):
        """Full 3-phase provisioning creates asset + 7 sensors."""
        c.GRID_PHASES = 3
        c.GRID_CAPACITY_PER_PHASE = 25
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1", "sensor.l2", "sensor.l3"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {}
        c.FM_RESIDENTIAL_LOAD_SENSOR_IDS = {}

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()

        # Mains Connection asset created
        fm_client_connected.ensure_asset.assert_called_once()
        asset_call = fm_client_connected.ensure_asset.call_args
        assert "Mains Connection" in asset_call.kwargs["name"]
        assert asset_call.kwargs["attributes"]["phases"] == 3

        assert c.FM_MAINS_CONNECTION_ASSET_ID == 500

        # 9 grid sensors (3 phases x consumption/production/residential)
        # + Aggregate Power + Aggregate Consumption + Aggregate Production
        # + EMS Status = 13 ensure_sensor calls, then the 5 reaction log
        # sensors in the background
        await globals_with_fm._reaction_log_sensors_task
        assert fm_client_connected.ensure_sensor.call_count == 18

        # Check grid sensor IDs are set for all 3 phases
        assert len(c.FM_GRID_CONSUMPTION_SENSOR_IDS) == 3
        assert len(c.FM_GRID_PRODUCTION_SENSOR_IDS) == 3
        assert len(c.FM_RESIDENTIAL_LOAD_SENSOR_IDS) == 3
        assert c.FM_AGGREGATE_POWER_SENSOR_ID is not None
        assert c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID is not None
        assert c.FM_AGGREGATE_PRODUCTION_SENSOR_ID is not None
        assert c.FM_EMS_STATUS_SENSOR_ID is not None

    @pytest.mark.asyncio
    async def test_full_provisioning_1_phase(
        self, globals_with_fm, fm_client_connected
    ):
        """1-phase provisioning creates asset + 3 sensors."""
        c.GRID_PHASES = 1
        c.GRID_CAPACITY_PER_PHASE = 40
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {}
        c.FM_RESIDENTIAL_LOAD_SENSOR_IDS = {}

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()

        # 3 grid sensors (consumption/production/residential)
        # + Aggregate Power + Aggregate Consumption/Production + EMS Status
        # + 5 reaction log sensors in the background = 12
        await globals_with_fm._reaction_log_sensors_task
        assert fm_client_connected.ensure_sensor.call_count == 12
        assert len(c.FM_GRID_CONSUMPTION_SENSOR_IDS) == 1
        assert len(c.FM_GRID_PRODUCTION_SENSOR_IDS) == 1
        assert len(c.FM_RESIDENTIAL_LOAD_SENSOR_IDS) == 1

    @pytest.mark.asyncio
    async def test_reaction_log_sensors(self, globals_with_fm, fm_client_connected):
        """The reaction log's five sensors are created on the Mains Connection,
        the events instantaneous, and are not shown on the asset's page."""
        c.GRID_PHASES = 1
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1"]
        c.FM_REACTION_LOG_SENSOR_IDS = {}

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()
        await globals_with_fm._reaction_log_sensors_task

        created = {
            call.kwargs["name"]: call.kwargs
            for call in fm_client_connected.ensure_sensor.call_args_list
        }
        expected = {
            "Reaction switch": ("PT0M", "dimensionless"),
            "Reaction write": ("PT0M", "kW"),
            "Reaction deviation": ("PT5M", "kWh"),
            "Reaction other mode": ("PT5M", "%"),
            "Reaction coverage": ("PT5M", "%"),
        }
        for name, (resolution, unit) in expected.items():
            assert created[name]["event_resolution"] == resolution
            assert created[name]["unit"] == unit
            assert created[name]["asset_id"] == 500
        assert set(c.FM_REACTION_LOG_SENSOR_IDS) == {
            "switch",
            "write",
            "deviation",
            "other_mode",
            "coverage",
        }
        shown = next(
            call.args[1]["sensors_to_show"]
            for call in fm_client_connected.client.update_asset.call_args_list
            if "sensors_to_show" in call.args[1]
        )
        assert not set(c.FM_REACTION_LOG_SENSOR_IDS.values()) & set(shown)

    @pytest.mark.asyncio
    async def test_a_refused_reaction_log_sensor_leaves_the_grid_as_it_is(
        self, globals_with_fm, fm_client_connected, log_mock
    ):
        """A refusal of a reaction log sensor is only logged: the grid
        sensors are published, the reaction log gets no ids."""
        c.GRID_PHASES = 1
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1"]
        c.FM_REACTION_LOG_SENSOR_IDS = {}
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}

        def ensure_sensor(**kw):
            if kw["name"] == "Reaction write":
                raise ValueError("Request failed with status code 422")
            return hash(kw["name"]) % 10000

        fm_client_connected.ensure_sensor.side_effect = ensure_sensor

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()
        await globals_with_fm._reaction_log_sensors_task

        assert len(c.FM_GRID_CONSUMPTION_SENSOR_IDS) == 1
        assert c.FM_REACTION_LOG_SENSOR_IDS == {}
        assert any(
            call.kwargs.get("level") == "WARNING"
            and "reaction log's sensors" in call.args[0]
            for call in log_mock.call_args_list
        )

    @pytest.mark.asyncio
    async def test_consumption_sensors_have_attribute(
        self, globals_with_fm, fm_client_connected
    ):
        """Consumption sensors are created with consumption_is_positive attribute."""
        c.GRID_PHASES = 1
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {}
        c.FM_RESIDENTIAL_LOAD_SENSOR_IDS = {}

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()

        # Find consumption, production and residential ensure_sensor calls
        calls = fm_client_connected.ensure_sensor.call_args_list
        cons_call = next(c_ for c_ in calls if "Consumption" in c_.kwargs["name"])
        prod_call = next(c_ for c_ in calls if "Production" in c_.kwargs["name"])
        resid_call = next(c_ for c_ in calls if "Residential" in c_.kwargs["name"])

        assert cons_call.kwargs["attributes"] == {"consumption_is_positive": True}
        assert prod_call.kwargs.get("attributes") is None
        # Residential load is a consumption quantity.
        assert resid_call.kwargs["attributes"] == {"consumption_is_positive": True}
        assert resid_call.kwargs["unit"] == "kW"

    @pytest.mark.asyncio
    async def test_residential_sensors_in_sensors_to_show(
        self, globals_with_fm, fm_client_connected
    ):
        """Residential load sensors are added to the asset's sensors_to_show."""
        c.GRID_PHASES = 3
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1", "sensor.l2", "sensor.l3"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {}
        c.FM_RESIDENTIAL_LOAD_SENSOR_IDS = {}

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()

        update_call = fm_client_connected.client.update_asset.call_args
        sensors_to_show = update_call.args[1]["sensors_to_show"]
        for sensor_id in c.FM_RESIDENTIAL_LOAD_SENSOR_IDS.values():
            assert sensor_id in sensors_to_show

    @pytest.mark.asyncio
    async def test_exception_propagates(
        self, globals_with_fm, fm_client_connected, log_mock
    ):
        """Provisioning lets ensure_* exceptions propagate (no swallow), so the
        save handler can convert them to an fm_error response."""
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1"]
        c.GRID_PHASES = 1
        fm_client_connected.ensure_asset.side_effect = Exception("FM down")

        with pytest.raises(Exception, match="FM down"):
            await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()

    @pytest.mark.asyncio
    async def test_mains_connection_sensors_to_show(
        self, globals_with_fm, fm_client_connected
    ):
        """All provisioned grid sensors are written to the Mains Connection's
        top-level sensors_to_show field (not as an attribute)."""
        c.GRID_PHASES = 3
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1", "sensor.l2", "sensor.l3"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {}
        c.FM_RESIDENTIAL_LOAD_SENSOR_IDS = {}

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()

        sts_calls = [
            call_
            for call_ in fm_client_connected.client.update_asset.call_args_list
            if "sensors_to_show" in call_.args[1]
        ]
        assert len(sts_calls) == 1
        asset_id_arg, payload = sts_calls[0].args
        assert asset_id_arg == c.FM_MAINS_CONNECTION_ASSET_ID

        expected = []
        for phase in range(1, 4):
            expected.append(c.FM_GRID_CONSUMPTION_SENSOR_IDS[phase])
            expected.append(c.FM_GRID_PRODUCTION_SENSOR_IDS[phase])
            expected.append(c.FM_RESIDENTIAL_LOAD_SENSOR_IDS[phase])
        expected += [
            c.FM_AGGREGATE_POWER_SENSOR_ID,
            c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID,
            c.FM_AGGREGATE_PRODUCTION_SENSOR_ID,
            c.FM_EMS_STATUS_SENSOR_ID,
        ]
        assert payload["sensors_to_show"] == expected
        # sensors_to_show is a top-level field, never inside attributes
        assert "attributes" not in payload


class TestChargerReparent:
    """Tests for charger asset re-parenting — task 15."""

    @pytest.mark.asyncio
    async def test_reparents_charger_asset(self, globals_with_fm, fm_client_connected):
        """Charger asset is set as child of Mains Connection."""
        c.GRID_PHASES = 1
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {}
        fm_client_connected._charger_asset_id = 99

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()

        fm_client_connected.client.update_asset.assert_any_call(
            99, {"parent_asset_id": 500}
        )

    @pytest.mark.asyncio
    async def test_skips_reparent_when_no_charger_asset(
        self, globals_with_fm, fm_client_connected
    ):
        """No reparent call when charger asset ID is not known."""
        c.GRID_PHASES = 1
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {}
        fm_client_connected._charger_asset_id = None

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()

        # No reparent call when the charger asset id is unknown; the only
        # update_asset call is the sensors_to_show write on Mains Connection.
        reparent_calls = [
            call_
            for call_ in fm_client_connected.client.update_asset.call_args_list
            if "parent_asset_id" in call_.args[1]
        ]
        assert reparent_calls == []


class TestProvisioningTriggerOnSave:
    """Tests for provisioning trigger from save handler — task 17."""

    @pytest.mark.asyncio
    async def test_triggers_provisioning_when_fm_connected(
        self, globals_with_fm, settings_manager_mock, hass_mock, fm_client_connected
    ):
        """Saving grid settings triggers provisioning when FM is connected."""
        data = {
            "phases": 1,
            "capacity_per_phase": 25,
            "consumption_entities": ["sensor.l1"],
            "production_entities": ["sensor.p1"],
        }
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {}

        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event", data, {}
        )

        # Provisioning was triggered (ensure_asset called)
        fm_client_connected.ensure_asset.assert_called_once()

    @pytest.mark.asyncio
    async def test_no_provisioning_when_fm_not_connected(
        self, globals_instance, settings_manager_mock, hass_mock, fm_client_mock
    ):
        """Saving grid settings does NOT trigger provisioning when FM is not connected."""
        data = {
            "phases": 1,
            "capacity_per_phase": 25,
            "consumption_entities": ["sensor.l1"],
            "production_entities": ["sensor.p1"],
        }

        await globals_instance._V2GLibertyGlobals__save_grid_connection_settings(
            "event", data, {}
        )

        # fm_client_mock.client is None → no provisioning
        fm_client_mock.ensure_asset.assert_not_called()


class TestGridProvisioningResilience:
    """A slow/hung FlexMeasures must not block the save (wait_for-timeout), and a
    grid that could not be provisioned at startup self-heals once FM reconnects."""

    @staticmethod
    def _payload():
        return {
            "phases": 1,
            "capacity_per_phase": 25,
            "consumption_entities": ["sensor.l1"],
            "production_entities": ["sensor.p1"],
        }

    @staticmethod
    def _seed_constants():
        c.GRID_PHASES = 3
        c.GRID_CAPACITY_PER_PHASE = 99
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.keep"]
        c.GRID_PRODUCTION_ENTITIES = ["sensor.keep2"]

    @staticmethod
    def _snapshot():
        return (
            c.GRID_PHASES,
            c.GRID_CAPACITY_PER_PHASE,
            c.GRID_CONSUMPTION_ENTITIES,
            c.GRID_PRODUCTION_ENTITIES,
        )

    @pytest.mark.asyncio
    async def test_provisioning_timeout_blocks_save(
        self, globals_with_fm, settings_manager_mock, hass_mock
    ):
        """A hung FlexMeasures times out cleanly → fm_error, nothing persisted,
        constants unchanged (instead of hanging past the frontend's 60s limit)."""
        self._seed_constants()
        before = self._snapshot()

        async def _hang():
            await asyncio.sleep(5)

        # Replace provisioning with a hang and shrink the bound so the test is fast.
        globals_with_fm._V2GLibertyGlobals__provision_grid_assets = _hang
        globals_with_fm._FM_PROVISION_TIMEOUT = 0.02

        await globals_with_fm._V2GLibertyGlobals__save_grid_connection_settings(
            "event", self._payload(), {}
        )

        settings_manager_mock.store_object.assert_not_called()
        assert self._snapshot() == before
        args, kwargs = hass_mock.fire_event.call_args
        assert args[0] == "save_grid_connection_settings.result"
        assert kwargs.get("fm_error") == "FlexMeasures did not respond in time"

    @pytest.mark.asyncio
    async def test_reconnect_provisions_when_configured_and_unprovisioned(
        self, globals_with_fm
    ):
        """FM reconnects, grid configured but no FM ids yet → provision now."""
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        best_effort = AsyncMock()
        globals_with_fm._V2GLibertyGlobals__provision_grid_assets_best_effort = (
            best_effort
        )

        await globals_with_fm._V2GLibertyGlobals__on_fm_connection_status(
            "Successfully connected"
        )
        await asyncio.sleep(0)  # let the scheduled task start

        best_effort.assert_called_once()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("state", ["Error", "Connecting", ""])
    async def test_reconnect_noop_when_not_connected(self, globals_with_fm, state):
        """Any non-connected status is ignored."""
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        best_effort = AsyncMock()
        globals_with_fm._V2GLibertyGlobals__provision_grid_assets_best_effort = (
            best_effort
        )

        await globals_with_fm._V2GLibertyGlobals__on_fm_connection_status(state)
        await asyncio.sleep(0)

        best_effort.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconnect_noop_when_grid_not_configured(self, globals_with_fm):
        """No grid config → nothing to provision, even when FM is back."""
        c.GRID_CONSUMPTION_ENTITIES = []
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        best_effort = AsyncMock()
        globals_with_fm._V2GLibertyGlobals__provision_grid_assets_best_effort = (
            best_effort
        )

        await globals_with_fm._V2GLibertyGlobals__on_fm_connection_status(
            "Successfully connected"
        )
        await asyncio.sleep(0)

        best_effort.assert_not_called()

    @pytest.mark.asyncio
    async def test_reconnect_noop_when_already_provisioned(self, globals_with_fm):
        """Already has FM ids → idempotent, but skip the needless round-trip."""
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {1: 500}
        best_effort = AsyncMock()
        globals_with_fm._V2GLibertyGlobals__provision_grid_assets_best_effort = (
            best_effort
        )

        await globals_with_fm._V2GLibertyGlobals__on_fm_connection_status(
            "Successfully connected"
        )
        await asyncio.sleep(0)

        best_effort.assert_not_called()
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}  # reset for other tests

    @pytest.mark.asyncio
    async def test_best_effort_guard_prevents_concurrent_run(self, globals_with_fm):
        """A run already in flight → skip (no second concurrent provisioning)."""
        globals_with_fm._grid_prov_in_flight = True
        provision = AsyncMock()
        globals_with_fm._V2GLibertyGlobals__provision_grid_assets = provision

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets_best_effort()

        provision.assert_not_called()
        # The in-flight run keeps ownership of the flag.
        assert globals_with_fm._grid_prov_in_flight is True

    @pytest.mark.asyncio
    async def test_best_effort_swallows_failure_and_clears_flag(self, globals_with_fm):
        """Background provisioning failure is swallowed and the flag is released."""
        globals_with_fm._grid_prov_in_flight = False
        globals_with_fm._V2GLibertyGlobals__provision_grid_assets = AsyncMock(
            side_effect=Exception("boom")
        )

        await globals_with_fm._V2GLibertyGlobals__provision_grid_assets_best_effort()

        assert globals_with_fm._grid_prov_in_flight is False

    @pytest.mark.asyncio
    async def test_partial_provisioning_leaves_ids_untouched_for_retry(
        self, globals_with_fm, fm_client_connected
    ):
        """Provisioning is atomic: a mid-run failure must NOT leave a partial
        FM-id map. Otherwise the self-heal guard (non-empty == provisioned)
        would treat a half-done multi-phase grid as complete and never finish
        it."""
        c.GRID_PHASES = 3
        c.GRID_CAPACITY_PER_PHASE = 25
        c.GRID_CONSUMPTION_ENTITIES = ["sensor.l1", "sensor.l2", "sensor.l3"]
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = {}
        c.FM_GRID_PRODUCTION_SENSOR_IDS = {}
        c.FM_RESIDENTIAL_LOAD_SENSOR_IDS = {}

        # Fail on the 4th ensure_sensor call: phase 1 (3 sensors) fully
        # succeeds, then phase 2 fails — exactly the partial-completion window.
        calls = {"n": 0}

        def flaky_sensor(**kw):
            calls["n"] += 1
            if calls["n"] >= 4:
                raise Exception("FM went away mid-provision")
            return calls["n"]

        fm_client_connected.ensure_sensor.side_effect = flaky_sensor

        with pytest.raises(Exception):
            await globals_with_fm._V2GLibertyGlobals__provision_grid_assets()

        # Nothing published → a later reconnect re-provisions from scratch.
        assert c.FM_GRID_CONSUMPTION_SENSOR_IDS == {}
        assert c.FM_GRID_PRODUCTION_SENSOR_IDS == {}
        assert c.FM_RESIDENTIAL_LOAD_SENSOR_IDS == {}

        # And the self-heal guard therefore does NOT skip as "already done".
        best_effort = AsyncMock()
        globals_with_fm._V2GLibertyGlobals__provision_grid_assets_best_effort = (
            best_effort
        )
        await globals_with_fm._V2GLibertyGlobals__on_fm_connection_status(
            "Successfully connected"
        )
        await asyncio.sleep(0)
        best_effort.assert_called_once()

    @pytest.mark.asyncio
    async def test_initialize_wires_self_heal_listener(self, globals_with_fm):
        """The self-heal listener must actually be subscribed on the event bus
        with the exact event name the emitter uses (fm_client emits
        'fm_connection_status'); every other test invokes the handler directly,
        so this is the only guard against a broken registration."""
        globals_with_fm.hass.get_plugin_config = AsyncMock(
            return_value={"time_zone": "Europe/Amsterdam", "location_name": "Test"}
        )
        event_bus = MagicMock()
        globals_with_fm.event_bus = event_bus

        await globals_with_fm.initialize()

        event_bus.add_event_listener.assert_any_call(
            "fm_connection_status",
            globals_with_fm._V2GLibertyGlobals__on_fm_connection_status,
        )


class TestFmReachableProbe:
    """The grid wizard's fresh FM liveness probe (test_fm_reachable) uses the
    existing authenticated client so the intro gate reflects current reality."""

    @staticmethod
    def _fired_reachable(hass_mock):
        args, kwargs = hass_mock.fire_event.call_args
        assert args[0] == "test_fm_reachable.result"
        return kwargs.get("reachable")

    @pytest.mark.asyncio
    async def test_reachable_when_get_assets_succeeds(
        self, globals_with_fm, fm_client_connected, hass_mock
    ):
        fm_client_connected.client.get_assets = AsyncMock(return_value=[])

        await globals_with_fm._V2GLibertyGlobals__test_fm_reachable("e", {}, {})

        assert self._fired_reachable(hass_mock) is True

    @pytest.mark.asyncio
    async def test_not_reachable_when_client_is_none(self, globals_instance, hass_mock):
        # fm_client_mock.client is None → FM not connected at all.
        await globals_instance._V2GLibertyGlobals__test_fm_reachable("e", {}, {})

        assert self._fired_reachable(hass_mock) is False

    @pytest.mark.asyncio
    async def test_not_reachable_when_get_assets_raises(
        self, globals_with_fm, fm_client_connected, hass_mock
    ):
        fm_client_connected.client.get_assets = AsyncMock(
            side_effect=Exception("FM down")
        )

        await globals_with_fm._V2GLibertyGlobals__test_fm_reachable("e", {}, {})

        assert self._fired_reachable(hass_mock) is False
