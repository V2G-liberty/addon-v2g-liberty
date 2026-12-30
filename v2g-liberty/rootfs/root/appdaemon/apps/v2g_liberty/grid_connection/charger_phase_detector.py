"""Automatic detection of which grid phase(s) the charger is connected to.

Runs a short charge (and optionally discharge) test while observing which
phase of the grid connection responds, to determine the charger's phase.

The algorithm:
1. Rest: wait until the charger has reported 0 W for 10 s, at most a
   minute: started while the car (dis)charges, a baseline taken too soon
   hides the test's own change
2. Baseline: snapshot of the net power per phase (instant, get_state reads)
3. Charge test: charge at the test power, poll every 5 sec until a clear
   result is found or max 2 min timeout. Charger may take time to ramp up.
4. Discharge test (bidi only): same approach as charge test; skipped with
   the car at or below its minimum SoC, where it would be 0 W
5. Determine result: the phase(s) closest to the expected power change win;
   a result with another number of phases than the driver's is refused

A car that is (almost) full cannot take the charge test, so the detection
refuses to start from FULL_SOC. The texts of a test that timed out name the
car's SoC, its own charge limit and a home battery that steers the meter to
zero: each can hide the test, and the user can choose the phase by hand.

What counts is the net power per phase, consumption minus production, in W,
and a change only counts in the direction of the test: up while charging,
down while discharging. A meter's consumption sensor reads 0 while its phase
exports, so a discharge shows on the production sensor; and the first reading
of the discharge test can still show the charge test (a meter updates every
few seconds, a charger takes time to stop and turn), which must not pass for
a discharge. Sensors in kW or MW are converted to W.

The detector commands the charger directly, not through the fuse guard:
while the phase is unknown the guard has nothing to go on, and on a
re-detection it would reason with the very phase that is in question. So the
test power is bounded here, the way the guard bounds a charger it cannot see
the house for: the configured maximum charge power, at most ``BLIND_SHARE`` of
one phase (see ``detection_power_w``). One phase, because a single-phase
charger is the case that can overload one. The discharge test uses the same
power, at most the configured maximum discharge power. The thresholds follow
the power of each test, so the change on the meter stays clear, and the house
keeps the rest of the phase for the up to two minutes a test takes.

The detector stores nothing: v2g_globals reports the result to the dialog,
which proposes the phase, and the dialog's Save stores it. Closing the dialog,
going back or saving another choice cancels a running detection: it stops at
its next check, at most a poll interval later, and restores the charge mode.
"""

import asyncio
import uuid

from .. import constants as c
from .fuse_guard import BLIND_SHARE, NOMINAL_VOLTAGE_V

# Factor from a power sensor's unit_of_measurement to W. An unknown unit is
# taken as W, with a WARNING. That is the safe guess here: a kW sensor read
# as W shows changes too small to clear, so the detection fails, whereas a W
# sensor read as kW would let a thousandfold noise pick a phase. The data
# monitor takes an unknown unit as kW, the safe guess for the fuse guard,
# which would rather limit the charger on a phantom overload than miss one.
_UNIT_TO_W = {"W": 1.0, "kW": 1000.0, "MW": 1_000_000.0}
CHARGE = 1
DISCHARGE = -1
# From this SoC (%) a car may not take the charge test at all.
FULL_SOC = 97
# What a test that timed out can also come from, besides the car and the
# charger: told to the user with the car's SoC.
_HIDDEN_BY = (
    "A car at its own charge limit does not charge, and a home battery that "
    "steers the meter to zero can hide the test: switch it off during the "
    "test. Or choose the phase by hand."
)


class _Cancelled(Exception):
    """The user cancelled the detection."""


def detection_power_w(max_charge_power_w: int, capacity_per_phase_a: int) -> int:
    """The power for the charge test; the discharge test uses at most this.

    The configured maximum charge power, at most ``BLIND_SHARE`` of one phase
    of the grid connection. Without a known capacity: the configured maximum.
    """
    maximum = max(0, int(max_charge_power_w))
    if not capacity_per_phase_a or capacity_per_phase_a <= 0:
        return maximum
    return min(maximum, round(capacity_per_phase_a * NOMINAL_VOLTAGE_V * BLIND_SHARE))


