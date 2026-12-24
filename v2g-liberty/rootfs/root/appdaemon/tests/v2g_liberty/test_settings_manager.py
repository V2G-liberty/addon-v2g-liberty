"""Unit test (pytest) for settings_manager module."""

import json
import os
from unittest.mock import ANY, Mock, mock_open, patch

import pytest
from apps.v2g_liberty.settings_manager import SettingsManager


@pytest.fixture
def log_mock():
    return Mock()


@pytest.fixture
def settings_manager(log_mock):
    return SettingsManager(log=log_mock)


@pytest.fixture
def json_dump_mock():
    return Mock()


@pytest.fixture(autouse=True)
def no_load_balancer_json(tmp_path, monkeypatch):
    """The one-off import of the removed load balancer's file must not see a
    file on the machine running the tests; the import's own tests point the
    path at a file they wrote."""
    monkeypatch.setattr(
        SettingsManager, "_LOAD_BALANCER_JSON_PATH", str(tmp_path / "absent.json")
    )


# The real one, for the tests that rename a file in tmp_path while
# no_disk_writes keeps os.replace away from the settings file.
_REAL_OS_REPLACE = os.replace


@pytest.fixture(autouse=True)
def no_disk_writes():
    """These tests mock `open`, so there is no temporary file to fsync or
    rename. Keep both away from the real filesystem; what they are about is the
    content that gets written, not how it lands. Tests that assert on the
    rename patch `os.replace` again inside their own block."""
    with patch("os.fsync"), patch("os.replace"):
        yield


