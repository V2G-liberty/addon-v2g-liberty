"""Module to initialise settings and CONSTANTS"""

import asyncio
import functools
import logging
import math
from datetime import datetime, timedelta, timezone

from zoneinfo import ZoneInfo

from appdaemon.plugins.hass.hassapi import Hass

from .fm_historical_importer import clear_import_flag, run_historical_import
from .forecast_automations import (
    ForecastTarget,
    deactivate_forecast_automation,
    ensure_forecast_automations,
)
from .notifier_util import Notifier
from . import constants as c
from .log_wrapper import get_class_method_logger
from .grid_connection.charger_phase_detector import (
    ChargerPhaseDetector,
    detection_power_w,
)
from .grid_connection.fuse_guard import shared_power_sensors
from .grid_connection.grid_entity_detector import detect_grid_entities
from .grid_connection.meter_register_detector import detect_meter_registers
from .recourse.reaction_log import SENSORS as REACTION_LOG_SENSORS
from .chargers.factory import DEFAULT_CHARGER_TYPE, create_evse_client
from .settings_manager import SettingsManager
from .timer_utils import (
    TIMER_PENDING,
    cancel_timer_silent,
    set_oneshot_timer,
    set_recurring_timer,
)
from .util.conversion_util import parse_to_int  # noqa: F401  re-exported for main_app
from .util.dashboard_util import replace_price_sensors
from .util.log_masking import (
    MASK,
    SECRET_SETTINGS,
    error_for_the_log,
    setting_for_the_log,
    without_credentials,
)

_log = get_class_method_logger(module_name="v2g_globals")
_SAVE_FAILED = "The settings could not be saved. Please try again."


def _guard_credentials(result_event: str, **failure):
    """For a callback that gets credentials from a dialog.

    AppDaemon reports a callback that raises with its arguments: the dialog's
    data, password included. Log only the type and the masked message, and
    answer the dialog with ``failure``. A dialog that already got its answer
    ignores a second one."""

    def wrap(method):
        @functools.wraps(method)
        async def guarded(self, event=None, data=None, kwargs=None):
            try:
                return await method(self, event, data, kwargs)
            except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                _log(
                    f"{method.__name__} failed: "
                    f"{type(e).__name__}: {error_for_the_log(e)}",
                    level="WARNING",
                )
                self.hass.fire_event(result_event, **failure)
                return None

        return guarded

    return wrap


