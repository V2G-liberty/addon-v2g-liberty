"""Main module for setting up the app."""

import asyncio
import traceback
from datetime import datetime
from appdaemon.plugins.hass.hassapi import Hass
from .event_bus import EventBus
from .ha_ui_manager import HAUIManager
from .notifier_util import Notifier
from .v2g_globals import V2GLibertyGlobals
from .chargers.factory import create_evse_client
from .evs.electric_vehicle import ElectricVehicle
from .fm_client import FMClient
from .reservations_client import ReservationsClient
from .main_app import V2Gliberty
from .data_monitor import DataMonitor
from .grid_connection.fuse_guard import FuseGuard
from .recourse.engine import ReactionEngine
from .recourse.reaction_log import ReactionLogSender
from .fm_data_sender import FMDataSender
from .api_server import ApiServer
from .data_repairer import DataRepairer
from .data_store import DataStore
from .fm_data_importer import FlexMeasuresDataImporter
from .amber_price_data_manager import ManageAmberPriceData
from .octopus_price_data_manager import ManageOctopusPriceData
from .reference_price_manager import ReferencePriceManager
from .naive_charging_simulator import NaiveChargingSimulator
from .nissan_leaf_monitor import NissanLeafMonitor
from .monitor_pause_at_reconnect import MonitorPauseAtReconnect


