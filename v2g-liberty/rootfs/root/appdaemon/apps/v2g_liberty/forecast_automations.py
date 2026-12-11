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
panel is saved; a removed panel's automation is set inactive, not deleted.

What it never does:
- touch an automation that already forecasts a sensor (one Seita made by
  hand stays as it is), except to switch a panel's back on when the panel
  returns, since the app switched it off;
- let a failure stop anything else: a server without automations, a refusal
  or no connection is logged, and the app carries on.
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
    There is no maximum distance.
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
    public assets. None without a home location, without a station, or when
    the lookup fails; the panels' automations then go without a regressor."""
    if latitude is None or longitude is None:
        log("No home location in Home Assistant: PV forecasts without irradiance.")
        return None
    try:
        assets, _ = await client.request(
            uri="assets/public", method="GET", params={"fields": PUBLIC_ASSET_FIELDS}
        )
    except Exception as e:
        log(f"Looking up a weather station failed: {e}", level="WARNING")
        return None
    found = nearest_irradiance_sensor(
        assets if isinstance(assets, list) else [], latitude, longitude
    )
    if found is None:
        log("No public weather station with irradiance: PV forecasts without it.")
    else:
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
) -> None:
    """Give every target sensor a forecasting automation. Never raises."""
    if client is None or mains_asset_id is None or not targets:
        return
    try:
        by_sensor = await _automations_by_sensor(client, mains_asset_id)
    except InsufficientServerVersionError as e:
        log(f"No forecasting automations: {e}")
        return
    except Exception as e:
        log(f"Reading the forecasting automations failed: {e}", level="WARNING")
        return

    irradiance = None
    if any(t.solar and t.sensor_id not in by_sensor for t in targets):
        irradiance = await find_irradiance_sensor(client, latitude, longitude, log)

    created = switched_on = failed = 0
    for target in targets:
        existing = by_sensor.get(target.sensor_id)
        try:
            if existing is None:
                await _create(client, target, irradiance, log)
                created += 1
            elif target.solar and not existing.get("active"):
                await client.update_automation(
                    existing["asset"], existing["id"], active=True
                )
                switched_on += 1
                log(
                    f"Switched the forecasting automation {existing['id']} of "
                    f"'{target.label}' back on."
                )
        except Exception as e:
            failed += 1
            log(
                f"Forecasting automation for '{target.label}' "
                f"(sensor {target.sensor_id}) failed: {e}",
                level="WARNING",
            )
    # One line also when nothing changed, so the log shows the check ran.
    there = len(targets) - created - switched_on - failed
    log(
        f"Forecasting automations for {len(targets)} sensors: {created} created, "
        f"{switched_on} switched back on, {there} already there"
        f"{f', {failed} failed' if failed else ''}."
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
    for warning in result.get("warnings") or []:
        log(f"FlexMeasures warns on that automation: {warning}", level="WARNING")


async def deactivate_forecast_automation(
    client, mains_asset_id: int, sensor_id: int, label: str, log: Callable
) -> None:
    """Switch off the forecasting automation of a removed panel's sensor.
    Never raises."""
    if client is None or mains_asset_id is None or sensor_id is None:
        return
    try:
        existing = (await _automations_by_sensor(client, mains_asset_id)).get(sensor_id)
        if existing is None or not existing.get("active"):
            return
        await client.update_automation(existing["asset"], existing["id"], active=False)
        log(f"Switched off the forecasting automation {existing['id']} of '{label}'.")
    except InsufficientServerVersionError:
        return
    except Exception as e:
        log(
            f"Switching off the forecasting automation of '{label}' failed: {e}",
            level="WARNING",
        )