class V2GLibertyGlobals:
    """Class to initialise settings and CONSTANTS"""

    v2g_settings: SettingsManager
    v2g_main_app: object
    evse_client_app: object
    data_monitor: object = None
    fm_client_app: object
    calendar_client: object
    fm_data_retrieve_client: object
    amber_price_data_manager: object
    octopus_price_data_manager: object

    # Settings related to FlexMeasures
    SCHEDULE_SETTINGS_INITIALISED = {
        "entity_name": "schedule_settings_initialised",
        "entity_type": "input_boolean",
        "value_type": "bool",
        "factory_default": False,
    }
    SETTING_FM_ACCOUNT_USERNAME = {
        "entity_name": "fm_account_username",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }
    SETTING_FM_ACCOUNT_PASSWORD = {
        "entity_name": "fm_account_password",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }
    SETTING_USE_OTHER_FM_BASE_URL = {
        "entity_name": "fm_show_option_to_change_url",
        "entity_type": "input_boolean",
        "value_type": "bool",
        "factory_default": False,
    }
    SETTING_FM_BASE_URL = {
        "entity_name": "fm_host_url",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": "https://ems.seita.energy",
    }
    SETTING_FM_ASSET = {
        "entity_name": "fm_asset",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }

    # Settings related to energy contract
    ELECTRICITY_CONTRACT_SETTINGS_INITIALISED = {
        "entity_name": "electricity_contract_settings_initialised",
        "entity_type": "input_boolean",
        "value_type": "bool",
        "factory_default": False,
    }
    SETTING_ELECTRICITY_PROVIDER = {
        "entity_name": "electricity_provider",
        "entity_type": "input_select",
        "value_type": "str",
        "factory_default": "nl_generic",
    }

    # Settings related to VAT / Markup
    SETTING_USE_VAT_AND_MARKUP = {
        "entity_name": "use_vat_and_markup",
        "entity_type": "input_boolean",
        "value_type": "bool",
        "factory_default": False,
    }
    SETTING_ENERGY_PRICE_VAT = {
        "entity_name": "energy_price_vat",
        "entity_type": "input_number",
        "value_type": "int",
        "factory_default": 0,
        "min": 0,
        "max": 50,
    }
    SETTING_ENERGY_PRICE_MARKUP_PER_KWH = {
        "entity_name": "energy_price_markup_per_kwh",
        "entity_type": "input_number",
        "value_type": "float",
        "factory_default": 0,
        "min": 0,
        "max": 200,
    }
    # What the supplier pays on top of the market price per kWh fed in;
    # negative when it withholds an amount (a feed-in fee). Entered VAT included,
    # as the contract states it: the app adds no VAT to it.
    # 0 is the bare market price, as before this setting.
    SETTING_ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH = {
        "entity_name": "energy_price_feed_in_payment_per_kwh",
        "entity_type": "input_number",
        "value_type": "float",
        "factory_default": 0,
        "min": -10,
        "max": 10,
    }

    # The entity_name's to which the third party integration
    # writes the Consumption- and Production Price (Forecasts)
    SETTING_OWN_PRODUCTION_PRICE_ENTITY_ID = {
        "entity_name": "own_production_price_entity_id",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }
    SETTING_OWN_CONSUMPTION_PRICE_ENTITY_ID = {
        "entity_name": "own_consumption_price_entity_id",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }

    # Settings related to Octopus Agile contracts
    SETTING_OCTOPUS_IMPORT_CODE = {
        "entity_name": "octopus_import_code",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }
    SETTING_OCTOPUS_EXPORT_CODE = {
        "entity_name": "octopus_export_code",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }
    SETTING_GB_DNO_REGION = {
        "entity_name": "gb_dno_region",
        "entity_type": "input_select",
        "value_type": "str",
        "factory_default": None,
    }

    # Settings related to charger
    CHARGER_SETTINGS_INITIALISED = {
        "entity_name": "charger_settings_initialised",
        "entity_type": "input_boolean",
        "value_type": "bool",
        "factory_default": False,
    }
    SETTING_CHARGER_TYPE = {
        "entity_name": "charger_type",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }
    SETTING_CHARGER_HOST_URL = {
        "entity_name": "charger_host_url",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }
    SETTING_CHARGER_PORT = {
        "entity_name": "charger_port",
        "entity_type": "input_number",
        "value_type": "int",
        "factory_default": 502,
    }
    SETTING_USE_REDUCED_MAX_CHARGE_POWER = {
        "entity_name": "use_reduced_max_charge_power",
        "entity_type": "input_boolean",
        "value_type": "bool",
        "factory_default": False,
    }
    SETTING_CHARGER_MAX_CHARGE_POWER = {
        "entity_name": "charger_max_charging_power",
        "entity_type": "input_number",
        "value_type": "int",
        "factory_default": 1380,
        "min": 1380,
        "max": 25000,
    }
    SETTING_CHARGER_MAX_DISCHARGE_POWER = {
        "entity_name": "charger_max_discharging_power",
        "entity_type": "input_number",
        "value_type": "int",
        "factory_default": 1380,
        "min": 1380,
        "max": 25000,
    }

    # Settings related to car.
    # The values live in the "cars" list in the settings file (one car in this
    # release); these dicts only describe the HA entities the values are
    # projected to, and the limits (mirrored from the HA package, pinned by a
    # test) that a stored value is clamped to.
    SETTING_CHARGER_PLUS_CAR_ROUNDTRIP_EFFICIENCY = {
        "entity_name": "charger_plus_car_roundtrip_efficiency",
        "entity_type": "input_number",
        "value_type": "int",
        "factory_default": 85,
        "min": 50,
        "max": 100,
    }
    SETTING_CAR_MAX_CAPACITY_IN_KWH = {
        "entity_name": "car_max_capacity_in_kwh",
        "entity_type": "input_number",
        "value_type": "int",
        "factory_default": 24,
        "min": 10,
        "max": 200,
    }
    SETTING_CAR_CONSUMPTION_WH_PER_KM = {
        "entity_name": "car_consumption_wh_per_km",
        "entity_type": "input_number",
        "value_type": "int",
        "factory_default": 175,
        "min": 100,
        "max": 400,
    }

    # Settings related to optimisation
    SETTING_OPTIMISATION_MODE = {
        "entity_name": "optimisation_mode",
        "entity_type": "input_select",
        "value_type": "str",
        "factory_default": "price",
    }
    SETTING_CAR_MIN_SOC_IN_PERCENT = {
        "entity_name": "car_min_soc_in_percent",
        "entity_type": "input_number",
        "value_type": "int",
        "factory_default": 20,
        "min": 10,
        "max": 55,
    }
    SETTING_CAR_MAX_SOC_IN_PERCENT = {
        "entity_name": "car_max_soc_in_percent",
        "entity_type": "input_number",
        "value_type": "int",
        "factory_default": 80,
        "min": 60,
        "max": 95,
    }
    SETTING_ALLOWED_DURATION_ABOVE_MAX_SOC_IN_HRS = {
        "entity_name": "allowed_duration_above_max_soc_in_hrs",
        "entity_type": "input_number",
        "value_type": "int",
        "factory_default": 4,
        "min": 1,
        "max": 12,
    }
    # Which key in the stored car object feeds which setting dict.
    CAR_VALUE_SETTINGS = {
        "capacity_kwh": SETTING_CAR_MAX_CAPACITY_IN_KWH,
        "roundtrip_efficiency": SETTING_CHARGER_PLUS_CAR_ROUNDTRIP_EFFICIENCY,
        "consumption_wh_per_km": SETTING_CAR_CONSUMPTION_WH_PER_KM,
        "min_soc_percent": SETTING_CAR_MIN_SOC_IN_PERCENT,
        "max_soc_percent": SETTING_CAR_MAX_SOC_IN_PERCENT,
        "allowed_duration_above_max_soc_hrs": SETTING_ALLOWED_DURATION_ABOVE_MAX_SOC_IN_HRS,
    }
    # Whether the car is configured is derived, not stored, and lives in a
    # runtime sensor written with set_state: no package entry, so no Home
    # Assistant restart is needed to get it, and it can never trip
    # __process_setting over an entity HA does not know yet.
    CAR_SETTINGS_INITIALISED_ENTITY = "sensor.car_settings_initialised"
    # The numbers of a save_car_settings payload: payload key, object key, label.
    CAR_FIELDS = (
        ("capacity_kwh", "capacity_kwh", "Usable capacity"),
        ("efficiency", "roundtrip_efficiency", "Roundtrip efficiency"),
        ("consumption_wh_km", "consumption_wh_per_km", "Energy consumption"),
        ("min_soc", "min_soc_percent", "Schedule lower limit"),
        ("max_soc", "max_soc_percent", "Schedule upper limit"),
        (
            "allowed_duration_above_max",
            "allowed_duration_above_max_soc_hrs",
            "Allowed duration above the upper limit",
        ),
    )
    CAR_NAME_MAX_LENGTH = 40

    # Settings related to notifications
    ADMIN_SETTINGS_INITIALISED = {
        "entity_name": "admin_settings_initialised",
        "entity_type": "input_boolean",
        "value_type": "bool",
        "factory_default": False,
    }
    SETTING_ADMIN_MOBILE_NAME = {
        "entity_name": "admin_mobile_name",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": "",
    }
    SETTING_ADMIN_MOBILE_PLATFORM = {
        "entity_name": "admin_mobile_platform",
        "entity_type": "input_select",
        "value_type": "str",
        "factory_default": "ios",
    }

    # Settings related to calendar
    CALENDAR_SETTINGS_INITIALISED = {
        "entity_name": "calendar_settings_initialised",
        "entity_type": "input_boolean",
        "value_type": "bool",
        "factory_default": False,
    }
    SETTING_CAR_CALENDAR_SOURCE = {
        "entity_name": "car_calendar_source",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": "remoteCaldav",
    }
    SETTING_INTEGRATION_CALENDAR_ENTITY_NAME = {
        "entity_name": "integration_calendar_entity_name",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": "",
    }
    SETTING_CALENDAR_ACCOUNT_INIT_URL = {
        "entity_name": "calendar_account_init_url",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }
    SETTING_CALENDAR_ACCOUNT_USERNAME = {
        "entity_name": "calendar_account_username",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }
    SETTING_CALENDAR_ACCOUNT_PASSWORD = {
        "entity_name": "calendar_account_password",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }
    SETTING_CAR_CALENDAR_NAME = {
        "entity_name": "car_calendar_name",
        "entity_type": "input_text",
        "value_type": "str",
        "factory_default": None,
    }

    hass: Hass = None
    notifier: Notifier = None
    event_bus = None

    # Grid FM provisioning: bound each attempt so a slow/hung FlexMeasures cannot
    # block the save or startup, and guard against overlapping background
    # (startup / FM-reconnect) provisioning runs. Kept below the cards'
    # callFunction timeout (60s) so a save always returns a definitive
    # success/fm_error to the UI before the frontend gives up.
    _FM_PROVISION_TIMEOUT: int = 45
    _grid_prov_in_flight: bool = False
    _reaction_log_sensors_task: asyncio.Task | None = None
    # Forecasting automations (with the reaction opt-in only): one run at a
    # time, in the background. A request while one runs is remembered and
    # done once that run ends, so a panel saved or removed meanwhile is not
    # missed.
    _forecast_automations_running: bool = False
    _forecast_automations_wanted: bool = False
    # Settings key of the ids of the forecasting automations the app switched
    # off itself (a removed panel's). Only those are switched back on; one
    # paused on the server by someone else stays paused.
    _FORECAST_SWITCHED_OFF_KEY = "forecast_automations_switched_off"
    # Settings key of the sensors whose forecasting automation is still to be
    # switched off (a removed panel's, a phase's that is gone), as
    # {"sensor": id, "label": name}. Kept until it is done, with or without
    # the opt-in: once the sensor is gone from the settings, no later run
    # knows it.
    _FORECAST_TO_SWITCH_OFF_KEY = "forecast_automations_to_switch_off"
    # Settings key of the Residential Load sensors of the last provisioning
    # of the grid connection, phase → sensor id. A phase that is gone is
    # then also recognised after a restart, when a provisioning failed
    # (FlexMeasures not reachable) between the change and the restart.
    _RESIDENTIAL_LOAD_SENSORS_KEY = "fm_residential_load_sensor_ids"
    # A forecast run that could not finish (FlexMeasures not reachable, a
    # refusal, the weather station lookup failed) is done again after an
    # hour, at most this many times in a row.
    _FORECAST_RETRY_DELAY: int = 3600
    _FORECAST_RETRY_MAX: int = 3
    _forecast_retry_timer: str = ""
    _forecast_retries: int = 0
    # The start of the first run in a row in which a panel waited because
    # the weather station lookup failed; failures of another kind
    # (FlexMeasures not reachable) do not count. The stations may not be
    # public yet, so a panel waits for time, not for a number of runs: once
    # this is _FORECAST_RETRY_MAX retries ago, it goes without irradiance.
    # Panels saved one after the other in a few minutes all wait. Cleared
    # once a run finishes.
    _station_lookup_failing_since: datetime | None = None
    # FlexMeasures not reachable when the client is initialised (at start-up,
    # say after a power cut with the router still booting): tried again after
    # one minute, then twice as long each time, up to fifteen minutes, until
    # it works. Not for settings the user has to correct. A recurring timer,
    # not a one-shot: AppDaemon discards timer callbacks that fire while the
    # app's initialize() still runs, and with FlexMeasures and the calendar
    # timing out that can take longer than the first wait. The next tick then
    # still comes; each try replaces the timer.
    # The memo that asks for the markup of the generic Dutch contract.
    _MARKUP_ZERO_MEMO_ID = "nl_generic_markup_zero"
    _FM_START_RETRY_FIRST_DELAY: int = 60
    _FM_START_RETRY_MAX_DELAY: int = 900
    _fm_start_retry_timer: str = ""
    _fm_start_retry_delay: int = _FM_START_RETRY_FIRST_DELAY

    # The price sensors the dashboard still shows while it is behind on the
    # settings, None when it is not.
    __prices_on_dashboard: tuple[int, int] | None = None

    def __init__(self, hass: Hass, notifier: Notifier, event_bus=None):
        self.hass = hass
        self.notifier = notifier
        self.event_bus = event_bus
        self.__log = get_class_method_logger(module_name="v2g_globals")
        self.v2g_settings = SettingsManager(log=self.__log)

        # VAT/markup settings for data import (only used for nl_generic provider)
        self.use_vat_and_markup: bool = False
        self.energy_price_vat: int = 0
        self.energy_price_markup_per_kwh: float = 0
        self.energy_price_feed_in_payment_per_kwh: float = 0

        # Held for one attempt to update the dashboard.
        self.__dashboard_lock = asyncio.Lock()

    async def initialize(self):
        self.__log("Initializing V2GLibertyGlobals")
        config = await self.hass.get_plugin_config()
        # Use the HA time_zone, and not the TZ from appdaemon.yaml that AD uses.
        c.TZ = ZoneInfo(config["time_zone"])
        # It is recommended to always use the utility function get_local_now() from this module and
        # not use self.get_now() as this depends on AppDaemon OS timezone,
        # and that we have not been able to set from this code.

        # For footer of notifications
        c.HA_NAME = config["location_name"]
        c.HA_LATITUDE = config.get("latitude")
        c.HA_LONGITUDE = config.get("longitude")
        # The currency is dictated by the energy provider so it is not retrieved from config here.
        self.__log(f"initialize | {c.HA_NAME=}, {c.TZ=}, local_now: {get_local_now()}.")

        c.EVENT_RESOLUTION = timedelta(minutes=c.FM_EVENT_RESOLUTION_IN_MINUTES)

        self.hass.listen_event(
            self.__save_administrator_settings, "save_administrator_settings"
        )
        self.hass.listen_event(self.__save_calendar_settings, "save_calendar_settings")
        self.hass.listen_event(self.__save_charger_settings, "save_charger_settings")
        self.hass.listen_event(self.__save_car_settings, "save_car_settings")
        self.hass.listen_event(self.__get_car_settings, "get_car_settings")
        self.hass.listen_event(self.__get_connected_car_id, "get_connected_car_id")
        self.hass.listen_event(
            self.__save_electricity_contract_settings,
            "save_electricity_contract_settings",
        )
        self.hass.listen_event(self.__save_schedule_settings, "save_schedule_settings")
        self.hass.listen_event(self.__save_setting, "save_setting")
        # Listen to [TEST] buttons
        self.hass.listen_event(
            self.__test_charger_connection, "test_charger_connection"
        )
        self.hass.listen_event(self.__test_caldav_connection, "test_caldav_connection")
        self.hass.listen_event(
            self.__test_schedule_connection, "test_schedule_connection"
        )
        self.hass.listen_event(self.__test_fm_reachable, "test_fm_reachable")

        self.hass.listen_event(
            self.__save_grid_connection_settings, "save_grid_connection_settings"
        )
        self.hass.listen_event(
            self.__get_grid_connection_settings, "get_grid_connection_settings"
        )
        self.hass.listen_event(self.__get_charger_phase, "get_charger_phase")
        self.hass.listen_event(self.__test_grid_entities, "test_grid_entities")
        self.hass.listen_event(self.__detect_grid_entities, "detect_grid_entities")
        self.hass.listen_event(self.__detect_charger_phase, "detect_charger_phase")
        self.hass.listen_event(
            self.__cancel_charger_phase_detection, "cancel_charger_phase_detection"
        )
        self.hass.listen_event(self.__get_solar_panels, "get_solar_panels")
        self.hass.listen_event(self.__save_solar_panel, "save_solar_panel")
        self.hass.listen_event(self.__delete_solar_panel, "delete_solar_panel")

        self.hass.listen_event(
            self.__reset_to_factory_defaults, "reset_to_factory_defaults"
        )
        self.hass.listen_event(self.__reset_database, "reset_database")

        # Self-heal grid FM provisioning when FlexMeasures becomes reachable
        # again (e.g. it was down at the last save or at startup).
        if self.event_bus is not None:
            self.event_bus.add_event_listener(
                "fm_connection_status", self.__on_fm_connection_status
            )

        self.__log("Completed initializing V2GLibertyGlobals")

    ######################################################################
    #                    INITIALISATION METHODS                          #
    ######################################################################

    def get_configured_charger_type(self) -> str:
        """The charger type to build the driver for at start-up: the stored
        setting, or the default for installations that predate the setting.
        Reads the settings file if that has not happened yet.
        """
        if not self.v2g_settings.settings:
            self.v2g_settings.retrieve_settings()
        charger_type = self.v2g_settings.get("input_text.charger_type")
        return charger_type or DEFAULT_CHARGER_TYPE

    SETTINGS_FILE_PROBLEM_TAG = "settings_file_problem"

    def __report_settings_file_problem(self):
        """The settings file failed to load. Say so: without this the app runs
        on factory defaults and the user, who cannot reach /data, has no way to
        tell that from a fresh install. The two cases need different actions.
        """
        problem = self.v2g_settings.file_problem
        if problem == SettingsManager.FILE_OK:
            return
        if problem == SettingsManager.FILE_SET_ASIDE:
            message = (
                "Your settings could not be read and have been set aside as "
                f"'{self.v2g_settings.set_aside_path}'. V2G Liberty has started "
                "with factory defaults, so please set it up again."
            )
        else:
            message = (
                "The settings file could not be read. V2G Liberty is running on "
                "factory defaults and will not save anything until the add-on "
                "has been restarted."
            )
        # A sticky memo, not notify_user: that one pushes to the mobile apps of
        # the registered recipients, and after a file was set aside there are
        # none -- the recipients lived in the settings too. This lands in the
        # Home Assistant sidebar, where the user is already looking, and needs
        # nothing configured to arrive.
        self.notifier.post_sticky_memo(
            message=message,
            title="V2G Liberty settings could not be read",
            memo_id=self.SETTINGS_FILE_PROBLEM_TAG,
        )

    async def kick_off_settings(self):
        # To be called from initialise or restart event
        self.__log("called")

        self.v2g_settings.retrieve_settings()
        await self.__initialise_notification_settings()
        self.__report_settings_file_problem()

        # The car before the charger: initialising the charger runs its first
        # poll, and with a car already plugged in that is a connect transition
        # that compares the connected car against c.CAR_EV_ID.
        await self.__initialise_car_settings()
        await self.__initialise_charger_settings()
        await self.__initialise_electricity_contract_settings()
        await self.__initialise_general_settings()
        # Grid connection must be initialised before FM client, because
        # FM provisioning needs GRID_CONSUMPTION_ENTITIES to be set.
        self.__initialise_grid_connection_settings()
        self.__initialise_charger_phase_settings()
        # Solar panels must be loaded before FM client too, because PV
        # provisioning will need SOLAR_PANELS to be set.
        self.__initialise_solar_panel_settings()
        # FlexMeasures settings are influenced by the optimisation_ and general_settings.
        await self.__initialise_fm_client_settings()
        await self.__initialise_calendar_settings()

    ######################################################################
    #                    CALLBACK METHODS FROM UI                        #
    ######################################################################

    async def __save_administrator_settings(self, event, data, kwargs):
        self.__store_setting("input_text.admin_mobile_name", data["mobileName"])
        self.__store_setting(
            "input_select.admin_mobile_platform", data["mobilePlatform"]
        )
        self.__store_setting("input_boolean.admin_settings_initialised", True)

        self.hass.fire_event("save_administrator_settings.result")

        await self.__initialise_notification_settings()

    @_guard_credentials("save_calendar_settings.result", error=_SAVE_FAILED)
    async def __save_calendar_settings(self, event, data, kwargs):
        if data["source"] == "remoteCaldav":
            self.__store_setting("input_text.calendar_account_init_url", data["url"])
            self.__store_setting(
                "input_text.calendar_account_username", data["username"]
            )
            self.__store_setting(
                "input_text.calendar_account_password", data["password"]
            )
            self.__store_setting("input_text.car_calendar_name", data["calendar"])
        else:
            self.__store_setting(
                "input_text.integration_calendar_entity_name", data["calendar"]
            )
        self.__store_setting("input_text.car_calendar_source", data["source"])
        self.__store_setting("input_boolean.calendar_settings_initialised", True)

        self.hass.fire_event("save_calendar_settings.result")

        await self.__initialise_calendar_settings()
        await self.v2g_main_app.kick_off_v2g_liberty()

    async def __save_charger_settings(self, event, data, kwargs):
        charger_type = data.get("charger_type") or self.evse_client_app.CHARGER_TYPE

        # The phase arrives together with the rest of the charger settings: the
        # dialog collects everything and saves once, at the end. Saving the type
        # earlier (and swapping the driver with it) left whoever abandoned the
        # flow with a new charger and the phase of the one it replaced.
        # Validate before storing anything, so a refused phase does not leave
        # half of the settings applied -- the very thing this prevents.
        raw_phase = data.get("connected_to_phase")
        phases = None
        if raw_phase is not None:
            phases = self.normalise_charger_phases(raw_phase)
            if phases is None:
                self.__log(
                    f"rejected connected_to_phase={raw_phase!r}",
                    level="WARNING",
                )
                self.hass.fire_event(
                    "save_charger_settings.result",
                    error=(
                        "connected_to_phase must be a phase (1, 2 or 3) "
                        "or a list of distinct phases"
                    ),
                )
                return

        self.__store_setting("input_text.charger_type", charger_type)
        self.__store_setting("input_text.charger_host_url", data["host"])
        self.__store_setting("input_number.charger_port", data["port"])
        self.__store_setting(
            "input_boolean.use_reduced_max_charge_power",
            data["useReducedMaxChargePower"],
        )
        if data["useReducedMaxChargePower"]:
            self.__store_setting(
                "input_number.charger_max_charging_power", data["maxChargingPower"]
            )
            self.__store_setting(
                "input_number.charger_max_discharging_power",
                data["maxDischargingPower"],
            )
        if phases is not None:
            self.v2g_settings.store_object(
                "charger_phase", {"connected_to_phase": phases}
            )
            self.__initialise_charger_phase_settings()
            self.__signal_charger_phase_changed()
            asyncio.ensure_future(self.__write_charger_phase_to_fm())

        self.__store_setting("input_boolean.charger_settings_initialised", True)

        self.hass.fire_event("save_charger_settings.result")

        if charger_type != self.evse_client_app.CHARGER_TYPE:
            await self.__switch_evse_client(charger_type)
        # The car flag depends on the charger: a car without an id is finished
        # on a Quasar but not on a charger that identifies cars.
        await self.__refresh_car_settings_initialised()
        await self.__initialise_charger_settings()
        await self.__try_historical_import()
        await self.v2g_main_app.kick_off_v2g_liberty()

    async def __switch_evse_client(self, charger_type: str):
        """Replace the running charger driver by one for ``charger_type``.

        The driver is created at start-up from the stored type; when the user
        selects another type it is swapped here without a restart: the old
        driver releases its polling, timers and connection, the new one is
        wired to the same consumers and initialised by the caller.
        """
        self.__log(f"switching charger driver to '{charger_type}'")
        new_evse = create_evse_client(
            charger_type, self.hass, self.event_bus, self.notifier
        )
        old_evse = self.evse_client_app
        if old_evse is not None:
            await old_evse.shutdown()
        new_evse.v2g_main_app = self.v2g_main_app
        self.evse_client_app = new_evse
        self.v2g_main_app.evse_client_app = new_evse
        if self.data_monitor is not None:
            self.data_monitor.evse_client_app = new_evse

    async def __get_car_settings(self, event, data, kwargs):
        """Answer the car card and dialog with everything they show: the stored
        car, or the factory defaults when there is none. Always fires its
        result, so the card's call never waits for its timeout."""
        car = self.__stored_car()
        payload = {
            "name": str(car.get("name") or ""),
            "ev_id": str(car.get("ev_id") or ""),
            "configured": bool(car.get("configured")),
            "identifies_car": self.__charger_identifies_car(),
        }
        for key, setting in self.CAR_VALUE_SETTINGS.items():
            payload[key] = self.__car_value_or_default(setting, car.get(key))
        self.hass.fire_event("get_car_settings.result", **payload)

    @staticmethod
    def __car_value_or_default(setting: dict, value):
        """One stored car value as a number, or the factory default when there
        is none. Coerced because a value migrated from the old entity-keyed
        settings can be a string ("59.0"), and the card would show that as it
        is -- and the dialog would put it in a number field."""
        if value is None or value == "":
            return setting["factory_default"]
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return setting["factory_default"]

    async def __save_car_settings(self, event, data, kwargs):
        """Store the car in one go, from the last page of the car dialog.

        Everything is validated first; a refusal stores nothing and answers
        with an error, so an abandoned or faulty dialog never leaves half a
        car behind. On success the bare result goes out before the follow-up
        work, so the dialog closes at once.
        """
        stored = self.__stored_car()

        name = str(data.get("name") or "").strip()[: self.CAR_NAME_MAX_LENGTH]
        if not name:
            self.__refuse_car_settings("Please give the car a name.")
            return

        values = {}
        for payload_key, object_key, label in self.CAR_FIELDS:
            setting = self.CAR_VALUE_SETTINGS[object_key]
            value, error = self.__validate_car_number(
                setting, data.get(payload_key), label
            )
            if error:
                self.__refuse_car_settings(error)
                return
            values[object_key] = value

        # An empty id keeps the stored one: the dialog only sends an id when
        # the user read (and accepted) a new one.
        ev_id = str(data.get("ev_id") or "").strip() or str(stored.get("ev_id") or "")
        if not ev_id and self.__charger_identifies_car():
            self.__refuse_car_settings(
                "Connect the car to the charger so its ID can be read, then try again."
            )
            return

        self.__store_car({"name": name, "ev_id": ev_id, "configured": True, **values})
        self.hass.fire_event("save_car_settings.result")

        await self.__initialise_car_settings()
        resumed = await self.v2g_main_app.handle_car_settings_saved()
        if not resumed:
            # Restoring the charge mode already re-activates the driver through
            # the charge-mode listener; a kick-off on top would race it.
            await self.v2g_main_app.kick_off_v2g_liberty()

    async def __get_connected_car_id(self, event, data, kwargs):
        """Read the id of the connected car on request from the car dialog.
        Always fires its result: the dialog's call would otherwise wait for
        its timeout."""
        evse = self.evse_client_app
        identifies_car = self.__charger_identifies_car()
        ev_id, reason = "", "unsupported"
        if identifies_car:
            try:
                ev_id, reason = await evse.read_connected_car_id()
            except Exception as e:
                # The driver catches its own errors; this is the safety net.
                self.__log(f"reading the car id failed: {e}", level="WARNING")
                ev_id, reason = "", "read_failed"
        stored_ev_id = str(self.__stored_car().get("ev_id") or "")
        # The dialog shows the user whatever comes back here, so a complaint
        # about what it shows is only diagnosable if the answer is in the log.
        self.__log(
            f"answering with ev_id='{ev_id}', reason='{reason}', "
            f"stored_ev_id='{stored_ev_id}', identifies_car={identifies_car}."
        )
        self.hass.fire_event(
            "get_connected_car_id.result",
            ev_id=ev_id,
            reason=reason,
            stored_ev_id=stored_ev_id,
            identifies_car=identifies_car,
        )

    def __refuse_car_settings(self, error: str):
        self.__log(f"refused car settings: {error}", level="WARNING")
        self.hass.fire_event("save_car_settings.result", error=error)

    @staticmethod
    def __validate_car_number(setting: dict, raw, label: str):
        """Refuse, do not clamp: a settings dialog must say no. (Clamping with a
        memo is right for a stored value at boot, wrong for user input.)"""
        low, high = setting["min"], setting["max"]
        try:
            value = int(float(raw))
        except (TypeError, ValueError):
            return None, f"{label} must be a whole number between {low} and {high}."
        if not low <= value <= high:
            return None, f"{label} must be between {low} and {high}."
        return value, None

    def __store_car(self, car: dict):
        """This release holds one car: the list is replaced by that one."""
        self.v2g_settings.store_object("cars", [car])

    async def __save_electricity_contract_settings(self, event, data, kwargs):
        self.__log("Saving electricity contract settings")
        if data["contract"] == "nl_generic":
            # Both are checked before either is stored: a refusal stores nothing.
            vat, vat_error = self.__validate_price_component(
                self.SETTING_ENERGY_PRICE_VAT, data.get("vat"), "VAT"
            )
            markup, markup_error = self.__validate_price_component(
                self.SETTING_ENERGY_PRICE_MARKUP_PER_KWH,
                data.get("markup"),
                "Purchase costs",
            )
            # Optional: a dialog from before this setting does not send it, and
            # then the stored value stays.
            feed_in, feed_in_error = None, None
            if "feedInPayment" in data:
                feed_in, feed_in_error = self.__validate_price_component(
                    self.SETTING_ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH,
                    data["feedInPayment"],
                    "Feed-in payment",
                )
            error = vat_error or markup_error or feed_in_error
            if error:
                self.__log(
                    f"refused electricity contract settings: {error}", level="WARNING"
                )
                self.hass.fire_event(
                    "save_electricity_contract_settings.result", error=error
                )
                return
            self.__store_setting("input_number.energy_price_vat", vat)
            self.__store_setting("input_number.energy_price_markup_per_kwh", markup)
            if feed_in is not None:
                self.__store_setting(
                    "input_number.energy_price_feed_in_payment_per_kwh", feed_in
                )
        elif data["contract"] == "au_amber_electric":
            self.__store_setting(
                "input_text.own_consumption_price_entity_id",
                data["consumptionPriceEntity"],
            )
            self.__store_setting(
                "input_text.own_production_price_entity_id",
                data["productionPriceEntity"],
            )
        elif data["contract"] == "gb_octopus_energy":
            self.__store_setting("input_text.octopus_import_code", data["importCode"])
            self.__store_setting("input_text.octopus_export_code", data["exportCode"])
            self.__store_setting("input_select.gb_dno_region", data["region"])
        self.__store_setting("input_select.electricity_provider", data["contract"])
        self.__store_setting(
            "input_boolean.electricity_contract_settings_initialised", True
        )
        self.hass.fire_event("save_electricity_contract_settings.result")

        previous_prices = self.__price_sensor_ids()
        await self.__initialise_electricity_contract_settings()
        await self.v2g_main_app.kick_off_v2g_liberty()
        await self.fm_data_retrieve_client.initialize(
            v2g_args="changed energy contract settings",
            use_vat_and_markup=self.use_vat_and_markup,
            energy_price_vat=self.energy_price_vat,
            markup_per_kwh=self.energy_price_markup_per_kwh,
            feed_in_payment_per_kwh=self.energy_price_feed_in_payment_per_kwh,
        )
        # Last, so that a slow FlexMeasures does not hold up the new schedule.
        await self.__show_new_prices_on_dashboard(previous_prices)
        self.__log("Completed saving electricity contract settings")

    @staticmethod
    def __price_sensor_ids() -> tuple[int, int]:
        """The price sensors schedules use now: (consumption, production)."""
        return c.FM_PRICE_CONSUMPTION_SENSOR_ID, c.FM_PRICE_PRODUCTION_SENSOR_ID

    async def __show_new_prices_on_dashboard(self, previous_prices: tuple[int, int]):
        """Show the prices schedules now use on the charger's FlexMeasures page,
        in place of the previous supplier's, with retry mechanism.

        Best-effort: the dashboard is only for looking at, so a failure is
        logged and never gets in the way of the settings or the schedules.
        After the last attempt the dashboard stays behind until the contract is
        saved again, with the same supplier or another."""
        if self.__prices_on_dashboard is None:
            if previous_prices == self.__price_sensor_ids():
                return
            self.__prices_on_dashboard = previous_prices

        max_attempts = 5
        delay = 15
        for attempt in range(max_attempts):
            try:
                await self.__update_prices_on_dashboard()
                return
            except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                self.__log(
                    f"Could not show the new prices on the dashboard "
                    f"(attempt {attempt + 1}/{max_attempts}): {e}",
                    level="WARNING",
                )
            if attempt < max_attempts - 1:
                await asyncio.sleep(delay)

    async def __update_prices_on_dashboard(self):
        """One attempt to bring the dashboard in step with the settings.

        The prices are read here and not passed in: the supplier can change
        again while an earlier change is still being retried."""
        async with self.__dashboard_lock:
            shown = self.__prices_on_dashboard
            prices = self.__price_sensor_ids()
            if shown is None or shown == prices:
                self.__prices_on_dashboard = None
                return
            client = self.fm_client_app.client
            asset_id = self.fm_client_app._charger_asset_id
            if client is None or asset_id is None:
                raise ConnectionError("FlexMeasures is not connected")

            asset = await client.get_asset(asset_id, parse_json_fields=True)
            current = asset.get("sensors_to_show")
            updated = replace_price_sensors(current, shown, prices)
            if updated != current:
                await client.update_asset(asset_id, {"sensors_to_show": updated})
                self.__log(
                    f"Dashboard of asset {asset_id} now shows price sensors {prices}."
                )
            # Still behind if the supplier changed during the update.
            in_step = prices == self.__price_sensor_ids()
            self.__prices_on_dashboard = None if in_step else prices

    @staticmethod
    def __validate_price_component(setting: dict, raw, label: str):
        """Refuse, do not clamp, like the car values. Above all an empty value
        must never be stored: converting it fails at every start. 0 is fine."""
        low, high = setting["min"], setting["max"]
        whole = setting["value_type"] == "int"
        try:
            # float(True) is 1.0, so a boolean has to be stopped before it.
            value = math.nan if isinstance(raw, bool) else float(raw)
        except (TypeError, ValueError):
            value = math.nan
        # A NaN fails the range check too, so text and empty land here as well.
        if not low <= value <= high or (whole and not value.is_integer()):
            kind = "a whole number" if whole else "a number"
            return None, f"{label} must be {kind} between {low} and {high}."
        return (int(value) if whole else value), None

    @_guard_credentials("save_schedule_settings.result", error=_SAVE_FAILED)
    async def __save_schedule_settings(self, event, data, kwargs):
        self.__store_setting("input_text.fm_account_username", data["username"])
        self.__store_setting("input_text.fm_account_password", data["password"])
        self.__store_setting(
            "input_boolean.fm_show_option_to_change_url", data["useOtherServer"]
        )
        self.__store_setting("input_text.fm_host_url", data["host"])
        self.__store_setting("input_text.fm_asset", data["asset"])
        self.__store_setting("input_boolean.schedule_settings_initialised", True)

        self.hass.fire_event("save_schedule_settings.result")

        await self.__initialise_fm_client_settings()
        await self.v2g_main_app.kick_off_v2g_liberty()

    async def __save_setting(self, event, data, kwargs):
        self.__store_setting(data["entity"], data["value"])

        self.hass.fire_event("save_setting.result")

        await self.__initialise_general_settings()
        if data["entity"] == "input_select.optimisation_mode":
            # Only now: the context is built from c.OPTIMISATION_MODE, which
            # __initialise_general_settings has just read.
            await self.__set_fm_optimisation_context()
        await self.v2g_main_app.kick_off_v2g_liberty()

    # ── Grid connection settings (entity-free, JSON-based) ─────────────

    # Canonical schema of the persisted ``grid_connection`` settings object.
    # NB two different kinds of sensor are stored here (JSON cannot carry
    # comments, so the distinction is documented in code):
    #   - ``consumption_entities`` / ``production_entities`` — per-phase POWER
    #     sensors (W/kW): power drawn from / fed back to the grid.
    #   - ``consumption_registers`` / ``production_registers`` — cumulative
    #     ENERGY meter registers (kWh, state_class total_increasing; OBIS
    #     1.8.x import / 2.8.x export), summed per tariff.
    _GRID_CONNECTION_DEFAULTS = {
        "phases": 3,
        "capacity_per_phase": 25,
        "consumption_entities": [],  # power sensors (W/kW), per phase
        "production_entities": [],  # power sensors (W/kW), per phase
        "consumption_registers": [],  # cumulative energy registers (kWh, import)
        "production_registers": [],  # cumulative energy registers (kWh, export)
    }

    def __initialise_solar_panel_settings(self):
        """Load solar panel settings from JSON and set constants.

        Solar panels are stored as a list of dicts under the
        ``solar_panels`` key in the settings JSON. An empty list means
        no PV monitoring is configured.
        """
        self.__log("called")
        panels = self.v2g_settings.get_object("solar_panels", default=[])
        if not isinstance(panels, list):
            self.__log(
                f"solar_panels has invalid type {type(panels).__name__}, ignoring"
            )
            panels = []
        c.SOLAR_PANELS = panels
        self.__log(f"Solar panels: {len(panels)} configured")

    def __signal_solar_panels_changed(self):
        """Let data_monitor register its PV listeners on the saved panels,
        without an app restart."""
        if self.event_bus is not None:
            self.event_bus.emit_event("solar_panels_changed")

    def __initialise_grid_connection_settings(self):
        """Load grid connection settings from JSON and set constants."""
        self.__log("called")
        data = self.v2g_settings.get_object("grid_connection")
        if data is None:
            self.__log("Grid connection not configured")
            c.GRID_PHASES = self._GRID_CONNECTION_DEFAULTS["phases"]
            c.GRID_CAPACITY_PER_PHASE = self._GRID_CONNECTION_DEFAULTS[
                "capacity_per_phase"
            ]
            c.GRID_CONSUMPTION_ENTITIES = []
            c.GRID_PRODUCTION_ENTITIES = []
            c.METER_CONSUMPTION_REGISTERS = []
            c.METER_PRODUCTION_REGISTERS = []
            return

        c.GRID_PHASES = data.get("phases", self._GRID_CONNECTION_DEFAULTS["phases"])
        c.GRID_CAPACITY_PER_PHASE = data.get(
            "capacity_per_phase",
            self._GRID_CONNECTION_DEFAULTS["capacity_per_phase"],
        )
        c.GRID_CONSUMPTION_ENTITIES = data.get("consumption_entities", [])
        c.GRID_PRODUCTION_ENTITIES = data.get("production_entities", [])
        c.METER_CONSUMPTION_REGISTERS = data.get("consumption_registers", [])
        c.METER_PRODUCTION_REGISTERS = data.get("production_registers", [])
        self.__log(
            f"Grid connection: {c.GRID_PHASES} phase(s), "
            f"{c.GRID_CAPACITY_PER_PHASE}A, "
            f"{len(c.GRID_CONSUMPTION_ENTITIES)} consumption entities"
        )

    async def __save_grid_connection_settings(self, event, data, kwargs):
        """Handle save_grid_connection_settings event from UI.

        FM provisioning is blocking: nothing is persisted (neither to disk nor
        to the ``c.GRID_*`` constants) unless provisioning succeeds first.

        **Response event:** ``save_grid_connection_settings.result``
            - success: no error keys (empty payload).
            - ``error`` (str): validation failure. Nothing persisted.
            - ``fm_error`` (str): FM provisioning failed (client not connected,
              missing/duplicate asset, or exception from ``ensure_*``). Nothing
              persisted and ``c.GRID_*`` left unchanged. The UI keeps the form
              values and offers Retry; ``ensure_*`` is idempotent so a Retry is
              safe.
        """
        phases = data.get("phases")
        capacity = data.get("capacity_per_phase")
        consumption = data.get("consumption_entities", [])
        production = data.get("production_entities", [])
        # Cumulative energy meter registers are optional (a grid connection may
        # be configured without them). Coerce to lists; no per-phase count.
        consumption_registers = data.get("consumption_registers") or []
        production_registers = data.get("production_registers") or []

        # Validate
        if phases not in (1, 3):
            self.hass.fire_event(
                "save_grid_connection_settings.result",
                error="phases must be 1 or 3",
            )
            return
        if not isinstance(capacity, (int, float)) or capacity <= 0:
            self.hass.fire_event(
                "save_grid_connection_settings.result",
                error="capacity_per_phase must be a positive number",
            )
            return
        if len(consumption) != phases or len(production) != phases:
            self.hass.fire_event(
                "save_grid_connection_settings.result",
                error=f"Expected {phases} entity/entities per list",
            )
            return
        shared = shared_power_sensors(consumption, production)
        if shared:
            # A sensor chosen twice hides a phase or a direction from the fuse
            # guard, which would then take a loaded phase for an idle one. The
            # dialog checks this first, in the user's language; this is the
            # safety net, so it still says what to do.
            self.hass.fire_event(
                "save_grid_connection_settings.result",
                error=(
                    f"A sensor is chosen more than once ({', '.join(shared)}). "
                    "Each phase and direction needs its own sensor. If your "
                    "meter only has a sensor per phase that goes negative when "
                    "you return power, make two template sensors from it: see "
                    "'Load balancing' in the add-on documentation."
                ),
            )
            return

        # The charger phase is a phase number, tied to the order of the
        # consumption sensors. Detection reads consumption minus production
        # per phase, but the consumption sensors set the order. Another number
        # of phases or other consumption sensors may make it point at another
        # phase, so it is cleared for re-detection. Other production sensors
        # alone leave it valid: they could at worst make a new detection fail
        # (the discharge test pointing elsewhere), never point the stored
        # phase at another one.
        old = self.v2g_settings.get_object("grid_connection") or {}
        phases_changed = old.get("phases") != phases
        consumption_changed = old.get("consumption_entities") != consumption

        grid_data = {
            "phases": phases,
            "capacity_per_phase": capacity,
            "consumption_entities": consumption,
            "production_entities": production,
            "consumption_registers": consumption_registers,
            "production_registers": production_registers,
        }

        # FM provisioning must succeed BEFORE anything is persisted. Apply the
        # new values to the in-memory constants so __provision_grid_assets uses
        # them, but roll back on failure so a failed save leaves no trace —
        # neither on disk nor in c.GRID_*.
        prev_constants = (
            c.GRID_PHASES,
            c.GRID_CAPACITY_PER_PHASE,
            c.GRID_CONSUMPTION_ENTITIES,
            c.GRID_PRODUCTION_ENTITIES,
            c.METER_CONSUMPTION_REGISTERS,
            c.METER_PRODUCTION_REGISTERS,
        )
        c.GRID_PHASES = phases
        c.GRID_CAPACITY_PER_PHASE = capacity
        c.GRID_CONSUMPTION_ENTITIES = consumption
        c.GRID_PRODUCTION_ENTITIES = production
        c.METER_CONSUMPTION_REGISTERS = consumption_registers
        c.METER_PRODUCTION_REGISTERS = production_registers
        try:
            await asyncio.wait_for(
                self.__provision_grid_assets(),
                timeout=self._FM_PROVISION_TIMEOUT,
            )
        except Exception as e:
            (
                c.GRID_PHASES,
                c.GRID_CAPACITY_PER_PHASE,
                c.GRID_CONSUMPTION_ENTITIES,
                c.GRID_PRODUCTION_ENTITIES,
                c.METER_CONSUMPTION_REGISTERS,
                c.METER_PRODUCTION_REGISTERS,
            ) = prev_constants
            reason = (
                "FlexMeasures did not respond in time"
                if isinstance(e, asyncio.TimeoutError)
                else str(e)
            )
            self.__log(f"Grid FM provisioning failed: {reason}", level="WARNING")
            self.hass.fire_event(
                "save_grid_connection_settings.result", fm_error=reason
            )
            return

        # Provisioning succeeded → persist locally.
        self.v2g_settings.store_object("grid_connection", grid_data)

        if phases_changed or consumption_changed:
            self.v2g_settings.store_object(
                "charger_phase",
                {"connected_to_phase": None},
            )
            self.__initialise_charger_phase_settings()
            asyncio.ensure_future(self.__write_charger_phase_to_fm())
            self.__log(
                "Cleared charger phase (grid phases or consumption sensors changed)"
            )

        # Let data_monitor re-register its grid listeners on the new entities
        # without an app restart.
        if self.event_bus is not None:
            self.event_bus.emit_event("grid_settings_changed")

        self.hass.fire_event("save_grid_connection_settings.result")

    async def __get_grid_connection_settings(self, event, data, kwargs):
        """Handle get_grid_connection_settings event from UI."""
        grid_data = self.v2g_settings.get_object("grid_connection")
        if grid_data is None:
            grid_data = dict(self._GRID_CONNECTION_DEFAULTS)
            grid_data["configured"] = False
        else:
            grid_data["configured"] = True
        self.hass.fire_event("get_grid_connection_settings.result", **grid_data)

    # ── Solar panel CRUD ──────────────────────────────────────────────

    # Fields accepted from the save_solar_panel event payload. AppDaemon's
    # HA plugin attaches a "metadata" key (time_fired, origin, context) to
    # event data; whitelisting prevents that — and any other unknown keys —
    # from leaking into the persisted panel dict.
    _PANEL_FIELDS = frozenset(
        {
            "id",
            "name",
            "phases",
            "connected_to_phase",
            "peak_power_wp",
            "power_entity_id",
            "curtailable",
            "curtail_entity_id",
            "fm_asset_id",
            "fm_sensor_id",
        }
    )

    def __load_solar_panels_list(self) -> list[dict]:
        """Read the solar panels list from settings, normalised to a list."""
        panels = self.v2g_settings.get_object("solar_panels", default=[])
        return panels if isinstance(panels, list) else []

    def __next_solar_panel_id(self, panels: list[dict]) -> str:
        """Return the next free `sp_<n>` id (max n + 1, never reuses)."""
        max_n = 0
        for p in panels:
            pid = p.get("id", "")
            if isinstance(pid, str) and pid.startswith("sp_"):
                try:
                    n = int(pid[3:])
                    if n > max_n:
                        max_n = n
                except ValueError:
                    pass
        return f"sp_{max_n + 1}"

    def __validate_solar_panel(self, panel: dict) -> str | None:
        """Validate a solar panel payload.

        Returns ``None`` if the panel is valid, or an error message string
        suitable for the ``save_solar_panel.result`` response.

        Rules:
        - ``name`` must be a non-empty string.
        - ``power_entity_id`` must be a non-empty string (HA entity id).
        - ``peak_power_wp`` must be a whole number between 500 and 15000.
        - ``phases`` must be 1 or 3 and may not exceed ``GRID_PHASES``.
        - ``connected_to_phase`` (1, 2, or 3) is required when a 1-phase
          panel is installed on a 3-phase grid.
        - ``curtail_entity_id`` is required when ``curtailable`` is True.
        """
        name = panel.get("name")
        if not isinstance(name, str) or not name.strip():
            return "Name must be a non-empty string"

        power_entity_id = panel.get("power_entity_id")
        if not isinstance(power_entity_id, str) or not power_entity_id.strip():
            return "power_entity_id is required"

        peak_power_wp = panel.get("peak_power_wp")
        # bool is a subclass of int, so reject it explicitly.
        if (
            not isinstance(peak_power_wp, (int, float))
            or isinstance(peak_power_wp, bool)
            or peak_power_wp != int(peak_power_wp)
            or peak_power_wp < 500
            or peak_power_wp > 15000
        ):
            return "peak_power_wp must be a whole number between 500 and 15000"

        phases = panel.get("phases")
        if phases not in (1, 3):
            return "phases must be 1 or 3"
        if phases > c.GRID_PHASES:
            return f"phases ({phases}) cannot exceed grid phases ({c.GRID_PHASES})"

        if phases == 1 and c.GRID_PHASES == 3:
            connected_to_phase = panel.get("connected_to_phase")
            if connected_to_phase not in (1, 2, 3):
                return (
                    "connected_to_phase (1, 2, or 3) is required for a "
                    "1-phase panel on a 3-phase grid"
                )

        if panel.get("curtailable") is True:
            curtail_entity_id = panel.get("curtail_entity_id")
            if not isinstance(curtail_entity_id, str) or not curtail_entity_id.strip():
                return "curtail_entity_id is required when curtailable is True"

        return None

    def __solar_panel_inconsistency_reason(self, panel: dict) -> str | None:
        """Check whether ``panel`` still fits the current grid configuration.

        Returns ``None`` if the panel is consistent, or a user-facing string
        explaining what's wrong. Inconsistency typically appears when the
        user changes the grid phase count after panels have been saved
        (plan task 30) — nothing is auto-fixed; the UI marks affected
        panels so the user can correct them via the edit dialog.
        """
        phases = panel.get("phases")
        if not isinstance(phases, int) or phases > c.GRID_PHASES:
            return (
                f"Panel is configured for {phases}-phase but the grid is now "
                f"{c.GRID_PHASES}-phase. Edit the panel to update its phases."
            )
        if phases == 1 and c.GRID_PHASES == 3:
            connected = panel.get("connected_to_phase")
            if connected not in (1, 2, 3):
                return (
                    "1-phase panel on a 3-phase grid needs a connected_to_phase "
                    "value (L1, L2 or L3). Edit the panel to set it."
                )
        return None

    async def __get_solar_panels(self, event, data, kwargs):
        """Handle ``get_solar_panels`` HA event.

        **Emitted by:** cards (UI) to fetch the current list.

        **Request payload:** none.

        **Response event:** ``get_solar_panels.result``
            - ``solar_panels`` (list[dict]): the current configured panels.
              Each panel dict is annotated with an extra ``inconsistency_reason``
              field (``str | null``) so the card can flag panels whose
              configuration no longer matches the current grid setup.
        """
        panels = self.__load_solar_panels_list()
        annotated = [
            {**p, "inconsistency_reason": self.__solar_panel_inconsistency_reason(p)}
            for p in panels
        ]
        self.hass.fire_event("get_solar_panels.result", solar_panels=annotated)

    async def __save_solar_panel(self, event, data, kwargs):
        """Handle ``save_solar_panel`` HA event (insert or update).

        **Emitted by:** cards (UI) when the user adds or edits a panel.

        **Request payload:** panel fields. When ``id`` is absent the
        payload is treated as a new panel and an ``sp_<n>`` id is
        generated. When ``id`` is present the existing panel is updated
        (merge semantics: missing keys retain their stored value).

        Fields (see ``__validate_solar_panel`` for rules):
            - ``name`` (str, required)
            - ``power_entity_id`` (str, required)
            - ``phases`` (1 or 3, required; ≤ ``GRID_PHASES``)
            - ``connected_to_phase`` (1, 2, or 3; required when 1-phase
              panel on 3-phase grid)
            - ``peak_power_wp`` (number, optional)
            - ``curtailable`` (bool, optional)
            - ``curtail_entity_id`` (str, required when curtailable)

        **Response event:** ``save_solar_panel.result`` (mutually exclusive
        payload variants)
            - ``solar_panels`` (list[dict]): updated full list on success;
              the saved panel includes ``fm_asset_id`` and ``fm_sensor_id``
              from FM provisioning.
            - ``error`` (str): validation or id-lookup failure. Nothing
              was persisted.
            - ``fm_error`` (str): FM provisioning failed (client not
              connected, missing parent asset, or exception from
              ``ensure_asset`` / ``ensure_sensor``). Nothing was
              persisted. The UI is expected to keep form values and
              offer Retry; ``ensure_*`` is idempotent so a Retry is safe.
        """
        # Whitelist known fields; ignore HA event metadata and any other
        # unexpected keys (see _PANEL_FIELDS docstring).
        incoming = {k: v for k, v in data.items() if k in self._PANEL_FIELDS}
        panel_id = incoming.get("id")
        panels = self.__load_solar_panels_list()

        if panel_id:
            updated_index = next(
                (i for i, p in enumerate(panels) if p.get("id") == panel_id),
                None,
            )
            if updated_index is None:
                self.hass.fire_event(
                    "save_solar_panel.result",
                    error=f"Solar panel '{panel_id}' not found",
                )
                return
            candidate = {**panels[updated_index], **incoming}
            error = self.__validate_solar_panel(candidate)
            if error:
                self.hass.fire_event("save_solar_panel.result", error=error)
                return
        else:
            error = self.__validate_solar_panel(incoming)
            if error:
                self.hass.fire_event("save_solar_panel.result", error=error)
                return
            incoming["id"] = self.__next_solar_panel_id(panels)
            candidate = incoming

        # Cross-panel uniqueness checks: a panel must not clash with
        # another on either name (display label) or power_entity_id (the
        # physical sensor). Two panels sharing the same sensor would feed
        # FM the same readings under two asset identities, corrupting the
        # forecasts for both.
        candidate_name_norm = candidate["name"].strip().casefold()
        candidate_power_entity = candidate["power_entity_id"]
        for p in panels:
            if p.get("id") == candidate.get("id"):
                continue  # skip self on update
            if (p.get("name") or "").strip().casefold() == candidate_name_norm:
                self.hass.fire_event(
                    "save_solar_panel.result",
                    error=(
                        f"A solar panel named '{candidate['name'].strip()}' "
                        "already exists. Please choose a different name."
                    ),
                )
                return
            if p.get("power_entity_id") == candidate_power_entity:
                self.hass.fire_event(
                    "save_solar_panel.result",
                    error=(
                        f"The sensor '{candidate_power_entity}' is already used "
                        f"by solar panel '{p.get('name')}'. Each panel must "
                        "have its own power sensor."
                    ),
                )
                return

        # FM provisioning must succeed before the panel is persisted locally.
        # An exception here (FM disconnected, missing parent asset, error
        # in ensure_*) is reported as fm_error so the UI can show the
        # message and offer Retry. Idempotent ensure_* calls keep a Retry
        # safe even if ensure_asset already succeeded on a previous try.
        try:
            await self.__provision_solar_panel_assets(candidate)
        except Exception as e:
            self.__log(
                f"Solar panel FM provisioning failed for "
                f"'{candidate.get('name')}': {e}",
                level="WARNING",
            )
            self.hass.fire_event("save_solar_panel.result", fm_error=str(e))
            return

        if panel_id:
            panels[updated_index] = candidate
        else:
            panels.append(candidate)

        self.v2g_settings.store_object("solar_panels", panels)
        self.__initialise_solar_panel_settings()
        self.__signal_solar_panels_changed()
        self.__ensure_forecast_automations_soon()
        self.hass.fire_event("save_solar_panel.result", solar_panels=c.SOLAR_PANELS)

    async def __provision_solar_panel_assets(self, panel: dict) -> None:
        """Ensure an FM asset + power sensor exist for ``panel``.

        Mutates ``panel`` in place to add ``fm_asset_id`` and
        ``fm_sensor_id``. Idempotent: existing FM asset/sensor (matched
        by name) are reused.

        Raises ``RuntimeError`` with a user-facing message when FM is
        not available (client disconnected, Mains Connection asset
        missing). Underlying ``ensure_*`` exceptions propagate unchanged.
        The caller is expected to convert any exception into an
        ``fm_error`` response so the UI can show the message and offer
        Retry.
        """
        if self.fm_client_app.client is None:
            raise RuntimeError(
                "FlexMeasures is not connected. "
                "Configure FlexMeasures access and try again."
            )
        if c.FM_MAINS_CONNECTION_ASSET_ID is None:
            raise RuntimeError(
                "Grid connection has not been registered with FlexMeasures. "
                "Save the grid connection first."
            )

        asset_attributes = {
            "peak_power_wp": panel.get("peak_power_wp"),
            "connected_to_phase": self.panel_phases(panel),
            # Re-asserting the asset is active. Clears the deletion
            # marker set by mark_asset_deleted if this is a re-add of a
            # panel that was previously locally deleted.
            "v2g_liberty_deleted_at": None,
        }
        # Pass the stored fm_asset_id so a rename updates the existing FM
        # asset in place (preserving identity + history) instead of creating
        # a new one and orphaning the old.
        asset_id = await self.fm_client_app.ensure_asset(
            name=panel["name"],
            generic_asset_type="solar",
            parent_asset_id=c.FM_MAINS_CONNECTION_ASSET_ID,
            attributes=asset_attributes,
            asset_id=panel.get("fm_asset_id"),
        )
        panel["fm_asset_id"] = asset_id

        sensor_id = await self.fm_client_app.ensure_sensor(
            name="Power",
            unit="kW",
            asset_id=asset_id,
        )
        panel["fm_sensor_id"] = sensor_id

        # Show the power sensor on the PV asset's FM page (top-level field,
        # leaves the asset attributes untouched).
        await self.fm_client_app.client.update_asset(
            asset_id,
            {"sensors_to_show": [sensor_id]},
        )

        self.__log(
            f"Solar panel FM provisioning complete for '{panel['name']}': "
            f"asset={asset_id}, sensor={sensor_id}, "
            f"sensors_to_show=[{sensor_id}]"
        )

    async def __delete_solar_panel(self, event, data, kwargs):
        """Handle ``delete_solar_panel`` HA event.

        **Emitted by:** cards (UI) when the user removes a panel.

        **Request payload:**
            - ``id`` (str, required): the panel id to delete.

        **Response event:** ``delete_solar_panel.result``
            - ``solar_panels`` (list[dict]): updated full list on success.
            - ``error`` (str): error message when ``id`` is missing or no
              panel with that id exists. Mutually exclusive with
              ``solar_panels``.

        Any provisioned FM asset/sensor for the deleted panel is left in
        place; a warning is logged so the orphaned resources can be
        cleaned up manually if desired.
        """
        panel_id = data.get("id")
        if not panel_id:
            self.hass.fire_event(
                "delete_solar_panel.result", error="Missing 'id' field"
            )
            return

        panels = self.__load_solar_panels_list()
        deleted = next((p for p in panels if p.get("id") == panel_id), None)
        if deleted is None:
            self.hass.fire_event(
                "delete_solar_panel.result",
                error=f"Solar panel '{panel_id}' not found",
            )
            return
        new_panels = [p for p in panels if p.get("id") != panel_id]

        fm_asset_id = deleted.get("fm_asset_id")
        fm_sensor_id = deleted.get("fm_sensor_id")
        if fm_asset_id is not None or fm_sensor_id is not None:
            self.__log(
                f"Solar panel '{deleted.get('name')}' (id={panel_id}) removed "
                f"locally; FM asset {fm_asset_id} and sensor {fm_sensor_id} "
                f"are left in place and must be cleaned up manually.",
                level="WARNING",
            )

        # Best-effort: mark the FM asset as locally deleted so admins
        # browsing FM can spot abandoned assets and future "rebuild from
        # FM" tooling can filter them out. FM unreachable → log + carry
        # on; the local delete must not depend on FM availability.
        if fm_asset_id is not None and self.fm_client_app.client is not None:
            try:
                deleted_at = datetime.now(timezone.utc).isoformat()
                await self.fm_client_app.mark_asset_deleted(fm_asset_id, deleted_at)
            except Exception as e:
                self.__log(
                    f"Could not mark FM asset {fm_asset_id} as deleted: {e}",
                    level="WARNING",
                )

        self.v2g_settings.store_object("solar_panels", new_panels)
        self.__initialise_solar_panel_settings()
        self.__signal_solar_panels_changed()
        self.__switch_off_forecast_soon(
            deleted.get("fm_sensor_id"), deleted.get("name") or ""
        )
        self.hass.fire_event("delete_solar_panel.result", solar_panels=c.SOLAR_PANELS)

    async def __detect_grid_entities(self, event, data, kwargs):
        """Auto-detect grid connection settings from available HA entities."""
        self.__log("called")
        states = await self.hass.get_state()
        sensor_count = sum(1 for k in states if k.startswith("sensor."))
        emulated_count = sum(1 for k in states if "emulated" in k)
        self.__log(
            f"Scanning {len(states)} entities "
            f"({sensor_count} sensors, {emulated_count} emulated)"
        )
        result = detect_grid_entities(states)
        result.update(detect_meter_registers(states))
        self.__log(f"Detection result: {result}")
        self.hass.fire_event("detect_grid_entities.result", **result)

    # ── FM grid asset provisioning ────────────────────────────────────

    async def __provision_grid_assets(self):
        """Create/adopt FM assets and sensors for the grid connection.

        Idempotent: existing assets/sensors are found by name and reused.
        Returns early (no-op) when the grid connection is not configured.

        Raises ``RuntimeError`` when the FM client is not connected, and lets
        any ``ensure_*`` / ``update_asset`` exception propagate. Callers must
        surface the failure: the save handler converts it into an ``fm_error``
        response, while the startup caller logs a WARNING and continues.

        Atomic: the module-global ``c.FM_*`` id constants are published only
        after every FM call has succeeded, so a partially-completed run leaves
        them untouched rather than half-filled.
        """
        if not c.GRID_CONSUMPTION_ENTITIES:
            self.__log("Grid connection not configured, skipping FM provisioning")
            return

        if self.fm_client_app.client is None:
            raise RuntimeError(
                "FlexMeasures is not connected. "
                "Configure FlexMeasures access and try again."
            )

        # Build all ids into locals and publish the module-global constants
        # only after every FM call has succeeded (see the "Atomic" note above).
        # Mains Connection asset
        mains_asset_id = await self.fm_client_app.ensure_asset(
            name="Mains Connection",
            generic_asset_type="building",
            attributes={
                "phases": c.GRID_PHASES,
                "capacity_per_phase": c.GRID_CAPACITY_PER_PHASE,
            },
        )

        # Re-parent charger asset under Mains Connection
        if self.fm_client_app._charger_asset_id is not None:
            await self.fm_client_app.client.update_asset(
                self.fm_client_app._charger_asset_id,
                {"parent_asset_id": mains_asset_id},
            )
            self.__log(
                f"Set charger asset {self.fm_client_app._charger_asset_id} "
                f"as child of Mains Connection {mains_asset_id}"
            )

        # Grid sensors per phase
        consumption_ids: dict[int, int] = {}
        production_ids: dict[int, int] = {}
        residential_ids: dict[int, int] = {}
        for phase in range(1, c.GRID_PHASES + 1):
            consumption_ids[phase] = await self.fm_client_app.ensure_sensor(
                name=f"Grid Consumption L{phase}",
                unit="kW",
                asset_id=mains_asset_id,
                attributes={"consumption_is_positive": True},
            )
            production_ids[phase] = await self.fm_client_app.ensure_sensor(
                name=f"Grid Production L{phase}",
                unit="kW",
                asset_id=mains_asset_id,
            )
            # Residential (net household) load: grid minus solar and car.
            residential_ids[phase] = await self.fm_client_app.ensure_sensor(
                name=f"Residential Load L{phase}",
                unit="kW",
                asset_id=mains_asset_id,
                attributes={"consumption_is_positive": True},
            )

        # Aggregate Power sensor (written by FM scheduler, not by V2G Liberty)
        aggregate_power_id = await self.fm_client_app.ensure_sensor(
            name="Aggregate Power",
            unit="kW",
            asset_id=mains_asset_id,
        )

        # Aggregate metered energy: whole-connection import/export from the
        # cumulative meter registers. kW-defined; V2G posts kWh increments per
        # interval and FM converts. Left unfilled when no registers configured.
        aggregate_consumption_id = await self.fm_client_app.ensure_sensor(
            name="Aggregate Consumption",
            unit="kW",
            asset_id=mains_asset_id,
            attributes={"consumption_is_positive": True},
        )
        aggregate_production_id = await self.fm_client_app.ensure_sensor(
            name="Aggregate Production",
            unit="kW",
            asset_id=mains_asset_id,
        )

        # EMS Status sensor
        ems_status_id = await self.fm_client_app.ensure_sensor(
            name="EMS Status",
            unit="dimensionless",
            asset_id=mains_asset_id,
        )

        # Show all provisioned grid sensors on the Mains Connection's FM
        # page. sensors_to_show is a top-level asset field (not an
        # attribute), so phases/capacity stay untouched.
        sensors_to_show = []
        for phase in range(1, c.GRID_PHASES + 1):
            sensors_to_show.append(consumption_ids[phase])
            sensors_to_show.append(production_ids[phase])
            sensors_to_show.append(residential_ids[phase])
        sensors_to_show.append(aggregate_power_id)
        sensors_to_show.append(aggregate_consumption_id)
        sensors_to_show.append(aggregate_production_id)
        sensors_to_show.append(ems_status_id)
        await self.fm_client_app.client.update_asset(
            mains_asset_id,
            {"sensors_to_show": sensors_to_show},
        )

        # All FM calls succeeded — publish the ids atomically.
        previous_residential_ids = self.__stored_residential_load_ids()
        c.FM_MAINS_CONNECTION_ASSET_ID = mains_asset_id
        c.FM_GRID_CONSUMPTION_SENSOR_IDS = consumption_ids
        c.FM_GRID_PRODUCTION_SENSOR_IDS = production_ids
        c.FM_RESIDENTIAL_LOAD_SENSOR_IDS = residential_ids
        c.FM_AGGREGATE_POWER_SENSOR_ID = aggregate_power_id
        c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID = aggregate_consumption_id
        c.FM_AGGREGATE_PRODUCTION_SENSOR_ID = aggregate_production_id
        c.FM_EMS_STATUS_SENSOR_ID = ems_status_id

        self.__log(
            f"Grid FM provisioning complete: "
            f"asset={c.FM_MAINS_CONNECTION_ASSET_ID}, "
            f"consumption={c.FM_GRID_CONSUMPTION_SENSOR_IDS}, "
            f"production={c.FM_GRID_PRODUCTION_SENSOR_IDS}, "
            f"residential_load={c.FM_RESIDENTIAL_LOAD_SENSOR_IDS}, "
            f"aggregate_power={c.FM_AGGREGATE_POWER_SENSOR_ID}, "
            f"aggregate_consumption={c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID}, "
            f"aggregate_production={c.FM_AGGREGATE_PRODUCTION_SENSOR_ID}, "
            f"ems_status={c.FM_EMS_STATUS_SENSOR_ID}, "
            f"sensors_to_show={sensors_to_show}"
        )
        # The flex-context is built before provisioning at start-up; rebuild it
        # so the next schedule request carries the aggregate sensors.
        await self.__set_fm_optimisation_context()
        # A phase that is gone (three phases to one) leaves its sensor in
        # FlexMeasures; its forecast would keep running on no data.
        for phase, sensor_id in sorted(previous_residential_ids.items()):
            if sensor_id and sensor_id not in residential_ids.values():
                self.__switch_off_forecast_soon(sensor_id, f"Residential Load L{phase}")
        # Stored after the switch-offs are: a restart in between still knows
        # either the phases that are gone or the switch-offs to do.
        self.v2g_settings.store_object(
            self._RESIDENTIAL_LOAD_SENSORS_KEY,
            {str(phase): sensor_id for phase, sensor_id in residential_ids.items()},
        )
        # Only now do the Residential Load sensors exist (the panels' exist
        # since they were saved), so their forecasts can be set up.
        self.__ensure_forecast_automations_soon()
        self.__ensure_reaction_log_sensors_soon(mains_asset_id)

    def __ensure_reaction_log_sensors_soon(self, mains_asset_id: int):
        """Create the reaction log's sensors (recourse/reaction_log.py) in the
        background, after and apart from the grid sensors: a refusal or a slow
        server leaves the grid connection as it is, and a save does not wait
        for them. A failure is only logged; the next provisioning, at the next
        start or save, tries again. Not shown on the asset's page."""
        task = self._reaction_log_sensors_task
        if task is not None and not task.done():
            return
        self._reaction_log_sensors_task = asyncio.create_task(
            self.__ensure_reaction_log_sensors(mains_asset_id)
        )

    async def __ensure_reaction_log_sensors(self, mains_asset_id: int):
        ids: dict[str, int] = {}
        try:
            for key, (name, resolution, unit) in REACTION_LOG_SENSORS.items():
                ids[key] = await asyncio.wait_for(
                    self.fm_client_app.ensure_sensor(
                        name=name,
                        unit=unit,
                        asset_id=mains_asset_id,
                        event_resolution=resolution,
                    ),
                    timeout=self._FM_PROVISION_TIMEOUT,
                )
        except Exception as e:  # noqa: BLE001  # best effort, see the docstring
            self.__log(
                "Could not create the reaction log's sensors; it sends nothing "
                f"until the next start or save: {error_for_the_log(e)}",
                level="WARNING",
            )
            return
        c.FM_REACTION_LOG_SENSOR_IDS = ids
        self.__log(f"Reaction log sensors: {ids}.")

    async def __provision_grid_assets_best_effort(self):
        """Provision FM grid assets in the background (startup / FM reconnect).

        A bounded, guarded, failure-swallowing wrapper around
        ``__provision_grid_assets`` so it never blocks startup and self-heals once
        FlexMeasures is reachable. User-triggered saves do NOT use this — they
        surface failures to the UI as ``fm_error``.
        """
        if self._grid_prov_in_flight:
            return
        self._grid_prov_in_flight = True
        try:
            await asyncio.wait_for(
                self.__provision_grid_assets(),
                timeout=self._FM_PROVISION_TIMEOUT,
            )
        except Exception as e:
            self.__log(
                f"Grid FM provisioning (background) failed: {e}", level="WARNING"
            )
            return
        finally:
            self._grid_prov_in_flight = False
        # Here too, so an existing install, or a charger asset changed in
        # FlexMeasures meanwhile, is brought in line without a save.
        if c.GRID_CONSUMPTION_ENTITIES:
            await self.__write_charger_phase_to_fm()

    # ── Forecasting automations (reaction opt-in only) ─────────────────

    def __forecast_targets(self) -> list[ForecastTarget]:
        """The house's Residential Load per phase and every provisioned panel."""
        targets = [
            ForecastTarget(
                c.FM_MAINS_CONNECTION_ASSET_ID,
                sensor_id,
                f"Residential Load L{phase}",
                solar=False,
            )
            for phase, sensor_id in sorted(c.FM_RESIDENTIAL_LOAD_SENSOR_IDS.items())
            if sensor_id
        ]
        for panel in c.SOLAR_PANELS:
            asset_id, sensor_id = panel.get("fm_asset_id"), panel.get("fm_sensor_id")
            if asset_id and sensor_id:
                label = panel.get("name") or f"Solar panel {sensor_id}"
                targets.append(ForecastTarget(asset_id, sensor_id, label, solar=True))
        return targets

    def __ensure_forecast_automations_soon(self, from_retry: bool = False):
        """Give the house and the panels their forecasting automations in
        FlexMeasures, in the background, with the reaction opt-in only.
        Switch-offs still to do are done also without it. A run not started
        by a retry (a saved panel, the grid connection provisioned) gets its
        own series of retries."""
        # Late import: fm_client imports this module.
        from .fm_client import reaction_opt_in_on

        if not from_retry:
            self._forecast_retries = 0
        if reaction_opt_in_on():
            self._forecast_automations_wanted = True
        elif not self.__forecast_to_switch_off():
            return
        self.__start_forecast_automations_run()

    def __switch_off_forecast_soon(self, sensor_id: int | None, label: str):
        """Switch off the forecasting automation of a sensor that is no longer
        used, in the background. Also without the opt-in: it may have been on
        when the automation was made. Kept in the settings until it is done."""
        if sensor_id is None:
            return
        pending = self.__forecast_to_switch_off()
        if all(item["sensor"] != sensor_id for item in pending):
            pending.append({"sensor": sensor_id, "label": label})
            self.v2g_settings.store_object(self._FORECAST_TO_SWITCH_OFF_KEY, pending)
        self.__start_forecast_automations_run()

    def __stored_residential_load_ids(self) -> dict[int, int]:
        """The Residential Load sensors of the last provisioning, per phase,
        as stored; also from before a restart. Before anything is stored
        (the first start after the update), the ones in memory."""
        stored = self.v2g_settings.get_object(self._RESIDENTIAL_LOAD_SENSORS_KEY)
        if not isinstance(stored, dict):
            return dict(c.FM_RESIDENTIAL_LOAD_SENSOR_IDS)
        return {
            int(phase): sensor_id
            for phase, sensor_id in stored.items()
            if str(phase).isdigit() and isinstance(sensor_id, int)
        }

    def __forecast_to_switch_off(self) -> list[dict]:
        """The sensors whose forecasting automation is still to be switched
        off, as stored; an odd entry is left out."""
        stored = self.v2g_settings.get_object(self._FORECAST_TO_SWITCH_OFF_KEY)
        if not isinstance(stored, list):
            return []
        return [
            item
            for item in stored
            if isinstance(item, dict) and isinstance(item.get("sensor"), int)
        ]

    def __forget_forecast_switch_off(self, sensor_id: int):
        pending = self.__forecast_to_switch_off()
        self.v2g_settings.store_object(
            self._FORECAST_TO_SWITCH_OFF_KEY,
            [item for item in pending if item["sensor"] != sensor_id],
        )

    def __start_forecast_automations_run(self):
        """No await before the run is claimed, so calls close together start
        one run; a call during a run makes it go round once more."""
        if self._forecast_automations_running:
            return
        self._forecast_automations_running = True
        asyncio.ensure_future(self.__run_forecast_automations())

    async def __run_forecast_automations(self):
        """Switching off and creating in one run, switching off first.

        In one run, a panel removed while its automation is being created is
        switched off in the next round, after the creation. Switching off
        first also means a panel removed and added again ends up switched on.
        Each switch-off is tried once per run; one that fails stays stored and
        makes the run unfinished, so it is tried again with the retries.
        """
        switch_off_failed = creating_unfinished = False
        tried: set[int] = set()
        try:
            switched_off = self.__forecast_switched_off()
            while True:
                todo = [
                    item
                    for item in self.__forecast_to_switch_off()
                    if item["sensor"] not in tried
                ]
                if todo:
                    sensor_id = todo[0]["sensor"]
                    tried.add(sensor_id)
                    done = await deactivate_forecast_automation(
                        self.fm_client_app.client,
                        c.FM_MAINS_CONNECTION_ASSET_ID,
                        sensor_id,
                        todo[0].get("label") or "",
                        self.__log,
                        switched_off=switched_off,
                    )
                    self.__store_forecast_switched_off(switched_off)
                    if done:
                        self.__forget_forecast_switch_off(sensor_id)
                    else:
                        switch_off_failed = True
                elif self._forecast_automations_wanted:
                    self._forecast_automations_wanted = False
                    started = get_local_now()
                    outcome = await ensure_forecast_automations(
                        self.fm_client_app.client,
                        c.FM_MAINS_CONNECTION_ASSET_ID,
                        self.__forecast_targets(),
                        c.HA_LATITUDE,
                        c.HA_LONGITUDE,
                        self.__log,
                        switched_off=switched_off,
                        last_try=self.__station_wait_over(started),
                    )
                    self.__store_forecast_switched_off(switched_off)
                    creating_unfinished = outcome.unfinished
                    if outcome.waiting_for_station:
                        if self._station_lookup_failing_since is None:
                            self._station_lookup_failing_since = started
                    elif not outcome.unfinished:
                        self._station_lookup_failing_since = None
                else:
                    break
        finally:
            self._forecast_automations_running = False
        await self.__plan_forecast_retry(switch_off_failed or creating_unfinished)

    def __station_wait_over(self, now: datetime) -> bool:
        """Whether panels have waited long enough for the weather station:
        the first failed lookup in a row is _FORECAST_RETRY_MAX retries ago.
        Measured from the start of that run to the start of this one, so
        the last retry of its series (each planned after the run before it
        ended) is never early."""
        since = self._station_lookup_failing_since
        return since is not None and now - since >= timedelta(
            seconds=self._FORECAST_RETRY_MAX * self._FORECAST_RETRY_DELAY
        )

    async def __plan_forecast_retry(self, unfinished: bool):
        """After a run that could not finish, plan one more an hour later, at
        most _FORECAST_RETRY_MAX times in a row. Otherwise a failure at
        start-up waited for the next restart."""
        if not unfinished:
            self._forecast_retries = 0
            return
        if self._forecast_retries >= self._FORECAST_RETRY_MAX:
            self.__log(
                f"Forecasting automations still unfinished after "
                f"{self._FORECAST_RETRY_MAX} retries; the next try is at the "
                f"next start of the app or the next change of the panels.",
                level="WARNING",
            )
            self._forecast_retries = 0
            return
        self._forecast_retries += 1
        self.__log(
            f"Forecasting automations unfinished; trying again in an hour "
            f"(retry {self._forecast_retries} of {self._FORECAST_RETRY_MAX})."
        )
        handle = self._forecast_retry_timer
        self._forecast_retry_timer = TIMER_PENDING
        self._forecast_retry_timer = await set_oneshot_timer(
            self.hass,
            handle,
            self.__retry_forecast_automations,
            delay=self._FORECAST_RETRY_DELAY,
        )

    async def __retry_forecast_automations(self, kwargs: dict | None = None):
        """Timer callback for __plan_forecast_retry."""
        self._forecast_retry_timer = ""
        self.__ensure_forecast_automations_soon(from_retry=True)

    def __forecast_switched_off(self) -> set[int]:
        """The ids of the forecasting automations the app switched off."""
        stored = self.v2g_settings.get_object(self._FORECAST_SWITCHED_OFF_KEY)
        if not isinstance(stored, list):
            return set()
        return {i for i in stored if isinstance(i, int)}

    def __store_forecast_switched_off(self, switched_off: set[int]):
        """Keep the ids in the settings, so a restart between switching off
        and on does not turn the app's own switch-off into a pause it leaves
        alone. Written only when they changed."""
        ids = sorted(switched_off)
        stored = self.v2g_settings.get_object(self._FORECAST_SWITCHED_OFF_KEY, [])
        if ids != stored:
            self.v2g_settings.store_object(self._FORECAST_SWITCHED_OFF_KEY, ids)

    async def __on_fm_connection_status(self, state):
        """Self-heal grid provisioning when FlexMeasures becomes reachable.

        If the grid is configured but its FM sensors were never provisioned (FM
        was down at the last save or at startup), provision them now.
        """
        if state != "Successfully connected":
            return
        if not c.GRID_CONSUMPTION_ENTITIES:
            return
        if c.FM_GRID_CONSUMPTION_SENSOR_IDS:
            # __provision_grid_assets publishes the ids atomically, so a
            # non-empty map means a fully-completed run — nothing to redo.
            return
        self.__log(
            "FlexMeasures reachable and grid not yet provisioned; provisioning now"
        )
        asyncio.ensure_future(self.__provision_grid_assets_best_effort())

    # ── Charger phase setting (entity-free, JSON-based) ────────────────

    def __initialise_charger_phase_settings(self):
        """Load charger phase setting from JSON and set constant."""
        self.__log("called")
        data = self.v2g_settings.get_object("charger_phase")
        if data is None:
            c.CHARGER_CONNECTED_TO_PHASE = None
            return
        c.CHARGER_CONNECTED_TO_PHASE = data.get("connected_to_phase", None)
        self.__log(f"Charger connected to phase: {c.CHARGER_CONNECTED_TO_PHASE}")

    def __signal_charger_phase_changed(self):
        """Let the fuse guard write its sensor now: it reads the phase live,
        but its sensor, which the charger card shows, would otherwise wait
        for its next tick. Not after the grid settings: grid_settings_changed
        covers that."""
        if self.event_bus is not None:
            self.event_bus.emit_event("charger_phase_changed")

    async def __write_charger_phase_to_fm(self):
        """Record the charger's phase(s) on its FlexMeasures asset, as solar
        panels have theirs. A list, because a charger can take one phase or
        several; None when it is not set. set_asset_attributes merges, so the
        asset's other attributes stay as they are.
        """
        phases = self.normalise_charger_phases(c.CHARGER_CONNECTED_TO_PHASE)
        await self.fm_client_app.set_asset_attributes({"connected_to_phase": phases})

    @staticmethod
    def panel_phases(panel: dict) -> list | None:
        """The phase(s) a solar panel feeds into, in the same shape as the
        charger's phase on its FlexMeasures asset: a sorted list, or None when
        not known (on a 1-phase grid, where no phase is chosen). Locally a
        1-phase panel keeps its bare number.
        """
        if panel.get("phases") == 3:
            return [1, 2, 3]
        return V2GLibertyGlobals.normalise_charger_phases(
            panel.get("connected_to_phase")
        )

    VALID_CHARGER_PHASES = (1, 2, 3)

    @staticmethod
    def normalise_charger_phases(value) -> list | None:
        """Normalise a charger phase setting to a sorted list of phase numbers.

        A charger occupies one or more phases: a Wallbox Quasar 1 sits on a
        single one, an EVtec BiDiPro on all three, and a 2-phase charger on
        e.g. [2, 3]. Accepts a bare phase number (as older settings and the
        manual 1-phase selection supply) as well as a list.

        Returns None when the value is not a usable phase set, so callers can
        reject it rather than store something no consumer can interpret.
        """
        phases = value if isinstance(value, list) else [value]
        if not 0 < len(phases) <= len(V2GLibertyGlobals.VALID_CHARGER_PHASES):
            return None
        if any(isinstance(p, bool) for p in phases):
            return None
        if any(p not in V2GLibertyGlobals.VALID_CHARGER_PHASES for p in phases):
            return None
        if len(set(phases)) != len(phases):
            return None
        return sorted(phases)

    # TODO: Should charger_settings_initialised be set to False when
    # charger_phase_is_valid() returns False? This would block charging
    # until the phase is configured, which may be too aggressive. A milder
    # approach could be a separate warning without blocking the charger.
    # Decide before implementing.

    def charger_phase_is_required(self) -> bool:
        """Return True if the charger phase must be configured.

        This is the case when the grid connection is configured AND set to 3 phases.
        If the grid connection is not configured, the phase is not required.
        """
        return c.GRID_PHASES == 3 and len(c.GRID_CONSUMPTION_ENTITIES) > 0

    def charger_phase_is_valid(self) -> bool:
        """Return True if the charger phase config is valid.

        Valid means: either not required (1-phase grid or grid not configured),
        or required and a phase has been chosen.
        """
        if not self.charger_phase_is_required():
            return True
        return self.normalise_charger_phases(c.CHARGER_CONNECTED_TO_PHASE) is not None

    async def __get_charger_phase(self, event, data, kwargs):
        """Handle get_charger_phase event from UI.

        Response includes whether the field is required and whether
        the current config is valid, so the UI can show warnings.
        """
        data = self.v2g_settings.get_object("charger_phase")
        phase = data.get("connected_to_phase") if data else None
        self.hass.fire_event(
            "get_charger_phase.result",
            connected_to_phase=phase,
            required=self.charger_phase_is_required(),
            valid=self.charger_phase_is_valid(),
        )

    async def __detect_charger_phase(self, event, data, kwargs):
        """Run automatic charger phase detection, from the charger dialog.

        Stores nothing: the dialog proposes the detected phase, and its Save
        stores it, like everything else in that flow.
        """
        self.__log("called")

        if not c.GRID_CONSUMPTION_ENTITIES:
            self.hass.fire_event(
                "detect_charger_phase.result",
                success=False,
                error="Grid connection not configured",
            )
            return

        if self.evse_client_app.is_released:
            # The detection commands the charger, so it would take control.
            self.hass.fire_event(
                "detect_charger_phase.result",
                success=False,
                error=(
                    "The charger is controlled by the Wallbox app. "
                    "Take over first, then try again."
                ),
            )
            return

        detector = ChargerPhaseDetector(
            hass=self.hass,
            evse_client=self.evse_client_app,
            log=self.__log,
            consumption_entities=c.GRID_CONSUMPTION_ENTITIES,
            production_entities=c.GRID_PRODUCTION_ENTITIES,
            charge_power_w=detection_power_w(
                c.CHARGER_MAX_CHARGE_POWER, c.GRID_CAPACITY_PER_PHASE
            ),
            run_id=data.get("run_id"),
        )
        result = await detector.run()
        self.hass.fire_event("detect_charger_phase.result", **result)

    async def __cancel_charger_phase_detection(self, event, data, kwargs):
        """The charger dialog was closed, or left or saved another way,
        while a detection ran."""
        if ChargerPhaseDetector.request_cancel(data.get("run_id")):
            self.__log("Phase detection cancelled from the dialog.")
        else:
            self.__log("Cancel from the dialog for a detection not running (yet).")

    # ── Grid entity validation ─────────────────────────────────────────

    _GRID_ENTITY_TEST_TIMEOUT = 30  # seconds

    async def __test_grid_entities(self, event, data, kwargs):
        """Test whether configured grid entities are emitting state changes.

        Triggered from the grid connection settings dialog.
        Sends progress events per entity as they respond, and a final
        result event after all entities respond or the timeout expires.
        """
        self.__log("called")

        entities = data.get("consumption_entities", []) + data.get(
            "production_entities", []
        )
        if not entities:
            self.hass.fire_event(
                "test_grid_entities.result",
                success=False,
                error="No entities to test",
                results={},
            )
            return

        # Shared mutable state for callbacks
        state = {
            "pending": set(entities),
            "results": {e: False for e in entities},
            "listeners": [],
            "timeout_handle": None,
            "finished": False,
        }

        def on_state_change(entity, attribute, old, new, cb_kwargs):
            """Called when an entity emits a state change."""
            if state["finished"] or entity not in state["pending"]:
                return
            # Ignore non-numeric or unavailable states
            if new in (None, "", "unknown", "unavailable"):
                return
            try:
                float(new)
            except (TypeError, ValueError):
                return

            state["pending"].discard(entity)
            state["results"][entity] = True
            self.hass.fire_event(
                "test_grid_entities.progress",
                entity=entity,
                status="ok",
            )
            if not state["pending"]:
                self._finish_grid_entity_test(state)

        for entity in entities:
            handle = self.hass.listen_state(on_state_change, entity)
            state["listeners"].append(handle)

        state["timeout_handle"] = self.hass.run_in(
            self._grid_entity_test_timeout,
            self._GRID_ENTITY_TEST_TIMEOUT,
            state=state,
        )

    def _grid_entity_test_timeout(self, kwargs):
        """Called when the grid entity test times out."""
        self._finish_grid_entity_test(kwargs["state"])

    def _finish_grid_entity_test(self, state):
        """Clean up listeners and fire the result event.

        Safe to call multiple times — only the first call has effect.
        """
        if state["finished"]:
            return
        state["finished"] = True

        for handle in state["listeners"]:
            try:
                self.hass.cancel_listen_state(handle)
            except Exception:
                pass
        if state["timeout_handle"] is not None:
            try:
                self.hass.cancel_timer(state["timeout_handle"])
            except Exception:
                pass

        results = state["results"]
        all_ok = all(results.values())
        failed = [e for e, ok in results.items() if not ok]
        self.__log(f"Grid entity test finished: all_ok={all_ok}, failed={failed}")
        self.hass.fire_event(
            "test_grid_entities.result",
            success=all_ok,
            results=results,
            failed=failed,
        )

    @_guard_credentials(
        "test_caldav_connection.result", msg="Failed to connect", calendars=None
    )
    async def __test_caldav_connection(self, event=None, data=None, kwargs=None):
        self.__log("called")
        url = data["url"]
        username = data["username"]
        password = data["password"]

        msg = "Successfully connected"
        calendars = self.calendar_client.test_caldav_connection(url, username, password)
        if isinstance(calendars, str):
            msg = calendars
            calendars = None

        self.hass.fire_event(
            "test_caldav_connection.result", msg=msg, calendars=calendars
        )

    async def __reset_to_factory_defaults(self, event=None, data=None, kwargs=None):
        """Reset to factory defaults by emptying the settings file"""
        self.__log("called")
        self.v2g_settings.reset()
        # Before the restart: the dialog waits for this, and without it reports
        # that nothing was reset.
        self.hass.fire_event("reset_to_factory_defaults.result")
        await self.__restart_home_assistant()

    async def __reset_database(self, event=None, data=None, kwargs=None):
        """Reset database and/or re-import. Called from data page menu.

        Event data 'mode':
          'reimport' — delete import flag only, re-run historical import
          'full'     — delete DB + import flag, re-create DB, re-run import
        """
        from .data_store import DataStore

        mode = (data or {}).get("mode", "full")
        self.__log(f"called with mode={mode}")

        if mode == "full":
            self.data_store.close()
            deleted = DataStore.delete_database()
            self.__log(f"Database {'deleted' if deleted else 'not found'}")
            await self.data_store.initialise()

        # Clear historical import flag so it re-runs
        clear_import_flag()

        # Re-run data repair and kick off historical import
        if hasattr(self, "data_repairer") and self.data_repairer is not None:
            await self.data_repairer.initialise()
        await self.__try_historical_import()

        self.hass.fire_event("reset_database.result", success=True)
        self.__log(f"Reset ({mode}) complete, historical import started")

    async def __restart_home_assistant(self):
        self.__log("called")
        await self.hass.call_service("homeassistant/restart")
        # This also results in the V2G Liberty python modules to be reloaded (not a restart of appdaemon).

    _CHARGER_CONNECTION_MESSAGES = {
        "success": "Successfully connected",
        "connection_failed": "Failed to connect",
        "not_recognised": "Charger not recognised",
        "no_active_plug": "No active plug found",
    }

    async def __test_charger_connection(self, event, data, kwargs):
        """Tests the connection with the charger of the selected type, validates
        its signature and reads the maximum charge power. Called from the
        settings page, possibly for a type other than the running driver's.
        """
        self.__log("Called")
        host = data["host"]
        port = data["port"]
        charger_type = data.get("charger_type") or self.evse_client_app.CHARGER_TYPE

        max_available_power = None
        try:
            if charger_type == self.evse_client_app.CHARGER_TYPE:
                evse = self.evse_client_app
            else:
                # A temporary, unconnected driver of the selected type.
                evse = create_evse_client(
                    charger_type, self.hass, self.event_bus, self.notifier
                )
            status, max_available_power = await evse.test_charger_connection(host, port)
        except ValueError as e:
            self.__log(f"Cannot test charger connection: {e}", level="WARNING")
            status = "connection_failed"

        msg = self._CHARGER_CONNECTION_MESSAGES.get(status, "Failed to connect")
        self.__log(f'result: "{msg}" ({status}), {max_available_power}')
        self.hass.fire_event(
            "test_charger_connection.result",
            msg=msg,
            max_available_power=max_available_power,
        )

    @_guard_credentials(
        "test_schedule_connection.result", msg="Failed to connect", assets=None
    )
    async def __test_schedule_connection(self, event, data, kwargs):
        self.__log("called")
        username = data["username"]
        password = data["password"]
        use_other_server = data["useOtherServer"]
        # Not c.FM_BASE_URL: that global holds the *configured* URL, which is
        # still the custom one while the user is switching back to the default.
        # Testing against it would silently keep hitting the old server.
        host = (
            data["host"]
            if use_other_server
            else self.SETTING_FM_BASE_URL["factory_default"]
        )

        try:
            assets = await self.fm_client_app.test_fm_connection(
                host, username, password
            )
            msg = "Successfully connected"
        except Exception as e:
            self.__log(
                f"failed. {type(e).__name__}: {error_for_the_log(e)}",
                level="WARNING",
            )
            assets = None
            msg = "Failed to connect"

        self.hass.fire_event("test_schedule_connection.result", msg=msg, assets=assets)

    async def __test_fm_reachable(self, event, data, kwargs):
        """Lightweight liveness probe for the grid-connection wizard.

        Answers "is FlexMeasures reachable right now?" using the existing
        authenticated client (no credentials needed), so the wizard can gate on
        a fresh signal rather than the lagging fm_connection_status sensor.
        """
        reachable = False
        client = self.fm_client_app.client
        if client is None:
            self.__log("FM reachability probe: no client (FM not initialised)")
        else:
            try:
                await client.get_assets()
                reachable = True
            except Exception as e:
                self.__log(f"FM reachability probe failed: {e}", level="WARNING")
        self.__log(f"FM reachability probe: reachable={reachable}")
        self.hass.fire_event("test_fm_reachable.result", reachable=reachable)

    ######################################################################
    #                            HA METHODS                              #
    ######################################################################

    async def __write_setting_to_ha(
        self,
        setting: dict,
        setting_value: any,
        source: str,
        min_allowed_value: int | float = None,
        max_allowed_value: int | float = None,
    ):
        """
        This method writes the value to the HA entity.
        :param setting: A setting object, o.a. containing the entity_id
        :param setting_value: The actual value to write
        :param source: user_input, settings, factory_default, ha.
                       Needed for the "initialised" attribute in the entity.
        :param min_allowed_value:
        :param max_allowed_value:
        :return: Nothing
        """
        entity_name = setting["entity_name"]
        entity_type = setting["entity_type"]
        entity_id = f"{entity_type}.{entity_name}"

        if setting_value is not None:
            # setting_value has a relevant setting_value to set to HA
            if entity_type == "input_select":
                await self.__select_option(entity_id, setting_value)
            elif entity_type == "input_boolean":
                if setting_value is True:
                    await self.hass.turn_on(entity_id)
                else:
                    await self.hass.turn_off(entity_id)
            else:
                initialised_sourced = ["user_input", "settings"]
                new_attributes = {"initialised": (source in initialised_sourced)}

                # Unfortunately the UI does not pick up these new limits from the attributes
                # (maybe in a new version?), so need to check locally also.
                if min_allowed_value:
                    new_attributes["min"] = min_allowed_value
                if max_allowed_value:
                    new_attributes["max"] = max_allowed_value
                await self.hass.set_state(
                    entity_id, state=setting_value, attributes=new_attributes
                )

    async def __select_option(self, entity_id: str, option: str):
        """Helper function to select an option in an input_select. It should be used instead of
        self.hass.select_option.
        It prevents the problem whereby an error is raised if the option is not available in the
        input_select. This ususally kills the (web) server.

        Args:
            entity_id (str): full entity_id, must of course be input_select.xyz
            option (str): The option to select.

        Returns:
            bool: If option was successfully selected or not
        """

        self.__log("Called")

        if option == "Please choose an option":
            self.__log(
                "aborted - option to select == 'Please choose an option'.",
                level="WARNING",
            )
            return False
        if entity_id is None or entity_id[:13] != "input_select.":
            self.__log(
                f"aborted - entity type is not input_select: '{entity_id[:13]}'.",
                level="WARNING",
            )
            return False
        if not self.hass.entity_exists(entity_id):
            self.__log(
                f"aborted - entity_id does not exist: '{entity_id}'.", level="WARNING"
            )
            return False
        res = await self.hass.get_state(entity_id=entity_id, attribute="options")
        if res is None or option not in res:
            self.__log(
                f"aborted - option '{option}' not in options {res}.", level="WARNING"
            )
            return False

        await self.hass.select_option(entity_id=entity_id, option=option)
        return True

    ######################################################################
    #                METHODS FOR IO of SETTINGS FILE                     #
    ######################################################################

    def __store_setting(self, entity_id: str, setting_value: any):
        """Store (overwrite or create) a setting in settings file.

        Args:
            entity_id (str): setting name = the full entity_id from HA
            setting_value: the value to set.
        """
        if setting_value in ["unknown", "Please choose an option"]:
            return False
        self.v2g_settings.store_setting(entity_id, setting_value)
        return True

    ######################################################################
    #                           CORE METHODS                             #
    ######################################################################

    # Entities Home Assistant did not know about, logged once each so a boot
    # without a restart does not fill the log with the same warning per setting.
    _missing_entities: set = set()

    def _log_missing_entity(self, entity_id: str):
        if entity_id in self._missing_entities:
            return
        self._missing_entities.add(entity_id)
        self.__log(
            f"'{entity_id}' is unknown to Home Assistant; using the stored value. "
            f"Restart Home Assistant to pick up new entities.",
            level="WARNING",
        )

    async def __process_setting(self, setting_object: dict):
        """
        This method checks if the setting-entity is empty, if so:
        - set the setting-entity setting_value to the default that is set in constants
        if not empty:
        - return the setting_value of the setting-entity
        A stored value that cannot be converted to the setting's type counts as
        empty: the factory default replaces it.
        """
        entity_name = setting_object["entity_name"]
        entity_type = setting_object["entity_type"]
        entity_id = f"{entity_type}.{entity_name}"
        setting_entity = await self.hass.get_state(entity_id, attribute="all")
        if setting_entity is None:
            # Home Assistant does not know this entity (yet). The add-on copies
            # the package on every start but does not restart HA, so a release
            # that adds a helper runs one boot without it. Everything below
            # works from the stored settings; only what is read FROM the entity
            # has to be guarded. Crashing here would abort kick_off_settings and
            # with it the whole app -- no charger, no schedules.
            self._log_missing_entity(entity_id)
            # An empty entity rather than {}: the code below reads .state and
            # .attributes, and "no value in the UI" is exactly what an unknown
            # entity means. That keeps the documented "" as the empty answer
            # instead of leaking a None into the constants.
            setting_entity = {"state": "", "attributes": {}}

        # Get the setting from store
        stored_setting_value = self.v2g_settings.get(entity_id)

        # read the setting from store, write to UI and return it so the constant can be set.
        return_value = ""
        if stored_setting_value is not None:
            try:
                return_value, has_changed = await self.__check_and_convert_value(
                    setting_object, stored_setting_value
                )
            except (TypeError, ValueError, OverflowError):
                # A number that cannot be converted, such as the "" an older
                # electricity contract dialog could store. Raising here aborted
                # kick_off_settings at every start, and with it the whole app.
                self.__log(
                    f"stored value "
                    f"'{setting_for_the_log(entity_id, stored_setting_value)}' "
                    f"of '{entity_id}' is not "
                    f"a valid {setting_object.get('value_type', 'str')}; "
                    f"replacing it with the factory default.",
                    level="WARNING",
                )
                # Tell the user too: running on a default (a markup of 0, say)
                # gives a wrong schedule without anything looking wrong.
                name = setting_entity.get("attributes", {}).get(
                    "friendly_name", entity_id
                )
                self.notifier.post_sticky_memo(
                    message=(
                        f"The stored value of '{name}' could not be read and is now "
                        f"{setting_object['factory_default']}. Please check it in "
                        f"the V2G Liberty settings."
                    ),
                    title="Automatically adjusted setting",
                    memo_id=f"auto_adjusted_setting_{entity_id}",
                )
                stored_setting_value = None
            else:
                if has_changed:
                    # Store the value within the limits, or the memo about
                    # it came back at every start.
                    self.__store_setting(
                        entity_id=entity_id, setting_value=return_value
                    )
                # Write that to HA for UI and return this value to set in constants
                await self.__write_setting_to_ha(
                    setting=setting_object,
                    setting_value=return_value,
                    source="settings",
                )
        if stored_setting_value is None:
            # v2g_setting was empty, populate it with the factory default from settings_object
            factory_default = setting_object["factory_default"]
            if factory_default is not None and factory_default != "":
                return_value, has_changed = await self.__check_and_convert_value(
                    setting_object, factory_default
                )
                self.__store_setting(entity_id=entity_id, setting_value=return_value)
                await self.__write_setting_to_ha(
                    setting=setting_object,
                    setting_value=return_value,
                    source="factory_default",
                )
            else:
                # This most likely is the situation after a re-install or
                # "reset to factory defaults": no stored setting. Then there might be relevant
                # information stored in the entity (in the UI). Store this setting, but not if it is
                # empty or "unknown" or "Please choose an option" (the latter for input_select
                # entities).
                return_value = setting_entity.get("state", None)
                if return_value is not None and return_value not in [
                    "",
                    "unknown",
                    "Please choose an option",
                ]:
                    self.__store_setting(
                        entity_id=entity_id, setting_value=return_value
                    )
                else:
                    # There is no relevant default to set...
                    self.__log(
                        f"setting '{entity_id}' has no stored value, "
                        f"no factory_default, no value in UI."
                    )
        # TODO: notify user of changed setting
        # Just for logging
        # Not an exact match of the constant name but good enough for logging
        message = f"set c.{entity_name.upper()} to"
        attributes = setting_entity.get("attributes", {})
        mode = attributes.get("mode", "none").lower()
        if mode == "password" or entity_id in SECRET_SETTINGS:
            message = f"{message} {MASK}"
        else:
            message = f"{message} '{without_credentials(return_value)}'"

        uom = attributes.get("unit_of_measurement")
        if uom:
            message = f"{message} {uom}."
        else:
            message = f"{message}."
        self.__log(message)

        return return_value

    async def __initialise_charger_settings(self):
        self.__log("called")

        is_initialised = await self.__process_setting(
            setting_object=self.CHARGER_SETTINGS_INITIALISED
        )
        if not is_initialised:
            return

        charger_type = await self.__process_setting(
            setting_object=self.SETTING_CHARGER_TYPE
        )
        if charger_type and charger_type != self.evse_client_app.CHARGER_TYPE:
            await self.__switch_evse_client(charger_type)

        c.CHARGER_HOST_URL = await self.__process_setting(
            setting_object=self.SETTING_CHARGER_HOST_URL
        )
        c.CHARGER_PORT = await self.__process_setting(
            setting_object=self.SETTING_CHARGER_PORT
        )
        (
            connection,
            max_power_by_charger,
        ) = await self.evse_client_app.initialise_charger()

        if not connection:
            self.__log("Unable to connect to charger", level="WARNING")
            # TODO: Set is_initialised to false? Set error state?
            return

        if max_power_by_charger is None:
            self.__log("Could not initialise charger.", level="WARNING")
            return

        self.SETTING_CHARGER_MAX_CHARGE_POWER["max"] = max_power_by_charger
        self.SETTING_CHARGER_MAX_DISCHARGE_POWER["max"] = max_power_by_charger

        # For showing this maximum in the UI.
        await self.hass.set_state(
            "sensor.charger_max_available_power", state=max_power_by_charger
        )

        use_reduced_max_charge_power = await self.__process_setting(
            setting_object=self.SETTING_USE_REDUCED_MAX_CHARGE_POWER
        )
        if use_reduced_max_charge_power:
            # Use max from settings page
            c.CHARGER_MAX_CHARGE_POWER = await self.__process_setting(
                setting_object=self.SETTING_CHARGER_MAX_CHARGE_POWER,
            )
            c.CHARGER_MAX_DISCHARGE_POWER = await self.__process_setting(
                setting_object=self.SETTING_CHARGER_MAX_DISCHARGE_POWER,
            )
        else:
            # Use max from charger
            c.CHARGER_MAX_CHARGE_POWER = self.SETTING_CHARGER_MAX_CHARGE_POWER["max"]
            c.CHARGER_MAX_DISCHARGE_POWER = self.SETTING_CHARGER_MAX_DISCHARGE_POWER[
                "max"
            ]

        await self.evse_client_app.complete_init()

        self.__log(f"{c.CHARGER_MAX_CHARGE_POWER=}, {c.CHARGER_MAX_DISCHARGE_POWER=}.")

    async def __initialise_notification_settings(self):
        self.__log("called")

        is_initialised = await self.__process_setting(
            setting_object=self.ADMIN_SETTINGS_INITIALISED
        )
        if not is_initialised:
            return

        c.ADMIN_MOBILE_NAME = await self.__process_setting(
            setting_object=self.SETTING_ADMIN_MOBILE_NAME
        )
        c.ADMIN_MOBILE_PLATFORM = await self.__process_setting(
            setting_object=self.SETTING_ADMIN_MOBILE_PLATFORM
        )

        # Assume iOS as standard
        # TODO: Move to module where notifications are sent?
        c.PRIORITY_NOTIFICATION_CONFIG = {
            "push": {"sound": {"critical": 1, "name": "default", "volume": 0.9}}
        }
        if c.ADMIN_MOBILE_PLATFORM.lower() == "android":
            c.PRIORITY_NOTIFICATION_CONFIG = {
                "ttl": 0,
                "priority": "high",
                "importance": "max",
                "channel": "alarm_stream",
                "media_stream": "alarm_stream",
            }

        # At start-up and after a save: is that phone (still) known?
        self.notifier.check_admin_mobile()
        self.__log("completed")

    async def __initialise_general_settings(self):
        self.__log("called")

        c.OPTIMISATION_MODE = await self.__process_setting(
            setting_object=self.SETTING_OPTIMISATION_MODE,
        )

        self.__log("completed")

    def __stored_car(self) -> dict:
        """The configured car, or {} when there is none. The settings hold a
        list of cars; this release uses exactly one, so this is cars[0]."""
        cars = self.v2g_settings.get_object("cars", default=[]) or []
        return dict(cars[0]) if cars else {}

    async def __initialise_car_settings(self):
        """Load the car object, set every car constant and its derived values,
        write the values to the HA entities that feed the graph, the dashboard
        and FlexMeasures, and derive the initialised flag.

        Called at start-up, before the charger (whose first poll compares the
        connected car against c.CAR_EV_ID), and after every successful save.
        The constants are always set, also for an unconfigured car: nine
        modules read them, and an empty capacity would break FlexMeasures
        requests and the simulator. Adds no HA helper of its own: the name
        lives in the car object and the flag is a runtime sensor.
        """
        self.__log("called")
        car = self.__stored_car()
        c.CAR_NAME = str(car.get("name") or "")
        c.CAR_EV_ID = str(car.get("ev_id") or "")

        values = {}
        for key, setting in self.CAR_VALUE_SETTINGS.items():
            values[key] = await self.__apply_car_value(setting, car.get(key))

        c.CAR_MAX_CAPACITY_IN_KWH = values["capacity_kwh"]
        c.CHARGER_PLUS_CAR_ROUNDTRIP_EFFICIENCY = values["roundtrip_efficiency"]
        c.CAR_CONSUMPTION_WH_PER_KM = values["consumption_wh_per_km"]
        c.CAR_MIN_SOC_IN_PERCENT = values["min_soc_percent"]
        c.CAR_MAX_SOC_IN_PERCENT = values["max_soc_percent"]
        c.ALLOWED_DURATION_ABOVE_MAX_SOC = values["allowed_duration_above_max_soc_hrs"]

        c.USAGE_PER_EVENT_TIME_INTERVAL = (
            c.KM_PER_HOUR_OF_CALENDAR_ITEM * c.CAR_CONSUMPTION_WH_PER_KM / 1000
        ) / (60 / c.FM_EVENT_RESOLUTION_IN_MINUTES)
        c.CAR_MIN_SOC_IN_KWH = (
            c.CAR_MAX_CAPACITY_IN_KWH * c.CAR_MIN_SOC_IN_PERCENT / 100
        )
        c.CAR_MAX_SOC_IN_KWH = (
            c.CAR_MAX_CAPACITY_IN_KWH * c.CAR_MAX_SOC_IN_PERCENT / 100
        )
        c.CAR_MAX_RANGE_IN_KM = round(
            c.CAR_MAX_CAPACITY_IN_KWH
            * (c.CAR_MAX_CAPACITY_IN_PERCENT / 100)
            / c.CAR_CONSUMPTION_WH_PER_KM
            * 1000
        )
        c.ROUNDTRIP_EFFICIENCY_FACTOR = c.CHARGER_PLUS_CAR_ROUNDTRIP_EFFICIENCY / 100

        await self.__refresh_car_settings_initialised(car)
        self.__log(
            f"completed, name='{c.CAR_NAME}', ev_id='{c.CAR_EV_ID}', "
            f"configured={bool(car.get('configured'))}."
        )

    async def __apply_car_value(self, setting: dict, value):
        """One car value: fall back to the factory default when absent, clamp to
        the dict's min/max (the same safety net __process_setting has for
        stored values) and project it to the HA entity. Returns the value the
        constant is set to."""
        source = "settings"
        if value is None or value == "":
            value = setting["factory_default"]
            source = "factory_default"
        value, _ = await self.__check_and_convert_value(setting, value)
        await self.__write_setting_to_ha(
            setting=setting, setting_value=value, source=source
        )
        return value

    async def __refresh_car_settings_initialised(self, car: dict | None = None):
        """The flag is derived, not latched: a car without an id on a charger
        that identifies cars is not finished, so the moment the charger becomes
        an identifying one the car goes back into the blocking dialog. Also
        called after a charger save, when the driver may have been swapped."""
        if car is None:
            car = self.__stored_car()
        is_initialised = bool(car.get("configured")) and (
            bool(car.get("ev_id")) or not self.__charger_identifies_car()
        )
        await self.hass.set_state(
            self.CAR_SETTINGS_INITIALISED_ENTITY,
            state="on" if is_initialised else "off",
        )

    def __charger_identifies_car(self) -> bool:
        """Whether the running charger driver can read the id of the connected
        car. A class attribute on the driver, no I/O; drivers without it do not."""
        return bool(getattr(self.evse_client_app, "IDENTIFIES_CAR", False))

    async def __initialise_calendar_settings(self):
        self.__log("called")

        is_initialised = await self.__process_setting(
            setting_object=self.CALENDAR_SETTINGS_INITIALISED
        )
        if not is_initialised:
            return

        c.CAR_CALENDAR_SOURCE = await self.__process_setting(
            setting_object=self.SETTING_CAR_CALENDAR_SOURCE,
        )
        if c.CAR_CALENDAR_SOURCE == "remoteCaldav":
            c.CALENDAR_ACCOUNT_INIT_URL = await self.__process_setting(
                setting_object=self.SETTING_CALENDAR_ACCOUNT_INIT_URL,
            )
            c.CALENDAR_ACCOUNT_USERNAME = await self.__process_setting(
                setting_object=self.SETTING_CALENDAR_ACCOUNT_USERNAME,
            )
            c.CALENDAR_ACCOUNT_PASSWORD = await self.__process_setting(
                setting_object=self.SETTING_CALENDAR_ACCOUNT_PASSWORD,
            )
            c.CAR_CALENDAR_NAME = await self.__process_setting(
                setting_object=self.SETTING_CAR_CALENDAR_NAME
            )
        else:
            c.INTEGRATION_CALENDAR_ENTITY_NAME = await self.__process_setting(
                setting_object=self.SETTING_INTEGRATION_CALENDAR_ENTITY_NAME,
            )

        try:
            res = await self.calendar_client.initialise_calendar()
        except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            # The start-up of the whole app waits on this; a calendar that
            # fails in a way nobody foresaw must not stop it. The calendar
            # client catches what it knows; this is the last net.
            self.__log(
                "Calendar could not be initialised: "
                f"{type(e).__name__}: {error_for_the_log(e)}",
                level="WARNING",
            )
            return
        self.__log(f"init reservations_calendar result: '{res}'.")

        self.__log("completed")

    async def __initialise_fm_client_settings(self) -> bool:
        """Read the FlexMeasures settings, connect and read the sensors.

        Returns whether the client is ready. When FlexMeasures cannot be
        reached, it is tried again on a timer; without that, the sensor ids
        stayed 0 and every schedule request failed until a restart."""
        self.__log("called")
        # A save of the settings, or the retry itself, replaces a retry that
        # is still waiting. Taken before the first await.
        handle, self._fm_start_retry_timer = self._fm_start_retry_timer, ""
        await cancel_timer_silent(self.hass, handle)

        is_initialised = await self.__process_setting(
            setting_object=self.SCHEDULE_SETTINGS_INITIALISED
        )
        if not is_initialised:
            self.hass.log(
                "Historical import: skipping, FM client settings not yet configured."
            )
            return False

        c.FM_ACCOUNT_USERNAME = await self.__process_setting(
            setting_object=self.SETTING_FM_ACCOUNT_USERNAME,
        )
        c.FM_ACCOUNT_PASSWORD = await self.__process_setting(
            setting_object=self.SETTING_FM_ACCOUNT_PASSWORD,
        )
        use_other_url = await self.__process_setting(
            setting_object=self.SETTING_USE_OTHER_FM_BASE_URL,
        )
        if use_other_url:
            c.FM_BASE_URL = await self.__process_setting(
                setting_object=self.SETTING_FM_BASE_URL,
            )
        else:
            c.FM_BASE_URL = self.SETTING_FM_BASE_URL["factory_default"]

        c.FM_ASSET_NAME = await self.__process_setting(
            setting_object=self.SETTING_FM_ASSET
        )

        try:
            init_result = await self.fm_client_app.initialise_and_test_fm_client()
        except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            # Not foreseen: treated as not reachable, so it is tried again
            # and the start-up of the app goes on.
            init_result = f"{type(e).__name__}: {e}"
        if init_result != "Successfully connected":
            await self.fm_client_app.set_fm_connection_status(
                connected=False, error_message=str(init_result)
            )
            if isinstance(init_result, Exception):
                # A refused login or a malformed setting: trying again does
                # not help. Saving corrected settings initialises again. A
                # server that does not answer (a str result) may be back
                # later, so that is tried again.
                self.__log(
                    f"FlexMeasures client initialisation failed: {init_result}",
                    level="WARNING",
                )
                self._fm_start_retry_delay = self._FM_START_RETRY_FIRST_DELAY
                return False
            delay = self._fm_start_retry_delay
            self.__log(
                f"FlexMeasures client initialisation failed: {init_result}. "
                f"Trying again in {delay} s.",
                level="WARNING",
            )
            self._fm_start_retry_delay = min(2 * delay, self._FM_START_RETRY_MAX_DELAY)
            handle = self._fm_start_retry_timer
            self._fm_start_retry_timer = TIMER_PENDING
            self._fm_start_retry_timer = await set_recurring_timer(
                self.hass,
                handle,
                self.__retry_fm_client_settings,
                # "now": the first tick after one interval. AppDaemon adds
                # an offset in "now+N" to the interval, not to now.
                start="now",
                interval=delay,
            )
            return False
        self._fm_start_retry_delay = self._FM_START_RETRY_FIRST_DELAY
        sensors = await self.fm_client_app.get_fm_sensors_by_asset_name(c.FM_ASSET_NAME)
        await self.__process_fm_sensors(sensors)
        await self.__set_fm_optimisation_context()
        self.__set_fm_user_id(self.fm_client_app.user_id)
        asyncio.ensure_future(self.__discover_source_id_and_import())

        # Provision grid assets/sensors in FM (if grid connection is configured).
        # Best-effort and non-blocking: never abort init on a slow/unreachable FM;
        # it self-heals via __on_fm_connection_status once FM is reachable. The
        # save handler is where failures surface to the user as fm_error.
        asyncio.ensure_future(self.__provision_grid_assets_best_effort())

        self.__log("completed")
        return True

    async def __retry_fm_client_settings(self, kwargs: dict | None = None):
        """Timer callback: initialise the FlexMeasures client again, and on
        success ask for a schedule now instead of at the next 15-minute
        check."""
        if await self.__initialise_fm_client_settings():
            self.__log("FlexMeasures client initialised on a retry.")
            await self.v2g_main_app.set_next_action(v2g_args="fm_client_initialised")

    def __set_fm_user_id(self, user_id: int):
        """Persist the FM user_id and reset account-derived values if it changed.

        If the user_id differs from the stored one, the cached power source_id
        and historical import flag are cleared so that discovery and re-import
        run automatically for the new account.
        """
        old_user_id = self.v2g_settings.get_fm_user_id()
        self.v2g_settings.store_fm_user_id(user_id)

        if old_user_id is None or old_user_id == user_id:
            return

        self.__log(
            f"FM user_id changed ({old_user_id} → {user_id}): "
            "clearing power source_id and historical import flag."
        )
        self.v2g_settings.store_fm_power_source_id(None)
        c.FM_ACCOUNT_POWER_SOURCE_ID = None
        clear_import_flag()

    async def __discover_source_id_and_import(self):
        """Background task: discover source_id then attempt historical import."""
        await self.__initialise_fm_power_source_id()
        await self.__try_historical_import()

    async def __initialise_fm_power_source_id(self):
        """Load or discover the FM source_id for measured charger power data.

        Loads a previously stored source_id from settings. If none is stored,
        queries the FM chart_data endpoint to find the non-scheduler source.
        The discovered id is persisted so subsequent startups skip discovery.
        """
        stored = self.v2g_settings.get_fm_power_source_id()
        if stored is not None:
            c.FM_ACCOUNT_POWER_SOURCE_ID = stored
            self.__log(f"FM power source_id loaded from settings: {stored}.")
            return

        if not c.FM_ACCOUNT_POWER_SENSOR_ID:
            self.__log(
                "FM power source_id discovery skipped: power sensor ID not known.",
                level="WARNING",
            )
            return

        self.__log("FM power source_id not yet stored -- starting discovery.")
        source_id = await self.fm_client_app.discover_power_source_id(
            sensor_id=c.FM_ACCOUNT_POWER_SENSOR_ID,
        )
        if source_id is not None:
            c.FM_ACCOUNT_POWER_SOURCE_ID = source_id
            self.v2g_settings.store_fm_power_source_id(source_id)
            self.__log(f"FM power source_id={source_id} discovered and stored.")
        else:
            self.__log(
                "FM power source_id discovery failed: no matching source found.",
                level="WARNING",
            )

    def __set_fm_user_id(self, user_id: int):
        """Persist the FM user_id and reset account-derived values if it changed.

        If the user_id differs from the stored one, the cached power source_id
        and historical import flag are cleared so that discovery and re-import
        run automatically for the new account.
        """
        old_user_id = self.v2g_settings.get_fm_user_id()
        self.v2g_settings.store_fm_user_id(user_id)

        if old_user_id is None or old_user_id == user_id:
            return

        self.__log(
            f"FM user_id changed ({old_user_id} → {user_id}): "
            "clearing power source_id and historical import flag."
        )
        self.v2g_settings.store_fm_power_source_id(None)
        c.FM_ACCOUNT_POWER_SOURCE_ID = None
        clear_import_flag()

    async def __try_historical_import(self):
        """Attempt to start the historical import if all required settings are ready.

        Checks that both schedule and charger settings have been initialised
        before starting the import. The import itself is idempotent: if the
        flag file already exists, nothing happens (checked in run_historical_import).

        Note: car battery capacity (general settings) does not have its own
        initialised boolean. Assess later whether a guard for this is needed.
        """
        schedule_ready = await self.__process_setting(
            setting_object=self.SCHEDULE_SETTINGS_INITIALISED
        )
        charger_ready = await self.__process_setting(
            setting_object=self.CHARGER_SETTINGS_INITIALISED
        )
        if not schedule_ready or not charger_ready:
            self.__log(
                "Historical import: deferred -- not all settings configured yet "
                f"(schedule={schedule_ready}, charger={charger_ready})."
            )
            return

        # Use a plain closure rather than self.__log to avoid log_wrapper's
        # frame inspection (which requires a 'self' in the caller's locals).
        def _hist_log(msg, level="INFO"):
            self.hass.log(msg, level=level)

        def _hist_notify(message):
            self.notifier.post_sticky_memo(
                title="Historical import",
                message=message,
                memo_id="notification_historical_import",
            )

        repairer = getattr(self, "data_repairer", None)
        on_import_complete = None
        if repairer is not None:

            async def on_import_complete():
                # run_full_repair_async off-loads the synchronous repair to an
                # executor so the event loop stays responsive on large DBs.
                await repairer.run_full_repair_async()

        asyncio.ensure_future(
            run_historical_import(
                self.data_store,
                _hist_log,
                self.fm_client_app.client,
                on_complete=on_import_complete,
                on_notify=_hist_notify,
            )
        )

    async def __process_fm_sensors(self, sensors):
        self.__log("called")

        for sensor in sensors:
            sensor_name = sensor["name"].lower()
            if "power" in sensor_name and "aggregate" not in sensor_name:
                # E.g. "aggregate power" and "Nissan Leaf Power"
                c.FM_ACCOUNT_POWER_SENSOR_ID = sensor["id"]
            elif "availability" in sensor_name:
                c.FM_ACCOUNT_AVAILABILITY_SENSOR_ID = sensor["id"]
            elif "state of charge" in sensor_name:
                c.FM_ACCOUNT_SOC_SENSOR_ID = sensor["id"]
            elif "charging cost" in sensor_name:
                c.FM_ACCOUNT_COST_SENSOR_ID = sensor["id"]

            if c.ELECTRICITY_PROVIDER in ["au_amber_electric", "gb_octopus_energy"]:
                if "consumption" in sensor_name:
                    # E.g. 'consumption price' or 'consumption tariff'
                    c.FM_PRICE_CONSUMPTION_SENSOR_ID = sensor["id"]
                elif "production" in sensor_name:
                    # E.g. 'production price' or 'production tariff'
                    c.FM_PRICE_PRODUCTION_SENSOR_ID = sensor["id"]
                elif "intensity" in sensor_name:
                    # E.g. 'Amber CO₂ intensity'
                    c.FM_EMISSIONS_SENSOR_ID = sensor["id"]

        self.__log(
            f"FM sensors: \n"
            f"    c.FM_ACCOUNT_POWER_SENSOR_ID: {c.FM_ACCOUNT_POWER_SENSOR_ID}. \n"
            f"    c.FM_ACCOUNT_AVAILABILITY_SENSOR_ID: {c.FM_ACCOUNT_AVAILABILITY_SENSOR_ID}. \n"
            f"    c.FM_ACCOUNT_SOC_SENSOR_ID: {c.FM_ACCOUNT_SOC_SENSOR_ID}. \n"
            f"    c.FM_ACCOUNT_COST_SENSOR_ID: {c.FM_ACCOUNT_COST_SENSOR_ID}."
        )

        if c.ELECTRICITY_PROVIDER in ["au_amber_electric", "gb_octopus_energy"]:
            self.__log(
                f"FM sensors, (own_prices): \n"
                f"    c.FM_PRICE_CONSUMPTION_SENSOR_ID:  {c.FM_PRICE_CONSUMPTION_SENSOR_ID}. \n"
                f"    c.FM_PRICE_PRODUCTION_SENSOR_ID:  {c.FM_PRICE_PRODUCTION_SENSOR_ID}. \n"
                f"    c.FM_EMISSIONS_SENSOR_ID: {c.FM_EMISSIONS_SENSOR_ID}."
            )

        self.__log("completed")

    async def __initialise_electricity_contract_settings(self):
        self.__log("called")

        is_initialised = await self.__process_setting(
            setting_object=self.ELECTRICITY_CONTRACT_SETTINGS_INITIALISED
        )
        if not is_initialised:
            return

        c.ELECTRICITY_PROVIDER = await self.__process_setting(
            setting_object=self.SETTING_ELECTRICITY_PROVIDER,
        )

        if c.ELECTRICITY_PROVIDER == "au_amber_electric":
            c.HA_OWN_CONSUMPTION_PRICE_ENTITY_ID = await self.__process_setting(
                setting_object=self.SETTING_OWN_CONSUMPTION_PRICE_ENTITY_ID,
            )
            c.HA_OWN_PRODUCTION_PRICE_ENTITY_ID = await self.__process_setting(
                setting_object=self.SETTING_OWN_PRODUCTION_PRICE_ENTITY_ID,
            )
            c.UTILITY_CONTEXT_DISPLAY_NAME = "Amber Electric"
            c.EMISSIONS_UOM = "%"
            c.CURRENCY = "AUD"
            c.PRICE_RESOLUTION_MINUTES = 30

            await self.amber_price_data_manager.kick_off_amber_price_management()

        elif c.ELECTRICITY_PROVIDER == "gb_octopus_energy":
            c.OCTOPUS_IMPORT_CODE = await self.__process_setting(
                setting_object=self.SETTING_OCTOPUS_IMPORT_CODE,
            )
            c.OCTOPUS_EXPORT_CODE = await self.__process_setting(
                setting_object=self.SETTING_OCTOPUS_EXPORT_CODE,
            )
            c.GB_DNO_REGION = await self.__process_setting(
                setting_object=self.SETTING_GB_DNO_REGION,
            )
            c.UTILITY_CONTEXT_DISPLAY_NAME = "Octopus Energy"
            c.EMISSIONS_UOM = "kg/MWh"
            c.CURRENCY = "GBP"
            c.PRICE_RESOLUTION_MINUTES = 30

            await self.octopus_price_data_manager.kick_off_octopus_price_management()

        else:
            context = c.DEFAULT_UTILITY_CONTEXTS.get(
                c.ELECTRICITY_PROVIDER,
                c.DEFAULT_UTILITY_CONTEXTS["nl_generic"],
            )
            c.EMISSIONS_UOM = "kg/MWh"
            c.CURRENCY = "EUR"
            c.PRICE_RESOLUTION_MINUTES = 15
            # TODO Notify user if fallback "nl_generic" is used..
            c.FM_PRICE_PRODUCTION_SENSOR_ID = context["production-sensor"]
            c.FM_PRICE_CONSUMPTION_SENSOR_ID = context["consumption-sensor"]
            c.FM_EMISSIONS_SENSOR_ID = context["emissions-sensor"]
            c.UTILITY_CONTEXT_DISPLAY_NAME = context["display-name"]
            self.__log(
                f"FM sensors (generic):\n"
                f"    FM_PRICE_PRODUCTION_SENSOR_ID: {c.FM_PRICE_PRODUCTION_SENSOR_ID}.\n"
                f"    FM_PRICE_CONSUMPTION_SENSOR_ID: {c.FM_PRICE_CONSUMPTION_SENSOR_ID}.\n"
                f"    FM_EMISSIONS_SENSOR_ID: {c.FM_EMISSIONS_SENSOR_ID}.\n"
                f"    UTILITY_CONTEXT_DISPLAY_NAME: {c.UTILITY_CONTEXT_DISPLAY_NAME}."
            )

        # VAT & Markup are only relevant for electricity_providers "generic", for others we expect
        # netto prices including VAT and Markup. This also applies to self_provided data (e.g.
        # au_amber_electric and gb_octopus_energy).
        self.use_vat_and_markup = c.ELECTRICITY_PROVIDER == "nl_generic"

        if self.use_vat_and_markup:
            self.energy_price_vat = await self.__process_setting(
                setting_object=self.SETTING_ENERGY_PRICE_VAT,
            )
            self.energy_price_markup_per_kwh = await self.__process_setting(
                setting_object=self.SETTING_ENERGY_PRICE_MARKUP_PER_KWH,
            )
            self.energy_price_feed_in_payment_per_kwh = await self.__process_setting(
                setting_object=self.SETTING_ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH,
            )
        else:
            # Reset to defaults when not using VAT/markup
            self.energy_price_vat = 0
            self.energy_price_markup_per_kwh = 0
            self.energy_price_feed_in_payment_per_kwh = 0
        # For the prices that fm_client sends.
        c.ENERGY_PRICE_VAT = self.energy_price_vat
        c.ENERGY_PRICE_MARKUP_PER_KWH = self.energy_price_markup_per_kwh
        c.ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH = (
            self.energy_price_feed_in_payment_per_kwh
        )
        self.__remind_of_a_markup_of_zero()

        await self.__set_fm_optimisation_context()

    def __remind_of_a_markup_of_zero(self):
        """A memo while the generic Dutch contract has a markup of 0.

        The dialog of 0.9.1 filled in 0 and said it could stay 0, so many
        users have it. From 1 January 2027 the markup and VAT make the price
        of taking from the grid; with 0 the schedules count that energy at
        the bare market price, while every kWh costs at least the energy tax.
        Nothing on the dashboard shows it, so the memo stays until fixed."""
        if self.use_vat_and_markup and not self.energy_price_markup_per_kwh:
            self.__log(
                "Generic Dutch contract with a markup of 0: posting a memo.",
                level="WARNING",
            )
            # Dutch first: only users of a Dutch contract see this memo. The
            # English below is for those whose Home Assistant is in English.
            self.notifier.post_sticky_memo(
                message=(
                    "Je energiecontract heeft inkoopkosten van 0. Vanaf 1 januari "
                    "2027, als de salderingsregeling stopt, rekent V2G Liberty met "
                    "de inkoopkosten en de btw uit wat stroom van het net je kost. "
                    "Met inkoopkosten van 0 rekenen je schema's met de kale "
                    "marktprijs, "
                    "en die is te laag: elke kWh kost minstens de energiebelasting."
                    "\n\n"
                    "Vul bij de instellingen van het energiecontract in V2G Liberty "
                    "je inkoopkosten in (de inkoopvergoeding van je leverancier plus "
                    "de energiebelasting, per kWh, excl. btw) en de btw.\n\n"
                    "---\n\n"
                    "Your electricity contract has purchase costs of 0. From 1 January "
                    "2027, when net metering (saldering) ends, V2G Liberty uses the "
                    "purchase costs and the VAT to work out what taking electricity "
                    "from the grid costs you. With purchase costs of 0 your "
                    "schedules count "
                    "that at the bare market price, which is too low: every kWh "
                    "costs at least the energy tax.\n\n"
                    "Please enter your purchase costs (your supplier's fee plus the "
                    "energy tax, per kWh, excl. VAT) and the VAT in the "
                    "electricity contract settings of V2G Liberty."
                ),
                title="Vul de inkoopkosten van je energiecontract in",
                memo_id=self._MARKUP_ZERO_MEMO_ID,
            )
        else:
            self.notifier.dismiss_sticky_memo(self._MARKUP_ZERO_MEMO_ID)

    async def __set_fm_optimisation_context(self):
        is_electricity_contract_initialised = await self.__process_setting(
            setting_object=self.ELECTRICITY_CONTRACT_SETTINGS_INITIALISED
        )
        are_schedule_settings_initialised = await self.__process_setting(
            setting_object=self.SCHEDULE_SETTINGS_INITIALISED
        )
        if (
            not is_electricity_contract_initialised
            or not are_schedule_settings_initialised
        ):
            return

        if c.OPTIMISATION_MODE == "price":
            c.FM_OPTIMISATION_CONTEXT = {
                "consumption-price": {"sensor": c.FM_PRICE_CONSUMPTION_SENSOR_ID},
                "production-price": {"sensor": c.FM_PRICE_PRODUCTION_SENSOR_ID},
            }
        else:
            # Assumed optimisation = emissions
            c.FM_OPTIMISATION_CONTEXT = {
                "consumption-price": {"sensor": c.FM_EMISSIONS_SENSOR_ID},
                "production-price": {"sensor": c.FM_EMISSIONS_SENSOR_ID},
            }

        c.FM_OPTIMISATION_CONTEXT.update(
            {
                "relax-soc-constraints": True,
                "relax-capacity-constraints": True,
            }
        )
        # FlexMeasures stores the scheduled aggregate on these sensors. Their
        # ids exist only once the grid connection is provisioned, and a None
        # reference makes FlexMeasures reject the whole schedule request.
        if c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID is not None:
            c.FM_OPTIMISATION_CONTEXT["aggregate-consumption"] = {
                "sensor": c.FM_AGGREGATE_CONSUMPTION_SENSOR_ID
            }
        if c.FM_AGGREGATE_PRODUCTION_SENSOR_ID is not None:
            c.FM_OPTIMISATION_CONTEXT["aggregate-production"] = {
                "sensor": c.FM_AGGREGATE_PRODUCTION_SENSOR_ID
            }
        self.__log(f"{c.FM_OPTIMISATION_CONTEXT=}")

    ######################################################################
    #                           UTIL METHODS                             #
    ######################################################################

    async def __check_and_convert_value(self, setting_object, value_to_convert):
        """Check number against min/max from setting object, altering to stay within these limits.
            Convert to required type (in setting object)

        Args:
            setting_object (dict): dict with setting_object with entity_type/name and min/max
            value_to_convert (any): the value to convert

        Returns:
            any: depending on the setting type
        """
        entity_id = f"{setting_object['entity_type']}.{setting_object['entity_name']}"
        value_type = setting_object.get("value_type", "str")
        has_changed = False
        min_value = setting_object.get("min", None)
        max_value = setting_object.get("max", None)
        if value_type == "float":
            return_value = float(value_to_convert)
            if not math.isfinite(return_value):
                # nan or inf, from a hand-edited file: unreadable, like "".
                # Clamping would have turned an inf markup into the maximum.
                raise ValueError(f"not a finite number: {value_to_convert}")
            rv = return_value
            if min_value is not None:
                min_value = float(min_value)
                rv = max(min_value, return_value)
            if max_value is not None:
                max_value = float(max_value)
                # rv, not return_value: comparing the original again undid
                # the minimum, so a value below it passed unchanged.
                rv = min(max_value, rv)
            if rv != return_value:
                has_changed = True
                return_value = rv
        elif value_type == "int":
            # Assume int
            return_value = int(float(value_to_convert))
            rv = return_value
            if min_value is not None:
                min_value = int(float(min_value))
                rv = max(min_value, return_value)
            if max_value is not None:
                max_value = int(float(max_value))
                # rv, not return_value: comparing the original again undid
                # the minimum, so a value below it passed unchanged.
                rv = min(max_value, rv)
            if rv != return_value:
                has_changed = True
                return_value = rv
        elif value_type == "bool":
            if value_to_convert in [True, "true", "True", "on", 1]:
                return_value = True
            else:
                return_value = False
        elif value_type == "str":
            # Convert to string and strip leading and trailing whitespace chars.
            return_value = str(value_to_convert).strip()

        if has_changed:
            msg = f"Adjusted '{entity_id}' to '{return_value}' to stay within limits."
            memo_id = f"auto_adjusted_setting_{entity_id}"
            self.notifier.post_sticky_memo(
                message=msg,
                title="Automatically adjusted setting",
                memo_id=memo_id,
            )
            self.__log(f"Value has changed: {msg}")
        return return_value, has_changed


