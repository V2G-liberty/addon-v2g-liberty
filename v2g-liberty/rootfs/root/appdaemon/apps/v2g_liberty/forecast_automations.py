"""Forecasting automations in FlexMeasures for the house and the solar panels.

With the reaction rules, FlexMeasures sums the forecasts of the house's
Residential Load per phase and of each panel's power into every slot's
``reference``. Those forecasts come from automations on the server: one per
sensor, run every hour, the panels' ones with the irradiance forecast of the
nearest weather station as a future regressor. Seita proposed the recipe:
``type: forecasting``, ``parameters.sensor`` and, for a panel,
``config.future-regressors``.

V2G Liberty creates them, the way it creates its assets and sensors, so a
user who switches the feature on needs nothing from Seita. It runs after the
grid connection is provisioned (only then do the sensors exist) and after a
panel is saved; the automation of a removed panel, or of a phase that is
gone, is set inactive, not deleted.

What it never does:
- touch an automation that already forecasts a sensor (one Seita made by
  hand stays as it is, paused or not), except to switch one back on that the
  app switched off itself. The caller keeps those ids, so a pause by the
  server's operator stays a pause. Pausing (``active: false``) is therefore
  how the operator stops a forecast for an installation. Deleting does not
  stop it: a sensor without an automation gets a new one at the next run,
  since deleted cannot be told from never made;
- create a panel's automation while the weather station lookup failed: its
  regressor cannot be added later, so the panel waits for the next run. No
  public station at all counts as a failed lookup: the stations may not be
  public yet. Only once the lookup has kept failing for a few hours (the
  caller keeps the time and says when it is the last try) is it created
  without irradiance,
  with a WARNING, so a lookup that keeps failing still leaves the panel a
  forecast;
- let a failure stop anything else: a server without automations, a refusal
  or no connection is logged, and the app carries on.

Switching the reaction opt-in off leaves the automations as they are: they
keep running on the server.
"""

import math
from collections.abc import Callable
from dataclasses import dataclass

from flexmeasures_client.exceptions import InsufficientServerVersionError

# The longest name FlexMeasures accepts for an automation.
AUTOMATION_NAME_MAX = 80
WEATHER_STATION_TYPE = "weather station"
IRRADIANCE_SENSOR_NAME = "irradiance"
PUBLIC_ASSET_FIELDS = "id|name|generic_asset_type|latitude|longitude|sensors"
EARTH_RADIUS_KM = 6371.0
# Beyond this the station's irradiance says too little about the home's.
# With the stations in Utrecht and Antwerp, 200 km still covers all of the
# Netherlands (Delfzijl is ~185 km away) and of Belgium's north.
IRRADIANCE_MAX_DISTANCE_KM = 200.0


@dataclass(frozen=True)
class ForecastTarget:
    """A sensor that should have a forecasting automation."""

    asset_id: int
    sensor_id: int
    label: str
    solar: bool


@dataclass(frozen=True)
class IrradianceSensor:
    """The irradiance sensor of the weather station nearest to the home."""

    sensor_id: int
    station: str
    distance_km: float


@dataclass(frozen=True)
class EnsureOutcome:
    """How a run of ensure_forecast_automations ended.

    ``unfinished``: the caller can try again later. ``waiting_for_station``:
    a panel waits because the weather station lookup failed; from these
    the caller knows how long panels have waited, and so when a panel
    stops waiting (``last_try``), apart from failures of any other kind."""

    unfinished: bool = False
    waiting_for_station: bool = False


def automation_name(label: str) -> str:
    """The automation's name: the sensor's label with " forecast"."""
    return f"{label} forecast"[:AUTOMATION_NAME_MAX]


def cron_for(sensor_id: int) -> str:
    """Every hour, at a minute that follows from the sensor id.

    Seita asks to spread the runs over the hour. Sensor ids differ per
    installation, so this spreads them across users as well as within one
    house, and the same sensor always gets the same minute.
    """
    return f"{sensor_id % 60} * * * *"


