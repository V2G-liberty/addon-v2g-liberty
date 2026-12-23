"""V2G Liberty constants"""

######################## Feature Settings Card (FSC) ########################
# Many of these constants do not have to be set here but should be
# passed to the (re-) init method of a specific class. This is mentioned
# a comment marked by FSC (Feature Settings Card).
#############################################################################

# For showing dates in UI
# FSC: Now in 3 modules, should be used wider.
DATE_TIME_FORMAT: str = "%Y-%m-%d %H:%M:%S"

# Timezone, untyped here..
# FSC: Used in 4 modules. Keep here.
TZ = ""

# FSC: Only used in v2g_liberty module, move there.
HA_NAME: str = ""

# The home location from Home Assistant's configuration, None when not set.
# Used to find the nearest weather station for the PV forecasts.
HA_LATITUDE: float | None = None
HA_LONGITUDE: float | None = None

ADMIN_MOBILE_NAME: str = ""
ADMIN_MOBILE_PLATFORM: str = ""

# FSC: holds knowledge of HA specifics, based on previous, move to v2g_liberty module and
# pass previous to that module
PRIORITY_NOTIFICATION_CONFIG: str = ""


# USER PREFERENCE
# See remark for charger constants
# Battery protection boundaries
# A hard setting that is always respected (and used for Max_Charge_Now when
# car is connected with a SoC below this value)
# Defaults to 20 (to be safe)
# FSC: Used in several modules, keep here for now.
CAR_MIN_SOC_IN_PERCENT: int = 20
# Derived from above setting and CAR_MAX_CAPACITY_IN_KWH
# FSC: Used in fm_client only, move there.
CAR_MIN_SOC_IN_KWH: float = 0

# A 'soft' setting, that is respected during normal cycling but is ignored when
# a calendar item requires a higher SoC.
# Defaults to 80% (to be safe)
# FSC: Used only in v2g_liberty module, move there? See next...
CAR_MAX_SOC_IN_PERCENT: int = 80
# Derived from above setting and CAR_MAX_CAPACITY_IN_KWH
# FSC: Used in v2g_liberty and fm_client module, keep here?
CAR_MAX_SOC_IN_KWH: float = 0

# A practical absolute max. capacity of the car battery in percent.
# E.g. a Quasar + Nissan Leaf will never charge higher than 97%.
# FSC: Used only in v2g_liberty module, move there.
CAR_MAX_CAPACITY_IN_PERCENT: int = 97

# Car consumption per km. Defaults to the Nissan Leaf average.
# FSC: Used only in v2g_liberty module, move there.
CAR_CONSUMPTION_WH_PER_KM: int = 175
CAR_MAX_RANGE_IN_KM: int = 1

# Average distance travelled for every hour that a calendar item lasts
# E.g. with value of 20km and a duration of 2 hours estimated distance is 40km
# From this we derive an average usage.
# TODO: Maybe make this a user setting?
# FSC: Not used anywhere yet...
KM_PER_HOUR_OF_CALENDAR_ITEM: int = 20

# Assumed car consumption during a calendar event per time_interval, calculate as follows:
# (KM_PER_HOUR_OF_CALENDAR_ITEM * CAR_CONSUMPTION_WH_PER_KM / 1000) / (60 / FM_EVENT_RESOLUTION_IN_MINUTES)
# FSC: Expected to be only used in fm_client. Move this and previous there.
USAGE_PER_EVENT_TIME_INTERVAL: float = None

# Duration in hours, defaults to 4 should be between 2 and 12 hours
# FSC: Used in v2g_liberty and fm_client module, keep here?
ALLOWED_DURATION_ABOVE_MAX_SOC: int = 4

# FSC: Used in v2g_liberty and amber (why not Octopus?) module, keep here?
OPTIMISATION_MODE: str = "price"

# FSC: Used in amber and Octopus module, keep here?
ELECTRICITY_PROVIDER: str = "nl_generic"
# FSC: Used in data_import, Octopus (why not Amber?) module, keep here?
EMISSIONS_UOM: str = "kg/MWh"  # For some ELECTRICITY_PROVIDER-s this can be %
# For some ELECTRICITY_PROVIDER-s this can be different, e.g. GBP or AUD.
CURRENCY: str = "EUR"
PRICE_RESOLUTION_MINUTES: int = 15  # For some ELECTRICITY_PROVIDER-s this can be 30
# Only for ELECTRICITY_PROVIDER nl_generic, 0 for the others: the VAT in percent
# and the markup in ct/kWh (energy tax included) the user entered. The app adds
# them to the prices it sends FlexMeasures, see nl_generic_price.py.
ENERGY_PRICE_VAT: int = 0
ENERGY_PRICE_MARKUP_PER_KWH: float = 0
# Likewise the feed-in payment in ct/kWh: what the supplier pays on top of the
# market price for a kWh fed in, negative when it withholds an amount. Entered as
# the contract states it, VAT included: the app adds no VAT or energy tax to it.
# It counts once net metering has ended.
ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH: float = 0