######################################################################
#                           UTIL FUNCTIONS                           #
######################################################################


def is_price_epex_based() -> bool:
    # Alle EPEX based electricity providers have a daily update frequency.
    # This also applies to Octopus Energy
    return c.ELECTRICITY_PROVIDER not in ["au_amber_electric", "gb_octopus_energy"]


def time_mod(time_to_mod, delta, epoch=None):
    """From https://stackoverflow.com/a/57877961/13775459"""
    if epoch is None:
        epoch = datetime(1970, 1, 1, tzinfo=time_to_mod.tzinfo)
    return (time_to_mod - epoch) % delta


def time_round(time_to_round, delta, epoch=None):
    """From https://stackoverflow.com/a/57877961/13775459"""
    mod = time_mod(time_to_round, delta, epoch)
    if mod < (delta / 2):
        return time_to_round - mod
    return time_to_round + (delta - mod)


def time_ceil(time_to_ceil, delta, epoch=None):
    """From https://stackoverflow.com/a/57877961/13775459"""
    mod = time_mod(time_to_ceil, delta, epoch)
    if mod:
        return time_to_ceil + (delta - mod)
    return time_to_ceil


def time_floor(time_to_floor, delta, epoch=None):
    mod = time_mod(time_to_floor, delta, epoch)
    return time_to_floor - mod


