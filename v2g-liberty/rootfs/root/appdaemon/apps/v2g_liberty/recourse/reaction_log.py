"""How the reaction rules would steer the charger, logged to FlexMeasures.

The engine runs in shadow (engine.py): it computes a setpoint on every meter
sample and writes nothing to the charger. Before live mode can follow those
setpoints, we need to know how often the charger would switch between
charging, idle and discharging, how often it would get a new setpoint, and
how far it would move from the plan, across many households. This module
counts that from the engine's ``reaction_sample`` events, per five-minute
interval as the data monitor concludes them, and posts it to five sensors on
the installation's Mains Connection once an hour:

- **Reaction switch** (instantaneous, dimensionless): one event per change of
  mode of the setpoint, with the new mode as its value: -1 discharging, 0
  idle, 1 charging. No dwell, so any dwell can be applied afterwards. The
  first sample of every covered stretch gets an event too, so that the kind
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
phases the sum is briefly half-updated, for milliseconds up to some tens of
them, also across a second's boundary. So a sample counts only once it has
stood SETTLE_S, until the next sample came; one replaced sooner is dropped,
unless nothing has counted for MAX_UNSETTLED_S, as with a meter that sends
more than four updates a second: then the newest counts all the same.
A counted sample holds until the next one, for at most HOLD_MAX_S: the
engine's stale limit, after which it follows the plan without evaluating
samples. A longer gap ends the stretch.

Every second counts for the five-minute interval it lies in, by the
sample's time, counted in UTC: in local time the hour in which the clock
goes back would fall twice into the same intervals. The data monitor closes
an interval a moment after its end, and skips one that is too short, after a
restart, or that it could not store: the sums of a skipped interval are
dropped, not added to the next.
An interval without coverage is posted as coverage only, so that it does not
read as following the plan.

Once an hour, when the interval that ends on the whole hour is concluded (or
the first interval of a later hour, if that one was skipped), the hour's
figures go as one JSON post per sensor, a post per unbroken run of intervals,
and the hour's events as one CSV file per sensor. FlexMeasures asked for
this: every post becomes a job on its ingestion queue, and nobody needs these
figures within the hour. The posts wait a delay drawn per start between the
bounds of POST_DELAY_S, so that installations do not all post at the same
moment, and come after the regular interval data, which the schedules
depend on. The event times keep their milliseconds: rounded to whole
seconds, two events in one second would get the same time, and the server
refuses the whole file for that.

Posting is best effort: no database, and a post that fails is tried once
more RETRY_AFTER_S later, so that a server that restarts around the hour
does not cost every installation the hour; then it is dropped. So are the
figures not yet posted when the app stops. Failures are logged at most once
an hour. If the server refuses
a post of these sensors (a 4xx other than 401 or 429), the sender stops until
the app next starts, so FlexMeasures can switch it off for every installation.
The sensors are created after the other grid sensors, in the background and
apart from them (v2g_globals): a refusal there leaves the grid connection as
it is. They are not shown on the asset's page.
"""

from __future__ import annotations

import asyncio
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from .. import constants as c
from ..log_wrapper import get_class_method_logger
from .engine import REACTION_SAMPLE_EVENT, STALE_AFTER_S

# A new setpoint counts as a write once it is this far from the last one.
WRITE_STEP_W = 200
# A sample holds until the next one for at most this long.
HOLD_MAX_S = STALE_AFTER_S
# A sample counts once it has stood this long: between the updates of two
# phases the sum is half-updated for milliseconds up to some tens of them.
SETTLE_S = 0.25
# Unless nothing has counted for this long: then the newest sample counts.
MAX_UNSETTLED_S = 2.0
FAILURE_LOG_EVERY = timedelta(hours=1)
# The figures and events go to FlexMeasures once per this period,
POST_EVERY_S = 3600
# this long after its end, drawn per start between these bounds,
POST_DELAY_S = (60, 240)
# and a post that failed once more, this long after.
RETRY_AFTER_S = 300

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


@dataclass
class _Bucket:
    """The sums of one interval, in seconds and watt-hours."""

    covered_s: float = 0.0
    deviation_wh: float = 0.0
    other_mode_s: float = 0.0