class ChargerPhaseDetector:
    """Detects which grid phase(s) the charger is connected to."""

    _POLL_INTERVAL = 5  # seconds between polls
    _TEST_TIMEOUT = 120  # max seconds per charge/discharge test
    _REST_POLL = 1  # seconds between checks while waiting
    _INACTIVE_TIMEOUT = 10  # max seconds to wait for the Stop to reach the driver
    # Seconds the charger must report 0 W before the baseline: a P1 meter
    # reports every 1 (DSMR 5) to 10 s (DSMR 4).
    _METER_SETTLE = 10
    _REST_TIMEOUT = 60  # max seconds to wait for rest; then measure anyway
    _MIN_DELTA_FACTOR = 0.5  # delta must be >= 50% of the test power

    # A detection pauses the charge mode, commands power and restores the mode
    # afterwards. A second, concurrent run would read "Stop" as the mode to
    # restore -- leaving the user with a charger that does nothing -- and the
    # two runs would measure each other's power, so the detected phase cannot
    # be trusted either. The detector is constructed fresh per call (see
    # v2g_globals.__detect_charger_phase), so the guard has to live on the
    # class rather than on the instance.
    _is_running: bool = False
    _running_id: str | None = None  # the run_id of the running detection
    # Set by request_cancel(), from the dialog; read at every check.
    _cancelled_id: str | None = None

    @classmethod
    def is_running(cls) -> bool:
        """Whether a detection is running, and so commanding the charger."""
        return cls._is_running

    @classmethod
    def request_cancel(cls, run_id: str | None = None) -> bool:
        """Ask detection ``run_id`` to stop, also one that has not started
        yet: a cancel sent right after the start can overtake it. Without an
        id: the running detection. Whether that detection is running."""
        target = run_id if run_id is not None else cls._running_id
        if target is None:
            return False
        cls._cancelled_id = target
        return cls._is_running and target == cls._running_id

    def __init__(
        self,
        hass,
        evse_client,
        log,
        consumption_entities,
        production_entities,
        charge_power_w,
        run_id: str | None = None,
    ):
        """Initialise the detector.

        Args:
            hass: AppDaemon Hass instance (for get_state, fire_event, run_in)
            evse_client: EVSE client (start_charge_with_power, stop_charging, etc.)
            log: logging callable
            consumption_entities: the grid consumption power sensor per phase (3)
            production_entities: the grid production power sensor per phase (3)
            charge_power_w: the test power in watts; v2g_globals passes
                ``detection_power_w`` (see the module docstring)
            run_id: the dialog's id for this run, which a cancel names;
                without one the detector makes its own
        """
        self._hass = hass
        self._evse = evse_client
        self._log = log
        self._consumption_entities = consumption_entities
        self._production_entities = production_entities
        self._charge_power = charge_power_w
        self._unit_factor: dict[str, float] = {}
        self._run_id = run_id if run_id is not None else uuid.uuid4().hex

    async def run(self) -> dict:
        """Run the full phase detection sequence.

        Automatically determines if the charger is bidirectional based on
        whether a discharge power limit is configured.

        Returns:
            dict with keys:
                connected_to_phase: int | list[int] | None
                success: bool
                error: str | None
                charge_test_only: bool, True when no discharge test
                    cross-checked a successful result
        """
        self._log(f"Starting charger phase detection at {self._charge_power} W")

        if ChargerPhaseDetector._is_running:
            self._log("Detection already running, refusing this run.", level="WARNING")
            return self._failure(
                "Phase detection is already running. Please wait for it to finish."
            )
        # Claimed before the first await, released whatever happens.
        ChargerPhaseDetector._is_running = True
        ChargerPhaseDetector._running_id = self._run_id
        try:
            if self._is_cancelled():
                return self._failure("Detection cancelled.")
            return await self._run()
        finally:
            ChargerPhaseDetector._is_running = False
            ChargerPhaseDetector._running_id = None

    def _is_cancelled(self) -> bool:
        return ChargerPhaseDetector._cancelled_id == self._run_id

    def _check_cancelled(self):
        if self._is_cancelled():
            raise _Cancelled

    async def _run(self) -> dict:
        """The detection itself, once the run is claimed."""
        if not await self._evse.is_car_connected():
            return self._failure(
                "No car connected. Please connect your car to the charger "
                "before starting the detection."
            )

        if len(self._consumption_entities) != 3:
            return self._failure(
                "Expected 3 grid consumption entities, "
                f"got {len(self._consumption_entities)}"
            )
        if len(self._production_entities) != 3:
            return self._failure(
                "Expected 3 grid production entities, "
                f"got {len(self._production_entities)}"
            )

        # Pause charging: remember current charge_mode and set to "Stop".
        # Everything below has to end up in the finally that restores it.
        original_charge_mode = await self._hass.get_state("input_select.charge_mode")
        # A cancel that came in during the awaits above: nothing touched yet.
        if self._is_cancelled():
            return self._failure("Detection cancelled.")
        try:
            self._log(f"Pausing charge_mode (was: {original_charge_mode})")
            await self._hass.call_service(
                "input_select/select_option",
                entity_id="input_select.charge_mode",
                option="Stop",
            )
            if original_charge_mode != "Stop":
                await self._wait_for_inactive()
            # Re-activate EVSE client so detection can control the charger
            # (charge_mode "Stop" deactivates it)
            await self._evse.set_active()

            # Read now, not before the Stop: with nothing cached the Quasar
            # reads the SoC by charging briefly.
            soc = await self._evse.get_car_soc()
            soc = soc if isinstance(soc, (int, float)) else None
            if soc is not None and soc >= FULL_SOC:
                return self._failure(
                    f"The car is almost full ({soc:.0f} %), so it cannot take the "
                    "charge test. Try again once it is below "
                    f"{FULL_SOC} %, or choose the phase by hand."
                )

            await self._wait_for_rest()

            # Step 1: Baseline (instant snapshot via get_state)
            self._fire_progress("baseline")
            baseline = await self._read_net_power()
            if baseline is None:
                return self._failure(
                    "Could not read the grid power sensors. "
                    "Please check that your grid connection is configured "
                    "and the sensors are available in Home Assistant."
                )

            # Step 2: Charge test (poll until clear result or timeout)
            self._check_cancelled()
            self._fire_progress("charge_test")
            await self._evse.start_charge_with_power(
                charge_power=self._charge_power, source="phase_detection"
            )
            charge_delta = await self._poll_until_clear(
                baseline, self._charge_power, CHARGE
            )
            await self._evse.stop_charging()

            if charge_delta is None:
                return self._failure(
                    "Charge test timed out without a clear result. "
                    f"{self._soc_text(soc)}{_HIDDEN_BY}"
                )

            # Step 3: Discharge test (bidi only, poll until clear or timeout)
            discharge_delta = None
            discharge_power = min(self._charge_power, c.CHARGER_MAX_DISCHARGE_POWER)
            is_bidi = c.CHARGER_MAX_DISCHARGE_POWER > 0
            skipped_discharge = (
                is_bidi and soc is not None and soc <= c.CAR_MIN_SOC_IN_PERCENT
            )
            if skipped_discharge:
                # The driver would discharge at 0 W: the charge test decides.
                self._log(
                    f"SoC {soc:.0f} % is at or below the minimum "
                    f"({c.CAR_MIN_SOC_IN_PERCENT} %): no discharge test."
                )
            elif is_bidi:
                self._check_cancelled()
                self._fire_progress("discharge_test")
                self._log(f"Discharge test at {discharge_power} W")
                await self._evse.start_charge_with_power(
                    charge_power=-discharge_power, source="phase_detection"
                )
                discharge_delta = await self._poll_until_clear(
                    baseline, discharge_power, DISCHARGE
                )
                await self._evse.stop_charging()

                if discharge_delta is None:
                    return self._failure(
                        "Discharge test timed out without a clear result. "
                        f"{self._soc_text(soc)}{_HIDDEN_BY}"
                    )

            # Step 4: Determine result
            result = self._determine_phase(
                charge_delta, discharge_delta, discharge_power
            )
            result = self._checked_against_the_charger(result)
            if skipped_discharge and result["success"]:
                self._log(
                    "This result rests on the charge test only: no discharge "
                    "test cross-checked it."
                )
                result["charge_test_only"] = True
            return result

        except _Cancelled:
            # The finally stops the charger and restores the charge mode.
            return self._failure("Detection cancelled.")

        except Exception as e:
            # Ensure charger is stopped on any error
            try:
                await self._evse.stop_charging()
            except Exception:
                pass
            return self._failure(f"Detection failed: {e}")

        finally:
            # Always restore original charge_mode and EVSE state
            self._log(f"Restoring charge_mode to: {original_charge_mode}")
            try:
                await self._evse.stop_charging()
                restored_mode = original_charge_mode or "Automatic"
                await self._hass.call_service(
                    "input_select/select_option",
                    entity_id="input_select.charge_mode",
                    option=restored_mode,
                )
                if restored_mode == "Stop":
                    await self._evse.set_inactive()
            except Exception:
                self._log("Failed to restore charge_mode", level="WARNING")

    async def _wait_for_inactive(self):
        """Wait until the Stop has made the driver inactive, at most
        _INACTIVE_TIMEOUT seconds.

        main_app calls set_inactive when the mode change reaches it, after
        the service call has returned. The driver's last call wins, so a
        set_active of the detector before it would be undone, and the
        charger would refuse the test's power."""
        waited = 0
        while self._evse.is_active:
            if waited >= self._INACTIVE_TIMEOUT:
                self._log(
                    f"Charger not made inactive {self._INACTIVE_TIMEOUT} s after "
                    "Stop; going on.",
                    level="WARNING",
                )
                return
            await asyncio.sleep(self._REST_POLL)
            self._check_cancelled()
            waited += self._REST_POLL

    async def _wait_for_rest(self):
        """Wait until the charger has reported 0 W for _METER_SETTLE seconds,
        at most _REST_TIMEOUT seconds; then measure anyway.

        The settle time gives the meter the time to show the charger at
        rest. A fixed time, because AppDaemon's state cache cannot tell a
        meter that reports an unchanged value from one that does not: HA
        sends such a report as state_reported, which does not reach it. A
        charger that has reported no power yet counts as at rest."""
        rest_since = None
        waited = 0
        while waited < self._REST_TIMEOUT:
            power = getattr(self._evse, "reported_charge_power", None)
            if isinstance(power, (int, float)) and power != 0:
                rest_since = None
            elif rest_since is None:
                rest_since = waited
            if rest_since is not None and waited - rest_since >= self._METER_SETTLE:
                self._log(f"Charger and meter at rest after {waited} s.")
                return
            await asyncio.sleep(self._REST_POLL)
            self._check_cancelled()
            waited += self._REST_POLL
        self._log(
            f"Charger not seen at rest after {self._REST_TIMEOUT} s; "
            "measuring the baseline anyway.",
            level="WARNING",
        )

    @staticmethod
    def _soc_text(soc: float | None) -> str:
        """The car's SoC for a text on a test that timed out."""
        return "" if soc is None else f"The car was at {soc:.0f} %. "

    def _checked_against_the_charger(self, result: dict) -> dict:
        """A result with another number of phases than the driver's charger
        uses is refused; nothing is then saved."""
        expected = getattr(self._evse, "PHASES", None)
        if not result["success"] or not isinstance(expected, int):
            return result
        found = result["connected_to_phase"]
        count = len(found) if isinstance(found, list) else 1
        if count == expected:
            return result
        return self._failure(
            f"The test found {count} phases, but this charger uses {expected}. "
            "Nothing was saved: please try again, or choose the phase by hand."
        )

    async def _poll_until_clear(
        self, baseline: dict[int, float], power: int, direction: int
    ) -> dict[int, float] | None:
        """Poll the net power until a clear change or the timeout.

        Returns the change per phase against the baseline once it is clear,
        or None on timeout. Clear means a change in the test's ``direction``
        (``CHARGE``: up, ``DISCHARGE``: down) of at least 50 % of the test
        power on one phase (single-phase charger), or of 50 % of its share
        per phase on all three (3-phase charger). A change the other way,
        such as the charge test still on the meter during the discharge
        test, does not count.
        """
        min_delta = power * self._MIN_DELTA_FACTOR
        min_delta_3p = (power / 3) * self._MIN_DELTA_FACTOR
        elapsed = 0

        while elapsed < self._TEST_TIMEOUT:
            await asyncio.sleep(self._POLL_INTERVAL)
            self._check_cancelled()
            elapsed += self._POLL_INTERVAL

            readings = await self._read_net_power()
            if readings is None:
                continue  # skip bad reading, try again

            delta = {phase: readings[phase] - baseline[phase] for phase in baseline}
            toward = {phase: direction * change for phase, change in delta.items()}

            # Check: any single phase above threshold?
            max_phase = max(toward, key=toward.get)
            if toward[max_phase] >= min_delta:
                self._log(
                    f"Clear result after {elapsed}s: "
                    f"L{max_phase} delta={delta[max_phase]:.0f}W"
                )
                return delta

            # Check: all phases above 3-phase threshold?
            if all(toward[p] >= min_delta_3p for p in toward):
                self._log(f"Clear 3-phase result after {elapsed}s: deltas={delta}")
                return delta

        self._log(
            f"Timeout after {self._TEST_TIMEOUT}s, no clear result",
            level="WARNING",
        )
        return None

    async def _read_net_power(self) -> dict[int, float] | None:
        """The net power per phase in W: consumption minus production.

        Returns dict {1: watts, 2: watts, 3: watts} or None if any read fails.
        """
        net = {}
        entities = zip(self._consumption_entities, self._production_entities)
        for phase, (consumption, production) in enumerate(entities, start=1):
            imported = await self._read_power_w(consumption)
            exported = await self._read_power_w(production)
            if imported is None or exported is None:
                return None
            net[phase] = imported - exported
        return net

    async def _read_power_w(self, entity_id: str) -> float | None:
        """A power sensor's value in W, or None if it has none."""
        state = await self._hass.get_state(entity_id)
        if state in (None, "", "unknown", "unavailable"):
            self._log(f"Grid entity {entity_id} returned '{state}'", level="WARNING")
            return None
        try:
            value = float(state)
        except (TypeError, ValueError):
            self._log(
                f"Grid entity {entity_id} returned non-numeric: '{state}'",
                level="WARNING",
            )
            return None
        if entity_id not in self._unit_factor:
            unit = await self._hass.get_state(
                entity_id, attribute="unit_of_measurement"
            )
            if unit not in _UNIT_TO_W:
                self._log(
                    f"Grid entity {entity_id} reports unit '{unit}', assuming W.",
                    level="WARNING",
                )
            self._unit_factor[entity_id] = _UNIT_TO_W.get(unit, 1.0)
        return value * self._unit_factor[entity_id]

    def _determine_phase(
        self,
        charge_delta: dict[int, float],
        discharge_delta: dict[int, float] | None,
        discharge_power: int,
    ) -> dict:
        """Determine which phase(s) the charger is connected to.

        Logic:
        - The phase with the largest rise in the charge test
        - Check if that rise is >= 50% of charge power
        - Check if all 3 phases rose similarly (3-phase charger)
        - For bidi: verify the discharge test is consistent: a drop on the
          same phase(s), against the discharge test's own power
        """
        min_delta = self._charge_power * self._MIN_DELTA_FACTOR
        expected_per_phase_3p = self._charge_power / 3
        discharge_per_phase_3p = discharge_power / 3

        self._log(
            f"Charge deltas: {charge_delta}, "
            f"min_delta: {min_delta}, "
            f"discharge deltas: {discharge_delta}"
        )

        # Check for 3-phase charger: all phases rose similarly
        all_above_threshold = all(
            charge_delta[p] >= expected_per_phase_3p * self._MIN_DELTA_FACTOR
            for p in charge_delta
        )
        if all_above_threshold:
            # All phases respond significantly — likely 3-phase charger
            if discharge_delta is not None:
                # Verify the discharge dropped all phases too
                all_discharge = all(
                    -discharge_delta[p]
                    >= discharge_per_phase_3p * self._MIN_DELTA_FACTOR
                    for p in discharge_delta
                )
                if not all_discharge:
                    return self._failure(
                        "Charge and discharge results inconsistent (3-phase)"
                    )
            return self._success([1, 2, 3])

        # Single phase: find the phase with the largest rise
        best_phase = max(charge_delta, key=charge_delta.get)
        best_delta = charge_delta[best_phase]

        if best_delta < min_delta:
            return self._failure(
                f"No phase reached 50% threshold "
                f"(best: L{best_phase} at {best_delta:.0f}W, "
                f"needed: {min_delta:.0f}W)"
            )

        # Verify with the discharge test if available: the largest drop
        if discharge_delta is not None:
            discharge_phase = min(discharge_delta, key=discharge_delta.get)
            if discharge_phase != best_phase:
                return self._failure(
                    f"Charge test points to L{best_phase}, "
                    f"discharge test points to L{discharge_phase}"
                )

        return self._success(best_phase)

    def _success(self, connected_to_phase) -> dict:
        self._log(f"Phase detection succeeded: {connected_to_phase}")
        return {
            "connected_to_phase": connected_to_phase,
            "success": True,
            "error": None,
            "charge_test_only": False,
        }

    def _failure(self, error: str) -> dict:
        self._log(f"Phase detection failed: {error}", level="WARNING")
        return {
            "connected_to_phase": None,
            "success": False,
            "error": error,
        }

    def _fire_progress(self, step: str):
        self._hass.fire_event("charger_phase_detection.progress", step=step)