def get_local_now():
    return datetime.now(tz=c.TZ)


def get_keepalive():
    now = get_local_now().strftime(c.DATE_TIME_FORMAT)
    return {"keep_alive": now}


_html_escape_table = {
    "&": "&amp;",
    '"': "&quot;",
    "'": "&apos;",
    ">": "&gt;",
    "<": "&lt;",
}


def he(text):
    """HTML Escape function"""
    return "".join(_html_escape_table.get(c, c) for c in text)


def convert_to_duration_string(duration_in_minutes: int) -> str:
    """
    Converts minutes to ISO 8601 duration formated string e.g. PT9H35M or P2D

    Args:
        duration_in_minutes (int): duration in minutes to convert

    Returns:
        str: a duration in ISO 8601 format
    """

    duration_in_minutes = round(duration_in_minutes, c.FM_EVENT_RESOLUTION_IN_MINUTES)
    MIH = 60  # Minutes In an Hour
    MID = MIH * 24  # Minutes In a Day
    days = math.floor(duration_in_minutes / MID)
    hours = math.floor((duration_in_minutes - (days * MID)) / 60)
    minutes = int(duration_in_minutes - (hours * MIH) - (days * MID))
    if days > 0:
        str_days = str(days) + "D"
    else:
        str_days = ""
    if hours > 0:
        str_hours = str(hours) + "H"
    else:
        str_hours = ""
    if minutes > 0:
        str_minutes = str(minutes) + "M"
    else:
        str_minutes = ""
    if str_hours == "" and str_minutes == "":
        str_t = ""
    else:
        str_t = "T"
    return f"P{str_days}{str_t}{str_hours}{str_minutes}"