class V2GLibertyApp(Hass):
    async def initialize(self):
        start_app = datetime.now()
        print(
            f"[{start_app.isoformat(sep=' ')}] Starting V2GLibertyApp initialization..."
        )

        start_module = datetime.now()
        event_bus = EventBus(self)
        # Reachable through get_app("v2g-app") for the dev tools' recorder.
        self.event_bus = event_bus
        self._log_init_time("EventBus", start_module)

        start_module = datetime.now()
        ha_ui_manager = HAUIManager(self, event_bus=event_bus)
        self._log_init_time("HAUIManager", start_module)

        start_module = datetime.now()
        notifier = Notifier(self, event_bus=event_bus)
        self._log_init_time("Notifier", start_module)

        start_module = datetime.now()
        v2g_globals = V2GLibertyGlobals(self, notifier=notifier, event_bus=event_bus)
        self._log_init_time("V2GLibertyGlobals", start_module)

        # The driver for the configured charger type (Wallbox Quasar 1 unless
        # the settings say otherwise). Construction is cheap and does not
        # connect; v2g_globals swaps it at runtime if the type is changed.
        start_module = datetime.now()
        charger_type = v2g_globals.get_configured_charger_type()
        evse_client = create_evse_client(charger_type, self, event_bus, notifier)
        self._log_init_time(type(evse_client).__name__, start_module)

        start_module = datetime.now()
        fm_client = FMClient(self, event_bus=event_bus)
        # Reachable through get_app("v2g-app") for the dev tools' grid/PV
        # emulator, which follows the PV forecast.
        self.fm_client = fm_client
        self._log_init_time("FMClient", start_module)

        start_module = datetime.now()
        reservations_client = ReservationsClient(self, event_bus=event_bus)
        self._log_init_time("ReservationsClient", start_module)

        # Construct the EV before main_app so its soc_change subscription is
        # registered first (belt-and-braces alongside its sync, run-inline handler).
        start_module = datetime.now()
        electric_vehicle = ElectricVehicle(self, event_bus=event_bus)
        self._log_init_time("ElectricVehicle", start_module)

        start_module = datetime.now()
        main_app = V2Gliberty(self, event_bus=event_bus, notifier=notifier)
        self._log_init_time("V2Gliberty", start_module)

        start_module = datetime.now()
        data_store = DataStore(self)
        self._log_init_time("DataStore", start_module)

        start_module = datetime.now()
        data_repairer = DataRepairer(self)
        self._log_init_time("DataRepairer", start_module)

        start_module = datetime.now()
        api_server = ApiServer(self)
        self._log_init_time("ApiServer", start_module)

        start_module = datetime.now()
        data_monitor = DataMonitor(self, event_bus=event_bus)
        self._log_init_time("DataMonitor", start_module)

        start_module = datetime.now()
        # The driver is looked up late: v2g_globals replaces it on a
        # charger-type change, and the guard asks it for its minimum power.
        fuse_guard = FuseGuard(
            self,
            event_bus=event_bus,
            get_evse_client=lambda: v2g_globals.evse_client_app,
            notifier=notifier,
        )
        self._log_init_time("FuseGuard", start_module)

        start_module = datetime.now()
        reaction_engine = ReactionEngine(self, event_bus=event_bus)
        self._log_init_time("ReactionEngine", start_module)
        reaction_log_sender = ReactionLogSender(self, event_bus=event_bus)

        start_module = datetime.now()
        fm_data_sender = FMDataSender(self)
        self._log_init_time("FMDataSender", start_module)

        reference_price_manager = ReferencePriceManager(self)
        naive_charging_simulator = NaiveChargingSimulator(self, event_bus=event_bus)

        start_module = datetime.now()
        nissan_leaf_monitor = NissanLeafMonitor(
            self, event_bus=event_bus, notifier=notifier
        )
        self._log_init_time("NissanLeafMonitor", start_module)

        start_module = datetime.now()
        pause_at_reconnect = MonitorPauseAtReconnect(
            self, event_bus=event_bus, notifier=notifier
        )
        self._log_init_time("MonitorPauseAtReconnect", start_module)

        start_module = datetime.now()
        get_fm_data = FlexMeasuresDataImporter(self, notifier=notifier)
        self._log_init_time("FlexMeasuresDataImporter", start_module)

        start_module = datetime.now()
        amber_price_data_manager = ManageAmberPriceData(self)
        self._log_init_time("ManageAmberPriceData", start_module)

        start_module = datetime.now()
        octopus_price_data_manager = ManageOctopusPriceData(self)
        self._log_init_time("ManageOctopusPriceData", start_module)

        v2g_globals.v2g_main_app = main_app
        # For bookkeeping that must survive a restart (an unknown car standing).
        main_app.v2g_settings = v2g_globals.v2g_settings
        v2g_globals.evse_client_app = evse_client
        v2g_globals.fm_client_app = fm_client
        v2g_globals.data_store = data_store
        v2g_globals.calendar_client = reservations_client
        v2g_globals.amber_price_data_manager = amber_price_data_manager
        v2g_globals.octopus_price_data_manager = octopus_price_data_manager
        v2g_globals.fm_data_retrieve_client = get_fm_data
        evse_client.v2g_main_app = main_app
        main_app.evse_client_app = evse_client
        main_app.pause_at_reconnect = pause_at_reconnect
        main_app.fuse_guard = fuse_guard
        main_app.reaction_engine = reaction_engine
        main_app.electric_vehicle = electric_vehicle
        main_app.fm_client_app = fm_client
        main_app.reservations_client = reservations_client
        data_repairer.data_store = data_store
        data_repairer.event_bus = event_bus
        v2g_globals.data_repairer = data_repairer
        naive_charging_simulator.data_store = data_store
        data_monitor.evse_client_app = evse_client
        # So a charger-type switch can re-point the monitor to the new driver.
        v2g_globals.data_monitor = data_monitor
        data_monitor.reservations_client = reservations_client
        data_monitor.data_store = data_store
        api_server.data_store = data_store
        api_server.data_repairer = data_repairer
        fm_data_sender.data_store = data_store
        fm_data_sender.fm_client_app = fm_client
        reaction_log_sender.fm_client_app = fm_client
        get_fm_data.data_store = data_store
        amber_price_data_manager.data_store = data_store
        octopus_price_data_manager.data_store = data_store
        get_fm_data.v2g_main_app = main_app
        get_fm_data.fm_client_app = fm_client
        amber_price_data_manager.fm_client_app = fm_client
        amber_price_data_manager.v2g_main_app = main_app
        amber_price_data_manager.get_fm_data_module = get_fm_data
        octopus_price_data_manager.fm_client_app = fm_client
        octopus_price_data_manager.get_fm_data_module = get_fm_data
        reference_price_manager.data_store = data_store

        start_module = datetime.now()
        await v2g_globals.initialize()
        self._log_init_time("v2g_globals.initialize()", start_module)

        start_module = datetime.now()
        await main_app.initialize()
        self._log_init_time("main_app.initialize()", start_module)

        start_module = datetime.now()
        await notifier.initialize()
        self._log_init_time("notifier.initialize()", start_module)

        await pause_at_reconnect.initialize()

        start_module = datetime.now()
        try:
            await data_store.initialise()
        except Exception as e:
            self.log(
                f"Database initialisation failed: {e}. "
                "Data features are disabled for this session.",
                level="WARNING",
            )
            await self.call_service(
                "persistent_notification/create",
                title="V2G Liberty: data unavailable",
                message=(
                    "V2G Liberty could not access its stored data. "
                    "The app is running, but charging history and statistics "
                    "are temporarily unavailable.\n\n"
                    "**What to do:**\n"
                    "1. Open the V2G Liberty **Data** page\n"
                    "2. Click the \u2261 menu (top right)\n"
                    "3. Select **Reset history** \u2192 **Full database reset**\n\n"
                    "This will rebuild the data store and re-import "
                    "your charging history from FlexMeasures."
                ),
                notification_id="data_store_init_error",
            )
        self._log_init_time("data_store.initialise()", start_module)

        # Register the API event listener BEFORE kicking off the data repairer.
        # The repairer can take minutes on large/dirty databases, and previously
        # blocked the rest of init — including the api_server listener — causing
        # the data card to time out. By registering the listener first the UI
        # stays responsive (showing whatever is already in the DB) while repair
        # runs in the background.
        start_module = datetime.now()
        await api_server.initialise()
        self._log_init_time("api_server.initialise()", start_module)

        # Run the startup data repair in the background so it never blocks
        # the rest of init or the event loop.
        start_module = datetime.now()
        asyncio.create_task(data_repairer.initialise())
        self._log_init_time("data_repairer.initialise() scheduled", start_module)

        start_module = datetime.now()
        await amber_price_data_manager.initialize()
        self._log_init_time("amber_price_data_manager.initialize()", start_module)

        # Before kick_off_settings, which starts the charger: the driver
        # reports the charger's power only when it changes, the first time
        # during its first poll, and a listener registered later misses it.
        await reaction_engine.initialize()
        await reaction_log_sender.initialize()

        start_module = datetime.now()
        await v2g_globals.kick_off_settings()
        self._log_init_time("v2g_globals.kick_off_settings()", start_module)

        # Naive charging simulator must init after kick_off_settings so that
        # constants (CHARGER_MAX_CHARGE_POWER, CAR_MAX_CAPACITY_IN_KWH etc.)
        # have their runtime values instead of defaults.
        await naive_charging_simulator.initialise()

        start_module = datetime.now()
        await get_fm_data.initialize(
            use_vat_and_markup=v2g_globals.use_vat_and_markup,
            energy_price_vat=v2g_globals.energy_price_vat,
            markup_per_kwh=v2g_globals.energy_price_markup_per_kwh,
            feed_in_payment_per_kwh=v2g_globals.energy_price_feed_in_payment_per_kwh,
        )
        self._log_init_time("get_fm_data.initialize()", start_module)

        # DataMonitor and FMDataSender must be initialised before
        # kick_off_v2g_liberty, because set_active() emits the initial
        # soc_change event that DataMonitor needs to catch.
        # Before the data monitor, whose grid listeners feed it samples; after
        # kick_off_settings, so it reads the real grid and charger constants.
        await fuse_guard.initialize()

        start_module = datetime.now()
        await data_monitor.initialize()
        self._log_init_time("data_monitor()", start_module)

        start_module = datetime.now()
        await fm_data_sender.initialize()
        self._log_init_time("fm_data_sender()", start_module)

        await reference_price_manager.initialise()

        # Not awaited here: the kick-off's first schedule request waits for
        # FlexMeasures, about half a minute and with long-running jobs much
        # longer. While initialize() runs, AppDaemon discards this app's timers
        # and events, so short timers were lost and the settings cards got no
        # answer. Everything the kick-off needs is initialised above.
        # Keep this the last thing initialize() awaits: the kick-off stamps
        # sensor.last_reboot_at, on which the settings cards ask for their
        # settings again. Anything awaited after it lets that stamp land while
        # the cards' requests are still discarded, and they wait in vain.
        await self.create_task(self._kick_off(main_app))

        self._log_init_time("V2GLibertyApp (total)", start_app, True)

    async def _kick_off(self, main_app: V2Gliberty):
        """The kick-off, as a task of its own. An error raised inside
        initialize() reached AppDaemon's log; in a task it would vanish, so it
        is logged here.

        The versions go to the log first: the kick-off waits for its first
        schedule, which with a slow FlexMeasures takes minutes or longer. They
        go to FlexMeasures after the kick-off, failed or not: by then the
        Mains Connection asset they belong on is usually provisioned."""
        try:
            versions = await main_app.log_versions()
        except Exception:  # pylint: disable=broad-exception-caught
            # Logging the versions must never keep the kick-off from running.
            self.log(
                f"Logging the versions failed:\n{traceback.format_exc()}",
                level="ERROR",
            )
            versions = ("unknown", "unknown")
        start = datetime.now()
        try:
            await main_app.kick_off_v2g_liberty(v2g_args="initialise")
        except Exception:  # pylint: disable=broad-exception-caught
            self.log(f"Kick-off failed:\n{traceback.format_exc()}", level="ERROR")
        else:
            self._log_init_time(
                "main_app.kick_off_v2g_liberty() (in background)", start
            )
        await main_app.write_versions_to_fm(*versions)

    def _log_init_time(self, name: str, start: datetime, forced: bool = False):
        now = datetime.now()
        delta = now - start
        if forced or delta.total_seconds() >= 1.0:
            minutes, seconds = divmod(delta.seconds, 60)
            milliseconds = delta.microseconds // 1000
            time_diff = f"{minutes:02d}:{seconds:02d}.{milliseconds:03d}"
            if forced:
                msg = "initialised in:"
            else:
                msg = "took longer than expected:"
            print(f"[{now.isoformat(sep=' ')}] {name} {msg} {time_diff}.")
