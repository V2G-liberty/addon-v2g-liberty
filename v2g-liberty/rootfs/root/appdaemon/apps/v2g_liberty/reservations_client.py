"""Module to read and process calander data for reservations"""

import asyncio
import datetime as dt
import functools
import re

import caldav
import requests
from appdaemon.plugins.hass.hassapi import Hass
from pyee.asyncio import AsyncIOEventEmitter

from . import constants as c
from .event_bus import EventBus
from .log_wrapper import get_class_method_logger
from .timer_utils import cancel_timer_silent, set_recurring_timer
from .v2g_globals import get_local_now

# What the first read of a calendar integration gives when Home Assistant
# refused it in a way that asking too early explains; see FIRST_POLL_ATTEMPTS.
_ASKED_TOO_EARLY = object()
CALENDAR_NOT_READ = "Could not read the calendar"
# The user info of a URL (https://user:password@host/dav): everything from
# "://" up to the last "@" before the path, so a password with an "@" in it
# goes as a whole.
_URL_USER_INFO = re.compile(r"(?<=://)[^/\s]*@")


def _event_end(component):
    """The end of a calendar item, as a date or datetime.

    DTEND is optional in iCalendar (RFC 5545, 3.6.1): without it an item
    lasts its DURATION; with only a start date it lasts that one day; a start
    time alone is a moment, which the minimum duration then stretches."""
    if component.get("dtend") is not None:
        return component["dtend"].dt
    start = component["dtstart"].dt
    if component.get("duration") is not None:
        return start + component["duration"].dt
    if isinstance(start, dt.datetime):
        return start
    return start + dt.timedelta(days=1)


def _without_credentials(text) -> str:
    """The text with the user info of any URL in it replaced by ***.

    Logs are shared for support. A user may type the URL with the username
    and password in it, and an error message may repeat the URL."""
    return _URL_USER_INFO.sub("***@", str(text))


