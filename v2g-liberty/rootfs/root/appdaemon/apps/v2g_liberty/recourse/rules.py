"""The reaction rules FlexMeasures may serve with a schedule.

The design calls them recourse rules. Next to ``values`` a schedule may
carry a ``reaction`` array: one rule per slot, ``{reference, curve}``, and
for older clients also ``react`` and ``band``. The rule says how the device
may deviate from its plan when the uncontrolled part of the house differs
from the power the plan is balanced against (the deviation from the balance
point)::

    deviation = (meter - realised device power) - reference
    setpoint = curve(deviation)

or, for a rule without a curve::

    setpoint = p - react * deviation, held inside the band

This module is the contract: the dataclasses, the parser that checks a
schedule's rules against it, and ``react()``, the pure function the engine
applies on every meter sample. The JSON fixtures in
``tests/v2g_liberty/fixtures/fm/`` are the examples the contract is tested
against. Nothing here talks to FlexMeasures or to the charger, and nothing
here keeps state. A rule with a curve is evaluated by the flexmeasures-client's
own ``ReactionRule``, ``react()`` and ``unabsorbed()``, so the app reads a
curve exactly as the client does.

The contract, as agreed with Seita (kick-off document, 24 and 26 November
2026):

- The opt-in is ``"react": true`` on the device's flex-model item, in the
  trigger or stored on the asset. The flex-context changes not at all.
  Without the opt-in the schedule is today's: no array.
- ``reaction`` has exactly one entry per value, at the schedule's start and
  resolution. An absent array means no rules.
- ``reference``: the uncontrolled power the plan is balanced against, import
  positive: the forecast, or the balance point where the device's modes keep
  the plan from balancing the connection exactly (Seita, 26 November). A
  number, never null: 0.0 when there was no forecast.
- ``react``: 0 (follow the plan whatever the house does) or 1 (absorb the
  deviation one to one). Shares in between are reserved for later; the
  parser accepts [0, 1] and refuses anything outside, so a sign error on
  either side can never amplify a deviation.
- ``band``: the device powers the slot allows, as ascending ``[lo, hi]``
  ranges of finite numbers. The planner requires a power capacity for
  every device, so it never serves an open (``null``) side; one is refused,
  as the client does. Never empty: a device that must follow its plan gets
  ``[[p, p]]`` with ``react`` 0, which is also what a band that leaves no
  room comes with. That pairing is the planner's; the parser does not
  check it, a point band fixes the setpoint whatever the share. A charger
  with operation modes gets a list that leaves out its dead zone.
- Nothing per slot about sensors or retriggers: the meter is the one the
  flex-context already names, and retriggering on a band exit is on by
  default.
- The plan lies inside its own band: with no deviation the device follows
  its plan exactly. The parser enforces it, with half a watt of tolerance
  for rounding between ``values`` and the band's edges.
- A setpoint in a hole between two ranges, the charger's dead zone, takes
  the edge on the side of the range that holds the plan: the mode the
  device is in while it follows its plan, which it always does in shadow
  and under live mode's default policy of holding the plan's mode within
  a slot. A setpoint inside another range is returned as is; it asks for a
  mode change, and whether to follow that, with the hysteresis that takes,
  is the engine's policy, not the rule's (Seita, 26 November, amending the
  earlier "nearest edge").
- Numbers are plain and finite, in the schedule's ``unit``, at full
  precision. This module converts them to W.
- Signs: device power positive is consumption (charging), meter power
  positive is import.
- A FlexMeasures without the feature rejects ``react`` with HTTP 422, so
  nothing new goes into the trigger until the server version says it can.
- ``curve``: since FlexMeasures 1.2.0 every rule carries a response curve
  of ``[deviation, setpoint]`` pairs with ascending deviations, linear
  between the points and flat beyond them; a deviation listed twice is a
  jump between two modes. The curve is the rule: ``react`` and ``band``
  follow from it and are sent only for older clients, so with a curve they
  are not read. The band is what the curve reaches, one range per mode, so
  float noise around a jump cannot merge two modes or cut a band in two.
  The share is 1 for a curve that moves and 0 for a flat one, which
  follows the plan: for the log and the sensor only. A rule without a
  curve, from an older server, is read from ``react`` and ``band`` as
  above; an absent or null ``curve`` is no curve, an empty one is refused.
  ``ReactionSchedule.rules_with_curve`` says how many rules come with a
  curve.
"""

import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import isodate
from flexmeasures_client.reaction import InvalidReactionError as _ClientInvalidReaction
from flexmeasures_client.reaction import ReactionRule as CurveRule
from flexmeasures_client.reaction import react as curve_react
from flexmeasures_client.reaction import unabsorbed

