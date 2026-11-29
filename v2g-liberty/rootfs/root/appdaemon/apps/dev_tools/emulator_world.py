"""The world the grid/PV emulator measures: a house and solar panels under a
real sun, with errors shaped like those of a real forecast.

A forecaster trained on what the emulator writes learns this world; the
reaction engine then sees the errors below as its deviation, as it would in
a real house. After Seita's suggestion for the shadow run:

- The sun: PV follows the solar elevation at the configured location
  (Utrecht by default), so the days have their real length; a panel never
  gives more than its peak power x sin(elevation) x 1.05.
- A slow drift: an AR(1) process with a correlation time of 20 minutes, 20 %
  of the PV (one sky for all panels) and 400 W on the house (spread equally
  over the phases).
- Events: clouds that take 20-80 % of the PV for 1-10 minutes, only with the
  sun above 5 degrees; a kettle (about 2 kW, 2-3 minutes) and an oven (2-3
  kW, 10-30 minutes) a few times a day in waking hours, each on one phase.
- Meter noise of +/-50 W per phase per tick.

Everything random comes from one ``random.Random(seed)``: with the same
seed, start time and tick, the same world comes out, so a day can be
replayed. Kept apart from AppDaemon so it can be tested on its own.

Dev-only, like the emulator.
"""

import math
import random
from dataclasses import dataclass, fields
from datetime import datetime, timedelta

from astral import Observer
from astral.sun import elevation

PHASES = (1, 2, 3)
PV_SENSOR_PREFIX = "sensor.emulated_pv_power_"

# The share of its peak power a panel gives with the sun straight above it,
# after the losses in cables, inverter and heat.
PERFORMANCE_RATIO = 0.85
# No drift takes a panel above this share of sin(elevation): the sun sets
# the limit.
SUN_LIMIT = 1.05
# Clouds only start with the sun some way above the horizon.
CLOUD_MIN_ELEVATION_DEG = 5.0
# A house never uses less than this per phase (fridge, router, standby).
STANDBY_W = 50.0
# Kettles and ovens are used between these hours, local time.
WAKING_HOURS = (7, 23)


@dataclass(frozen=True)
class WorldParams:
    """The location and the error model; each can be set under ``world:``
    in apps.yaml."""

    # Utrecht: the weather station whose irradiance FlexMeasures uses for
    # its PV forecasts.
    latitude: float = 52.09
    longitude: float = 5.12
    drift_tau_s: float = 20 * 60
    pv_drift: float = 0.20  # standard deviation, as a share of the PV
    house_drift_w: float = 400.0  # standard deviation, the house in total
    clouds_per_hour: float = 4.0
    kettles_per_day: float = 4.0
    ovens_per_day: float = 1.5
    meter_noise_w: float = 50.0  # +/- per phase per tick

    @classmethod
    def from_args(cls, args: dict | None) -> tuple["WorldParams", list[str]]:
        """The params from apps.yaml's ``world:``, and the keys it does not
        know (left out, for the caller to warn about)."""
        args = dict(args or {})
        known = {f.name for f in fields(cls)}
        params = cls(**{k: float(v) for k, v in args.items() if k in known})
        return params, sorted(set(args) - known)


@dataclass(frozen=True)
class Panel:
    """One emulated inverter, ``sensor.emulated_pv_power_<number>``; its
    power is split equally over its phases."""

    number: int
    peak_wp: float
    phases: tuple[int, ...]


def panels_from(fallback: list[dict], settings: list[dict]) -> list[Panel]:
    """The panels to emulate. A solar panel in V2G Liberty's settings that
    reads an emulated sensor sets that panel's peak power and phases, so the
    meter and the settings agree; the panels of apps.yaml (``fallback``) fill
    in the numbers the settings do not name, so a sensor exists before it is
    chosen in the solar panel dialog."""
    panels = {
        number: Panel(number, float(panel.get("peak_wp", 5000)), _phases_of(panel))
        for number, panel in enumerate(fallback or [], start=1)
    }
    for panel in settings or []:
        number = _emulated_number(panel.get("power_entity_id"))
        if number is None:
            continue
        peak_wp = panel.get("peak_power_wp") or (
            panels[number].peak_wp if number in panels else 5000
        )
        panels[number] = Panel(number, float(peak_wp), _phases_of(panel))
    return [panels[number] for number in sorted(panels)]


def _phases_of(panel: dict) -> tuple[int, ...]:
    """As the data monitor attributes it: a three-phase panel feeds all
    three phases, a one-phase panel its own; an unknown phase counts as L1."""
    if panel.get("phases") == 3:
        return PHASES
    phase = panel.get("connected_to_phase")
    return (phase,) if phase in PHASES else (1,)


def _emulated_number(entity_id) -> int | None:
    if not isinstance(entity_id, str) or not entity_id.startswith(PV_SENSOR_PREFIX):
        return None
    suffix = entity_id[len(PV_SENSOR_PREFIX) :]
    return int(suffix) if suffix.isdigit() and int(suffix) > 0 else None


def house_profile_factor(now: datetime) -> float:
    """The household's day profile, local time: peaks in the morning and the
    evening, low at night."""
    hour = now.hour + now.minute / 60
    if 7 <= hour < 9 or 17 <= hour < 21:
        return 1.5
    if hour >= 23 or hour < 6:
        return 0.5
    return 1.0