class ReservationsClient(AsyncIOEventEmitter):
    """Class to read and process calander data for reservations"""

    cal_client: caldav.DAVClient
    principal: object
    car_reservation_calendar: object
    v2g_events: list[dict[str, any]] = []
    # To prevent problems with scheduling, showing in UI and with notifications
    MIN_EVENT_DURATION_IN_MINUTES: int = 30

    # Stores the user reply to a notification "Car still connected during calendar item:
    # keep / dismiss?", it cannot be stored in the remote calendar item.
    # When getting remote calendar items the dismissed status is added from this "local store".
    # Hash_id with True/False
    # Items are removed if v2g_events do not contain and event with this hash_id anymore.
    events_dismissed_statuses: dict = {}

    poll_timer_id: str = ""
    POLLING_INTERVAL_SECONDS: int = 300
    # The first poll is done directly, awaited, while the app initialises: not
    # on a timer. AppDaemon discards every timer callback that fires while an
    # app's initialize() is still running, and ours runs for close to a minute
    # (the kick-off awaits a FlexMeasures schedule), so a timer set here for
    # "shortly after start-up" never ran and the calendar was first read a
    # whole interval later. Done directly, the reservations are known before
    # the kick-off asks for its first schedule.
    # Right after AppDaemon starts, its copy of Home Assistant's service list
    # can still be empty. It then sends calendar.get_events without
    # return_response, and Home Assistant refuses the call with a
    # service_validation_error. A few seconds later the list is there, so a
    # first read that is refused that way is tried again a few times before
    # the kick-off goes ahead without it. The code is checked, not the text:
    # the text has changed before. A calendar that is refused for another
    # validation reason costs these few seconds too. Any other failure is
    # not retried.
    FIRST_POLL_ATTEMPTS: int = 5
    FIRST_POLL_RETRY_SECONDS: float = 2.0
    # The retries above cover a few seconds, while AppDaemon refreshes its
    # copy of the service list only once a minute. A first read that still
    # fails is therefore tried again this soon after, by the polling timer,
    # instead of a whole interval later. The timer fires after initialize()
    # has ended, which takes about a minute.
    FIRST_POLL_FALLBACK_SECONDS: int = 90
    # Without a time-out a CalDAV server that stops answering blocks the
    # whole app: the calls are synchronous, on AppDaemon's event loop.
    CALDAV_TIMEOUT_SECONDS: int = 20
    calender_listener_id: str = ""
    event_bus: EventBus = None
    hass: Hass = None

    def __init__(self, hass: Hass, event_bus: EventBus):
        super().__init__()
        self.hass = hass
        self.event_bus = event_bus
        self.__log = get_class_method_logger(module_name="reservations_client")

        self.principal = None
        self.poll_timer_id = ""

        self.__log("Completed __init__ ReservationsClient")

    ######################################################################
    #                         PUBLIC FUNCTIONS                           #
    ######################################################################

    def test_caldav_connection(self, url, username, password):
        """Test caldav connection and return calendar names.
        Called from settings frontend dialog.

        Args:
            url (str): caldav host URL
            username (str): caldav host username
            password (str): caldav host password

        Returns:
            list: list of calendar names or caldav status
        """
        # Logs are shared for support, so the password stays out of them.
        self.__log(
            f"url={_without_credentials(url)!r}, {username=}, "
            f"password {'given' if password else 'empty'}."
        )
        try:
            with caldav.DAVClient(
                url=url,
                username=username,
                password=password,
                timeout=self.CALDAV_TIMEOUT_SECONDS,
            ) as client:
                calendar_names = []
                principal = client.principal()
                if principal is None:
                    self.__log("principal is None", level="WARNING")
                    return "Caldav error"
                else:
                    for calendar in principal.calendars():
                        calendar_names.append(calendar.name)
                self.__log(f"returning {calendar_names=}.")
                return calendar_names

        # TODO: turn the error returns into Exceptions
        except caldav.lib.error.PropfindError:
            self.__log("Wrong URL error", level="WARNING")
            return "Wrong URL or authorisation error"
        except caldav.lib.error.AuthorizationError:
            self.__log("Authorization error", level="WARNING")
            return "Authorization error"
        except requests.exceptions.ConnectionError:
            self.__log("Connection error", level="WARNING")
            return "Connection error"
        except Exception as e:
            self.__log(f"Unknown error: '{_without_credentials(e)}'.", level="WARNING")
            return "Unknown error"

    async def initialise_calendar(self):
        """Called by globals when:
        + constants have been loaded from config
        + constants have changed from UI.

        Returns:
            string: Connection status
        """

        self.__log("Initialise ReservationsClient")
        # Cancel the lister that could be active because the previous setting
        # for c.CAR_CALENDAR_SOURCE was "localIntegration".
        # If source is "remoteCaldav" no listener is used as the calendar gets polled.
        # If source is "localIntegration" the current listener should be removed to make
        # place for the new one.
        if self.calender_listener_id != "":
            await self.hass.cancel_listen_state(self.calender_listener_id)
            self.calender_listener_id = ""
        # The poll of the previous source goes as well. Left running, it kept
        # reading the old calendar when the new one failed before it set its
        # own timer, and reported "Successfully connected" over that failure.
        await cancel_timer_silent(self.hass, self.poll_timer_id)
        self.poll_timer_id = ""

        # To force a "change" even if the local/remote calendar is empty.
        # If changing from one calendar source type to another this needs to be cleared.
        self.v2g_events.clear()
        self.v2g_events = [{"state": "un-initiated"}]

        if c.CAR_CALENDAR_SOURCE == "remoteCaldav":
            self.__log("remoteCaldav")
            # A configuration has been made earlier, so it is expected the calendar can be
            # initialised and activated.
            if (
                c.CALENDAR_ACCOUNT_INIT_URL == ""
                or c.CALENDAR_ACCOUNT_USERNAME == ""
                or c.CALENDAR_ACCOUNT_PASSWORD == ""
            ):
                await self.__set_caldav_connection_status(
                    connected=False, error_message="Incomplete caldav configuration"
                )
                return "Incomplete caldav configuration"

            self.cal_client = caldav.DAVClient(
                url=c.CALENDAR_ACCOUNT_INIT_URL,
                username=c.CALENDAR_ACCOUNT_USERNAME,
                password=c.CALENDAR_ACCOUNT_PASSWORD,
                timeout=self.CALDAV_TIMEOUT_SECONDS,
            )
            try:
                self.principal = self.cal_client.principal()
            except caldav.lib.error.PropfindError:
                self.__log("Wrong URL error")
                await self.__set_caldav_connection_status(
                    connected=False, error_message="Wrong URL or authorisation error"
                )
                return "Wrong URL or authorisation error"
            except caldav.lib.error.AuthorizationError:
                self.__log("Authorization error")
                await self.__set_caldav_connection_status(
                    connected=False, error_message="Authorization error"
                )
                return "Authorization error"
            except requests.exceptions.ConnectionError:
                self.__log("Connection error")
                await self.__set_caldav_connection_status(
                    connected=False, error_message="Connection error"
                )
                return "Connection error"
            except Exception as e:
                self.__log(f"Unknown error: '{_without_credentials(e)}'.")
                await self.__set_caldav_connection_status(
                    connected=False, error_message="Unknown error"
                )
                return "Unknown error"

            if self.principal is None:
                self.__log("No calendars found")
                await self.__set_caldav_connection_status(
                    connected=False, error_message="No calendars found"
                )
                return "No calendars found"

            if c.CAR_CALENDAR_NAME not in [
                None,
                "",
                "unknown",
                "Please choose an option",
            ]:
                # TODO: Here we should not be aware of "unknown", "Please choose an option",
                # fix in globals.
                self.__log(
                    f"selected calendar: {c.CAR_CALENDAR_NAME}, activating calendar"
                )
                await self.activate_selected_calendar()
            else:
                self.__log("No calendar selected")
            await self.__set_caldav_connection_status(connected=True)
            return "Successfully connected"

        elif c.CAR_CALENDAR_SOURCE == "localIntegration":
            self.__log(f"HA Integration, name: '{c.INTEGRATION_CALENDAR_ENTITY_NAME}'.")
            if c.INTEGRATION_CALENDAR_ENTITY_NAME not in [
                None,
                "",
                "unknown",
                "Please choose an option",
            ]:
                # TODO: Here we should not be aware of "unknown", "Please choose an option",
                # fix in globals.
                self.__log("setting listener")
                self.calender_listener_id = await self.hass.listen_state(
                    self.__handle_changed_event,
                    c.INTEGRATION_CALENDAR_ENTITY_NAME,
                    attribute="all",
                )
                # Unfortunately the listener only get called when the first coming (or current)
                # calendar item changes, not when other calendar items change. So we also set a
                # polling timer.
                self.poll_timer_id = await set_recurring_timer(
                    self.hass,
                    self.poll_timer_id,
                    self.__poll_calendar_integration,
                    start="now",
                    interval=self.POLLING_INTERVAL_SECONDS,
                )
                # The read sets the connection status, as the CalDAV read does.
                first_read = functools.partial(
                    self.__poll_calendar_integration, first_read=True
                )
                if await self.__first_poll(
                    first_read, self.__poll_calendar_integration
                ):
                    return "Successfully connected"
                return CALENDAR_NOT_READ
            self.__log("No calendar integrations found")
            await self.__set_caldav_connection_status(
                connected=False, error_message="No calendar integrations found"
            )
            return "No calendar integrations found"
        else:
            self.__log(
                f"Error, unknown calendar_source: '{c.CAR_CALENDAR_SOURCE}'.",
                level="WARNING",
            )

    async def __set_caldav_connection_status(
        self, connected: bool, error_message: str = ""
    ):
        """Helper to set connection status in HA entity"""
        if connected:
            state = "Successfully connected"
        else:
            if error_message != "":
                state = error_message
            else:
                state = "Error"

        # Force a changed trigger even if the state does not change
        keep_alive = {"keep_alive": get_local_now().strftime(c.DATE_TIME_FORMAT)}

        await self.hass.set_state(
            "sensor.calendar_account_connection_status",
            state=state,
            attributes=keep_alive,
        )

    async def activate_selected_calendar(self):
        """Start polling the selected caldav calendar"""
        self.__log("Called")
        if c.CAR_CALENDAR_NAME in [None, "", "unknown", "Please choose an option"]:
            self.__log("c.CAR_CALENDAR_NAME empty, not activating.", level="WARNING")
            # TODO: Check if this ever occurs, it is tested at initialisation already...
            # TODO: Create persistent notification
            return False
        try:
            self.car_reservation_calendar = self.principal.calendar(
                name=c.CAR_CALENDAR_NAME
            )
        except caldav.lib.error.NotFoundError:
            # There is an old calendar name stored which can't be found on (the new?) caldav remote?
            self.__log(f"{c.CAR_CALENDAR_NAME=}, not found on server, not activating.")
            c.CAR_CALENDAR_NAME = ""
            return False

        self.poll_timer_id = await set_recurring_timer(
            self.hass,
            self.poll_timer_id,
            self.__poll_dav_calendar,
            start="now",
            interval=self.POLLING_INTERVAL_SECONDS,
        )
        await self.__first_poll(self.__poll_dav_calendar, self.__poll_dav_calendar)
        self.__log(
            f"started polling_time {self.poll_timer_id} "
            f"every {self.POLLING_INTERVAL_SECONDS} sec."
        )
        self.__log("Completed")

    async def set_event_dismissed_status(self, event_hash_id: str, status: bool):
        """To be called from v2g_liberty main module when the user has reacted to the
        question in the notification."""
        if event_hash_id is None or event_hash_id == "":
            self.__log(f"no valid event_hash_id: '{event_hash_id}'.")
            return
        matching_event_found = False
        for event in self.v2g_events:
            if event["hash_id"] == event_hash_id:
                event["dismissed"] = status
                matching_event_found = True
                break
        if matching_event_found:
            self.events_dismissed_statuses[event_hash_id] = status
            self.__log(f"setting hash_id '{event_hash_id}' to {status}.")
        else:
            self.__log(
                f"no matching event found for '{event_hash_id}', changed/removed?"
            )
            return

        if status == True:
            await self.__set_events_in_main_app(v2g_args="dismissed calendar event")

    ######################################################################
    #                   PRIVATE (CALLBACK) FUNCTIONS                     #
    ######################################################################

    async def __handle_changed_event(
        self, entity=None, attribute=None, old=None, new=None, kwargs=None
    ):
        """Mainly here for logging
        It is expected that this method is called when the first upcoming calendar item changes
        """
        self.__log("Called from listener")
        await self.__poll_calendar_integration()

    async def __poll_calendar_integration(
        self,
        entity=None,
        attribute=None,
        old=None,
        new=None,
        kwargs=None,
        *,
        first_read: bool = False,
    ):
        """For the situation where a calendar integration is used (and not a remoteCaldav online
        calendar). It is expected that this method is called when:
         + the previous calendar item has passed (so there is a new first upcoming calendar item)
         + the first upcoming calendar item changes
         + Regularly by polling timer.
        Ideally the listener would trigger for any change in any future calendar item, then polling
        would not be necessary.
        """
        self.__log("Polling the calendar integration.")

        now = get_local_now()
        start = now.isoformat()
        end = (now + dt.timedelta(days=7)).isoformat()
        try:
            local_events = await self.hass.call_service(
                "calendar/get_events",
                entity_id=c.INTEGRATION_CALENDAR_ENTITY_NAME,
                start_date_time=start,
                end_date_time=end,
            )
        except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            # AppDaemon raises when it does not know the calendar domain, as
            # when Home Assistant's only calendar integration failed to load.
            self.__log(
                f"Could not read the calendar: {type(e).__name__}: "
                f"{_without_credentials(e)}",
                level="WARNING",
            )
            await self.__set_caldav_connection_status(
                connected=False, error_message=CALENDAR_NOT_READ
            )
            return False
        if first_read and self.__refused_as_invalid(local_events):
            # No status yet: __first_poll asks again, and sets it if that
            # does not help.
            message = local_events["error"].get("message")
            self.__log(f"Calendar refused the first read: {message}", level="WARNING")
            return _ASKED_TOO_EARLY
        if local_events is None:
            self.__log("Could not retrieve events, aborting", level="WARNING")
            await self.__set_caldav_connection_status(
                connected=False, error_message=CALENDAR_NOT_READ
            )
            return False
        result = local_events.get("result", {})
        if "response" not in result:
            self.__log(
                f"Calendar answered without events data (keys: {sorted(result.keys())}).",
                level="WARNING",
            )
            await self.__set_caldav_connection_status(
                connected=False, error_message=CALENDAR_NOT_READ
            )
            return False
        # Peel off some unneeded layers
        local_events = (
            result.get("response", {})
            .get(c.INTEGRATION_CALENDAR_ENTITY_NAME, {})
            .get("events", [])
        )
        self.__log(f"Polled calendar: {len(local_events)} event(s).")
        tmp_v2g_events = []

        for local_event in local_events:
            # Create a v2g_liberty specific event based on the caldav event
            start, is_start_midnight = self.__parse_to_tz_dt(local_event["start"])
            end, is_end_midnight = self.__parse_to_tz_dt(local_event["end"])
            if start is None or end is None:
                self.__log(
                    f"{local_event=} misses start- or end-date, ignoring",
                    level="WARNING",
                )
                continue
            is_all_day = is_start_midnight and is_end_midnight
            summary = str(local_event.get("summary", ""))
            description = str(local_event.get("description", ""))
            v2g_event = self.__make_v2g_event(
                start=start,
                end=end,
                is_all_day=is_all_day,
                summary=summary,
                description=description,
            )
            tmp_v2g_events.append(v2g_event)
        await self.__set_caldav_connection_status(connected=True)
        await self.__process_v2g_events(tmp_v2g_events)
        return True

    @staticmethod
    def __refused_as_invalid(answer) -> bool:
        """Whether Home Assistant refused the call with a validation error,
        as it does when the call goes out without return_response."""
        if not isinstance(answer, dict):
            return False
        error = answer.get("error")
        return isinstance(error, dict) and error.get("code") == (
            "service_validation_error"
        )

    async def __first_poll(self, poll, timer_poll):
        """Read the calendar once, now, so the reservations are known before
        the kick-off asks for the first schedule. Awaited directly: a timer
        would not do here, as AppDaemon drops timers that fire while
        initialize() is still running. A read that was asked too early (see
        FIRST_POLL_ATTEMPTS) is asked again; any other outcome is final, and
        after that the polling timer (``timer_poll``) has it, the first time
        FIRST_POLL_FALLBACK_SECONDS later when this read failed.

        Nothing raised here reaches the caller: the start-up of the whole
        app waits on this read, and a calendar must not be able to stop it.
        Returns whether the calendar was read."""
        outcome = await self.__first_poll_attempts(poll)
        if not outcome:
            self.poll_timer_id = await set_recurring_timer(
                self.hass,
                self.poll_timer_id,
                timer_poll,
                # A moment, not "now+90": AppDaemon 4.5.11 adds that offset
                # to the interval (first tick after 390 s), later versions
                # to now. A moment means the same in both.
                start=get_local_now()
                + dt.timedelta(seconds=self.FIRST_POLL_FALLBACK_SECONDS),
                interval=self.POLLING_INTERVAL_SECONDS,
            )
        return outcome

    async def __first_poll_attempts(self, poll):
        """The attempts of __first_poll. Returns whether the calendar was read."""
        attempts = self.FIRST_POLL_ATTEMPTS
        for attempt in range(1, attempts + 1):
            try:
                outcome = await poll()
            except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                self.__log(
                    f"Could not read the calendar: {type(e).__name__}: "
                    f"{_without_credentials(e)}",
                    level="WARNING",
                )
                await self.__set_caldav_connection_status(
                    connected=False, error_message=CALENDAR_NOT_READ
                )
                return False
            if outcome is not _ASKED_TOO_EARLY:
                # A read that failed has set its own status.
                return bool(outcome)
            if attempt < attempts:
                self.__log(
                    f"Calendar not read, trying again in "
                    f"{self.FIRST_POLL_RETRY_SECONDS:g} s "
                    f"(attempt {attempt} of {attempts})."
                )
                await asyncio.sleep(self.FIRST_POLL_RETRY_SECONDS)
        await self.__set_caldav_connection_status(
            connected=False, error_message=CALENDAR_NOT_READ
        )
        return False

    async def __poll_dav_calendar(self, kwargs=None):
        """Read the coming week from the CalDAV calendar. Returns whether
        it was read; an item that cannot be read is skipped."""
        # Get the items in from now to the next week from the calendar
        start = get_local_now()
        end = start + dt.timedelta(days=7)
        # It is a bit strange this is not async... for now we'll live with it.
        # TODO: Optimise by use of sync_tokens so that only the updated events get sent
        try:
            caldav_events = self.car_reservation_calendar.search(
                start=start,
                end=end,
                event=True,
                expand=True,
            )
        except Exception as e:
            self.__log(
                "Could not retrieve caldav items. "
                f"Exception: '{_without_credentials(e)}'.",
                level="WARNING",
            )
            await self.__set_caldav_connection_status(connected=False)
            return False
        remote_v2g_events = []
        for position, caldav_event in enumerate(caldav_events):
            try:
                cdi = caldav_event.icalendar_component
                # Create a v2g_liberty specific event based on the caldav event
                start, is_start_midnight = self.__parse_to_tz_dt(cdi["dtstart"].dt)
                end, is_end_midnight = self.__parse_to_tz_dt(_event_end(cdi))
            except Exception as e:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                # One unreadable item must not cost the others, nor the read.
                self.__log(
                    f"Calendar item {position} could not be read, ignoring it: "
                    f"{type(e).__name__}: {_without_credentials(e)}",
                    level="WARNING",
                )
                continue
            if start is None or end is None:
                self.__log(
                    f"Calendar item {position} misses a start or end, ignoring it.",
                    level="WARNING",
                )
                continue
            is_all_day = is_start_midnight and is_end_midnight
            summary = str(cdi.get("summary", ""))
            description = str(cdi.get("description", ""))
            v2g_event = self.__make_v2g_event(
                start=start,
                end=end,
                is_all_day=is_all_day,
                summary=summary,
                description=description,
            )
            remote_v2g_events.append(v2g_event)

        await self.__set_caldav_connection_status(connected=True)
        await self.__process_v2g_events(remote_v2g_events)
        return True

    def __make_v2g_event(
        self, start: dt, end: dt, is_all_day: bool, summary: str, description: str
    ):
        """
        Make a standard v2g_event, including target soc, hash_id, and dismissed status.
        :param start: start datetime
        :param end: end datetime
        :param is_all_day:
        :param summary:
        :param description:
        :return: v2g_event
        """
        if is_all_day and end > start:
            # Practical solution, normally the end is 00:00 the next day.
            # By subtracting a minute the date is today and time becomes 23:59 in the UI.
            # A moment at midnight (end equal to start) is no whole day: it
            # would end before it starts, so it gets the minimum duration.
            end = end + dt.timedelta(minutes=-1)
        elif (end - start).total_seconds() < self.MIN_EVENT_DURATION_IN_MINUTES * 60:
            end = start + dt.timedelta(minutes=self.MIN_EVENT_DURATION_IN_MINUTES)
            description += " Duration extended to minimum of 30 minutes."
            self.__log(
                "Duration of event '{summary}' too short, "
                "extended the end datetime to reach a minimum duration of 30 min."
            )
        v2g_event = {
            "start": start,
            "end": end,
            "summary": summary,
            "description": description,
        }
        # These next 3 actions on the v2g_event must always be in this order
        # The soc should be taken into account for the hash.
        # The dismissed status can only be set if the hash has been added.
        v2g_event = self.__add_target_soc(v2g_event)
        v2g_event = add_hash_id(v2g_event)
        v2g_event = self.__add_dismissed_status(v2g_event)
        return v2g_event

    def __parse_to_tz_dt(self, any_date_type: any):
        """
        Utility method to robustly convert a string into a dt.datetime object
        String may contain only date info, then time will be set to 00:00:00
        :param any_date_type: date or string
        :return: dt.datetime object with the right timezone.
        """

        if isinstance(any_date_type, str):
            if len(any_date_type) <= 10:
                # Assume this is only a date without timezone info.
                # This happens for all_day events in local calendar.
                any_date_type = dt.datetime.strptime(any_date_type, "%Y-%m-%d")
                any_date_type = any_date_type.replace(tzinfo=c.TZ)
            else:
                try:
                    any_date_type = dt.datetime.fromisoformat(any_date_type)
                except Exception as ex:
                    self.__log(
                        f"Exception: {ex} while trying to parse string:"
                        f" {any_date_type}, returning None.",
                        level="WARNING",
                    )
                    return None, None

        elif isinstance(any_date_type, dt.date):
            if isinstance(any_date_type, dt.datetime):
                any_date_type = any_date_type.astimezone(c.TZ)
            else:
                # No time in date, but for localize we need this.
                # Assume 00:00:00 and local timezone
                tm = dt.time(0, 0, 0)
                any_date_type = dt.datetime.combine(any_date_type, tm, tzinfo=c.TZ)
        else:
            self.__log(
                f"Could not parse date {any_date_type}, returning None", level="WARNING"
            )
            return None, None

        is_midnight = False
        if (
            any_date_type.hour == 0
            and any_date_type.minute == 0
            and any_date_type.second == 0
        ):
            is_midnight = True
        return any_date_type, is_midnight

    async def __process_v2g_events(self, new_v2g_events):
        # Check if list has changed and if so send these to v2g_main module
        new_v2g_events = sorted(new_v2g_events, key=lambda d: d["start"])

        if self.v2g_events == new_v2g_events:
            # Nothing has changed...
            return False

        self.__log("changed v2g_events")
        self.v2g_events.clear()
        self.v2g_events = new_v2g_events
        await self.__set_events_in_main_app(v2g_args="changed v2g_events")
        self.__clean_up_events_dismissed_statuses()
        return True

    async def __set_events_in_main_app(self, v2g_args: str = ""):
        # Send copies. The listeners then get events of their own: what they
        # change in them cannot make the next poll's comparison see a change
        # that is not in the calendar.
        v2g_events = [dict(v2g_event) for v2g_event in self.v2g_events]
        try:
            self.emit("calendar_change", v2g_events=v2g_events, v2g_args=v2g_args)
            await self.wait_for_complete()
        except Exception as e:
            self.__log(f"Problem calendar_change event. Exception: {e}.")

    def __add_target_soc(self, v2g_event: dict) -> dict:
        """Add a target SoC to a v2g_event dict based upon the summary and description.
        Prevent concatenation of possible None values

        Args:
            v2g_event (dict): v2g_event

        Returns:
            dict: v2g_event with target soc
        """
        text_to_search_in = " ".join(
            filter(None, [v2g_event["summary"], v2g_event["description"]])
        )

        target_soc_percent = search_for_soc_target("%", text_to_search_in)
        if target_soc_percent is None:
            km = search_for_soc_target("km", text_to_search_in)
            if km is not None:
                target_soc_percent = int(round(float(km / c.CAR_MAX_RANGE_IN_KM * 100)))
                self.__log(f"Target {km} km converted to {target_soc_percent}%.")

        if target_soc_percent is None:
            # Default % for calendar item with a target in summary or description
            # This used to be 100%, issueu #244 changed this.
            target_soc_percent = c.CAR_MAX_SOC_IN_PERCENT

        if target_soc_percent > c.CAR_MAX_CAPACITY_IN_PERCENT:
            target_soc_percent = c.CAR_MAX_CAPACITY_IN_PERCENT
            self.__log(
                f"{target_soc_percent=} lowered to meet {c.CAR_MAX_CAPACITY_IN_PERCENT=}"
            )
        elif target_soc_percent < c.CAR_MIN_SOC_IN_PERCENT:
            self.__log(
                f"{target_soc_percent=} raised to meet {c.CAR_MIN_SOC_IN_PERCENT=}"
            )
            target_soc_percent = c.CAR_MIN_SOC_IN_PERCENT

        v2g_event["target_soc_percent"] = target_soc_percent
        return v2g_event

    def __add_dismissed_status(self, v2g_event: dict) -> dict:
        # Adds the dismissed status to a v2g_event that has been fetched from remote.
        # For this the 'locally stored' status from self.events_dismissed_statuses is used.
        dismissed = None
        hid = v2g_event["hash_id"]
        for dismissed_event_hash_id in self.events_dismissed_statuses.keys():
            if dismissed_event_hash_id == hid:
                dismissed = self.events_dismissed_statuses[hid]
                break

        v2g_event["dismissed"] = dismissed
        return v2g_event

    def __clean_up_events_dismissed_statuses(self):
        """Check is any of the self.v2g_events is registered as dismissed (in
        self.events_dismissed_statuses).. Remove any hash_id's from self.events_dismissed_statuses
        that are not in self.v2g_events.
        To be called when new calendar items have come in.
        """
        if len(self.events_dismissed_statuses) == 0:
            # Nothing to clean up
            return

        if len(self.v2g_events) == 0:
            self.events_dismissed_statuses.clear()
            return

        # list creates a copy of the events_dismissed_statuses.keys.
        # This makes the pop on the original possible.
        for dismissed_event_hash_id in list(self.events_dismissed_statuses.keys()):
            hash_id_in_v2g_events = False
            for v2g_event in self.v2g_events:
                if dismissed_event_hash_id == v2g_event["hash_id"]:
                    hash_id_in_v2g_events = True
                    break

            if not hash_id_in_v2g_events:
                # The hash_id in self.events_dismissed_statuses is not current anymore.
                self.events_dismissed_statuses.pop(dismissed_event_hash_id)

    ######################################################################
    #                TEST FUNCTIONS (SHOULD BE REMOVED)                  #
    ######################################################################

    def get_constant_range_in_km(self):
        """
        TODO: The ReservationsClient should not have a method to get_constant_range_in_km
              but it is the only way i could get the test_reservations_client.py to work.
        """
        return c.CAR_MAX_RANGE_IN_KM

    def set_constant_range_in_km(self, range_in_km: int):
        """
        TODO: The ReservationsClient should not have a method to set_constant_range_in_km
              but it is the only way i could get the test_reservations_client.py to work.
        """
        c.CAR_MAX_RANGE_IN_KM = range_in_km