_UNIT_TO_W = {"W": 1.0, "kW": 1_000.0, "MW": 1_000_000.0}

# Rounding between ``values`` and the band's edges: the schedule is served in
# MW at full precision, the charger takes whole watts.
_TIE_W = 0.5


class InvalidReactionError(ValueError):
    """The ``reaction`` array of a schedule does not follow the contract.
    The client raises an error of the same name."""


@dataclass(frozen=True)
class Band:
    """The device powers a slot allows, in W.

    ``ranges`` are ascending ``(lo, hi)`` pairs of finite numbers; a range
    may touch the next but not overlap it, and there is always at least
    one. A charger with operation modes gets
    ``((-7400, -1400), (0, 0), (1400, 7400))``: the dead zone between idle
    and the minimum charge power is not in the band.
    """

    ranges: tuple[tuple[float, float], ...]

    def contains(self, power_w: float) -> bool:
        return any(lo <= power_w <= hi for lo, hi in self.ranges)

    def exceeds(self, power_w: float) -> bool:
        """True when ``power_w`` lies beyond the band: below its lowest bound
        or above its highest. A gap between two ranges, the charger's dead
        zone, is not beyond the band; ``nearest()`` rounds out of it, and
        that rounding is never a band exit."""
        return power_w < self.ranges[0][0] or power_w > self.ranges[-1][1]

    def nearest(self, power_w: float, plan_w: float) -> float:
        """The allowed power for ``power_w``.

        Inside the band that is ``power_w`` itself, also in another range
        than the plan's: a request for a mode change, which the engine's
        policy decides on. Beyond the band it is the outer bound. In a hole
        between two ranges, the charger's dead zone, it is the edge on the
        side of the range that holds ``plan_w``: a plan charging 1.4 kW that
        is asked 0.5 kW keeps charging, a plan idling that is asked 0.5 kW
        stays idle. That range is the mode the device is in as long as it
        follows its plan; an engine that has followed a mode change passes
        a power in the range it moved to instead.
        """
        if power_w <= self.ranges[0][0]:
            return self.ranges[0][0]
        if power_w >= self.ranges[-1][1]:
            return self.ranges[-1][1]
        if self.contains(power_w):
            return power_w
        plan_range = self._range_of(plan_w)
        for i, ((_, hi), (lo, _)) in enumerate(zip(self.ranges, self.ranges[1:])):
            if hi < power_w < lo:
                return hi if plan_range <= i else lo
        return power_w  # not reached: a power is inside, beyond or in a hole

    def _range_of(self, power_w: float) -> int:
        """The index of the range ``power_w`` lies in, or the nearest one."""

        def distance(i: int) -> float:
            lo, hi = self.ranges[i]
            return max(lo - power_w, power_w - hi, 0.0)

        return min(range(len(self.ranges)), key=distance)


@dataclass(frozen=True)
class ReactionRule:
    """What the device may do in one slot.

    All powers in W. ``p_w`` is the planned device power (consumption
    positive). ``reference_w`` is the uncontrolled power the plan is
    balanced against (import positive); the deviation is measured against
    it, and it is 0.0 when FlexMeasures had no forecast. ``react`` is 0
    (follow the plan), 1 (absorb the deviation) or a share in between.
    ``curve`` is the client's rule, in W, when the schedule served a curve:
    then the curve decides the setpoint, and ``band`` and ``react`` are
    derived from it.
    """

    start: datetime
    p_w: float
    reference_w: float
    react: float
    band: Band
    curve: CurveRule | None = None


@dataclass(frozen=True)
class ReactionSchedule:
    """The rules of one schedule for one device: a rule per slot, aligned
    with the schedule's ``values``. ``rules_with_curve`` is how many rules
    come with a response curve: reported, not read, so it is left out when
    two schedules are compared."""

    sensor_id: int
    start: datetime
    resolution: timedelta
    rules: tuple[ReactionRule, ...]
    rules_with_curve: int = field(default=0, compare=False)

    def __repr__(self) -> str:
        minutes = int(self.resolution.total_seconds()) // 60
        return (
            f"ReactionSchedule(sensor_id={self.sensor_id}, "
            f"start={self.start.isoformat()}, resolution={minutes} min, "
            f"slots={len(self.rules)}, curve={self._curve()})"
        )

    def _curve(self) -> str:
        """``no`` or ``yes``, the two cases of the contract: a curve on no
        rule or on every rule. ``mixed`` with the count for a schedule in
        between, which breaks it."""
        if self.rules_with_curve == 0:
            return "no"
        if self.rules_with_curve == len(self.rules):
            return "yes"
        return f"mixed, {self.rules_with_curve} of {len(self.rules)}"

    def rule_at(self, when: datetime) -> ReactionRule | None:
        """The rule of the slot that contains ``when``, or None when ``when``
        falls outside the schedule. ``when`` must carry a timezone, like the
        schedule's start; a naive datetime raises TypeError."""
        index = math.floor((when - self.start) / self.resolution)
        if 0 <= index < len(self.rules):
            return self.rules[index]
        return None