class ReactionLog:
    """The counting, synchronous and without I/O. See the module docstring."""

    def __init__(self, interval: timedelta = timedelta(minutes=5)):
        self._interval_s = int(interval.total_seconds())
        # The newest sample, until it has stood SETTLE_S: (time, setpoint, plan).
        self._pending: tuple[datetime, float, float] | None = None
        # The last settled sample, which holds until the next.
        self._held: tuple[datetime, float, float] | None = None
        # The first sample replaced unsettled since the last one counted.
        self._unsettled_since: datetime | None = None
        self._integrated_until: datetime | None = None
        self._mode: int | None = None
        self._written_w: float | None = None
        self._switches: list[tuple[datetime, int]] = []
        self._writes: list[tuple[datetime, float]] = []
        # Sums per interval, by the interval's start in epoch seconds.
        self._buckets: dict[int, _Bucket] = {}

    def add_sample(self, time: datetime, setpoint_w: float, plan_w: float):
        """A newer sample settles the one before it if that one stood at
        least SETTLE_S, or if nothing has counted for MAX_UNSETTLED_S; else
        it replaces it, as a half-updated sum."""
        time = time.astimezone(UTC)
        pending = self._pending
        if pending is not None:
            unsettled_since = self._unsettled_since or pending[0]
            if (time - pending[0]).total_seconds() >= SETTLE_S or (
                time - unsettled_since
            ).total_seconds() >= MAX_UNSETTLED_S:
                self._read(*pending)
                self._unsettled_since = None
            else:
                self._unsettled_since = unsettled_since
        self._pending = (time, float(setpoint_w), float(plan_w))

    def close(self, interval_start: datetime) -> IntervalFigures:
        """The figures of the interval that starts at ``interval_start``.
        Each second counts for the interval it lies in, also when the data
        monitor skipped an interval or concludes this one a moment late; the
        sums of earlier intervals that were never closed are dropped."""
        interval_start = interval_start.astimezone(UTC)
        interval_end = interval_start + timedelta(seconds=self._interval_s)
        pending = self._pending
        if (
            pending is not None
            and pending[0] + timedelta(seconds=SETTLE_S) <= interval_end
        ):
            # Nothing newer came, so it stood until the end of the interval.
            self._read(*pending)
            self._pending = None
            self._unsettled_since = None
        self._integrate(interval_end)
        key = self._key(interval_start)
        bucket = self._buckets.pop(key, _Bucket())
        self._buckets = {k: b for k, b in self._buckets.items() if k > key}
        return IntervalFigures(
            deviation_kwh=round(bucket.deviation_wh / 1000, 4),
            other_mode_pct=round(
                min(100.0, 100 * bucket.other_mode_s / self._interval_s), 1
            ),
            coverage_pct=round(
                min(100.0, 100 * bucket.covered_s / self._interval_s), 1
            ),
        )

    def take_events(
        self,
    ) -> tuple[list[tuple[datetime, int]], list[tuple[datetime, float]]]:
        """The switch and write events since the last call, oldest first."""
        switches, writes = self._switches, self._writes
        self._switches, self._writes = [], []
        return switches, writes

    def _key(self, time: datetime) -> int:
        epoch = int(time.timestamp())
        return epoch - epoch % self._interval_s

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
        """Count the held sample from where the counting stopped up to
        ``until``, at most HOLD_MAX_S after it, each part in the interval it
        lies in."""
        if self._held is None:
            return
        held_at, setpoint_w, plan_w = self._held
        start = held_at
        if self._integrated_until is not None and self._integrated_until > start:
            start = self._integrated_until
        end = min(until, held_at + timedelta(seconds=HOLD_MAX_S))
        other_mode = mode_of(setpoint_w) != mode_of(plan_w)
        deviation_w = abs(setpoint_w - plan_w)
        while start < end:
            key = self._key(start)
            boundary = datetime.fromtimestamp(key + self._interval_s, tz=start.tzinfo)
            part_end = min(end, boundary)
            dt_s = (part_end - start).total_seconds()
            bucket = self._buckets.setdefault(key, _Bucket())
            bucket.covered_s += dt_s
            bucket.deviation_wh += deviation_w * dt_s / 3600
            if other_mode:
                bucket.other_mode_s += dt_s
            start = part_end
        if self._integrated_until is None or end > self._integrated_until:
            self._integrated_until = end


def _hour_of(time: datetime) -> int:
    """The hour ``time`` lies in, in epoch seconds."""
    epoch = int(time.timestamp())
    return epoch - epoch % POST_EVERY_S


def _runs(
    intervals: list[tuple[str, datetime, IntervalFigures]],
) -> list[list[tuple[str, datetime, IntervalFigures]]]:
    """``intervals`` split where one does not follow on the one before."""
    interval = timedelta(minutes=c.FM_EVENT_RESOLUTION_IN_MINUTES)
    runs: list[list[tuple[str, datetime, IntervalFigures]]] = []
    for item in intervals:
        if runs and item[1] == runs[-1][-1][1] + interval:
            runs[-1].append(item)
        else:
            runs.append([item])
    return runs