######################################################################
#                    PRIVATE UTILITY FUNCTIONS                       #
######################################################################


def add_hash_id(v2g_event: dict):
    """Add a hash_id to a v2g_event
    The hash_id is used for keeping track of dismissed events
    Any changes to the event result in a different hash_id, including target_soc_
    """
    hash_id = hash(
        " ".join(
            filter(
                None,
                [
                    v2g_event["start"].isoformat(),
                    v2g_event["end"].isoformat(),
                    v2g_event["summary"],
                    v2g_event["description"],
                    str(v2g_event["target_soc_percent"]),
                ],
            )
        )
    )
    # As it is a key that will be sent in notifications a string is more convenient.
    v2g_event["hash_id"] = str(hash_id)
    return v2g_event


def search_for_soc_target(search_unit: str, string_to_search_in: str) -> int:
    """Search description for the first occurrence of some (integer) number of the search_unit.
    Forgives errors in incorrect capitalization of the unit and missing/double spaces.

    Parameters:
        search_unit (str): The unit to search for, typically %, km or kWh, found directly following
        the number string_to_search_in (str): The string in which the soc in searched.

    Returns:
        integer number or None if nothing is found
    """
    if string_to_search_in is None or search_unit is None:
        return None

    string_to_search_in = string_to_search_in.lower()

    pattern = re.compile(rf"(?P<quantity>\d+) *{search_unit.lower()}")
    match = pattern.search(string_to_search_in)
    if match:
        return int(float(match.group("quantity")))

    return None