def parse_reaction(schedule: dict, sensor_id: int) -> ReactionSchedule | None:
    """The reaction rules of a schedule as FlexMeasures serves it, in W.

    Returns None when the schedule carries no ``reaction`` array, which is
    today's normal case. Raises InvalidReactionError when the array does not follow
    the contract; what that means for the schedule is the caller's call.
    """
    reaction = schedule.get("reaction")
    if reaction is None:
        return None
    if not isinstance(reaction, list):
        raise InvalidReactionError(
            f"reaction is not a list but {type(reaction).__name__}"
        )

    values = schedule.get("values")
    if not isinstance(values, list) or not values:
        raise InvalidReactionError("the schedule has no values")
    if len(reaction) != len(values):
        raise InvalidReactionError(f"{len(reaction)} rules for {len(values)} values")

    factor = _unit_factor(schedule.get("unit"))
    try:
        start = isodate.parse_datetime(schedule["start"])
        duration = isodate.parse_duration(schedule["duration"])
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise InvalidReactionError(
            f"the schedule has no usable start and duration: {e}"
        ) from e
    if not isinstance(duration, timedelta):
        # isodate gives a Duration for months and years; no slot length
        # follows from that.
        raise InvalidReactionError("the schedule's duration is not a fixed length")
    resolution = duration / len(values)

    rules = tuple(
        _parse_slot(index, entry, values[index], start + index * resolution, factor)
        for index, entry in enumerate(reaction)
    )
    return ReactionSchedule(
        sensor_id=sensor_id,
        start=start,
        resolution=resolution,
        rules=rules,
        # Under the change every rule carries a curve and under today's
        # release none (Seita). Counting every rule shows a schedule that is
        # neither, a half-rolled-out change or a bug, in the log. Absent or
        # null counts as no curve. The parse has made sure every entry is an
        # object, and refused an empty curve.
        rules_with_curve=sum(1 for entry in reaction if entry.get("curve") is not None),
    )


def react(rule: ReactionRule, deviation_w: float) -> float:
    """The setpoint for the device under ``rule``, in W.

    ``deviation_w`` is the measured uncontrolled power minus the reference,
    import positive. With a curve the setpoint is the curve's value at the
    deviation, as the client computes it. Without one it is the plan minus
    the share of the deviation the rule says to absorb, held inside the band
    and, in a dead zone, rounded towards the plan's mode. Pure: the engine
    adds the sampling, the dwell and the mode-change policy around it.
    """
    if rule.curve is not None:
        return curve_react(rule.curve, rule.p_w, deviation_w)
    return rule.band.nearest(rule.p_w - rule.react * deviation_w, rule.p_w)


def asked(rule: ReactionRule, deviation_w: float) -> float:
    """The setpoint that would absorb what the rule says to absorb, before
    the band, in W: beyond the band by as much as the band cannot take.

    Without a curve that is the plan minus the share of the deviation. With
    one it is ``react()`` minus what the curve leaves unabsorbed beyond its
    ends, the client's ``unabsorbed()``; within the curve's ends it is the
    setpoint itself. A flat curve follows the plan and asks nothing beyond
    it, as ``react`` 0 does; the client counts the whole deviation there as
    unabsorbed, which is a question for live mode, not for the shadow
    numbers.
    """
    if rule.curve is None:
        return rule.p_w - rule.react * deviation_w
    setpoint_w = curve_react(rule.curve, rule.p_w, deviation_w)
    if not rule.curve.reacts:
        return setpoint_w
    return setpoint_w - unabsorbed(rule.curve, rule.p_w, deviation_w, setpoint_w)


def _unit_factor(unit) -> float:
    try:
        return _UNIT_TO_W[unit]
    except (KeyError, TypeError):
        raise InvalidReactionError(f"unknown unit {unit!r}") from None


