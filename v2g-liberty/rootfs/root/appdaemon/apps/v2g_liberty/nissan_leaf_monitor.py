"""Module to monitor Nissan Leaf for strange charging behaviour"""

from appdaemon.plugins.hass.hassapi import Hass

from . import constants as c
from .event_bus import EventBus
from .notifier_util import Notifier
from .log_wrapper import get_class_method_logger


class NissanLeafMonitor:
    """
    The Nissan Leaf (or to be specific, its BMS) skips values while (dis)charging: the state of
    charge (SoC) goes from 21% to 19%, even when the power is low or builds up slowly.
    If the skipped value is the lower limit for the schedules (c.CAR_MIN_SOC_IN_PERCENT), the
    software changes from a scheduled discharge to a boost charge. Then the limit is skipped again,
    from 19% to 21%. This cycle repeats every 15 minutes to an hour or so, until the schedule's
    optimum is no longer discharging to the lower limit.
    This is inefficient and possibly harmful for the battery.

    This module detects a skipped lower limit and warns the user, suggesting to set the limit
    1 percentage point higher or lower.
    """

    hass: Hass = None
    event_bus: EventBus = None
    notifier: Notifier = None

    PAUSE_AFTER_WARNING: int = 24 * 60 * 60  # seconds

    # The car left: the next old SoC can still be the one from before the trip.
    _was_disconnected: bool = False

    def __init__(self, hass: Hass, event_bus: EventBus, notifier: Notifier):
        self.hass = hass
        self.notifier = notifier
        self.event_bus = event_bus

        self.__log = get_class_method_logger(module_name="nissan_leaf_monitor")

        self.event_bus.add_event_listener(
            "is_car_connected", self._handle_car_connected
        )
        self._initialize()

        self.__log("Completed __init__ NissanLeafMonitor")

    def _initialize(self):
        self.event_bus.add_event_listener("soc_change", self._handle_soc_change)
        self.__log("Completed initialize")

    async def _resume(self, kwargs: dict):
        """Timer callback, AppDaemon passes the kwargs: listen again after the pause."""
        self._initialize()

    async def _handle_car_connected(self, is_car_connected: bool):
        if not is_car_connected:
            self._was_disconnected = True

    async def _handle_soc_change(self, new_soc: int, old_soc: int):
        """Handle changes in the car's state of charge (SoC).
        Assumption:
        soc values are numbers from 1 to 100, but can be "unknow" or None
        """

        if not isinstance(new_soc, (int, float)) or not isinstance(
            old_soc, (int, float)
        ):
            self.__log(
                f"Aborting: new_soc '{new_soc}' and/or old_soc '{old_soc}' not an int."
            )
            return

        if self._was_disconnected:
            # Not decided on is_car_connected=True: that can come before or after the new SoC.
            self._was_disconnected = False
            return

        if (new_soc < c.CAR_MIN_SOC_IN_PERCENT < old_soc) or (
            old_soc < c.CAR_MIN_SOC_IN_PERCENT < new_soc
        ):
            self.__log(
                f"SoC change jump: old_soc '{old_soc}', new_soc '{new_soc}', "
                f"skipped c.CAR_MIN_SOC_IN_PERCENT '{c.CAR_MIN_SOC_IN_PERCENT}'. "
                f"Warning user and not checking for the next 24h.",
                level="WARNING",
            )

            # As the skip-problem is specific to the Nissan Leaf it's message content (incl. a
            # solution) is documented here in this module and not in the general module V2G Liberty.
            message = (
                f"The Nissan Leaf faulted, skipping the state-of-charge "
                f"{c.CAR_MIN_SOC_IN_PERCENT}%. This often leads to toggled charging. "
                f"A possible solution is to change the setting for 'schedule lower limit' "
                f"to 1%-point higher or lower."
            )
            # Stop listening (and possibly repeating the message) for a day. Before the first await,
            # so that a next jump does not warn again.
            self.event_bus.remove_event_listener("soc_change", self._handle_soc_change)
            try:
                await self.notifier.notify_user(
                    message=message, tag="soc_skipped", ttl=self.PAUSE_AFTER_WARNING
                )
                await self.hass.run_in(self._resume, self.PAUSE_AFTER_WARNING)
            except Exception as e:
                self.__log(
                    f"Problem soc_skipped_warning event. Exception: {e}.",
                    level="WARNING",
                )
                self._initialize()
