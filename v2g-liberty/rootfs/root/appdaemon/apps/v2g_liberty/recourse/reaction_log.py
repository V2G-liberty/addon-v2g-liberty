"""How the reaction rules would steer the charger, logged to FlexMeasures.

The engine runs in shadow (engine.py): it computes a setpoint on every meter
sample and writes nothing to the charger. Before live mode can follow those
setpoints, we need to know how often the charger would switch between
charging, idle and discharging, how often it would get a new setpoint, and
how far it would move from the plan, across many households. This module
counts that from the engine's ``reaction_sample`` events and posts it to five
sensors on the installation's Mains Connection, every five minutes, when the
data monitor concludes an interval:

- **Reaction switch** (instantaneous, dimensionless): one event per change of
  mode of the setpoint, with the new mode as its value: -1 discharging, 0
  idle, 1 charging. No dwell, so any dwell can be applied afterwards. The
  first second of every covered stretch gets an event too, so that the kind
  of every switch follows from the event before it; such a start lies right
  after a gap in coverage.
- **Reaction write** (instantaneous, kW): one event whenever the setpoint has
  moved WRITE_STEP_W or more since the last event, with the new setpoint as
  its value; also at the start of every covered stretch, as live mode would
  write a first setpoint there.
- **Reaction deviation** (5 minutes, kWh): the energy of |setpoint - plan|.
- **Reaction other mode** (5 minutes, %): the share of the interval in which
  the setpoint's mode differs from the plan's.
- **Reaction coverage** (5 minutes, %): the share of the interval with a
  verdict: rules installed, a fresh meter, the charger's power known.

The engine evaluates every phase sample, and between the updates of two
phases the sum is briefly half-updated. So the log reads one sample per
second, the last one of that second, as the probes did: a switch shorter than
a second is not one. Each such sample holds until the next, for at most
HOLD_MAX_S: the engine's stale limit, after which it follows the plan without
evaluating samples. A longer gap ends the stretch.

The figures of an interval are closed when the data monitor concludes it,
a moment after the five-minute boundary; the samples of that moment count
for the interval just closed. Coverage is capped at 100 %.

Posting is best effort: no database, no catch-up, an interval that fails is
dropped, and failures are logged at most once an hour. If the server refuses
a post of these sensors (a 4xx other than 401 or 429), the sender stops until
the app next starts, so FlexMeasures can switch it off for every installation.
The sensors are created with the other grid sensors (v2g_globals) and are not
shown on the asset's page.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from .. import constants as c
from ..log_wrapper import get_class_method_logger
from .engine import REACTION_SAMPLE_EVENT, STALE_AFTER_S

# A new setpoint counts as a write once it is this far from the last one.
WRITE_STEP_W = 200
# A sample holds until the next one for at most this long.
HOLD_MAX_S = STALE_AFTER_S
FAILURE_LOG_EVERY = timedelta(hours=1)

# Keys of c.FM_REACTION_LOG_SENSOR_IDS, with each sensor's name, resolution
# and unit in FlexMeasures.
SWITCH = "switch"
WRITE = "write"
DEVIATION = "deviation"
OTHER_MODE = "other_mode"
COVERAGE = "coverage"
SENSORS = {
    SWITCH: ("Reaction switch", "PT0M", "dimensionless"),
    WRITE: ("Reaction write", "PT0M", "kW"),
    DEVIATION: ("Reaction deviation", "PT5M", "kWh"),
    OTHER_MODE: ("Reaction other mode", "PT5M", "%"),
    COVERAGE: ("Reaction coverage", "PT5M", "%"),
}


def mode_of(power_w: float) -> int:
    """1 charging, -1 discharging, 0 idle."""
    return (power_w > 0) - (power_w < 0)


@dataclass(frozen=True)
class IntervalFigures:
    deviation_kwh: float
    other_mode_pct: float
    coverage_pct: float


class ReactionLog:
    """The counting, synchronous and without I/O. See the module docstring."""

    def __init__(self, interval: timedelta = timedelta(minutes=5)):
        self._interval_s = interval.total_seconds()
        # The last sample of the second being read: (second, setpoint, plan).
        self._pending: tuple[datetime, float, float] | None = None
        # The last second read, which holds until the next.
        self._held: tuple[datetime, float, float] | None = None
        self._integrated_until: datetime | None = None
        self._mode: int | None = None
        self._written_w: float | None = None
        self._switches: list[tuple[datetime, int]] = []
        self._writes: list[tuple[datetime, float]] = []
        self._deviation_wh = 0.0
        self._other_mode_s = 0.0
        self._covered_s = 0.0

    def add_sample(self, time: datetime, setpoint_w: float, plan_w: float):
        second = time.replace(microsecond=0)
        if self._pending is not None and second != self._pending[0]:
            self._read(*self._pending)
        self._pending = (second, float(setpoint_w), float(plan_w))

    def close(self, interval_end: datetime) -> IntervalFigures:
        """The figures of the interval that ends at ``interval_end``; the
        next interval starts from zero. A second waiting to be read is
        complete once the interval it lies in has ended."""
        if self._pending is not None and self._pending[0] < interval_end:
            self._read(*self._pending)
            self._pending = None
        self._integrate(interval_end)
        figures = IntervalFigures(
            deviation_kwh=round(self._deviation_wh / 1000, 4),
            other_mode_pct=round(
                min(100.0, 100 * self._other_mode_s / self._interval_s), 1
            ),
            coverage_pct=round(min(100.0, 100 * self._covered_s / self._interval_s), 1),
        )
        self._deviation_wh = self._other_mode_s = self._covered_s = 0.0
        return figures

    def take_events(
        self,
    ) -> tuple[list[tuple[datetime, int]], list[tuple[datetime, float]]]:
        """The switch and write events since the last call, oldest first."""
        switches, writes = self._switches, self._writes
        self._switches, self._writes = [], []
        return switches, writes

    def _read(self, t: datetime, setpoint_w: float, plan_w: float):
        self._integrate(t)
        held = self._held
        new_stretch = held is None or (t - held[0]).total_seconds() > HOLD_MAX_S
        mode = mode_of(setpoint_w)
        if new_stretch or mode != self._mode:
            self._switches.append((t, mode))
            self._mode = mode
        if new_stretch or abs(setpoint_w - self._written_w) >= WRITE_STEP_W:
            self._writes.append((t, round(setpoint_w / 1000, 3)))
            self._written_w = setpoint_w
        self._held = (t, setpoint_w, plan_w)

    def _integrate(self, until: datetime):
        """Count the held second from where the counting stopped up to
        ``until``, at most HOLD_MAX_S after it was read."""
        if self._held is None:
            return
        held_at, setpoint_w, plan_w = self._held
        start = held_at
        if self._integrated_until is not None and self._integrated_until > start:
            start = self._integrated_until
        end = min(until, held_at + timedelta(seconds=HOLD_MAX_S))
        if end <= start:
            return
        dt_s = (end - start).total_seconds()
        self._covered_s += dt_s
        self._deviation_wh += abs(setpoint_w - plan_w) * dt_s / 3600
        if mode_of(setpoint_w) != mode_of(plan_w):
            self._other_mode_s += dt_s
        self._integrated_until = end


class ReactionLogSender:
    """Feeds the log from the engine's samples and posts its figures when the
    data monitor concludes an interval. See the module docstring."""

    fm_client_app = None

    def __init__(self, hass, event_bus):
        self.hass = hass
        self.event_bus = event_bus
        self.log = ReactionLog(timedelta(minutes=c.FM_EVENT_RESOLUTION_IN_MINUTES))
        self._log = get_class_method_logger(module_name="reaction_log")
        self._stopped = False
        self._last_failure_logged: datetime | None = None

    async def initialize(self):
        # Before the engine sees its first sample, which comes after the
        # settings kick-off starts the data monitor.
        self.event_bus.add_event_listener(REACTION_SAMPLE_EVENT, self._on_sample)
        self.event_bus.add_event_listener(
            "interval_concluded", self._on_interval_concluded
        )
        self._log("Reaction log initialised.")

    def _on_sample(self, time: datetime, setpoint_w: float, plan_w: float, **kwargs):
        self.log.add_sample(time, setpoint_w, plan_w)

    async def _on_interval_concluded(self, timestamp: str, **kwargs):
        start = datetime.fromisoformat(timestamp)
        duration = timedelta(minutes=c.FM_EVENT_RESOLUTION_IN_MINUTES)
        figures = self.log.close(start + duration)
        switches, writes = self.log.take_events()
        ids = c.FM_REACTION_LOG_SENSOR_IDS
        if self._stopped or not ids or self.fm_client_app is None:
            return
        posts = [
            (DEVIATION, {"values": [figures.deviation_kwh]}),
            (OTHER_MODE, {"values": [figures.other_mode_pct]}),
            (COVERAGE, {"values": [figures.coverage_pct]}),
        ]
        if switches:
            posts.append((SWITCH, {"events": switches}))
        if writes:
            posts.append((WRITE, {"events": writes}))
        for key, data in posts:
            sensor_id = ids.get(key)
            if not sensor_id:
                continue
            result = await self.fm_client_app.post_reaction_data(
                sensor_id,
                uom=SENSORS[key][2],
                start=timestamp,
                duration=f"PT{c.FM_EVENT_RESOLUTION_IN_MINUTES}M",
                **data,
            )
            if self._stopped:
                return
            if result == "refused":
                self._stopped = True
                self._log(
                    f"FlexMeasures refused the {SENSORS[key][0]} data; the reaction "
                    "log stops until the app next starts.",
                    level="WARNING",
                )
                return
            if result != "ok":
                self._log_failure(SENSORS[key][0])

    def _log_failure(self, name: str):
        now = datetime.now().astimezone()
        if (
            self._last_failure_logged is not None
            and now - self._last_failure_logged < FAILURE_LOG_EVERY
        ):
            return
        self._last_failure_logged = now
        self._log(
            f"Could not send the {name} data to FlexMeasures; that interval is "
            "dropped. Logged at most once an hour.",
            level="WARNING",
        )