class ReactionLogSender:
    """Feeds the log from the engine's samples, closes an interval when the
    data monitor concludes it, and posts the figures and events once an
    hour. See the module docstring."""

    fm_client_app = None

    def __init__(self, hass, event_bus):
        self.hass = hass
        self.event_bus = event_bus
        self.log = ReactionLog(timedelta(minutes=c.FM_EVENT_RESOLUTION_IN_MINUTES))
        self._log = get_class_method_logger(module_name="reaction_log")
        self._interval = timedelta(minutes=c.FM_EVENT_RESOLUTION_IN_MINUTES)
        self._stopped = False
        self._last_failure_logged: datetime | None = None
        # The concluded intervals not yet posted, all of one hour: the data
        # monitor's timestamp, its start and its figures.
        self._unposted: list[tuple[str, datetime, IntervalFigures]] = []
        self._post_delay_s = random.uniform(*POST_DELAY_S)
        # The hours being posted, kept so that their tasks are not collected.
        self._post_tasks: set[asyncio.Task] = set()

    async def initialize(self):
        # Before the engine sees its first sample, which comes after the
        # settings kick-off starts the data monitor.
        self.event_bus.add_event_listener(REACTION_SAMPLE_EVENT, self._on_sample)
        self.event_bus.add_event_listener(
            "interval_concluded", self._on_interval_concluded
        )
        self._log(
            "Reaction log initialised, posting each hour "
            f"{self._post_delay_s:.0f} s after it ends."
        )

    def _on_sample(self, time: datetime, setpoint_w: float, plan_w: float, **kwargs):
        self.log.add_sample(time, setpoint_w, plan_w)

    async def _on_interval_concluded(self, timestamp: str, **kwargs):
        # Nothing here awaits: the posting runs in a task of its own, so an
        # interval concluded while an hour is still being posted is added in
        # its place.
        start = datetime.fromisoformat(timestamp)
        figures = self.log.close(start)
        if self._unposted and _hour_of(self._unposted[0][1]) != _hour_of(start):
            # The interval that ends the earlier hour was skipped.
            self._send_the_hour()
        self._unposted.append((timestamp, start, figures))
        end = start + self._interval
        if int(end.timestamp()) % POST_EVERY_S == 0:
            self._send_the_hour()

    def _send_the_hour(self):
        """Take the hour's figures and events and post them in a task."""
        intervals, self._unposted = self._unposted, []
        switches, writes = self.log.take_events()
        ids = c.FM_REACTION_LOG_SENSOR_IDS
        if self._stopped or not ids or self.fm_client_app is None:
            return
        posts = self._posts(intervals, switches, writes)
        task = asyncio.create_task(self._post(posts))
        self._post_tasks.add(task)
        task.add_done_callback(self._post_tasks.discard)

    @staticmethod
    def _posts(intervals, switches, writes) -> list[tuple[str, dict]]:
        """(key, the data for post_reaction_data) of every post of the hour."""
        minutes = c.FM_EVENT_RESOLUTION_IN_MINUTES

        def post(key: str, run: list, figure: str) -> tuple[str, dict]:
            return key, {
                "start": run[0][0],
                "duration": f"PT{len(run) * minutes}M",
                "values": [getattr(f, figure) for _, _, f in run],
            }

        posts = [post(COVERAGE, run, "coverage_pct") for run in _runs(intervals)]
        # Without coverage, 0 kWh and 0 % would read as following the plan.
        covered = [item for item in intervals if item[2].coverage_pct > 0]
        for run in _runs(covered):
            posts.append(post(DEVIATION, run, "deviation_kwh"))
            posts.append(post(OTHER_MODE, run, "other_mode_pct"))
        if switches:
            posts.append((SWITCH, {"events": switches}))
        if writes:
            posts.append((WRITE, {"events": writes}))
        return posts

    async def _post(self, posts: list[tuple[str, dict]]):
        await asyncio.sleep(self._post_delay_s)
        failed = await self._try(posts)
        if not failed:
            return
        await asyncio.sleep(RETRY_AFTER_S)
        failed = await self._try(failed)
        if failed:
            self._log_failure(SENSORS[failed[0][0]][0])

    async def _try(self, posts: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
        """Post each; the ones that failed, none once the server refused."""
        failed = []
        for key, data in posts:
            sensor_id = c.FM_REACTION_LOG_SENSOR_IDS.get(key)
            if self._stopped:
                return []
            if not sensor_id:
                continue
            result = await self.fm_client_app.post_reaction_data(
                sensor_id, uom=SENSORS[key][2], **data
            )
            if self._stopped:
                return []
            if result == "refused":
                self._stopped = True
                self._log(
                    f"FlexMeasures refused the {SENSORS[key][0]} data; the reaction "
                    "log stops until the app next starts.",
                    level="WARNING",
                )
                return []
            if result != "ok":
                failed.append((key, data))
        return failed

    def _log_failure(self, name: str):
        now = datetime.now().astimezone()
        if (
            self._last_failure_logged is not None
            and now - self._last_failure_logged < FAILURE_LOG_EVERY
        ):
            return
        self._last_failure_logged = now
        self._log(
            f"Could not send the {name} data to FlexMeasures, also not on a "
            "second try; that hour is dropped. Logged at most once an hour.",
            level="WARNING",
        )