class Drift:
    """An AR(1) process of unit variance: each value keeps exp(-dt/tau) of
    the last and adds fresh noise, so values tau apart correlate by 1/e."""

    def __init__(self, rng: random.Random, tau_s: float):
        self._rng = rng
        self._tau_s = tau_s
        self.value = rng.gauss(0.0, 1.0)  # start in the stationary state

    def step(self, dt_s: float) -> float:
        keep = math.exp(-dt_s / self._tau_s)
        self.value = keep * self.value + math.sqrt(1 - keep * keep) * self._rng.gauss(
            0.0, 1.0
        )
        return self.value


@dataclass(frozen=True)
class Event:
    """A cloud (``depth``: the share of the PV it takes) or an appliance
    (``power_w`` on ``phase``), until ``ends_at``."""

    kind: str  # "cloud", "kettle" or "oven"
    ends_at: datetime
    depth: float = 0.0
    power_w: float = 0.0
    phase: int = 0

    def describe(self) -> str:
        if self.kind == "cloud":
            return f"cloud taking {self.depth:.0%} of the PV"
        return f"{self.kind} {self.power_w:.0f} W on L{self.phase}"

    def minutes_left(self, now: datetime) -> float:
        return (self.ends_at - now).total_seconds() / 60


@dataclass(frozen=True)
class Tick:
    """One tick of the world, in W, consumption positive."""

    house_w: dict[int, float]  # per phase: profile + drift + appliances + noise
    pv_w: dict[int, float]  # per panel number
    pv_by_phase: dict[int, float]
    elevation_deg: float
    active: tuple[Event, ...]  # in progress, this tick's included
    started: tuple[Event, ...]  # began this tick


class World:
    """The house and the panels, one step per tick."""

    def __init__(self, base_load_w: dict[int, float], params: WorldParams, seed: int):
        self.params = params
        self.seed = seed
        self._base_load_w = base_load_w
        self._observer = Observer(latitude=params.latitude, longitude=params.longitude)
        self._rng = random.Random(seed)
        self._house_drift = Drift(self._rng, params.drift_tau_s)
        self._pv_drift = Drift(self._rng, params.drift_tau_s)
        self._events: list[Event] = []

    def step(self, now: datetime, dt_s: float, panels: list[Panel]) -> Tick:
        """The world at ``now`` (time zone aware, local), ``dt_s`` after the
        previous step. The draws come in a fixed order, so the same inputs
        give the same world."""
        p = self.params
        self._events = [e for e in self._events if e.ends_at > now]
        house_x = self._house_drift.step(dt_s)
        pv_x = self._pv_drift.step(dt_s)
        sun_deg = elevation(self._observer, now)
        started = self._start_events(now, dt_s, sun_deg)
        self._events.extend(started)
        noise = {
            phase: self._rng.uniform(-p.meter_noise_w, p.meter_noise_w)
            for phase in PHASES
        }

        appliances = dict.fromkeys(PHASES, 0.0)
        cloud = 1.0
        for event in self._events:
            if event.kind == "cloud":
                cloud *= 1 - event.depth
            else:
                appliances[event.phase] += event.power_w

        factor = house_profile_factor(now)
        drift_w = p.house_drift_w * house_x / len(PHASES)
        house_w = {
            phase: max(
                STANDBY_W, self._base_load_w[phase] * factor + drift_w + noise[phase]
            )
            + appliances[phase]
            for phase in PHASES
        }

        sun = max(0.0, math.sin(math.radians(sun_deg)))
        share = sun * PERFORMANCE_RATIO * max(0.0, 1 + p.pv_drift * pv_x) * cloud
        share = min(share, sun * SUN_LIMIT)
        pv_w = {panel.number: panel.peak_wp * share for panel in panels}
        pv_by_phase = dict.fromkeys(PHASES, 0.0)
        for panel in panels:
            for phase in panel.phases:
                pv_by_phase[phase] += pv_w[panel.number] / len(panel.phases)

        return Tick(
            house_w=house_w,
            pv_w=pv_w,
            pv_by_phase=pv_by_phase,
            elevation_deg=sun_deg,
            active=tuple(self._events),
            started=tuple(started),
        )

    def _start_events(self, now: datetime, dt_s: float, sun_deg: float) -> list[Event]:
        """Each kind starts as a Poisson process at its rate per tick. Every
        draw is made every tick, used or not: a replayed tick on the other
        side of a threshold (the sun at 5 degrees, 7:00) then changes only
        that tick, not the rest of the run."""
        p = self.params
        rng = self._rng
        started = []
        chance = rng.random()
        duration_s = rng.uniform(60, 600)
        depth = rng.uniform(0.2, 0.8)
        if (
            sun_deg > CLOUD_MIN_ELEVATION_DEG
            and chance < p.clouds_per_hour * dt_s / 3600
        ):
            ends_at = now + timedelta(seconds=duration_s)
            started.append(Event("cloud", ends_at, depth=depth))
        waking = WAKING_HOURS[0] <= now.hour < WAKING_HOURS[1]
        waking_s = (WAKING_HOURS[1] - WAKING_HOURS[0]) * 3600
        for kind, per_day, power_range, duration_range in (
            ("kettle", p.kettles_per_day, (1800, 2200), (120, 180)),
            ("oven", p.ovens_per_day, (2000, 3000), (600, 1800)),
        ):
            chance = rng.random()
            duration_s = rng.uniform(*duration_range)
            power_w = rng.uniform(*power_range)
            phase = rng.choice(PHASES)
            if waking and chance < per_day * dt_s / waking_s:
                ends_at = now + timedelta(seconds=duration_s)
                started.append(Event(kind, ends_at, power_w=power_w, phase=phase))
        return started
