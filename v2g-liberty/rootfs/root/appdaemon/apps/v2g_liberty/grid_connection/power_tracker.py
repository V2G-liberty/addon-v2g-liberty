"""Power-weighted-duration tracker for calculating average power over intervals.

Tracks power changes and calculates the weighted average power over a
concluded interval. Used for grid consumption/production per phase and
PV production per panel.

The power is unknown until the first value, and again after an update with
None (the entity became unavailable). Unknown time does not count: the
average covers the known part of the interval, and an interval without any
known time concludes to None, a gap, rather than to an invented 0. The
caller can also ask how much of the interval was known (the coverage): an
average over a small part of it does not stand for the whole.

Usage:
    tracker = PowerTracker()
    tracker.update(power=1500.0, now=datetime.now())  # power changed
    tracker.update(power=None, now=datetime.now())    # power unknown
    avg = tracker.conclude(now=datetime.now())         # returns weighted avg
    # avg is now ready to store; tracker is reset for next interval
"""

from datetime import datetime


class PowerTracker:
    """Tracks power×duration to calculate weighted average power over intervals."""

    def __init__(self):
        self._power_x_duration: float = 0.0
        self._total_duration: float = 0.0
        self._current_power: float = 0.0
        self._is_known: bool = False
        self._last_update: datetime | None = None

    @property
    def current_power(self) -> float:
        """The last power recorded, in the unit it was given; 0.0 before any.

        It stays while the power is unknown: the grid samples for the fuse
        guard are built from it, and the guard has its own check on silence.
        """
        return self._current_power

    def update(self, power: float | None, now: datetime):
        """Record a power change.

        Accumulates the previous power × elapsed time since last update, if
        that power was known.

        Args:
            power: current power value (any unit, e.g. W or kW), or None when
                it is unknown from now on (the entity is unavailable)
            now: current timestamp
        """
        self._accumulate(now)
        if power is not None:
            self._current_power = power
        self._is_known = power is not None

    def conclude(self, now: datetime) -> float | None:
        """Conclude the current interval and return the weighted average power.

        Accumulates the final segment (from last update to now), calculates
        the average over the known part of the interval, and resets for the
        next interval.

        Args:
            now: current timestamp (end of interval)

        Returns:
            Weighted average power over the known part of the interval, or
            None when the power was unknown throughout.
        """
        avg, _ = self.conclude_with_coverage(now, interval_seconds=1)
        return avg

    def conclude_with_coverage(
        self, now: datetime, interval_seconds: float
    ) -> tuple[float | None, float]:
        """As conclude, and also the part of the interval of
        ``interval_seconds`` that was known, from 0.0 to 1.0."""
        self._accumulate(now)
        avg = None
        if self._total_duration > 0:
            avg = round(self._power_x_duration / self._total_duration, 3)
        coverage = min(1.0, self._total_duration / interval_seconds)
        self.reset(now)
        return avg, coverage

    def reset(self, now: datetime):
        """Reset for the next interval, keeping the current power value."""
        self._power_x_duration = 0.0
        self._total_duration = 0.0
        self._last_update = now

    def _accumulate(self, now: datetime):
        """Add the known power × the time since the last update."""
        if self._is_known:
            elapsed = (now - self._last_update).total_seconds()
            if elapsed > 0:
                self._power_x_duration += self._current_power * elapsed
                self._total_duration += elapsed
        self._last_update = now