class TestRetrieveSettings:
    @patch("os.path.exists", lambda _: False)
    def test_retrieve_initial_settings(self, log_mock, settings_manager):
        # Act
        settings_manager.retrieve_settings()
        # Assert
        log_mock.assert_called_with("no settings file found", level="WARNING")
        assert settings_manager.settings == {}

    @patch("os.path.exists", lambda _: True)
    @patch("builtins.open", mock_open(read_data="[]"))
    def test_non_dict_settings(self, log_mock, settings_manager):
        # Act
        settings_manager.retrieve_settings()
        # Assert
        assert settings_manager.file_problem == SettingsManager.FILE_SET_ASIDE
        assert settings_manager.settings == {}

    @patch("os.path.exists", lambda _: True)
    @patch("builtins.open", mock_open(read_data='{"key":"value"}'))
    def test_existing_settings(self, settings_manager):
        # Act
        settings_manager.retrieve_settings()
        # Assert
        assert settings_manager.settings == {"key": "value"}

    @patch("os.path.exists", lambda _: True)
    def test_upgrade(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_select.admin_mobile_name": "mobile_name",
                "input_select.fm_asset": "asset",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert settings_manager.settings == {
            "input_text.admin_mobile_name": "mobile_name",
            "input_text.fm_asset": "asset",
        }

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_admin_settings_initialised(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_select.admin_mobile_name": "mobile_name",
                "input_select.admin_mobile_platform": "mobile_platform",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert settings_manager.get("input_boolean.admin_settings_initialised") is True

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_calendar_settings_initialised_caldav(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_text.car_calendar_source": "remoteCaldav",
                "input_text.calendar_account_init_url": "url",
                "input_text.calendar_account_username": "username",
                "input_text.calendar_account_password": "password",
                "input_text.car_calendar_name": "calendar",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert (
            settings_manager.get("input_boolean.calendar_settings_initialised") is True
        )

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_calendar_settings_initialised_homeassistant(
        self, settings_manager
    ):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_text.car_calendar_source": "localIntegration",
                "input_text.integration_calendar_entity_name": "calendar",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert (
            settings_manager.get("input_boolean.calendar_settings_initialised") is True
        )

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_calendar_source_caldav(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_select.car_calendar_source": "Direct caldav source",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert settings_manager.get("input_text.car_calendar_source") == "remoteCaldav"

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_calendar_source_homeassistant(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_select.car_calendar_source": "Home Assistant integration",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert (
            settings_manager.get("input_text.car_calendar_source") == "localIntegration"
        )

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_charger_settings_initialised(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_text.charger_host_url": "host",
                "input_number.charger_port": "port",
                "input_boolean.use_reduced_max_charge_power": False,
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert (
            settings_manager.get("input_boolean.charger_settings_initialised") is True
        )

    # Following four tests
    # Check the charger_type migration: users who configured a charger before the
    # charger_type setting existed get "wallbox-quasar-1", the only charger type
    # available back then. Anything else is left alone.

    @patch("os.path.exists", lambda _: True)
    @patch("os.replace")
    def test_upgrade_charger_type_existing_user(
        self, os_replace_mock, settings_manager, json_dump_mock
    ):
        # Arrange: charger configured, but from before charger_type existed
        saved_settings = json.dumps(
            {
                "input_text.charger_host_url": "192.168.1.1",
                "input_number.charger_port": 502,
                "input_boolean.use_reduced_max_charge_power": False,
            }
        )
        with (
            patch("builtins.open", mock_open(read_data=saved_settings)),
            patch("json.dump", json_dump_mock),
        ):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert settings_manager.get("input_text.charger_type") == "wallbox-quasar-1"
        # The migrated settings must be written back to the file
        json_dump_mock.assert_called_once()
        written_settings = json_dump_mock.call_args.args[0]
        assert written_settings["input_text.charger_type"] == "wallbox-quasar-1"

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_charger_type_already_set(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_text.charger_host_url": "192.168.1.1",
                "input_number.charger_port": 5020,
                "input_boolean.use_reduced_max_charge_power": False,
                "input_text.charger_type": "evtec-bidi-pro-10",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert settings_manager.get("input_text.charger_type") == "evtec-bidi-pro-10"

    @patch("os.path.exists", lambda _: True)
    @patch("builtins.open", mock_open(read_data="{}"))
    def test_upgrade_charger_type_fresh_install(self, settings_manager):
        # Act
        settings_manager.retrieve_settings()
        # Assert
        assert "input_text.charger_type" not in settings_manager.settings

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_charger_type_partial_charger_settings(self, settings_manager):
        # Arrange: only the host is present, charger never fully configured
        saved_settings = json.dumps(
            {
                "input_text.charger_host_url": "192.168.1.1",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert "input_text.charger_type" not in settings_manager.settings

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_electricity_contract_settings_initialised(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_select.electricity_provider": "nl_tibber",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert (
            settings_manager.get(
                "input_boolean.electricity_contract_settings_initialised"
            )
            is True
        )

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_electricity_contract_settings_initialised_nl_generic(
        self, settings_manager
    ):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_select.electricity_provider": "nl_generic",
                "input_number.energy_price_vat": "vat",
                "input_number.energy_price_markup_per_kwh": "markup",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert (
            settings_manager.get(
                "input_boolean.electricity_contract_settings_initialised"
            )
            is True
        )

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_electricity_contract_settings_initialised_amber(
        self, settings_manager
    ):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_select.electricity_provider": "au_amber_electric",
                "input_text.own_consumption_price_entity_id": "consumption",
                "input_text.own_production_price_entity_id": "production",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert (
            settings_manager.get(
                "input_boolean.electricity_contract_settings_initialised"
            )
            is True
        )

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_electricity_contract_settings_initialised_octopus(
        self, settings_manager
    ):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_select.electricity_provider": "gb_octopus_energy",
                "input_text.octopus_import_code": "import_code",
                "input_text.octopus_export_code": "export_code",
                "input_select.gb_dno_region": "region",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert (
            settings_manager.get(
                "input_boolean.electricity_contract_settings_initialised"
            )
            is True
        )

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_schedule_settings_initialised(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_text.fm_account_username": "username",
                "input_text.fm_account_password": "password",
                "input_boolean.fm_show_option_to_change_url": True,
                "input_text.fm_host_url": "host",
                "input_text.fm_asset": "asset",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert (
            settings_manager.get("input_boolean.schedule_settings_initialised") is True
        )

    # Following two tests
    # Check that the url to Seita's FlexMeasures server is updated automatically
    # (update version 0.5.3 from March 2025).
    # TODO: Review if this code can be removed again if all users have upgraded to version 0.5.3
    # or above."""

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_fm_url(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_text.fm_host_url": "https://seita.energy",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert (
            settings_manager.get("input_text.fm_host_url") == "https://ems.seita.energy"
        )

    @patch("os.path.exists", lambda _: True)
    def test_upgrade_fm_url_non_default(self, settings_manager):
        # Arrange
        saved_settings = json.dumps(
            {
                "input_text.fm_host_url": "https://localhost:81",
            }
        )
        with patch("builtins.open", mock_open(read_data=saved_settings)):
            # Act
            settings_manager.retrieve_settings()
        # Assert
        assert settings_manager.get("input_text.fm_host_url") == "https://localhost:81"


@patch("builtins.open", mock_open())
@patch("os.replace")
def test_store_setting(os_replace_mock, settings_manager, json_dump_mock):
    # Arrange
    with patch("json.dump", json_dump_mock):
        # Act
        settings_manager.store_setting("entity_id", "value")
    # Assert
    assert settings_manager.settings == {"entity_id": "value"}
    json_dump_mock.assert_called_with({"entity_id": "value"}, ANY, indent=2)


@patch("builtins.open", mock_open())
@patch("os.replace")
def test_the_debug_log_shows_no_credentials(
    os_replace_mock, settings_manager, json_dump_mock, log_mock
):
    """Logs are shared for support, also at DEBUG."""
    settings_manager.settings = {}
    with patch("json.dump", json_dump_mock):
        settings_manager.store_setting(
            "input_text.calendar_account_init_url", "https://me:pw1@cal.example/dav"
        )
        settings_manager.store_setting("input_text.fm_account_password", "pw2")
        settings_manager.store_setting("input_text.calendar_account_password", "pw3")

    logged = str(log_mock.call_args_list)
    for secret in ("pw1", "pw2", "pw3"):
        assert secret not in logged
    # Stored as given.
    assert settings_manager.settings["input_text.fm_account_password"] == "pw2"


@patch("builtins.open", mock_open())
@patch("os.replace")
def test_reset(os_replace_mock, settings_manager, json_dump_mock):
    # Arrange
    settings_manager.settings = {"entity_id": "value"}
    with patch("json.dump", json_dump_mock):
        # Act
        settings_manager.reset()
    # Assert
    assert settings_manager.settings == {}
    json_dump_mock.assert_called_with({}, ANY, indent=2)


class TestGet:
    def test_get_existing(self, settings_manager):
        # Arrange
        settings_manager.settings = {"entity_id": "value"}
        # Act
        value = settings_manager.get("entity_id")
        # Assert
        assert value == "value"

    def test_get_missing(self, settings_manager):
        # Arrange
        settings_manager.settings = {"entity_id": "value"}
        # Act
        value = settings_manager.get("missing_entity_id")
        # Assert
        assert value is None


class TestGetObject:
    def test_get_object_existing(self, settings_manager):
        # Arrange
        obj = {"phases": 3, "capacity_per_phase": 25}
        settings_manager.settings = {"grid_connection": obj}
        # Act
        result = settings_manager.get_object("grid_connection")
        # Assert
        assert result == obj

    def test_get_object_missing_key(self, settings_manager):
        # Arrange
        settings_manager.settings = {}
        # Act
        result = settings_manager.get_object("grid_connection")
        # Assert
        assert result is None

    def test_get_object_non_dict_value(self, settings_manager):
        # Arrange: key exists but value is not a dict
        settings_manager.settings = {"grid_connection": "not_a_dict"}
        # Act
        result = settings_manager.get_object("grid_connection")
        # Assert
        assert result is None

    def test_get_object_nested(self, settings_manager):
        # Arrange: object with nested structure
        obj = {
            "phases": 3,
            "consumption_entities": ["sensor.l1", "sensor.l2", "sensor.l3"],
        }
        settings_manager.settings = {"grid_connection": obj}
        # Act
        result = settings_manager.get_object("grid_connection")
        # Assert
        assert result == obj
        assert result["consumption_entities"] == ["sensor.l1", "sensor.l2", "sensor.l3"]


class TestStoreObject:
    @patch("builtins.open", mock_open())
    @patch("os.replace")
    def test_store_object_new(self, os_replace_mock, settings_manager, json_dump_mock):
        # Arrange
        obj = {"phases": 3, "capacity_per_phase": 25}
        with patch("json.dump", json_dump_mock):
            # Act
            settings_manager.store_object("grid_connection", obj)
        # Assert
        assert settings_manager.settings["grid_connection"] == obj
        json_dump_mock.assert_called_once()

    @patch("builtins.open", mock_open())
    @patch("os.replace")
    def test_store_object_overwrite(
        self, os_replace_mock, settings_manager, json_dump_mock
    ):
        # Arrange: existing object
        settings_manager.settings = {
            "grid_connection": {"phases": 1, "capacity_per_phase": 16}
        }
        new_obj = {"phases": 3, "capacity_per_phase": 25}
        with patch("json.dump", json_dump_mock):
            # Act
            settings_manager.store_object("grid_connection", new_obj)
        # Assert
        assert settings_manager.settings["grid_connection"] == new_obj

    @patch("builtins.open", mock_open())
    @patch("os.replace")
    def test_store_object_preserves_other_settings(
        self, os_replace_mock, settings_manager, json_dump_mock
    ):
        # Arrange: existing settings should not be affected
        settings_manager.settings = {"input_text.charger_host_url": "192.168.1.1"}
        obj = {"phases": 3}
        with patch("json.dump", json_dump_mock):
            # Act
            settings_manager.store_object("grid_connection", obj)
        # Assert
        assert settings_manager.settings["input_text.charger_host_url"] == "192.168.1.1"
        assert settings_manager.settings["grid_connection"] == obj


# ── Car settings migration ────────────────────────────────────────────
# The six car values used to be six entity-keyed settings; they now live in
# one object in the "cars" list. The flat keys stay one release (roll-back).

_FLAT_CAR_DEFAULTS = {
    "input_number.car_max_capacity_in_kwh": 24,
    "input_number.charger_plus_car_roundtrip_efficiency": 85,
    "input_number.car_consumption_wh_per_km": 175,
    "input_number.car_min_soc_in_percent": 20,
    "input_number.car_max_soc_in_percent": 80,
    "input_number.allowed_duration_above_max_soc_in_hrs": 4,
}


def _retrieve(settings_manager, saved: dict, json_dump_mock=None):
    with (
        patch("os.path.exists", lambda _: True),
        patch("os.replace"),
        patch("builtins.open", mock_open(read_data=json.dumps(saved))),
        patch("json.dump", json_dump_mock or Mock()),
    ):
        settings_manager.retrieve_settings()


class TestUpgradeCarSettings:
    def test_changed_values_migrate_as_configured(
        self, settings_manager, json_dump_mock
    ):
        saved = {
            "input_number.car_max_capacity_in_kwh": 62,
            "input_number.charger_plus_car_roundtrip_efficiency": 90,
            "input_number.car_consumption_wh_per_km": 160,
            "input_number.car_min_soc_in_percent": 25,
            "input_number.car_max_soc_in_percent": 85,
            "input_number.allowed_duration_above_max_soc_in_hrs": 6,
        }
        _retrieve(settings_manager, saved, json_dump_mock)

        assert settings_manager.get_object("cars") == [
            {
                "capacity_kwh": 62,
                "roundtrip_efficiency": 90,
                "consumption_wh_per_km": 160,
                "min_soc_percent": 25,
                "max_soc_percent": 85,
                "allowed_duration_above_max_soc_hrs": 6,
                "name": "",
                "ev_id": "",
                "configured": True,
            }
        ]
        # The flat keys stay, so a roll-back finds its values.
        for key, value in saved.items():
            assert settings_manager.get(key) == value
        # And the migrated settings are written back to the file.
        json_dump_mock.assert_called_once()
        assert json_dump_mock.call_args.args[0]["cars"][0]["configured"] is True

    def test_untouched_defaults_without_charger_are_not_configured(
        self, settings_manager
    ):
        """The app writes the six defaults on the very first boot, so their
        presence alone does not mean the user ever configured a car."""
        _retrieve(settings_manager, dict(_FLAT_CAR_DEFAULTS))

        car = settings_manager.get_object("cars")[0]
        assert car["configured"] is False
        assert car["capacity_kwh"] == 24

    def test_untouched_defaults_with_charger_are_configured(self, settings_manager):
        """An installation that was in use (charger configured) kept the
        defaults on purpose."""
        saved = dict(_FLAT_CAR_DEFAULTS)
        saved["input_boolean.charger_settings_initialised"] = True
        _retrieve(settings_manager, saved)

        assert settings_manager.get_object("cars")[0]["configured"] is True

    def test_partial_flat_keys_migrate_what_is_there(self, settings_manager):
        _retrieve(
            settings_manager,
            {"input_number.car_max_capacity_in_kwh": 40},
        )

        assert settings_manager.get_object("cars") == [
            {"capacity_kwh": 40, "name": "", "ev_id": "", "configured": True}
        ]

    def test_existing_cars_list_is_left_alone(self, settings_manager):
        cars = [{"name": "Ioniq 5", "ev_id": "X", "configured": True}]
        saved = dict(_FLAT_CAR_DEFAULTS)
        saved["cars"] = cars
        _retrieve(settings_manager, saved)

        assert settings_manager.get_object("cars") == cars

    def test_no_car_keys_no_object(self, settings_manager):
        _retrieve(settings_manager, {"input_text.charger_host_url": "192.168.1.1"})

        assert "cars" not in settings_manager.settings

    def test_factory_defaults_match_v2g_globals(self):
        """The migration's notion of "unchanged" must be the app's defaults."""
        from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals

        expected = {
            key: setting["factory_default"]
            for key, setting in V2GLibertyGlobals.CAR_VALUE_SETTINGS.items()
        }
        assert SettingsManager._CAR_FACTORY_DEFAULTS == expected
        # And the legacy keys are exactly the entities those settings project to.
        assert SettingsManager._LEGACY_CAR_KEYS == {
            f"{setting['entity_type']}.{setting['entity_name']}": key
            for key, setting in V2GLibertyGlobals.CAR_VALUE_SETTINGS.items()
        }


class TestWriteDurability:
    """The settings file is the only record of what the user configured, and
    losing it has been seen in the wild. Writing to a temporary file and
    renaming only helps if the bytes are on disk before the rename."""

    def test_the_temporary_file_is_fsynced_before_the_rename(self, settings_manager):
        calls = []
        handle = mock_open()
        handle.return_value.fileno.return_value = 7

        with (
            patch("builtins.open", handle),
            patch("json.dump"),
            patch("os.fsync", side_effect=lambda fd: calls.append(("fsync", fd))),
            patch("os.replace", side_effect=lambda *a: calls.append(("replace", a))),
        ):
            settings_manager.store_setting("input_boolean.whatever", True)

        assert [name for name, _ in calls] == ["fsync", "replace"], (
            "a rename without a preceding fsync can publish an empty file over "
            "a good one, which is exactly what the rename is meant to prevent"
        )
        assert calls[0][1] == 7

    def test_it_renames_onto_the_real_path(self, settings_manager):
        handle = mock_open()
        handle.return_value.fileno.return_value = 7
        with (
            patch("builtins.open", handle),
            patch("json.dump"),
            patch("os.fsync"),
            patch("os.replace") as replace_mock,
        ):
            settings_manager.store_setting("input_boolean.whatever", True)

        tmp_path, target = replace_mock.call_args.args
        assert target == SettingsManager._SETTINGS_FILE_PATH
        assert tmp_path != target


class TestABrokenSettingsFile:
    """A file that cannot be used is handled two ways, because the user has to
    do two different things. Content that is demonstrably broken is set aside
    so the app can start clean -- nobody can reach /data to repair it, so
    leaving it there would strand the app with no way out. A file we merely
    could not read may be perfectly fine and briefly out of reach, so that one
    is left exactly where it is."""

    @patch("os.path.exists", lambda _: True)
    def test_unparsable_content_is_set_aside(self, settings_manager):
        with (
            patch("builtins.open", mock_open(read_data="{ not json")),
            patch("os.replace") as replace_mock,
        ):
            settings_manager.retrieve_settings()

        source, destination = replace_mock.call_args.args
        assert source == SettingsManager._SETTINGS_FILE_PATH
        assert destination.startswith(SettingsManager._SETTINGS_FILE_PATH + ".corrupt-")
        assert settings_manager.file_problem == SettingsManager.FILE_SET_ASIDE
        assert settings_manager.set_aside_path == destination

    @patch("os.path.exists", lambda _: True)
    def test_content_that_is_not_an_object_is_set_aside(self, settings_manager):
        with (
            patch("builtins.open", mock_open(read_data="[]")),
            patch("os.replace"),
        ):
            settings_manager.retrieve_settings()

        assert settings_manager.file_problem == SettingsManager.FILE_SET_ASIDE

    @patch("os.path.exists", lambda _: True)
    def test_saving_works_again_after_the_file_was_set_aside(self, settings_manager):
        """The whole point: the user can configure the app and it sticks."""
        with (
            patch("builtins.open", mock_open(read_data="{ not json")),
            patch("os.replace"),
        ):
            settings_manager.retrieve_settings()

        handle = mock_open()
        handle.return_value.fileno.return_value = 7
        with (
            patch("builtins.open", handle),
            patch("json.dump"),
            patch("os.fsync"),
            patch("os.replace") as replace_mock,
        ):
            settings_manager.store_setting("input_boolean.whatever", True)

        replace_mock.assert_called_once()

    @patch("os.path.exists", lambda _: True)
    def test_a_file_we_could_not_read_is_left_exactly_where_it_is(
        self, log_mock, settings_manager
    ):
        """Permissions, I/O, a volume not mounted yet: the content may be fine.
        Setting it aside on a passing fault would destroy a good file."""
        with (
            patch("builtins.open", side_effect=OSError("Input/output error")),
            patch("os.replace") as replace_mock,
        ):
            settings_manager.retrieve_settings()

        replace_mock.assert_not_called()
        assert settings_manager.file_problem == SettingsManager.FILE_UNREADABLE

        with patch("os.replace") as write_mock:
            settings_manager.store_setting("input_boolean.whatever", True)
        write_mock.assert_not_called()
        log_mock.assert_called_with(
            "Refusing to write: the settings file could not be read.", level="ERROR"
        )

    @patch("os.path.exists", lambda _: True)
    def test_a_file_that_cannot_even_be_moved_is_left_alone(self, settings_manager):
        with (
            patch("builtins.open", mock_open(read_data="{ not json")),
            patch("os.replace", side_effect=OSError("Read-only file system")),
        ):
            settings_manager.retrieve_settings()

        assert settings_manager.file_problem == SettingsManager.FILE_UNREADABLE

    @patch("os.path.exists", lambda _: True)
    def test_a_readable_file_still_writes(self, settings_manager):
        with patch("builtins.open", mock_open(read_data='{"key": "value"}')):
            settings_manager.retrieve_settings()
        assert settings_manager.file_problem == SettingsManager.FILE_OK

        handle = mock_open()
        handle.return_value.fileno.return_value = 7
        with (
            patch("builtins.open", handle),
            patch("json.dump"),
            patch("os.fsync"),
            patch("os.replace") as replace_mock,
        ):
            settings_manager.store_setting("input_boolean.whatever", True)

        replace_mock.assert_called_once()

    @patch("os.path.exists", lambda _: True)
    def test_a_second_read_does_not_wipe_the_problem(self, settings_manager):
        """Start-up reads the file more than once, and after one is set aside
        the next read finds nothing. That must not erase what we are about to
        tell the user."""
        with (
            patch("builtins.open", mock_open(read_data="{ not json")),
            patch("os.replace"),
        ):
            settings_manager.retrieve_settings()

        with patch("os.path.exists", lambda _: False):
            settings_manager.retrieve_settings()

        assert settings_manager.file_problem == SettingsManager.FILE_SET_ASIDE

    @patch("os.path.exists", lambda _: True)
    def test_a_repaired_file_clears_the_problem(self, settings_manager):
        with (
            patch("builtins.open", mock_open(read_data="{ not json")),
            patch("os.replace"),
        ):
            settings_manager.retrieve_settings()

        with patch("builtins.open", mock_open(read_data='{"key": "value"}')):
            settings_manager.retrieve_settings()

        assert settings_manager.file_problem == SettingsManager.FILE_OK
        assert settings_manager.set_aside_path == ""


# ── The removed Modbus-proxy load balancer ───────────────────────────────


_PROXIED = {
    "input_text.charger_host_url": "127.0.0.1",
    "input_number.charger_port": "5020",
    "input_boolean.charger_settings_initialised": True,
}
_LB_JSON = {
    "enabled": True,
    "quasar_host": "192.168.2.55",
    "quasar_port": 502,
    "total_power_entity_id": "sensor.sdm_phase_2_power",
    "total_power_limit": 5750,
}


def _upgrade_lb(settings_manager, saved: dict, lb_json, tmp_path, monkeypatch):
    """Run the load balancer import on `saved` with `lb_json` (a dict, a raw
    string, or None for no file) as the proxy's settings file, followed by
    what a successful save of the settings does: the pending rename."""
    path = tmp_path / "quasar_load_balancer.json"
    if isinstance(lb_json, dict):
        path.write_text(json.dumps(lb_json))
    elif lb_json is not None:
        path.write_text(lb_json)
    monkeypatch.setattr(SettingsManager, "_LOAD_BALANCER_JSON_PATH", str(path))
    upgraded = settings_manager._SettingsManager__upgrade_load_balancer_json(
        dict(saved)
    )
    settings_manager._SettingsManager__set_pending_load_balancer_json_aside()
    return upgraded


class TestUpgradeLoadBalancerJson:
    """The proxy is gone. Its users had pointed the charger settings at the
    proxy (127.0.0.1:5020) and kept the charger's real address in the proxy's
    JSON; that address goes back into the charger settings, once."""

    def test_a_proxied_charger_gets_its_real_address_back(
        self, settings_manager, log_mock, tmp_path, monkeypatch
    ):
        upgraded = _upgrade_lb(
            settings_manager, _PROXIED, _LB_JSON, tmp_path, monkeypatch
        )

        assert upgraded["input_text.charger_host_url"] == "192.168.2.55"
        assert upgraded["input_number.charger_port"] == "502"
        assert upgraded["load_balancer_json_import"] == {
            "enabled": True,
            "charger_host_restored": True,
        }
        warnings = [
            call.args[0]
            for call in log_mock.call_args_list
            if call.kwargs.get("level") == "WARNING"
        ]
        assert any("192.168.2.55:502" in w for w in warnings)
        assert any("grid connection settings" in w for w in warnings)

    def test_a_disabled_proxy_still_gives_the_address_back(
        self, settings_manager, tmp_path, monkeypatch
    ):
        """A loopback host no longer answers, enabled or not."""
        upgraded = _upgrade_lb(
            settings_manager,
            _PROXIED,
            {**_LB_JSON, "enabled": False},
            tmp_path,
            monkeypatch,
        )

        assert upgraded["input_text.charger_host_url"] == "192.168.2.55"
        assert upgraded["load_balancer_json_import"]["enabled"] is False
        assert upgraded["load_balancer_json_import"]["charger_host_restored"] is True

    def test_a_charger_that_was_not_proxied_is_left_alone(
        self, settings_manager, tmp_path, monkeypatch
    ):
        saved = {
            **_PROXIED,
            "input_text.charger_host_url": "192.168.2.55",
            "input_number.charger_port": "502",
        }

        upgraded = _upgrade_lb(settings_manager, saved, _LB_JSON, tmp_path, monkeypatch)

        assert upgraded["input_text.charger_host_url"] == "192.168.2.55"
        assert upgraded["input_number.charger_port"] == "502"
        assert upgraded["load_balancer_json_import"]["charger_host_restored"] is False

    def test_the_dev_mock_on_port_5020_is_not_the_proxy(
        self, settings_manager, tmp_path, monkeypatch
    ):
        saved = {**_PROXIED, "input_text.charger_host_url": "quasar-mock"}

        upgraded = _upgrade_lb(settings_manager, saved, _LB_JSON, tmp_path, monkeypatch)

        assert upgraded["input_text.charger_host_url"] == "quasar-mock"
        assert upgraded["load_balancer_json_import"]["charger_host_restored"] is False

    def test_a_proxy_on_its_own_port_is_still_the_proxy(
        self, settings_manager, tmp_path, monkeypatch
    ):
        """The proxy listened where its JSON said, not only on 5020."""
        saved = {**_PROXIED, "input_number.charger_port": "5021"}

        upgraded = _upgrade_lb(
            settings_manager, saved, {**_LB_JSON, "port": 5021}, tmp_path, monkeypatch
        )

        assert upgraded["input_text.charger_host_url"] == "192.168.2.55"
        assert upgraded["input_number.charger_port"] == "502"

    def test_a_proxy_on_its_own_host_is_still_the_proxy(
        self, settings_manager, tmp_path, monkeypatch
    ):
        saved = {**_PROXIED, "input_text.charger_host_url": "192.168.2.10"}

        upgraded = _upgrade_lb(
            settings_manager,
            saved,
            {**_LB_JSON, "host": "192.168.2.10"},
            tmp_path,
            monkeypatch,
        )

        assert upgraded["input_text.charger_host_url"] == "192.168.2.55"

    def test_an_imported_file_is_renamed_to_migrated(
        self, settings_manager, tmp_path, monkeypatch
    ):
        """After the import the file is renamed, so the user sees it is no
        longer needed; the marker key keeps it from being read again."""
        with patch("os.replace", _REAL_OS_REPLACE):
            _upgrade_lb(settings_manager, _PROXIED, _LB_JSON, tmp_path, monkeypatch)

        assert not (tmp_path / "quasar_load_balancer.json").exists()
        migrated = tmp_path / "quasar_load_balancer.json.migrated"
        assert json.loads(migrated.read_text()) == _LB_JSON

    def test_a_file_with_nothing_to_restore_is_renamed_too(
        self, settings_manager, tmp_path, monkeypatch
    ):
        saved = {**_PROXIED, "input_text.charger_host_url": "192.168.2.55"}

        with patch("os.replace", _REAL_OS_REPLACE):
            _upgrade_lb(settings_manager, saved, _LB_JSON, tmp_path, monkeypatch)

        assert (tmp_path / "quasar_load_balancer.json.migrated").exists()

    def test_the_file_is_renamed_only_once_the_settings_are_saved(
        self, log_mock, tmp_path, monkeypatch
    ):
        """A save that fails after the import must leave the file where the
        next start finds it: renamed before the save, the restored address
        and the marker would be lost with no file left to import them from."""
        settings_path = tmp_path / "v2g_liberty_settings.json"
        settings_path.write_text(json.dumps(_PROXIED))
        lb_path = tmp_path / "quasar_load_balancer.json"
        lb_path.write_text(json.dumps(_LB_JSON))
        monkeypatch.setattr(SettingsManager, "_SETTINGS_FILE_PATH", str(settings_path))
        monkeypatch.setattr(SettingsManager, "_LOAD_BALANCER_JSON_PATH", str(lb_path))

        def disk_full(self):
            raise OSError("No space left on device")

        with patch("os.replace", _REAL_OS_REPLACE):
            with (
                patch.object(
                    SettingsManager, "_SettingsManager__write_to_file", disk_full
                ),
                pytest.raises(OSError),
            ):
                SettingsManager(log=log_mock).retrieve_settings()
            assert lb_path.exists()  # still there for the next start
            assert json.loads(settings_path.read_text()) == _PROXIED  # unchanged

            restarted = SettingsManager(log=log_mock)
            restarted.retrieve_settings()

        saved = json.loads(settings_path.read_text())
        assert saved["input_text.charger_host_url"] == "192.168.2.55"
        assert saved["load_balancer_json_import"]["charger_host_restored"] is True
        assert not lb_path.exists()
        assert (tmp_path / "quasar_load_balancer.json.migrated").exists()

    @pytest.mark.parametrize(
        ("marker", "renamed"),
        [
            ({"enabled": True, "charger_host_restored": True}, True),
            ({"enabled": False, "charger_host_restored": False}, True),
            ({"enabled": False, "error": "Expecting value"}, False),
            (
                {
                    "enabled": True,
                    "charger_host_restored": False,
                    "charger_host_missing": True,
                },
                False,
            ),
        ],
        ids=["restored", "nothing_to_restore", "unreadable", "address_missing"],
    )
    def test_a_file_imported_by_an_earlier_version_is_renamed_now(
        self, settings_manager, tmp_path, monkeypatch, marker, renamed
    ):
        """An installation that imported the file before the rename existed
        still has it: rename it at the next start if that import succeeded,
        without reading it again."""
        saved = {**_PROXIED, "load_balancer_json_import": marker}
        with patch("os.replace", _REAL_OS_REPLACE):
            upgraded = _upgrade_lb(
                settings_manager, saved, _LB_JSON, tmp_path, monkeypatch
            )

        assert upgraded["input_text.charger_host_url"] == "127.0.0.1"  # not re-read
        assert (tmp_path / "quasar_load_balancer.json.migrated").exists() is renamed
        assert (tmp_path / "quasar_load_balancer.json").exists() is not renamed

    @pytest.mark.parametrize(
        "lb_json",
        [
            "{ not json",
            {**_LB_JSON, "quasar_host": None},
        ],
        ids=["unreadable", "proxied_without_an_address"],
    )
    def test_a_file_the_user_still_needs_stays_as_it_is(
        self, settings_manager, tmp_path, monkeypatch, lb_json
    ):
        """Unreadable, or the charger still points at the proxy without a
        real address in the file: the user has to look, so it stays."""
        with patch("os.replace", _REAL_OS_REPLACE):
            _upgrade_lb(settings_manager, _PROXIED, lb_json, tmp_path, monkeypatch)

        assert (tmp_path / "quasar_load_balancer.json").exists()
        assert not (tmp_path / "quasar_load_balancer.json.migrated").exists()

    def test_a_null_charger_address_is_not_restored(
        self, settings_manager, log_mock, tmp_path, monkeypatch
    ):
        """A null quasar_host must not become the host "None"."""
        upgraded = _upgrade_lb(
            settings_manager,
            _PROXIED,
            {**_LB_JSON, "quasar_host": None},
            tmp_path,
            monkeypatch,
        )

        assert upgraded["input_text.charger_host_url"] == "127.0.0.1"
        assert upgraded["load_balancer_json_import"]["charger_host_restored"] is False
        errors = [
            c.args[0]
            for c in log_mock.call_args_list
            if c.kwargs.get("level") == "ERROR"
        ]
        assert len(errors) == 1 and "127.0.0.1:5020" in errors[0]

    @pytest.mark.parametrize("bad_port", [None, "abc", 0, 70000])
    def test_an_unusable_charger_port_falls_back_to_502(
        self, settings_manager, tmp_path, monkeypatch, bad_port
    ):
        upgraded = _upgrade_lb(
            settings_manager,
            _PROXIED,
            {**_LB_JSON, "quasar_port": bad_port},
            tmp_path,
            monkeypatch,
        )

        assert upgraded["input_text.charger_host_url"] == "192.168.2.55"
        assert upgraded["input_number.charger_port"] == "502"

    def test_the_log_names_the_phase_sensor_and_limit_the_proxy_used(
        self, settings_manager, log_mock, tmp_path, monkeypatch
    ):
        """Automatically taking the sensor over would be wrong (one phase,
        sign convention unknown), but naming it saves the user a search."""
        _upgrade_lb(settings_manager, _PROXIED, _LB_JSON, tmp_path, monkeypatch)

        warnings = [
            c.args[0]
            for c in log_mock.call_args_list
            if c.kwargs.get("level") == "WARNING"
        ]
        lead = [w for w in warnings if "sensor.sdm_phase_2_power" in w]
        assert len(lead) == 1
        assert "5750 W (25 A)" in lead[0]
        assert "grid connection settings" in lead[0]

    def test_without_the_file_nothing_happens(
        self, settings_manager, log_mock, tmp_path, monkeypatch
    ):
        upgraded = _upgrade_lb(settings_manager, _PROXIED, None, tmp_path, monkeypatch)

        assert upgraded == _PROXIED
        log_mock.assert_not_called()

    def test_the_file_is_read_only_once(self, settings_manager, tmp_path, monkeypatch):
        saved = {
            **_PROXIED,
            "load_balancer_json_import": {
                "enabled": True,
                "charger_host_restored": True,
            },
        }

        upgraded = _upgrade_lb(settings_manager, saved, _LB_JSON, tmp_path, monkeypatch)

        assert (
            upgraded["input_text.charger_host_url"] == "127.0.0.1"
        )  # not touched again

    def test_a_file_without_a_charger_address_logs_an_error(
        self, settings_manager, log_mock, tmp_path, monkeypatch
    ):
        upgraded = _upgrade_lb(
            settings_manager, _PROXIED, {"enabled": True}, tmp_path, monkeypatch
        )

        assert upgraded["input_text.charger_host_url"] == "127.0.0.1"
        assert upgraded["load_balancer_json_import"]["charger_host_restored"] is False
        errors = [
            c.args[0]
            for c in log_mock.call_args_list
            if c.kwargs.get("level") == "ERROR"
        ]
        assert len(errors) == 1 and "still point at the proxy" in errors[0]

    def test_a_broken_file_is_recorded_and_not_retried(
        self, settings_manager, tmp_path, monkeypatch
    ):
        upgraded = _upgrade_lb(
            settings_manager, _PROXIED, "{not json", tmp_path, monkeypatch
        )

        assert "error" in upgraded["load_balancer_json_import"]
        assert upgraded["input_text.charger_host_url"] == "127.0.0.1"

    def test_the_import_runs_on_retrieve_and_is_written_back(
        self, settings_manager, json_dump_mock, tmp_path, monkeypatch
    ):
        """End to end: the import is part of the upgrade chain and its result
        lands in the settings file."""
        lb_path = tmp_path / "quasar_load_balancer.json"
        lb_path.write_text(json.dumps(_LB_JSON))
        monkeypatch.setattr(SettingsManager, "_LOAD_BALANCER_JSON_PATH", str(lb_path))
        real_open = open

        def open_either(path, *args, **kwargs):
            if str(path) == str(lb_path):
                return real_open(path, *args, **kwargs)
            return mock_open(read_data=json.dumps(_PROXIED))()

        with (
            patch("os.path.exists", lambda _: True),
            patch("os.replace"),
            patch("builtins.open", side_effect=open_either),
            patch("json.dump", json_dump_mock),
        ):
            settings_manager.retrieve_settings()

        assert settings_manager.get("input_text.charger_host_url") == "192.168.2.55"
        written = json_dump_mock.call_args.args[0]
        assert written["load_balancer_json_import"]["charger_host_restored"] is True
