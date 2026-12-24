"""Module to manage the communication with the FlexMeasures platform"""

import asyncio
import csv
import json
import logging
import math
import os
import re
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from pyee.asyncio import AsyncIOEventEmitter
import isodate
from appdaemon.plugins.hass.hassapi import Hass
from . import constants as c
from .log_wrapper import get_class_method_logger
from .recourse.rules import InvalidReactionError, parse_reaction
from .event_bus import EventBus
from .v2g_globals import time_round, time_ceil, time_floor, get_local_now
from .nl_generic_price import (
    NET_METERING_END,
    consumption_price_segments,
    production_price_segments,
)
from .time_range_util import (
    consolidate_time_ranges,
    convert_dates_to_iso_format,
    add_unit_to_values,
)


def _fm_http_status(exception: Exception) -> int | None:
    """Extract the HTTP status code from a flexmeasures-client exception.

    The client raises errors in two shapes:
      - "Request failed with status code NNN"
      - "Error occurred while communicating with the API: NNN, message=..."
    Returns the status code as an int, or None when the exception carries no
    HTTP status at all (transport error, timeout, DNS failure).
    """
    match = re.search(r"status code (\d{3})|API:\s*(\d{3})", str(exception))
    if match is None:
        return None
    return int(match.group(1) or match.group(2))


def _is_connection_error(exception: Exception) -> bool:
    """Classify an exception as a connection/auth failure vs an operational
    rejection of one specific request.

    Returns True (the connection is down) for:
      - no HTTP status at all (transport/timeout/DNS),
      - a 5xx server error (FlexMeasures itself is failing),
      - a 401 (token invalid, so the whole connection is unusable).
    Returns False (the connection is up, only this request was refused) for
    other 4xx such as 403/404/422: FlexMeasures is reachable but rejects this
    specific action.
    """
    status = _fm_http_status(exception)
    if status is None:
        return True
    if status >= 500:
        return True
    if status == 401:
        return True
    return False


# The reaction opt-in of the FlexMeasures contract: the trigger carries
# ``react: true`` and the charger's operation modes, and the inflexible
# sensors whose forecasts make each slot's reference. With the house in the
# request the plan uses the car for the house's own consumption, which after
# the end of net metering is worth far more than feeding in. Sent to every
# server of REACTION_MIN_SERVER_VERSION or newer. An older server refuses
# the fields as unknown, so it gets the request without them, as does a
# server whose version could not be read.
REACTION_MIN_SERVER_VERSION = "1.2.0"
# A test facility to switch the opt-in off, for comparing plans with and
# without it. Nothing for a user to set; a release does not ship the file.
# It is looked for in the add-on's own config folder first (/config here,
# /addon_configs/<slug>/ on the host, reachable without docker) and then in
# /data (the development container's bind mount).
TEST_REACTION_OFF_FILES = ("/config/fm_reaction_off", "/data/fm_reaction_off")
# The charger's minimum power in its operation modes: the contract's value;
# the Quasar's floor is 6 A, about 1380 W.
REACTION_MIN_POWER_W = 1400
# For the site capacity: the connection's phases times its amperes per phase
# at this voltage, as Seita proposed.
NOMINAL_VOLTAGE_V = 230


def _test_file(candidates) -> Path | None:
    """The first of the candidate paths that exists, or None."""
    for candidate in candidates:
        path = Path(candidate)
        if path.exists():
            return path
    return None


# Whether the server of the last connection takes the opt-in. False until a
# connection has read the server's version, so a request made before that
# is today's request.
_server_takes_reaction = False
# When the server last refused a request with the opt-in and took it
# without. The opt-in then stays off for REACTION_RETRY_AFTER_REFUSAL, not
# until the next connection: the version is only read again at a restart or
# when the user saves the FlexMeasures settings, often weeks away, and a
# refusal may pass (a deploy on the server) or be a misreading.
_reaction_refused_at: datetime | None = None
REACTION_RETRY_AFTER_REFUSAL = timedelta(hours=1)


def _set_server_takes_reaction(value: bool) -> None:
    """From the server's version, read at connecting; a fresh start for the
    opt-in, so it also forgets an earlier refusal."""
    global _server_takes_reaction, _reaction_refused_at  # pylint: disable=global-statement
    _server_takes_reaction = value
    _reaction_refused_at = None


def _set_reaction_refused_at(moment: datetime | None) -> None:
    global _reaction_refused_at  # pylint: disable=global-statement
    _reaction_refused_at = moment


def _reaction_refusal_in_force() -> bool:
    """Whether a refusal of the opt-in is less than
    REACTION_RETRY_AFTER_REFUSAL ago."""
    return (
        _reaction_refused_at is not None
        and get_local_now() - _reaction_refused_at < REACTION_RETRY_AFTER_REFUSAL
    )


def reaction_opt_in_on() -> bool:
    """Whether the schedule trigger carries the reaction opt-in: when the
    server takes it, it has not refused it within the last hour, and no test
    file switches it off."""
    return (
        _server_takes_reaction
        and not _reaction_refusal_in_force()
        and _test_file(TEST_REACTION_OFF_FILES) is None
    )


class _WithoutUploadErrors(logging.Filter):
    """flexmeasures-client logs an ERROR of its own for every failed file
    upload and then raises; against an answer that is not JSON, such as a
    proxy's error page, it logs a second one first. Only the reaction log
    uploads files, and it classifies and limits its own failure messages
    (post_reaction_data), so these lines are dropped: during an outage they
    would come every hour, and an error page can make them long."""

    _PREFIXES = ("Error uploading file", "Error parsing response")

    def filter(self, record: logging.LogRecord) -> bool:
        return not str(record.msg).startswith(self._PREFIXES)


logging.getLogger("flexmeasures_client.client").addFilter(_WithoutUploadErrors())

_STATUS_CODE = re.compile(r"status code (\d{3})")
# The answers of a server that will not take the request as it is.
_REFUSAL_STATUSES = {"400", "422"}


def _refused_by_the_server(error: Exception) -> bool:
    """Whether the server refused the request itself, as it does with HTTP
    422 for a field it does not take.

    The client raises a ValueError for every 4xx or 5xx answer that carries
    a message, and the call it makes covers more than the trigger: the job
    lookup and fetching the schedule too. So a ValueError counts only when
    the status it names is 400 or 422. Any other status says nothing about
    the fields: a 5xx is the server's own trouble, a 401 or 403 is about
    logging in, a 404, 409 or 429 about something else again. An answer
    whose body is a list of errors names no status; it still counts, as a
    refusal of the fields may come that way. A body that is not JSON (a
    JSONDecodeError is a ValueError) does not count. A misreading costs at
    most an hour without the opt-in, see REACTION_RETRY_AFTER_REFUSAL."""
    if not isinstance(error, ValueError) or isinstance(error, json.JSONDecodeError):
        return False
    status = _STATUS_CODE.search(str(error))
    return status is None or status.group(1) in _REFUSAL_STATUSES


def reaction_opt_in_fields() -> dict:
    """The flex-model fields of the reaction opt-in while it is on:
    ``react`` and the operation modes, a production range and a consumption
    range from the minimum power to the charger's maximum with idle between
    them. Empty otherwise."""
    if not reaction_opt_in_on():
        return {}
    discharge_max = c.CHARGER_MAX_DISCHARGE_POWER
    charge_max = c.CHARGER_MAX_CHARGE_POWER
    # A user may limit the charger to 1380 W, below the minimum: then the
    # range is that one power, as idle's is, never a minimum above its
    # maximum.
    discharge_min = min(REACTION_MIN_POWER_W, discharge_max)
    charge_min = min(REACTION_MIN_POWER_W, charge_max)
    return {
        "react": True,
        "operation-modes": [
            {"production-range": [f"{discharge_min} W", f"{discharge_max} W"]},
            {"consumption-range": ["0 W", "0 W"]},
            {"consumption-range": [f"{charge_min} W", f"{charge_max} W"]},
        ],
    }