def great_circle_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distance between two points on the earth, in km (haversine)."""
    phi1, phi2 = math.radians(lat1), math.radians(lat2)
    d_phi = phi2 - phi1
    d_lambda = math.radians(lon2 - lon1)
    a = (
        math.sin(d_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def nearest_irradiance_sensor(
    public_assets: list, latitude: float, longitude: float
) -> IrradianceSensor | None:
    """The irradiance sensor of the nearest public weather station.

    Found by asset type and sensor name, never by id: ids differ per server.
    A station without coordinates or without such a sensor is passed over.
    The maximum distance is up to the caller.
    """
    best = None
    for asset in public_assets or []:
        asset_type = asset.get("generic_asset_type")
        type_name = asset_type.get("name") if isinstance(asset_type, dict) else None
        if type_name != WEATHER_STATION_TYPE:
            continue
        lat, lon = asset.get("latitude"), asset.get("longitude")
        if lat is None or lon is None:
            continue
        sensor_id = next(
            (
                s.get("id")
                for s in asset.get("sensors") or []
                if isinstance(s, dict) and s.get("name") == IRRADIANCE_SENSOR_NAME
            ),
            None,
        )
        if sensor_id is None:
            continue
        distance = great_circle_km(latitude, longitude, lat, lon)
        if best is None or distance < best.distance_km:
            best = IrradianceSensor(sensor_id, asset.get("name", ""), distance)
    return best


def forecast_sensor_of(automation: dict) -> int | None:
    """The sensor a forecasting automation forecasts, from its details:
    ``parameters.sensor`` as in Seita's recipe, else a single output sensor."""
    sensor = (automation.get("parameters") or {}).get("sensor")
    if sensor is None:
        outputs = automation.get("output-sensors") or []
        sensor = outputs[0] if len(outputs) == 1 else None
    if isinstance(sensor, dict):
        sensor = sensor.get("id")
    return sensor if isinstance(sensor, int) else None


async def _automations_by_sensor(client, mains_asset_id: int) -> dict[int, dict]:
    """The forecasting automations on the Mains Connection and the assets
    below it (the panels), by the sensor they forecast. An active one wins
    over an inactive one on the same sensor."""
    listing = await client.get_automations(mains_asset_id, include_child_assets=True)
    by_sensor: dict[int, dict] = {}
    for automation in listing:
        if automation.get("type") != "forecasting":
            continue
        details = await client.get_automation(automation["asset"], automation["id"])
        sensor_id = forecast_sensor_of(details)
        if sensor_id is None:
            continue
        known = by_sensor.get(sensor_id)
        if known is None or (automation.get("active") and not known.get("active")):
            by_sensor[sensor_id] = automation
    return by_sensor


async def find_irradiance_sensor(
    client, latitude: float | None, longitude: float | None, log: Callable
) -> IrradianceSensor | None:
    """Look up the nearest weather station's irradiance sensor among the
    public assets. None without a home location, or when the nearest one is
    too far away: neither changes by trying again, so the panels' automations
    go without a regressor. A failed lookup raises, so the caller can try
    again later; so does an answer without any station, as the stations may
    not be public yet. (0, 0) is Home Assistant's location left unset."""
    if latitude is None or longitude is None or (latitude == 0 and longitude == 0):
        log(
            "No home location in Home Assistant: PV forecasts without irradiance.",
            level="WARNING",
        )
        return None
    assets, _ = await client.request(
        uri="assets/public", method="GET", params={"fields": PUBLIC_ASSET_FIELDS}
    )
    if not isinstance(assets, list):
        raise TypeError(f"the public assets came as {type(assets).__name__}")
    found = nearest_irradiance_sensor(assets, latitude, longitude)
    if found is None:
        raise LookupError("no public weather station with irradiance")
    if found.distance_km > IRRADIANCE_MAX_DISTANCE_KM:
        log(
            f"The nearest weather station with irradiance, '{found.station}', is "
            f"{found.distance_km:.0f} km away, more than "
            f"{IRRADIANCE_MAX_DISTANCE_KM:.0f} km: PV forecasts without it.",
            level="WARNING",
        )
        return None
    log(
        f"Irradiance for the PV forecasts: '{found.station}' "
        f"(sensor {found.sensor_id}), {found.distance_km:.0f} km away."
    )
    return found