# FlexMeasures settings
# This represents how often schedules should refresh. Keep at this setting.
FM_EVENT_RESOLUTION_IN_MINUTES: int = 5

# Should be timedelta but do not want to import that here, see globals.
EVENT_RESOLUTION: object

# CONSTANTS for FM URL's
# FSC: Used in fm_client only, move there.
FM_BASE_URL = "https://ems.seita.energy"
# Based on ELECTRICITY_PROVIDER
# FSC: Used in fm_client only, move there.
FM_OPTIMISATION_CONTEXT: dict = {}

# Utility context
# The utility (or electricity provider) are represented by different sensor's.
# These sensor's determine to which signal the schedules are optimised.
# These are the also used for fetching data from FM to show in the graph.
# FSC: Used in v2g_globals only, move there.
DEFAULT_UTILITY_CONTEXTS = {
    "nl_generic": {
        "consumption-sensor": 14,
        "production-sensor": 14,
        "emissions-sensor": 27,
        "display-name": "EPEX Day ahead NL",
    },
    "nl_anwb_energie": {
        "consumption-sensor": 60,
        "production-sensor": 71,
        "emissions-sensor": 27,
        "display-name": "ANWB Energie",
    },
    # Frank Energie twice: Frank pays a bonus on feeding in during the day only
    # if it controls the customer's inverter, and FlexMeasures counts it in its
    # production tariff. Customers who did not tick Slim Terugleveren when they
    # signed up pay a fee per kWh fed in instead of getting one; they are left
    # to the generic contract, where they enter that fee.
    "nl_frank_energie": {
        "consumption-sensor": 437,
        "production-sensor": 1261,
        "emissions-sensor": 27,
        "display-name": "Frank Energie",
    },
    "nl_frank_energie_bonus": {
        "consumption-sensor": 437,
        "production-sensor": 438,
        "emissions-sensor": 27,
        "display-name": "Frank Energie met terugleverbonus",
    },
    "nl_greenchoice": {
        "consumption-sensor": 129,
        "production-sensor": 130,
        "emissions-sensor": 27,
        "display-name": "Greenchoice",
    },
    "nl_next_energy": {
        "consumption-sensor": 90,
        "production-sensor": 91,
        "emissions-sensor": 27,
        "display-name": "NextEnergy",
    },
    "nl_tibber": {
        "consumption-sensor": 58,
        "production-sensor": 70,
        "emissions-sensor": 27,
        "display-name": "Tibber",
    },
    "nl_zonneplan": {
        "consumption-sensor": 1244,
        "production-sensor": 1245,
        "emissions-sensor": 27,
        "display-name": "Zonneplan",
    },
    "no_generic": {
        "consumption-sensor": 14,
        "production-sensor": 14,
        "emissions-sensor": 27,
        "display-name": "EPEX Day ahead NO",
    },
}

# FM ACCOUNT CONSTANTS
# These don't have defaults.
# They should asap be overwritten by v2g_globals with value from HA settings entities
# FSC: Used in fm_client only, move there.
FM_ACCOUNT_USERNAME: str = ""
FM_ACCOUNT_PASSWORD: str = ""

# Name of the user's *charger* asset in FlexMeasures (e.g. "John's Quasar").
# Historically called just FM_ASSET_NAME — predates the multi-asset model
# (Mains Connection / solar panels). A rename to FM_CHARGER_ASSET_NAME is
# deferred because it touches the on-disk settings JSON, the HA input_text
# entity (`fm_asset`) and the cards UI.
FM_ASSET_NAME: str = ""

# Sensor entity for sending and id for retrieving data to/from FM
# FSC: Used in fm_client, data_import, data_monitor, keep here.
FM_ACCOUNT_POWER_SENSOR_ID: int = 0

# FSC: Used in data_monitor only, move there.
FM_ACCOUNT_AVAILABILITY_SENSOR_ID: int = 0
FM_ACCOUNT_SOC_SENSOR_ID: int = 0

# FSC: Used in data_import only, move there.
FM_ACCOUNT_COST_SENSOR_ID: int = 0

# Source ID for the user's own charger measurements on the power sensor.
# Discovered at startup by probing FM.
# None = not yet known (no source filter applied).
# FSC: Used in fm_client and fm_historical_importer, keep here.
FM_ACCOUNT_POWER_SOURCE_ID: int | None = None

# Sensors for optimisation context, also in case prices are self_provided (e.g. au_amber_electric)
# Sensor entity for sending and id for retrieving data to/from FM
# FSC: Used in fm_client, data_import, octopus/amber, keep here.
FM_PRICE_PRODUCTION_SENSOR_ID: int = 0
FM_PRICE_CONSUMPTION_SENSOR_ID: int = 0
FM_EMISSIONS_SENSOR_ID: int = 0

# FSC: Used in v2g_liberty only, move there.
UTILITY_CONTEXT_DISPLAY_NAME: int = 0


# The sensor (or entity) id's to which the third party integration
# writes the Consumption- and Production Price (Forecasts)
# FSC: Used in amber module only, move there.
HA_OWN_CONSUMPTION_PRICE_ENTITY_ID: str = ""
HA_OWN_PRODUCTION_PRICE_ENTITY_ID: str = ""