def reaction_opt_in_context() -> dict:
    """The flex-context fields of the reaction opt-in while it is on: the
    inflexible sensors. FlexMeasures sums their forecasts
    into each slot's ``reference``, the uncontrolled power the plan is
    balanced against; without them the reference is 0. Each sensor goes
    under the field that matches the sign it is stored with: the house's
    Residential Load per phase (consumption positive) under
    ``inflexible-consumption``, each solar panel's power (production
    positive) under ``inflexible-production``. Empty while it is off.

    Only with the house: until the grid connection is provisioned, which
    after a start completes just after the first schedule request, the
    Residential Load sensors are unknown, and the panels alone would make a
    reference of the sun without the house. Then nothing is sent, and the
    reference stays 0 until the next request.

    The plan may change with them: the scheduler then plans the site as a
    whole, house and solar included, so with unequal consumption and
    production prices it plans the car around the forecast surplus, and the
    aggregate it writes covers the whole site, not only the car. That is
    what the design asks (the reference is the uncontrolled power the plan
    is balanced against), but it means the opt-in changes the plan as well
    as the reference.

    With the house goes ``site-power-capacity``: the connection's phases
    times its amperes per phase at 230 V, 3 x 25 A making "17250 W". Without
    it the planner does not know the connection's limit at all. With
    ``relax-capacity-constraints`` it is a limit with a breach price.
    FlexMeasures plans the connection as a whole, so each phase stays the
    fuse guard's. Sent with the house because the grid connection is then
    provisioned, so its phases and amperes are the user's, not the
    defaults."""
    if not reaction_opt_in_on():
        return {}
    consumption = [
        {"sensor": sensor_id}
        for _, sensor_id in sorted(c.FM_RESIDENTIAL_LOAD_SENSOR_IDS.items())
        if sensor_id
    ]
    production = [
        {"sensor": panel["fm_sensor_id"]}
        for panel in c.SOLAR_PANELS
        if panel.get("fm_sensor_id")
    ]
    if not consumption:
        return {}
    context = {"inflexible-consumption": consumption}
    if production:
        context["inflexible-production"] = production
    phases, amperes = c.GRID_PHASES, c.GRID_CAPACITY_PER_PHASE
    # A value FlexMeasures cannot read would refuse the whole request. The
    # same checks as when the grid connection is saved, so that what is
    # stored is also sent.
    if (
        phases in (1, 3)
        and not isinstance(phases, bool)
        and isinstance(amperes, (int, float))
        and amperes > 0
    ):
        watts = round(phases * amperes * NOMINAL_VOLTAGE_V)
        context["site-power-capacity"] = f"{watts} W"
    return context