async def ensure_forecast_automations(
    client,
    mains_asset_id: int,
    targets: list[ForecastTarget],
    latitude: float | None,
    longitude: float | None,
    log: Callable,
    *,
    switched_off: set[int],
    last_try: bool = False,
) -> EnsureOutcome:
    """Give every target sensor a forecasting automation. Never raises.

    The outcome says whether the run is unfinished (the automations could
    not be read, a sensor's creation or switch-on failed, or a panel waits
    for the weather station lookup), and whether a panel waits for that
    lookup. On ``last_try`` a panel no longer waits: it is created without
    irradiance.

    ``switched_off`` holds the ids of the automations the app switched off
    itself; only those are switched back on, and leave the set when they are.
    An inactive one that is not in it was paused by someone else and stays
    as it is. One that is active again leaves the set too: someone switched
    it on, so a later pause is theirs, not the app's. So does one that no
    longer exists.
    """
    if client is None or mains_asset_id is None or not targets:
        return EnsureOutcome()
    try:
        by_sensor = await _automations_by_sensor(client, mains_asset_id)
    except InsufficientServerVersionError as e:
        log(f"No forecasting automations: {e}")
        return EnsureOutcome()
    except Exception as e:
        log(f"Reading the forecasting automations failed: {e}", level="WARNING")
        return EnsureOutcome(unfinished=True)
    # Keep only the ids among the automations just read. One not among them
    # was deleted, or its sensor has an active automation besides it (which
    # wins, and forecasts the sensor already), or its sensor cannot be read:
    # in each case there is nothing for the app to switch on. A removed
    # panel's stays, as its asset and automation remain.
    switched_off.intersection_update(a["id"] for a in by_sensor.values())

    irradiance = None
    lookup_failed = False
    if any(t.solar and t.sensor_id not in by_sensor for t in targets):
        try:
            irradiance = await find_irradiance_sensor(client, latitude, longitude, log)
        except Exception as e:
            if last_try:
                log(
                    f"Looking up a weather station failed again: {e}. New PV "
                    f"forecasting automations are made without irradiance, which "
                    f"is not added later; delete one in FlexMeasures to have it "
                    f"made again.",
                    level="WARNING",
                )
            else:
                lookup_failed = True
                log(
                    f"Looking up a weather station failed, new PV forecasting "
                    f"automations wait for the next run: {e}",
                    level="WARNING",
                )

    created = switched_on = paused = failed = postponed = 0
    for target in targets:
        existing = by_sensor.get(target.sensor_id)
        if existing is None and target.solar and lookup_failed:
            postponed += 1
            continue
        try:
            if existing is None:
                await _create(client, target, irradiance, log)
                created += 1
            elif existing.get("active"):
                switched_off.discard(existing["id"])
            elif existing["id"] in switched_off:
                await client.update_automation(
                    existing["asset"], existing["id"], active=True
                )
                switched_off.discard(existing["id"])
                switched_on += 1
                log(
                    f"Switched the forecasting automation {existing['id']} of "
                    f"'{target.label}' back on."
                )
            else:
                paused += 1
                log(
                    f"The forecasting automation {existing['id']} of "
                    f"'{target.label}' is paused on the server; left as it is."
                )
        except Exception as e:
            failed += 1
            log(
                f"Forecasting automation for '{target.label}' "
                f"(sensor {target.sensor_id}) failed: {e}",
                level="WARNING",
            )
    # One line also when nothing changed, so the log shows the check ran.
    there = len(targets) - created - switched_on - paused - failed - postponed
    log(
        f"Forecasting automations for {len(targets)} sensors: {created} created, "
        f"{switched_on} switched back on, {there} already there"
        f"{f', {paused} paused on the server' if paused else ''}"
        f"{f', {postponed} postponed' if postponed else ''}"
        f"{f', {failed} failed' if failed else ''}."
    )
    return EnsureOutcome(
        unfinished=bool(failed or postponed), waiting_for_station=bool(postponed)
    )


async def _create(client, target: ForecastTarget, irradiance, log: Callable) -> None:
    config = None
    if target.solar and irradiance is not None:
        config = {"future-regressors": [irradiance.sensor_id]}
    result = await client.add_automation(
        asset_id=target.asset_id,
        name=automation_name(target.label),
        cron=cron_for(target.sensor_id),
        automation_type="forecasting",
        parameters={"sensor": target.sensor_id},
        config=config,
    )
    log(
        f"Created forecasting automation {result.get('id')} for "
        f"'{target.label}' (sensor {target.sensor_id}), "
        f"cron '{cron_for(target.sensor_id)}'"
        f"{f', irradiance sensor {irradiance.sensor_id}' if config else ''}."
    )
    # The client logs these too, but on its own logger, which does not
    # reach the app's log.
    for warning in result.get("warnings") or []:
        log(f"FlexMeasures warns on that automation: {warning}", level="WARNING")


async def deactivate_forecast_automation(
    client,
    mains_asset_id: int,
    sensor_id: int,
    label: str,
    log: Callable,
    *,
    switched_off: set[int],
) -> bool:
    """Switch off the forecasting automation of a sensor that is no longer
    used (a removed panel's, a phase's that is gone) and add its id to
    ``switched_off``. One that is already inactive is not the app's to switch
    on later, so it is left out. Never raises.

    Returns whether it is done: switched off, or nothing to switch off. Not
    done without a connection or after a failure; the caller keeps it to
    try again, as the sensor is known nowhere else once it is gone."""
    if sensor_id is None:
        return True
    if client is None or mains_asset_id is None:
        return False
    try:
        existing = (await _automations_by_sensor(client, mains_asset_id)).get(sensor_id)
        if existing is None or not existing.get("active"):
            return True
        await client.update_automation(existing["asset"], existing["id"], active=False)
        switched_off.add(existing["id"])
        log(f"Switched off the forecasting automation {existing['id']} of '{label}'.")
        return True
    except InsufficientServerVersionError:
        return True
    except Exception as e:
        log(
            f"Switching off the forecasting automation of '{label}' failed: {e}",
            level="WARNING",
        )
        return False