def _parse_slot(
    index: int, entry, value, start: datetime, factor: float
) -> ReactionRule:
    what = f"slot {index}"
    if not isinstance(entry, dict):
        raise InvalidReactionError(f"{what}: the rule is not an object")
    if entry.get("curve") is not None:
        return _parse_curve_slot(what, entry, value, start, factor)
    missing = [key for key in ("reference", "react", "band") if key not in entry]
    if missing:
        raise InvalidReactionError(f"{what}: the rule lacks {', '.join(missing)}")
    p_w = _number(value, f"{what}: value") * factor
    share = _number(entry["react"], f"{what}: react")
    if not 0.0 <= share <= 1.0:
        # Outside [0, 1] a share would amplify the deviation or invert it.
        raise InvalidReactionError(f"{what}: react {share} is outside [0, 1]")
    band = _parse_band(entry["band"], factor, f"{what}: band")
    if abs(band.nearest(p_w, p_w) - p_w) > _TIE_W:
        # The band is the device's own limits and the plan respects them, so
        # with no deviation react() must give the plan back.
        raise InvalidReactionError(
            f"{what}: the plan ({p_w:.0f} W) lies outside the band"
        )
    return ReactionRule(
        start=start,
        p_w=p_w,
        reference_w=_number(entry["reference"], f"{what}: reference") * factor,
        react=share,
        band=band,
    )


def _parse_curve_slot(
    what: str, entry: dict, value, start: datetime, factor: float
) -> ReactionRule:
    """A rule with a curve: the curve is the rule, a served ``react`` and
    ``band`` are not read. The client's ``ReactionRule`` checks the curve and
    derives the band from it, in the schedule's unit first, so that its
    tolerance for a jump's deviations served with float noise applies as the
    server meant it; the result is then converted to W."""
    if "reference" not in entry:
        raise InvalidReactionError(f"{what}: the rule lacks reference")
    reference = _number(entry["reference"], f"{what}: reference")
    points = []
    raw = entry["curve"]
    if not isinstance(raw, list):
        raise InvalidReactionError(f"{what}: curve is not a list of points")
    for position, point in enumerate(raw):
        if not isinstance(point, list) or len(point) != 2:
            raise InvalidReactionError(
                f"{what}: curve point {position} is not a [deviation, setpoint] pair"
            )
        points.append(
            tuple(_number(n, f"{what}: curve point {position}") for n in point)
        )
    try:
        served = CurveRule(reference=reference, curve=points)
    except _ClientInvalidReaction as e:
        raise InvalidReactionError(f"{what}: {e}") from None
    curve = CurveRule(
        reference=reference * factor,
        curve=[(d * factor, s * factor) for d, s in served.curve],
    )
    p_w = _number(value, f"{what}: value") * factor
    band = Band(tuple(curve.band))
    if abs(band.nearest(p_w, p_w) - p_w) > _TIE_W:
        raise InvalidReactionError(
            f"{what}: the plan ({p_w:.0f} W) lies outside the curve's band"
        )
    return ReactionRule(
        start=start,
        p_w=p_w,
        reference_w=curve.reference,
        # Whether the curve moves at all, as the share's 1 and 0 said it:
        # its slope at zero deviation would read 0 for a plan idling in a
        # flat stretch of a curve that does react to a larger deviation.
        react=1.0 if curve.reacts else 0.0,
        band=band,
        curve=curve,
    )


def _number(raw, what: str) -> float:
    # A bool is an int in Python; true and false are not numbers in JSON.
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise InvalidReactionError(f"{what} is not a number but {raw!r}")
    if not math.isfinite(raw):
        # json.loads lets NaN and Infinity through; a NaN setpoint would
        # pass every comparison in nearest() and come out the other end.
        raise InvalidReactionError(f"{what} is not a finite number but {raw!r}")
    return float(raw)


def _parse_band(raw, factor: float, what: str) -> Band:
    if not isinstance(raw, list) or not raw:
        raise InvalidReactionError(f"{what} is not a non-empty list of ranges")
    ranges: list[tuple[float, float]] = []
    previous_hi: float | None = None
    for position, pair in enumerate(raw):
        if not isinstance(pair, list) or len(pair) != 2:
            raise InvalidReactionError(
                f"{what}: range {position} is not a [lo, hi] pair"
            )
        lo = _number(pair[0], f"{what}: range {position} lo") * factor
        hi = _number(pair[1], f"{what}: range {position} hi") * factor
        if lo > hi:
            raise InvalidReactionError(
                f"{what}: range {position} has its lo above its hi"
            )
        if previous_hi is not None and lo < previous_hi:
            raise InvalidReactionError(
                f"{what}: ranges are not ascending and non-overlapping"
            )
        ranges.append((lo, hi))
        previous_hi = hi
    return Band(tuple(ranges))