class FMClient(AsyncIOEventEmitter):
    """This class manages the communication with the FlexMeasures platform, which delivers the
    charging schedules.

    Emits (via AsyncIOEventEmitter), handled in main_app:
    - "no_new_schedule": a schedule could not be retrieved
      (main_app.handle_no_new_schedule).
    - "fm_data_issue": FlexMeasures is reachable but refuses data for a
      specific sensor - an operational error, not a connection failure
      (main_app.handle_fm_data_issue). kwargs: active (bool), and when active
      also sensor_id (int) and detail (str). Raised from post_sensor_data.
    """

    event_bus: EventBus = None

    # Constants
    FM_SCHEDULE_DURATION: datetime
    FM_SCHEDULE_DURATION_STR: str
    # Attempts at trigger_and_get_schedule after the first one fails.
    SCHEDULE_MAX_RETRIES: int = 2

    # A slack for the constraint_relaxation_window in minutes
    WINDOW_SLACK_IN_MINUTES: int

    # FM Authentication token
    fm_token: str
    # Helper to prevent parallel calls to FM for getting a schedule. Up from the
    # start of a request until get_new_schedule returns — including while the
    # outcome is being reported — and cleared in a finally only, so neither an
    # exception nor a cancellation nor an early return can leave it standing or
    # drop it while a request is still in flight.
    fm_busy_getting_schedule: bool = False
    # Set when a request was refused because one was in flight. The refused
    # call carried newer input (a reservation, a SoC step), so the schedule
    # that is on its way is already stale. main_app takes this flag after it
    # has processed that schedule and asks once more, with the current data.
    # A refused watchdog tick counts too, on purpose: a schedule that took
    # longer than the watchdog interval to arrive is older than that interval
    # when it lands, so the refresh it is owed follows at once.
    schedule_request_deferred: bool = False
    # When the request in flight started (or, between requests, when the last
    # schedule arrived). A request older than __schedule_request_budget() is
    # assumed lost, as a last resort.
    fm_date_time_last_schedule: datetime

    # Helper to see if FM connection/ping has too many errors
    connection_error_counter: int
    handle_for_repeater: str
    connection_ping_interval: int
    errored_connection_ping_interval: int
    hass: Hass = None

    # Should be FlexMeasuresClient but (early) import statement gives errors..
    client = None
    # ID of the user's *charger* asset in FlexMeasures, resolved at FM
    # client init by name (c.FM_ASSET_NAME). Kept as a single-asset
    # reference for backward compat. The full rename of c.FM_ASSET_NAME →
    # c.FM_CHARGER_ASSET_NAME is deferred because it touches the on-disk
    # settings + HA YAML.
    _charger_asset_id: int = None
    user_id: int | None = None
    _cached_account_id: int | None = None
    _cached_asset_types: dict[str, int] = None

    def __init__(self, hass: Hass, event_bus: EventBus):
        super().__init__()
        self.hass = hass
        # The inflexible sensors last logged: a request logs them when they
        # differ, so without the opt-in nothing is logged at all.
        self._logged_opt_in_context: dict = {}
        # The last prices read for the generic Dutch contract, as
        # (first slot, resolution, prices): a request whose reading fails
        # uses the part of them that still lies ahead.
        self._last_good_prices: tuple[datetime, timedelta, list] | None = None
        self.__log = get_class_method_logger(module_name="fm_client")

        self.event_bus = event_bus

        # Maybe add these to constants / settings?
        self.FM_SCHEDULE_DURATION_STR = "PT27H"
        self.FM_SCHEDULE_DURATION = isodate.parse_duration(
            self.FM_SCHEDULE_DURATION_STR
        )
        self.WINDOW_SLACK_IN_MINUTES = 60

        # Ping every half hour. If offline, a separate process will run to increase frequency.
        self.connection_error_counter = 0
        # self.run_every(self.ping_server, "now", 30 * 60)
        self.handle_for_repeater = ""

        # Sensor ids whose data posts are currently rejected by FlexMeasures
        # with an operational error (e.g. 403). Used to raise/clear a single
        # persistent "fm_data_issue" warning without touching the connection
        # status. See post_sensor_data / _clear_data_issue.
        self._sensors_with_data_issue: set[int] = set()

    async def test_fm_connection(self, host_url, username, password):
        """Test if we can connect with given FlexMeasures host and port.
        Used from UI dialog flow.

        Args:
            host_url (str): FlexMeasures URL
            username (str): username (e-mail address)
            password (str): password

        Raises:
            ve: Value Error
            eve: Email Validation Error

        Returns:
            assets (list): list of asset names
        """

        # TODO: Fix this
        from flexmeasures_client import FlexMeasuresClient
        from flexmeasures_client.exceptions import (
            EmailValidationError,
            EmptyPasswordError,
            WrongHostError,
        )

        host, ssl = get_host_and_ssl_from_url(host_url)
        self.__log(f"host: '{host}', ssl: '{ssl}'.")

        try:
            client = FlexMeasuresClient(
                host=host,
                email=username,
                password=password,
                ssl=ssl,
            )
        except ValueError as ve:
            # e.g. a port in the host that is not a number
            self.__log(f"CLIENT ERROR: {ve}.", level="WARNING")
            raise ve
        except (EmailValidationError, EmptyPasswordError, WrongHostError) as e:
            # A malformed email, an empty password, or a scheme still in the host.
            # None of these subclass ValueError.
            self.__log(f"CLIENT ERROR: {e}.", level="WARNING")
            raise e

        self.__log("successfully connect to flexmeasures")
        try:
            assets = await client.get_assets(parse_json_fields=True)
            await self.set_fm_connection_status(connected=True)
            return assets
        except Exception as e:
            self.__log(
                f"Could not get assets from fm_client. Exception: {e}.", level="WARNING"
            )
            await self.set_fm_connection_status(connected=False)
            raise e
        finally:
            await client.close()

    async def __read_reaction_support(self):
        """Read whether the server takes the reaction opt-in, from its
        version, and log what the schedule trigger will carry. A version
        that cannot be read counts as too old: the request without the
        opt-in is one every server takes."""
        try:
            takes = await self.client.server_version_at_least(
                REACTION_MIN_SERVER_VERSION
            )
        except Exception as e:  # pylint: disable=broad-exception-caught
            _set_server_takes_reaction(False)
            self.__log(
                f"Could not read the FlexMeasures version ({e!r}): the schedule "
                "trigger carries no react, operation modes or inflexible sensors.",
                level="WARNING",
            )
            return
        _set_server_takes_reaction(takes)
        version = self.client.server_version
        off_file = _test_file(TEST_REACTION_OFF_FILES)
        if not takes:
            self.__log(
                f"FlexMeasures {version} is older than {REACTION_MIN_SERVER_VERSION}: "
                "the schedule trigger carries no react, operation modes or "
                "inflexible sensors."
            )
        elif off_file is not None:
            self.__log(
                f"{off_file} present: the schedule trigger carries no react, "
                "operation modes or inflexible sensors."
            )
        else:
            self.__log(
                f"FlexMeasures {version}: the schedule trigger carries react, the "
                "charger's operation modes and the inflexible sensors."
            )

    async def initialise_and_test_fm_client(self) -> str:
        """Initialise at startup"""
        self.__log("called")
        # Unusual place for the import, but it has to be in an async method otherwise it errors out
        # with problems with the async loop.
        from flexmeasures_client import FlexMeasuresClient
        from flexmeasures_client.exceptions import (
            EmailValidationError,
            EmptyPasswordError,
            WrongHostError,
        )

        self.fm_token = ""
        self.fm_busy_getting_schedule = False
        self.fm_date_time_last_schedule = get_local_now()

        host, ssl = get_host_and_ssl_from_url(c.FM_BASE_URL)
        self.__log(f"host: '{host}', ssl: '{ssl}'.")

        if self.client is not None:
            await self.client.close()
            self.client = None

        try:
            self.client = FlexMeasuresClient(
                host=host,
                email=c.FM_ACCOUNT_USERNAME,
                password=c.FM_ACCOUNT_PASSWORD,
                ssl=ssl,
            )
        except ValueError as ve:
            # e.g. a port in the host that is not a number
            self.__log(f"CLIENT ERROR: {ve}.", level="WARNING")
            return ve
        except (EmailValidationError, EmptyPasswordError, WrongHostError) as e:
            # A malformed email, an empty password, or a scheme still in the host.
            # None of these subclass ValueError. Returned, not raised: this runs
            # inside kick_off_settings at start-up, and an exception there stops
            # the whole app from starting instead of reporting a settings error.
            self.__log(f"CLIENT ERROR: {e}.", level="WARNING")
            return e

        self.__log("successfully initialised flexmeasures client")

        try:
            self.__log("getting access token...")
            await self.client.get_access_token()
        except ValueError as ve:
            self.__log(f"V2G ERROR: {ve}")
            # ValueErrors:
            # User with email 'xxx' does not exist
            # User password does not match
            return ve
        except ConnectionError as ce:
            self.__log(f"CLIENT ERROR: {ce}")
            # CommunicationErrors:
            # Error occurred while communicating with the API
            # = for invalid URL and none-fm-url
            return "Communication error. Wrong URL?"

        if self.client.access_token is None:
            self.__log("access token is None", level="WARNING")
            return "Unknown error with FlexMeasures"
        self.__log("access token received, returning 'Successfully connected'.")
        await self.__read_reaction_support()

        # TODO: Anti-pattern — connection status is set here on success but callers are
        # responsible for setting it on failure. Ideally callers own the status update in
        # both success and failure cases, so this method only returns the result string.
        await self.set_fm_connection_status(connected=True)

        self._charger_asset_id = await self.__get_asset_id_by_name(c.FM_ASSET_NAME)
        if self._charger_asset_id is None:
            self.__log(
                f"Could not find asset '{c.FM_ASSET_NAME}' in FlexMeasures.",
                level="WARNING",
            )

        try:
            user = await self.client.get_user()
            self.user_id = user.get("id")
            self.__log(f"FM user id: {self.user_id}.")
        except Exception as e:
            self.__log(f"Could not retrieve FM user id: {e}.", level="WARNING")
            self.user_id = None

        return "Successfully connected"

    async def set_asset_attributes(self, attributes: dict, asset_id: int | None = None):
        """Write attributes to an FM asset, with retry mechanism.

        ``asset_id`` defaults to ``self._charger_asset_id`` (the charger asset),
        which preserves the original single-asset behaviour. Pass an
        explicit ``asset_id`` to target another asset (e.g. the Main
        Connection asset for V2G Liberty / HA version attributes).

        Read-modify-write: FlexMeasures *replaces* the whole ``attributes``
        object on a PATCH (confirmed against staging), so the current
        attributes are fetched and the new keys are merged in before writing.
        This prevents separate writers — e.g. grid phases/capacity
        provisioning vs. version attributes on the Mains Connection — from
        clobbering each other's keys.
        """
        if self.client is None:
            self.__log(
                "Client not initialised, cannot write attributes.", level="WARNING"
            )
            return
        target_id = asset_id if asset_id is not None else self._charger_asset_id
        if target_id is None:
            self.__log("Asset ID not known, cannot write attributes.", level="WARNING")
            return
        if not attributes:
            self.__log("No attributes to write, abort.", level="WARNING")
            return

        max_attempts = 5
        delay = 15
        for attempt in range(max_attempts):
            try:
                # Merge into the existing attributes: a PATCH replaces the
                # whole attributes object on the FM side.
                current = await self.client.get_asset(target_id, parse_json_fields=True)
                existing = current.get("attributes") or {}
                merged = {**existing, **attributes}
                await self.client.update_asset(target_id, {"attributes": merged})
                self.__log(f"Wrote attributes to FM asset id={target_id}: {attributes}")
                return
            except Exception as e:
                self.__log(
                    f"Write attributes failed "
                    f"(attempt {attempt + 1}/{max_attempts}): {e}",
                    level="WARNING",
                )
                if attempt < max_attempts - 1:
                    await asyncio.sleep(delay)

        self.__log(
            f"Failed to write attributes after {max_attempts} attempts, aborting.",
            level="WARNING",
        )

    # ── Generic asset/sensor provisioning ────────────────────────────────

    async def _get_account_id(self) -> int:
        """Get the FM account ID for the logged-in user. Cached after first call."""
        if self._cached_account_id is None:
            account = await self.client.get_account()
            self._cached_account_id = account["id"]
        return self._cached_account_id

    async def _get_generic_asset_type_id(self, type_name: str) -> int:
        """Get the FM generic_asset_type_id for the given type name.

        Raises ValueError if the type is not found.
        """
        if self._cached_asset_types is None:
            self._cached_asset_types = {}
        if type_name in self._cached_asset_types:
            return self._cached_asset_types[type_name]

        types = await self.client.get_asset_types()
        for t in types:
            self._cached_asset_types[t["name"]] = t["id"]

        if type_name not in self._cached_asset_types:
            raise ValueError(f"Unknown generic_asset_type: '{type_name}'")
        return self._cached_asset_types[type_name]

    async def ensure_asset(
        self,
        name: str,
        generic_asset_type: str,
        parent_asset_id: int | None = None,
        attributes: dict | None = None,
        asset_id: int | None = None,
    ) -> int:
        """Find asset by name, create if not exists, update attributes if exists.

        When ``asset_id`` is provided, that asset is updated by id instead of
        looked up by name — this preserves identity across renames (the
        existing FM asset gets the new name and attributes; no orphan is
        created). When omitted, the original behaviour applies: match by
        name → reuse, or create new.

        Returns the asset ID.
        """
        if self.client is None:
            raise RuntimeError("FM client not initialised")

        # Update-by-id path: rename / update an existing asset without doing a
        # name-based lookup. Used when the caller already knows the asset ID.
        if asset_id is not None:
            payload: dict = {"name": name}
            if attributes:
                payload["attributes"] = attributes
            await self.client.update_asset(asset_id, payload)
            self.__log(
                f"Updated asset id={asset_id} → name='{name}'"
                f"{f', attributes: {attributes}' if attributes else ''}"
            )
            return asset_id

        # Search existing assets
        existing = await self.client.get_assets(parse_json_fields=True)
        match = next((a for a in existing if a["name"] == name), None)

        if match:
            existing_id = match["id"]
            if attributes:
                # Merge into the existing attributes: a PATCH replaces the whole
                # attributes object on the FM side, so writing only the new keys
                # would wipe others (e.g. version attributes on Mains Connection).
                merged = {**(match.get("attributes") or {}), **attributes}
                await self.client.update_asset(existing_id, {"attributes": merged})
                self.__log(
                    f"Updated attributes for asset '{name}' (id={existing_id}): "
                    f"{attributes}"
                )
            else:
                self.__log(f"Found existing asset '{name}' (id={existing_id})")
            return existing_id

        # Create new asset
        type_id = await self._get_generic_asset_type_id(generic_asset_type)
        account_id = await self._get_account_id()

        # Re-use lat/lon from the existing charger asset
        latitude = 52.0
        longitude = 4.0
        if self._charger_asset_id is not None:
            try:
                charger_asset = await self.client.get_asset(self._charger_asset_id)
                latitude = charger_asset.get("latitude", latitude)
                longitude = charger_asset.get("longitude", longitude)
            except Exception:
                pass

        result = await self.client.add_asset(
            name=name,
            account_id=account_id,
            latitude=latitude,
            longitude=longitude,
            generic_asset_type_id=type_id,
            parent_asset_id=parent_asset_id,
            attributes=attributes,
        )
        asset_id = result["id"]
        self.__log(f"Created asset '{name}' (id={asset_id})")
        return asset_id

    async def mark_asset_deleted(self, asset_id: int, deleted_at_iso: str) -> None:
        """Mark an FM asset as locally deleted by V2G Liberty.

        Sets the ``v2g_liberty_deleted_at`` attribute to the given ISO
        timestamp so admins browsing FM can spot abandoned assets, and
        so future tooling can filter out non-active assets when
        rebuilding local state from FM. The asset and its sensors are
        left in place — clean-up is an admin action.

        Raises if FM is not connected; the caller is expected to use
        this best-effort (catch and log) so a local delete never blocks
        on FM availability.
        """
        if self.client is None:
            raise RuntimeError("FM client not initialised")
        await self.client.update_asset(
            asset_id,
            {"attributes": {"v2g_liberty_deleted_at": deleted_at_iso}},
        )
        self.__log(f"Marked asset id={asset_id} as locally deleted at {deleted_at_iso}")

    async def ensure_sensor(
        self,
        name: str,
        unit: str,
        asset_id: int,
        event_resolution: str = "PT5M",
        attributes: dict | None = None,
    ) -> int:
        """Find sensor by name within asset, create if not exists.

        Returns the sensor ID.
        """
        if self.client is None:
            raise RuntimeError("FM client not initialised")

        sensors = await self.client.get_sensors(asset_id=asset_id)
        match = next((s for s in sensors if s["name"] == name), None)

        if match:
            sensor_id = match["id"]
            if attributes:
                await self.client.update_sensor(sensor_id, {"attributes": attributes})
                self.__log(f"Updated attributes for sensor '{name}' (id={sensor_id})")
            else:
                self.__log(f"Found existing sensor '{name}' (id={sensor_id})")
            return sensor_id

        result = await self.client.add_sensor(
            name=name,
            event_resolution=event_resolution,
            unit=unit,
            generic_asset_id=asset_id,
            timezone=str(c.TZ),
            attributes=attributes,
        )
        sensor_id = result["id"]
        self.__log(f"Created sensor '{name}' (id={sensor_id}) on asset {asset_id}")
        return sensor_id

    # ── Existing helpers ───────────────────────────────────────────────

    async def __get_asset_id_by_name(self, asset_name: str):
        assets = await self.client.get_assets(parse_json_fields=True)
        for asset in assets:
            if asset["name"] == asset_name:
                return asset["id"]
        return None

    async def get_fm_sensors_by_asset_name(self, asset_name: str):
        if self.client is None:
            self.__log(
                "Abort getting sensors, client not initialised (yet).",
                level="WARNING",
            )
            return []
        assets = await self.client.get_assets(parse_json_fields=True)
        for asset in assets:
            if asset["name"] == asset_name:
                sensors = [sensor for sensor in asset["sensors"]]
                return sensors
        return []

    async def discover_power_source_id(
        self,
        sensor_id: int,
    ) -> int | None:
        """Discover the FM source_id for actual charger measurements.

        Uses the chart_data endpoint which returns per-entry source metadata,
        allowing us to distinguish scheduler beliefs (type="scheduler") from
        real charger measurements (type!="scheduler") in a single API call.

        Scans backwards week-by-week (up to 6 months) until data is found.
        Returns None if no measured source is found or the client is not
        initialised.
        """
        if self.client is None:
            self.__log(
                "Abort source_id discovery, client not initialised.", level="WARNING"
            )
            return None

        self.client.ensure_session()

        today = get_local_now().replace(hour=0, minute=0, second=0, microsecond=0)
        for weeks_back in range(1, 27):  # up to ~6 months
            week_start = today - timedelta(weeks=weeks_back)
            week_end = week_start + timedelta(days=7)

            url = self.client.build_url(
                f"sensor/{sensor_id}/chart_data", path="/api/dev/"
            )
            headers = await self.client.get_headers(include_auth=True)
            params = {
                "event_starts_after": week_start.isoformat(),
                "event_ends_before": week_end.isoformat(),
            }

            try:
                response = await self.client.session.get(
                    url, headers=headers, params=params, ssl=self.client.ssl
                )
                if response.status != 200:
                    self.__log(
                        f"Source discovery: chart_data returned status {response.status} "
                        f"for week {week_start.date()}, skipping."
                    )
                    continue
                body = await response.text()
                entries = json.loads(body)
            except Exception as e:
                self.__log(
                    f"Source discovery: error fetching chart_data for week "
                    f"{week_start.date()}: {e}"
                )
                continue

            if not isinstance(entries, list) or not entries:
                if entries:
                    self.__log(
                        f"Source discovery: unexpected response type "
                        f"({type(entries).__name__}) for week {week_start.date()}, "
                        f"skipping.",
                        level="WARNING",
                    )
                continue

            # Validate that entries have the expected source structure.
            first = entries[0]
            if not isinstance(first, dict) or "source" not in first:
                self.__log(
                    f"Source discovery: response format changed — entries lack "
                    f"'source' field. First entry keys: {list(first.keys()) if isinstance(first, dict) else 'N/A'}.",
                    level="WARNING",
                )
                return None

            # Collect unique sources from the response.
            sources_by_id: dict[int, dict] = {}
            for entry in entries:
                src = entry.get("source", {})
                src_id = src.get("id")
                if src_id is not None and src_id not in sources_by_id:
                    sources_by_id[src_id] = src

            self.__log(
                f"Source discovery: week {week_start.date()} -- {week_end.date()} "
                f"has {len(entries)} entries from {len(sources_by_id)} source(s): "
                + ", ".join(
                    f"id={s['id']} name='{s.get('name')}' type='{s.get('type')}'"
                    for s in sources_by_id.values()
                )
                + "."
            )

            # Filter out scheduler sources.
            measured = {
                sid: src
                for sid, src in sources_by_id.items()
                if src.get("type") != "scheduler"
            }

            if len(measured) == 1:
                source_id = next(iter(measured))
                self.__log(
                    f"Source discovery: found measured source_id={source_id} "
                    f"(name='{measured[source_id].get('name')}')."
                )
                return source_id

            if len(measured) > 1:
                self.__log(
                    f"Source discovery: multiple non-scheduler sources found: "
                    f"{list(measured.keys())}. Cannot determine which is the "
                    f"charger reporter, returning None.",
                    level="WARNING",
                )
                return None

            # Only scheduler sources found — try an earlier week.
            self.__log(
                f"Source discovery: week {week_start.date()} has only scheduler "
                f"source(s), trying earlier week."
            )

        self.__log(
            "Source discovery: no measured source found in the last 6 months.",
            level="WARNING",
        )
        return None

    async def get_sensor_data(
        self,
        sensor_id: int,
        start: str | datetime,
        duration: str | timedelta,
        uom: str,
        resolution: str | timedelta,
        source: int = None,
        source_type: str = None,
    ) -> dict:
        """
        :param sensor_id: fm sensor id
        :param start:
        :param duration:
        :param uom: unit of measurement
        :param resolution:
        :param source: only data from the source with this ID
        :param source_type: only data from sources of this type, e.g. "market"
        :return: sensor data as dictionary, for example:
                {
                    'values': [2.15, 3, 2],
                    'start': '2015-06-02T10:00:00+00:00',
                    'duration': 'PT45M',
                    'unit': 'MW'
                }
        """
        self.__log(f"called for sensor_id: {sensor_id}.")

        if self.client is None:
            self.__log(
                "Abort getting sensor data, client not initialised (yet).",
                level="WARNING",
            )
            return None

        kwargs = {
            "sensor_id": sensor_id,
            "start": start,
            "duration": duration,
            "unit": uom,
            "resolution": resolution,
        }
        if source is not None:
            kwargs["source"] = source
        if source_type is not None:
            kwargs["source-type"] = source_type

        try:
            res = await self.client.get_sensor_data(**kwargs)
        except Exception as e:
            # ContentTypeError, ValueError, timeout, no data??:
            self.__log(
                f"for sensor_id: '{sensor_id}', start: '{start}', duration: '{duration}', unit: "
                f"'{uom}',  resolution: '{resolution}' failed, client returned exception: '{e}'."
            )
            return None

        return res

    async def post_sensor_data(
        self,
        sensor_id: int,
        values: list[float],
        start: str,
        duration: str,
        uom: str,
    ) -> bool:
        """Post sensor data to FlexMeasures.

        Args:
            sensor_id: FM sensor id to post to.
            values: List of values to send.
            start: ISO 8601 start timestamp.
            duration: ISO 8601 duration string.
            uom: Unit of measure (e.g. kW, MW, %).

        Returns:
            True if sending was successful, False otherwise.
        """
        self.__log(
            f"post_sensor_data called for sensor_id: {sensor_id}, "
            f"start: {start}, duration: {duration}, unit: {uom}, "
            f"nr_values: {len(values)}.",
            level="DEBUG",
        )

        if self.client is None:
            self.__log(
                "Abort posting sensor data, client not initialised (yet).",
                level="WARNING",
            )
            return False

        if len(values) == 0:
            self.__log(
                f"Value list empty, not sending data to sensor_id '{sensor_id}'."
            )
            return False

        try:
            # FlexMeasures answers a post with 202 (Accepted) and ingests the
            # data in a background job. From 0.10.0 the client waits for that
            # job by default; the sender does not read the data back, so it
            # returns as soon as the server has accepted the post, as before.
            await self.client.post_sensor_data(
                sensor_id=sensor_id,
                values=values,
                start=start,
                duration=duration,
                unit=uom,
                await_ingestion=False,
            )
        except Exception as e:
            # Older clients raise on any status other than their single
            # expected one, 202 (Accepted) included. A 2xx status means the
            # data was accepted, so treat it as success rather than a failure
            # (which would otherwise retry forever and flag FM as down).
            status = _fm_http_status(e)
            if status is not None and 200 <= status < 300:
                self.__log(
                    f"accepted (HTTP {status}) | sensor_id: '{sensor_id}', "
                    f"start: '{start}', duration: '{duration}', unit: '{uom}'.",
                    level="DEBUG",
                )
                self._clear_data_issue(sensor_id)
                return True

            if _is_connection_error(e):
                # Transport/timeout/5xx/401: the connection itself is down.
                # The values are not logged: the sender retries every five
                # minutes and a block holds up to 288 of them.
                self.__log(
                    f"connection failed | sensor_id: '{sensor_id}', "
                    f"start: '{start}', duration: '{duration}', unit: '{uom}', "
                    f"fm_client returned exception: '{e}'.",
                    level="WARNING",
                )
                await self.set_fm_connection_status(connected=False)
                return False

            # Operational 4xx (e.g. 403/404/422): FlexMeasures is reachable but
            # refuses this specific post. Leave the connection status untouched
            # and raise a persistent, actionable warning instead of a false
            # "Error" that would wrongly mark the whole FM connection as down.
            self.__log(
                f"rejected (HTTP {status}) | sensor_id: '{sensor_id}', "
                f"start: '{start}', duration: '{duration}', unit: '{uom}', "
                f"fm_client returned exception: '{e}'.",
                level="WARNING",
            )
            if sensor_id not in self._sensors_with_data_issue:
                # Raise the warning once per issue. The sender retries every
                # five minutes; raising it on every retry would bring back a
                # memo the user has dismissed.
                self._sensors_with_data_issue.add(sensor_id)
                self.emit(
                    "fm_data_issue",
                    active=True,
                    sensor_id=sensor_id,
                    detail=f"HTTP {status}",
                )
            return False

        self._clear_data_issue(sensor_id)
        return True

    async def post_reaction_data(
        self,
        sensor_id: int,
        uom: str,
        start: str | None = None,
        duration: str | None = None,
        values: list[float] | None = None,
        events: list[tuple[datetime, float]] | None = None,
    ) -> str:
        """Post the reaction log's data (recourse/reaction_log.py): either the
        ``values`` of a run of intervals, from ``start`` over ``duration``,
        or ``events`` with their own timestamps.

        The JSON post spreads its values evenly over the duration, so events
        go as a CSV file, already in the sensor's unit, with the time each
        was measured as its belief time. These are diagnostics: unlike
        post_sensor_data, a failure raises no warning for the user and does
        not mark the connection as down.

        Returns "ok", "refused" (a 4xx other than 401 or 429: the server will
        not take these data) or "failed" (anything else; worth another
        try)."""
        if self.client is None:
            return "failed"
        try:
            if events is not None:
                with tempfile.NamedTemporaryFile(
                    "w", suffix=".csv", delete=False, newline=""
                ) as file:
                    writer = csv.writer(file)
                    writer.writerow(["event_start", "event_value"])
                    for time, value in events:
                        writer.writerow(
                            [time.isoformat(timespec="milliseconds"), value]
                        )
                    path = file.name
                try:
                    await self.client.post_sensor_data(
                        sensor_id=sensor_id,
                        file_path=path,
                        belief_time_measured_instantly=True,
                        await_ingestion=False,
                    )
                finally:
                    os.unlink(path)
            else:
                await self.client.post_sensor_data(
                    sensor_id=sensor_id,
                    values=values,
                    start=start,
                    duration=duration,
                    unit=uom,
                    await_ingestion=False,
                )
        except Exception as e:  # noqa: BLE001  # every failure is classified
            status = _fm_http_status(e)
            if status is not None and 200 <= status < 300:
                return "ok"
            self.__log(
                f"Reaction data for sensor {sensor_id} not accepted: {e}",
                level="DEBUG",
            )
            if status is not None and 400 <= status < 500 and status not in (401, 429):
                return "refused"
            return "failed"
        return "ok"

    def _clear_data_issue(self, sensor_id: int):
        """Mark a sensor's data post as healthy again.

        When this clears the last sensor that had an operational issue, emit
        "fm_data_issue" with active=False so the persistent warning is
        dismissed. A silent no-op when the sensor had no issue, so the happy
        path emits nothing.
        """
        if sensor_id not in self._sensors_with_data_issue:
            return
        self._sensors_with_data_issue.discard(sensor_id)
        if not self._sensors_with_data_issue:
            self.emit("fm_data_issue", active=False)

    async def get_new_schedule(
        self, targets: list, current_soc_kwh: float, back_to_max_soc: datetime
    ):
        """Get a new schedule from FlexMeasures.
        But not if still busy with getting previous schedule.
        Trigger a new schedule to be computed and set a timer to retrieve it, by its schedule id.

        param: targets (list) a list of targets (=dict with start, end, soc)
        param: current_soc_kwh (float), the state of charge at the moment the schedule is requested
        param: back_to_max_soc (datetime) if current SoC > Max_SoC this setting informs the schedule
               when to be back at max soc. Can be None.

        The returned schedule carries its reaction rules, parsed and in W,
        under "reaction_rules": a ReactionSchedule, or None when FlexMeasures
        served none (see recourse/rules.py).
        """
        self.__log("called.")
        now = get_local_now()
        if self.client is None:
            # We are assuming this is a temporary situation and will be resolved soon,
            # not notifying the user.
            self.__log(
                "Abort getting schedule, client not initialised (yet).", level="WARNING"
            )
            return

        if self.fm_busy_getting_schedule:
            self.__log(
                f"busy with prior request since: {self.fm_date_time_last_schedule.isoformat()}."
            )
            seconds_since_last_schedule = int(
                (now - self.fm_date_time_last_schedule).total_seconds()
            )
            if seconds_since_last_schedule > self.__schedule_request_budget():
                self.__log(
                    f"Retrieving previous schedule is taking too long "
                    f"({seconds_since_last_schedule} sec.), assuming call got 'lost'. "
                    f"Getting new schedule."
                )
            else:
                self.__log(
                    "Not getting new schedule, still processing previous request; "
                    "asking again once that one is in."
                )
                self.schedule_request_deferred = True
                return
        else:
            self.__log("Was not busy getting schedule, but i am now!")

        # This has to be set here instead of in get_schedule because that function is called with a
        # delay and during this delay this get_new_schedule could be called.
        self.fm_busy_getting_schedule = True
        # This request reads the targets and the SoC as they are now, so it
        # covers whatever a refused call wanted. Also drops a deferral left by
        # a request that failed: the next trigger starts afresh anyway.
        self.schedule_request_deferred = False
        # Start the clock here as well. The guard above measures how long the
        # request we are waiting on has been running; without this it measured
        # the time since the last *successful* schedule, so a quiet night made
        # every call during a fresh request declare it lost and fire a duplicate.
        self.fm_date_time_last_schedule = now

        # The finally is the only place the flag comes down. It used to be
        # cleared early, before the outcome was reported; in the yield of that
        # reporting a trigger could then start a second request unrefused, and
        # this finally would clear that request's flag. Nothing on the reporting
        # path asks for a schedule, so keeping the flag up there blocks nothing,
        # and a trigger landing then is refused and remembered like any other.
        try:
            return await self.__get_new_schedule_while_busy(
                targets, current_soc_kwh, back_to_max_soc, now
            )
        finally:
            self.fm_busy_getting_schedule = False

    def pop_deferred_schedule_request(self) -> bool:
        """Whether a request was refused while the last one was in flight.

        Clears the flag. The caller has just processed the schedule that was
        in flight and uses this to ask once more with the current data.
        """
        deferred = self.schedule_request_deferred
        self.schedule_request_deferred = False
        return deferred

    def __schedule_request_budget(self) -> int:
        """Longest a healthy get_new_schedule can take, from the client's limits.

        Every request the client makes, retries included, ends within
        request_retry_timeout. One attempt is get_sensor (first call only),
        the trigger and get_schedule, and on FlexMeasures 0.33+ a wait for the
        scheduling job of up to job_polling_timeout, plus the status lookup
        that may start just before that deadline. Then the retries, with a
        one-second pause between them, and without a pause once the same
        attempt again without the reaction opt-in and once with the price
        sensors instead of the price series. Before all of it, for the
        generic Dutch contract, one request for the prices. With the
        client's defaults: 7202 s.

        A request younger than this is still being worked on, so a second one
        would only duplicate it; the guard in get_new_schedule only treats a
        request as lost once it has run longer than anything the client allows.
        """
        one_request = self.client.request_retry_timeout
        one_attempt = 3 * one_request + self.client.job_polling_timeout + one_request
        # The first attempt, the retries, the one without the opt-in and the
        # one with the price sensors.
        attempts = 1 + self.SCHEDULE_MAX_RETRIES + 2
        prices = one_request
        return int(prices + attempts * one_attempt + self.SCHEDULE_MAX_RETRIES)

    async def __get_new_schedule_while_busy(
        self, targets: list, current_soc_kwh: float, back_to_max_soc: datetime, now
    ):
        """The body of get_new_schedule, run while fm_busy_getting_schedule is up."""
        rounded_now = time_round(now, c.EVENT_RESOLUTION)

        # The schedule duration, usually just over a day long.
        schedule_end = time_round(
            rounded_now + self.FM_SCHEDULE_DURATION, c.EVENT_RESOLUTION
        )

        # Always add a placeholder target with soc CAR_MAX_SOC_IN_KWH one week from now.
        # FM needs this to be able to produce a schedule whereby the influence of this placeholder
        # is none.
        end_of_schedule_input_period = rounded_now + timedelta(days=7)
        soc_minima = [
            {
                "value": c.CAR_MAX_SOC_IN_KWH,
                "start": end_of_schedule_input_period - c.EVENT_RESOLUTION,
                "end": end_of_schedule_input_period,
            }
        ]

        # The schedule should not take into account that during calendar items it cannot
        # charge/discharge.
        # Further, if a b2ms is set, the schedule should not charge (but can dis-charge) until b2ms.
        # These power capacities are collected in the max_consumption_power_ranges and
        # idle_ranges_production.
        max_consumption_power_ranges = [
            {
                "value": c.CHARGER_MAX_CHARGE_POWER,
                "start": rounded_now,
                "end": schedule_end,
            }
        ]
        max_production_power_ranges = [
            {
                "value": c.CHARGER_MAX_DISCHARGE_POWER,
                "start": rounded_now,
                "end": schedule_end,
            }
        ]

        if targets is not None:
            ########################################################################################
            #    Make a list of soc_minima, max_power_ranges for consumption and production        #
            ########################################################################################
            self.__log("start generating soc_minima")
            for i, target in enumerate(targets):
                target_start = target["start"]
                target_end = target["end"]
                # Only add targets with a start in the schedule duration
                if target_start > schedule_end:
                    # Assuming the targets list is sorted we can break (instead of continue)
                    break
                target_soc_kwh = target["target_soc_kwh"]

                if i == 0:
                    # Only for the first v2g_event check if the target soc can be reached in time.
                    delta_to_target = target_soc_kwh - current_soc_kwh
                    if delta_to_target > 0:
                        min_charge_time = math.ceil(
                            delta_to_target
                            / (c.ROUNDTRIP_EFFICIENCY_FACTOR**0.5)
                            / (c.CHARGER_MAX_CHARGE_POWER / 1000)
                            * 60
                        )
                        soonest_at_target = time_ceil(
                            rounded_now + timedelta(minutes=min_charge_time),
                            c.EVENT_RESOLUTION,
                        )
                        if soonest_at_target > target_start:
                            # Target soc cannot be reached at start of v2g_event,
                            # relax the start time.
                            virtual_target_end = target_end - c.EVENT_RESOLUTION
                            max_target = None
                            if virtual_target_end < soonest_at_target:
                                # Target % cannot be reached within duration of v2g_event,
                                # relax the target %.
                                soonest_at_target = virtual_target_end
                                # Calculate highest possible target soc
                                minutes_left_to_charge = (
                                    virtual_target_end - rounded_now
                                ).total_seconds() / 60
                                self.__log(
                                    f"minutes_left_to_charge: '{minutes_left_to_charge}'."
                                )
                                max_target = current_soc_kwh + (
                                    minutes_left_to_charge
                                    / 60
                                    * c.ROUNDTRIP_EFFICIENCY_FACTOR**0.5
                                    * (c.CHARGER_MAX_CHARGE_POWER / 1000)
                                )
                                # Communicate the target soc to user in %
                                max_target = int(
                                    round(
                                        (max_target / c.CAR_MAX_CAPACITY_IN_KWH) * 100,
                                        0,
                                    )
                                )
                            self.emit(
                                "unreachable_target",
                                soonest_at_target=soonest_at_target,
                                max_target=max_target,
                            )
                            await self.wait_for_complete()

                soc_minima.append(
                    {
                        "value": target_soc_kwh,
                        "start": target_start,
                        "end": target_end,
                    }
                )
                max_consumption_power_ranges.append(
                    {
                        "value": 0,
                        "start": target_start,
                        "end": target_end,
                    }
                )
                max_production_power_ranges.append(
                    {
                        "value": 0,
                        "start": target_start,
                        "end": target_end,
                    }
                )
            # -- End for target in targets --

            # Remove any overlap and use the maximum in overlapping periods.
            soc_minima = consolidate_time_ranges(soc_minima, c.EVENT_RESOLUTION)

            ##################################
            #   Make a list of soc_maxima    #
            ##################################
            self.__log("start generating soc_maxima")

            # The basis maxima that can be lifted by adding other maxima
            soc_maxima = [
                {
                    "value": c.CAR_MAX_SOC_IN_KWH,
                    "start": rounded_now,
                    "end": end_of_schedule_input_period,
                }
            ]

            first_b2ms_reset_moment = schedule_end
            for soc_minimum in soc_minima:
                # Does this target need a relaxation window? This is the period before a calendar
                # item where soc_maxima should be set to the value target_soc_kwh to allow the
                # schedule to reach a target higher than the CAR_MAX_SOC_IN_KWH.
                soc_minimum_start = soc_minimum["start"]
                soc_minimum_end = soc_minimum["end"]
                minimum_soc_kwh = soc_minimum["value"]

                if minimum_soc_kwh > c.CAR_MAX_SOC_IN_KWH:
                    window_duration = (
                        math.ceil(
                            (minimum_soc_kwh - c.CAR_MAX_SOC_IN_KWH)
                            / (c.CHARGER_MAX_CHARGE_POWER / 1000)
                            * 60
                        )
                        + self.WINDOW_SLACK_IN_MINUTES
                    )
                    self.__log(f"window_duration: {window_duration} minutes.")
                    # srw = start_relaxation_window, erw = end_relaxation_window
                    srw = time_round(
                        (soc_minimum_start - timedelta(minutes=window_duration)),
                        c.EVENT_RESOLUTION,
                    )
                    erw = time_round(
                        (soc_minimum_end + timedelta(minutes=window_duration)),
                        c.EVENT_RESOLUTION,
                    )
                    if srw < rounded_now:
                        # This is when the target SoC cannot be reached at the calendar-item_start,
                        # Scenario 3.
                        srw = rounded_now
                        # In this case it is never relevant to go back to max_soc
                        back_to_max_soc = None
                        self.__log(
                            "strategy for soc_maxima: Priority for calendar target (Scenario 3)."
                        )
                    if srw < first_b2ms_reset_moment:
                        first_b2ms_reset_moment = srw
                    self.__log(f"start relaxation window (srw): {srw}.")

                    soc_maxima.append(
                        {
                            "value": minimum_soc_kwh,
                            "start": srw,
                            "end": erw,
                        }
                    )
            # -- End for soc_minimum in soc_minima --
            self.__log(
                f"soc_minima processed - "
                f"first_b2ms_reset_moment: {first_b2ms_reset_moment.isoformat()}."
            )
        # -- End if targets not None --

        # Range where schedule should only discharge. This when the SoC is above the max (80%).
        # This can be due to returning home and connection with a high SoC or when the car did not
        # get disconnected during a reservation with a target > max_soc and the calendar item is
        # dismissed. It is only added at the start (now) and not after future targets as we expect
        # these to lead to a SoC below the max as the car is used for driving and thus losing SoC.

        # If the current_soc is above the CAR_MAX_SOC_IN_KWH it need to be brought back below this
        # max. The back_to_max_soc parameter indicates when this task should be finished.
        #
        # Assume:
        # SRW  = Start of the relaxation window for the CTM, including the slack of 1 hour.
        #        Only relevant for calendar items with a target SoC above the CAR_MAX_SOC_IN_KWH.
        #        Relaxation refers to the fact that in this window the schedule does not get
        #        soc-maxima so that it can charge above the CAR_MAX_SOC_IN_KWH to reach the higher
        #        target SoC. To keep things simple, the SRW is always based on CAR_MAX_SOC_IN_KWH,
        #        even if the current soc is higher.
        # CTM  = Charge Target Moment which is the start of the first upcoming calendar item.
        #        By default, if there is no calendar item, the CTM is one week from now. This gives
        #        the schedule enough freedom for the coming 27 hours (total schedule duration).
        # B2MS = The datetime at which the ALLOWED_DURATION_ABOVE_MAX_SOC ends, it cannot be in the
        #        past. It serves as a target with a maximum SoC (where regular targets have a
        #        minimum). The CTM has a higher priority than the B2MS.
        # EMDW = End of Minimum Discharge Window. Minimum Discharge Window (MDW) = time needed to
        #        discharge from current SoC to CAR_MAX_SOC_IN_KWH with available discharge power.
        #        EMDW = Now + MDW.
        #        Scenario A: In case of EMDW > B2MS then the latter is extended to EMDW.
        #
        # These scenarios need to be handled, they might in time flow from one into the other:
        # 0. No B2MS
        #    The soc-maxima are based on the CAR_MAX_SOC_IN_KWH and run from "now" up to SRW.
        # 1. NOW < B2MS < SRW < CTM
        #    The B2MS is not influenced by the first calendar item (or there is none)
        #    The SoC maxima are based upon the CURRENT_SOC and run from "now" up to B2MS, from where
        #    they are set to CAR_MAX_SOC_IN_KWH. Furthermore, the schedule should not charge during
        #    this period. So this period should be added to the max_consumption_power_ranges.
        # 2. NOW < SRW < B2MS < CTM and NOW < SRW < CTM < B2MS
        #    In this case, the B2MS and CTM do not play a role. The soc-maxima are based on the
        #    current SoC and run from "now" up to SRW.
        # 3. SRW < NOW < B2MS < CTM and SRW < NOW < CTM < B2MS
        #    Here the priority is to reach the CTM and so do not set soc-maxima.
        #
        # The situation where CTM < NOW is not relevant anymore and is covered by scenario 1.

        if back_to_max_soc is not None and isinstance(back_to_max_soc, datetime):
            self.__log(f"back_to_max_soc: '{back_to_max_soc}'.")

            # Postpone discharge till after current calendar item if target soc has not been
            # fulfilled.
            start_b2ms = None
            if targets is not None and len(targets) > 0:
                first_target = targets[0]
                start = first_target.get("start", None)
                end = first_target.get("end", None)
                if start < rounded_now < end:
                    target_soc_kwh = first_target.get("target_soc_kwh", None)
                    if target_soc_kwh is not None and target_soc_kwh >= current_soc_kwh:
                        start_b2ms = end
            if start_b2ms is None:
                start_b2ms = rounded_now

            # Handle too high current_soc.
            minimum_discharge_window = math.ceil(
                (current_soc_kwh - c.CAR_MAX_SOC_IN_KWH)
                / (c.CHARGER_MAX_DISCHARGE_POWER / 1000)
                * 60
            )
            end_minimum_discharge_window = time_round(
                (start_b2ms - timedelta(minutes=minimum_discharge_window)),
                c.EVENT_RESOLUTION,
            )
            if end_minimum_discharge_window > back_to_max_soc:
                # Scenario A.
                back_to_max_soc = end_minimum_discharge_window

            if back_to_max_soc >= first_b2ms_reset_moment:
                # Scenario 2.
                soc_maxima.append(
                    {
                        "value": current_soc_kwh,
                        "start": rounded_now,
                        "end": first_b2ms_reset_moment,
                    }
                )
                self.__log(
                    "strategy for soc_maxima: "
                    "Maxima current_soc until Start of relaxation window (Scenario 2)."
                )
            else:
                # Scenario 1:
                soc_maxima.append(
                    {
                        "value": current_soc_kwh,
                        "start": rounded_now,
                        "end": back_to_max_soc,
                    }
                )
                max_consumption_power_ranges.append(
                    {
                        "value": 0,
                        "start": rounded_now,
                        "end": back_to_max_soc,
                    }
                )
        # -- End if back_to_max_soc is not None and isinstance(back_to_max_soc, datetime) --

        soc_maxima = consolidate_time_ranges(soc_maxima, c.EVENT_RESOLUTION)
        soc_maxima = convert_dates_to_iso_format(soc_maxima)

        soc_minima = convert_dates_to_iso_format(soc_minima)

        max_consumption_power_ranges = consolidate_time_ranges(
            max_consumption_power_ranges, c.EVENT_RESOLUTION, min_or_max="min"
        )
        max_consumption_power_ranges = add_unit_to_values(
            max_consumption_power_ranges, unit="W"
        )
        max_consumption_power_ranges = convert_dates_to_iso_format(
            max_consumption_power_ranges
        )

        max_production_power_ranges = consolidate_time_ranges(
            max_production_power_ranges, c.EVENT_RESOLUTION, min_or_max="min"
        )
        max_production_power_ranges = add_unit_to_values(
            max_production_power_ranges, unit="W"
        )
        max_production_power_ranges = convert_dates_to_iso_format(
            max_production_power_ranges
        )

        opt_in_fields = reaction_opt_in_fields()
        if opt_in_fields and _reaction_refused_at is not None:
            # The hour after a refusal has passed: this request tries again.
            _set_reaction_refused_at(None)
            self.__log(
                "An hour since FlexMeasures refused the reaction opt-in: the "
                "schedule trigger carries it again."
            )
        flex_model = {
            **opt_in_fields,
            "power-capacity": f"{c.CHARGER_MAX_CHARGE_POWER} W",
            "soc-at-start": current_soc_kwh,
            "soc-unit": "kWh",
            "soc-min": c.CAR_MIN_SOC_IN_KWH,
            "soc-max": c.CAR_MAX_CAPACITY_IN_KWH,
            "soc-minima": soc_minima,
            "soc-maxima": soc_maxima,
            "roundtrip-efficiency": c.ROUNDTRIP_EFFICIENCY_FACTOR,
            "consumption-capacity": max_consumption_power_ranges,
            "production-capacity": max_production_power_ranges,
            "state-of-charge": {"sensor": c.FM_ACCOUNT_SOC_SENSOR_ID},
        }

        flex_model_str = str(flex_model)
        if len(flex_model_str) > 1500:
            flex_model_str = flex_model_str[:1500] + "..."
        self.__log(f"flex_model: {flex_model_str}.")
        # A new dict, so the opt-in never ends up in the shared context.
        opt_in_context = reaction_opt_in_context()
        flex_context = {**c.FM_OPTIMISATION_CONTEXT, **opt_in_context}
        # Logged when the set changes, not on every request: it is known only
        # once the grid connection is provisioned, and then stays the same.
        if opt_in_context != self._logged_opt_in_context:
            self._logged_opt_in_context = opt_in_context
            self.__log(
                "flex_context inflexible sensors: consumption "
                f"{opt_in_context.get('inflexible-consumption', [])}, production "
                f"{opt_in_context.get('inflexible-production', [])}; site capacity "
                f"{opt_in_context.get('site-power-capacity')}."
            )
        price_series = await self._nl_generic_prices(rounded_now)
        flex_context.update(price_series)
        schedule = {}
        max_retries = self.SCHEDULE_MAX_RETRIES
        attempt = 0
        # Whether this request was refused with the opt-in and goes without it.
        without_opt_in = False
        # Whether it then went with the price sensors instead of the series.
        without_series = False
        while True:
            # Preferably the retry mechanism would be incorporated in the flexmeasures_client.
            # But this seems to make the system much more reliable so it is implemented here
            # until the fm client implements it.
            try:
                schedule = await self.client.trigger_and_get_schedule(
                    sensor_id=c.FM_ACCOUNT_POWER_SENSOR_ID,
                    duration=self.FM_SCHEDULE_DURATION_STR,
                    start=rounded_now.isoformat(),
                    flex_model=flex_model,
                    flex_context=flex_context,
                )
                break
            except Exception as e:
                if opt_in_fields and _refused_by_the_server(e):
                    # Not counted as an attempt: the request without the opt-in
                    # gets every attempt that today's request had.
                    self.__log(
                        "FlexMeasures refused the schedule request with the reaction "
                        f"opt-in ({e}). Asking again at once without react, operation "
                        "modes or inflexible sensors.",
                        level="WARNING",
                    )
                    without_opt_in = True
                    # New dicts, so the refused request stays as it was sent.
                    flex_model = {
                        k: v for k, v in flex_model.items() if k not in opt_in_fields
                    }
                    flex_context = {
                        k: v for k, v in flex_context.items() if k not in opt_in_context
                    }
                    opt_in_fields = {}
                    continue
                if price_series and not opt_in_fields and _refused_by_the_server(e):
                    # A server older than 1.2.0 gets no opt-in, and there the
                    # price series are the only new fields. Not remembered:
                    # each request tries the series again, so a server that
                    # is upgraded gets them without a restart. Not counted as
                    # an attempt either, as with the opt-in.
                    self.__log(
                        "FlexMeasures refused the schedule request with the price "
                        f"series ({e}). Asking again at once with the price "
                        "sensors: markup, VAT and feed-in payment do not count in "
                        "this schedule.",
                        level="WARNING",
                    )
                    # A new dict, so the refused request stays as it was sent.
                    flex_context = {
                        **flex_context,
                        **{k: c.FM_OPTIMISATION_CONTEXT[k] for k in price_series},
                    }
                    price_series = {}
                    without_series = True
                    continue
                if attempt < max_retries:
                    self.__log(
                        f"trigger_and_get_schedule attempt {attempt + 1} failed, retrying. "
                        f"Client exception: {e}.",
                        level="WARNING",
                    )
                    attempt += 1
                    await self.hass.sleep(1)
                else:
                    self.__log(
                        f"trigger_and_get_schedule failed after {attempt + 1} attempts. "
                        f"Client exception: {e!r}.",
                        level="WARNING",
                    )
                    if without_opt_in:
                        self.__log(
                            "The request failed without the reaction opt-in too, so "
                            "the opt-in was not the cause: the next request carries "
                            "it again."
                        )
                    self.emit(
                        "no_new_schedule", "timeouts_on_schedule", error_state=True
                    )
                    await self.wait_for_complete()
                    return

        if without_opt_in and without_series:
            # Taken only without the price series as well: the opt-in may not
            # have been the cause, so it stays on.
            self.__log(
                "The request was accepted only without the price series too, so "
                "the reaction opt-in may not have been the cause: the next "
                "request carries it again."
            )
        elif without_opt_in:
            # Only now is the opt-in known to be the cause: the server refused
            # the request with it and took the same request without it. Any
            # other refusal, of the state of charge say, fails both ways and
            # leaves the opt-in on.
            _set_reaction_refused_at(get_local_now())
            self.__log(
                "The request without the reaction opt-in was accepted, so the "
                "opt-in stays off for an hour; the first request after that "
                "carries it again.",
                level="WARNING",
            )

        if schedule == {}:
            self.__log("schedule is empty")
            self.emit("no_new_schedule", "timeouts_on_schedule", error_state=True)
            await self.wait_for_complete()
            return

        self.fm_date_time_last_schedule = get_local_now()
        self.emit("no_new_schedule", "timeouts_on_schedule", error_state=False)
        await self.wait_for_complete()
        await self.set_fm_connection_status(connected=True)
        schedule["reaction_rules"] = self._parse_reaction(schedule)
        # The parsed rules replace the raw array: 324 slots of it would
        # otherwise land in the "New schedule" log line of every request.
        schedule.pop("reaction", None)
        return schedule

    def _parse_reaction(self, schedule: dict):
        """The reaction rules of a schedule, or None.

        No "reaction" array is today's normal case. An array that cannot be
        parsed, for whatever reason, is dropped with a warning and the
        schedule is kept: the rules only ever add to the plan, and a glitch in them must
        not stop the car from charging.
        """
        try:
            rules = parse_reaction(schedule, sensor_id=c.FM_ACCOUNT_POWER_SENSOR_ID)
        except Exception as e:  # pylint: disable=broad-exception-caught
            # Not only contract errors: a bug in the parser or an odd shape
            # from the server must not take the schedule down with it.
            reason = (
                str(e)
                if isinstance(e, InvalidReactionError)
                else f"{type(e).__name__}: {e}"
            )
            self.__log(
                f"Reaction rules dropped, schedule kept: {reason}.", level="WARNING"
            )
            return None
        if rules is not None:
            self.__log(f"The schedule carries reaction rules: {rules!r}.")
        return rules

    async def _nl_generic_prices(self, start: datetime) -> dict:
        """The prices of the generic Dutch contract, as flex-context fields.

        Read from the price sensor at every request, so FlexMeasures plans
        with the prices it holds now, its forecasts included; see
        nl_generic_price.py for how markup, VAT and the feed-in payment come
        in. The price of taking from the grid always goes as a series. The
        price of feeding in goes as a series while the schedule starts before
        net metering ends, or when there is a feed-in payment; otherwise it is
        the bare price, which the sensor already gives.

        When the reading fails, the part of the last good reading that still
        lies ahead is used. Without that: no fields, and the flex-context
        keeps the sensors, without markup, VAT and feed-in payment. Empty for
        every other contract and in emissions mode.
        """
        if c.ELECTRICITY_PROVIDER != "nl_generic" or c.OPTIMISATION_MODE != "price":
            return {}
        resolution = timedelta(minutes=c.PRICE_RESOLUTION_MINUTES)
        first_slot = time_floor(start, resolution)
        sensor_id = c.FM_PRICE_CONSUMPTION_SENSOR_ID
        data = await self.get_sensor_data(
            sensor_id=sensor_id,
            start=first_slot.isoformat(),
            # One slot more, as the first slot may start before the schedule.
            duration=isodate.duration_isoformat(self.FM_SCHEDULE_DURATION + resolution),
            uom=f"c{c.CURRENCY}/kWh",
            resolution=isodate.duration_isoformat(resolution),
        )
        prices = (data or {}).get("values") or []
        read_now = any(price is not None for price in prices)
        if read_now:
            self._last_good_prices = (first_slot, resolution, prices)
        else:
            prices = self.__prices_still_ahead(first_slot, resolution)
        args = {
            "start": first_slot,
            "prices": prices,
            "resolution": resolution,
            "vat": c.ENERGY_PRICE_VAT,
            "markup": c.ENERGY_PRICE_MARKUP_PER_KWH,
        }
        feed_in_payment = c.ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH
        consumption = consumption_price_segments(**args)
        if not consumption:
            self.__log(
                f"No prices from sensor {sensor_id}, nor from an earlier reading: "
                "the request sends the sensor as the price of taking from the grid "
                "and of feeding in, without markup, VAT and feed-in payment.",
                level="WARNING",
            )
            return {}
        fields = {"consumption-price": consumption}
        feeding_in = "the sensor, bare"
        # After net metering a feed-in payment of 0 leaves the bare price,
        # which the sensor already gives; any other needs the series.
        if first_slot < NET_METERING_END or feed_in_payment:
            fields["production-price"] = production_price_segments(
                **args, feed_in_payment=feed_in_payment
            )
            feeding_in = (
                f"a series, from {NET_METERING_END:%Y-%m-%d} bare plus a feed-in "
                f"payment of {feed_in_payment} ct/kWh"
            )
        source = f"sensor {sensor_id}" if read_now else "the last good reading"
        self.__log(
            f"Prices from {source}: {len(consumption)} slots, taking from the grid "
            f"first {consumption[0]['value']}, last {consumption[-1]['value']}; "
            f"feeding in as {feeding_in}; markup {c.ENERGY_PRICE_MARKUP_PER_KWH} "
            f"ct/kWh and VAT {c.ENERGY_PRICE_VAT}%.",
            level="INFO" if read_now else "WARNING",
        )
        return fields

    def __prices_still_ahead(self, first_slot: datetime, resolution: timedelta) -> list:
        """The prices of the last good reading from first_slot on; empty when
        there is none, or when it is of another resolution."""
        if self._last_good_prices is None:
            return []
        read_from, read_resolution, prices = self._last_good_prices
        if read_resolution != resolution or first_slot < read_from:
            return []
        return prices[int((first_slot - read_from) / resolution) :]

    async def set_fm_connection_status(self, connected: bool, error_message: str = ""):
        """Helper to set fm connection status in HA entity"""
        if connected:
            state = "Successfully connected"
        else:
            if error_message != "":
                state = error_message
            else:
                state = "Error"
            self.__log(f"Could not connect to FM: '{state}'.")
        self.event_bus.emit_event("fm_connection_status", state=state)


def get_host_and_ssl_from_url(url: str) -> tuple[str, bool]:
    """Get the host and ssl from the url."""
    if url.startswith("http://"):
        ssl = False
        host = url.removeprefix("http://")
    elif url.startswith("https://"):
        ssl = True
        host = url.removeprefix("https://")
    else:
        # If no prefix is given in url
        ssl = True
        host = url

    return host, ssl