# Octopus Energy Agile contracts related settings:
# FSC: Used in octopus module only, move there.
OCTOPUS_IMPORT_CODE: str = ""
OCTOPUS_EXPORT_CODE: str = ""
GB_DNO_REGION: str = ""

# CHARGER CONSTANTS
# IP address and port for charger modbus communication
# FSC: Used in evse module only, move there.
CHARGER_HOST_URL: str = ""
CHARGER_PORT: int = 502

# Directly derived from CHARGER_PLUS_CAR_ROUNDTRIP_EFFICIENCY, used in flexmeasures client
# FSC: Used in fm_client, v2g_liberty, keep here.
ROUNDTRIP_EFFICIENCY_FACTOR: float = 0.85
# Defaults to 85, used in settings UI
CHARGER_PLUS_CAR_ROUNDTRIP_EFFICIENCY: int = 85

# Which phase(s) the charger is connected to: a list such as [2] or [1, 2, 3].
# A bare int is accepted from older settings. Only relevant when
# GRID_PHASES == 3. Stored via JSON (no HA entity).
# None means not yet configured.
CHARGER_CONNECTED_TO_PHASE: int | list[int] | None = None

# Defaults to min current setting of 6A * 230V = 1380W
# FSC: Used in fm_client, v2g_liberty, evse_client keep here.
CHARGER_MAX_CHARGE_POWER: int = 1380
CHARGER_MAX_DISCHARGE_POWER: int = 1380

# CAR CONSTANTS
# See remark for charger constants
# Defaults to 24 (to be safe)
# FSC: Used in fm_client, v2g_liberty, keep here.
CAR_MAX_CAPACITY_IN_KWH: int = 24

# Display name of the (single) configured car; "" until the user names it.
CAR_NAME: str = ""
# ISO 15118 EvccId of the configured car; "" = not known. Only a charger that
# identifies cars (EVtec) uses it, to tell a known car from an unknown one.
CAR_EV_ID: str = ""

# GRID CONNECTION CONSTANTS
# These are set from grid connection settings (JSON, no HA entities).
# Empty lists mean grid monitoring is not configured.
GRID_PHASES: int = 3
GRID_CAPACITY_PER_PHASE: int = 25
GRID_CONSUMPTION_ENTITIES: list[str] = []  # 1 or 3 HA entity IDs (raw meter values)
GRID_PRODUCTION_ENTITIES: list[str] = []  # 1 or 3 HA entity IDs (raw meter values)
# Cumulative energy meter registers (kWh, total_increasing) that feed the
# aggregate consumption/production sensors on the Mains Connection. Each list
# holds 1+ HA entity IDs: the tariff registers to sum, or a single total
# register. Empty = not configured.
METER_CONSUMPTION_REGISTERS: list[str] = []  # import registers (OBIS 1.8.x)
METER_PRODUCTION_REGISTERS: list[str] = []  # export registers (OBIS 2.8.x)

# FM asset/sensor IDs for grid monitoring.
# Set at runtime by __provision_grid_assets() in v2g_globals.
FM_MAINS_CONNECTION_ASSET_ID: int | None = None
FM_GRID_CONSUMPTION_SENSOR_IDS: dict[int, int] = {}  # phase → sensor_id
FM_GRID_PRODUCTION_SENSOR_IDS: dict[int, int] = {}  # phase → sensor_id
FM_RESIDENTIAL_LOAD_SENSOR_IDS: dict[int, int] = {}  # phase → sensor_id
FM_AGGREGATE_POWER_SENSOR_ID: int | None = None
FM_EMS_STATUS_SENSOR_ID: int | None = None
# Whole-connection metered import/export energy (from the cumulative meter
# registers). kW-defined FM sensors; filled with per-interval kWh increments.
FM_AGGREGATE_CONSUMPTION_SENSOR_ID: int | None = None
FM_AGGREGATE_PRODUCTION_SENSOR_ID: int | None = None
# The reaction log's sensors (recourse/reaction_log.py), by its keys.
FM_REACTION_LOG_SENSOR_IDS: dict[str, int] = {}

# SOLAR PANEL CONSTANTS
# Set from solar panel settings (JSON, no HA entities). Each entry is a
# dict with keys: id, name, phases, connected_to_phase, peak_power_wp,
# curtailable, power_entity_id, curtail_entity_id, fm_asset_id,
# fm_sensor_id. Empty list means no PV monitoring is configured.
SOLAR_PANELS: list[dict] = []

# CALENDAR CONSTANTS
# FSC: Used in reservations_client only, move there.
CALENDAR_ACCOUNT_INIT_URL: str = ""
CALENDAR_ACCOUNT_USERNAME: str = ""
CALENDAR_ACCOUNT_PASSWORD: str = ""
CAR_CALENDAR_NAME: str = ""
CAR_CALENDAR_SOURCE: str = ""
INTEGRATION_CALENDAR_ENTITY_NAME: str = ""