def is_local_now_between(start_time: str, end_time: str, now_time: str = None) -> bool:
    """Replacement for (and based upon) AppDaemon the now_is_between function,
    this had a problem with timezones.
    """
    today_date = datetime.today().date()
    if now_time is None:
        now = get_local_now()
    else:
        time_obj = datetime.strptime(now_time, "%H:%M:%S").time()
        now = datetime.combine(today_date, time_obj, tzinfo=c.TZ)

    time_obj = datetime.strptime(start_time, "%H:%M:%S").time()
    start_dt = datetime.combine(today_date, time_obj, tzinfo=c.TZ)
    time_obj = datetime.strptime(end_time, "%H:%M:%S").time()
    end_dt = datetime.combine(today_date, time_obj, tzinfo=c.TZ)

    if end_dt < start_dt:
        logging.getLogger("AppDaemon.v2g-app.v2g_globals").debug("end_dt < start_dt")
        # Start and end time backwards, so it spans midnight.
        # Let's start by assuming end_dt is wrong and should be tomorrow.
        # This will be true if we are currently after start_dt
        end_dt += timedelta(days=1)
        if now < start_dt and now < end_dt:
            # If both times are now in the future, we crossed into a new day and things changed.
            # Now all times have shifted relative to the new day, shift back and
            # set start_dt and end_dt back a day.
            start_dt -= timedelta(days=1)
            end_dt -= timedelta(days=1)

    result = start_dt <= now <= end_dt
    return result
