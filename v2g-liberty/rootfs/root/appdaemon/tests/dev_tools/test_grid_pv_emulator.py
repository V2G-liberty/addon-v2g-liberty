"""The grid/PV emulator: the deviation knob (the extra household load is
spread over the three phases, an unreadable value counts as nothing, a change
is logged once and the force-negative sensor leaves it out), and how it uses
its world (the seed, the events, the PV sensors, the panels). Built with
``object.__new__`` to skip ``hass.Hass.__init__``, like the other emulator
tests; the world and the charger are replaced by fixed values."""

from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from dev_tools.emulator_world import Event, Panel, Tick
from dev_tools.grid_pv_emulator import GridPvEmulator

SURPRISE = "input_number.emulator_surprise_w"
FORCE_NEGATIVE = "input_boolean.emulator_force_negative"
BASE = {1: 800.0, 2: 600.0, 3: 400.0}
NOTHING = {1: 0.0, 2: 0.0, 3: 0.0}
T0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone(timedelta(hours=1)))
QUIET_TICK = Tick(
    house_w=BASE,
    pv_w={},
    pv_by_phase=NOTHING,
    elevation_deg=-10.0,
    active=(),
    started=(),
)


def make_emulator(states, ticks=(QUIET_TICK,)):
    """``ticks`` are what the world gives, one per update; the last repeats."""
    ticks = list(ticks)
    e = object.__new__(GridPvEmulator)
    e.log = MagicMock()
    e.get_state = lambda entity_id: states.get(entity_id)
    e.set_state = MagicMock()
    e._update_interval = 10
    e._energy = {"import_t1": 0.0, "import_t2": 0.0, "export_t1": 0.0, "export_t2": 0.0}
    e._status_every = 0
    e._ticks_since_status = 0
    e._cycle = 1  # The first tick then adds an offset of 0.
    e._last_surprise_w = 0.0
    e._local_now = lambda: T0
    e._world = SimpleNamespace(
        step=lambda now, dt_s, panels: ticks.pop(0) if len(ticks) > 1 else ticks[0]
    )
    e._current_panels = list
    e._calculate_charger_impact = lambda: dict(NOTHING)
    return e


def sensors_of(e):
    return {call.args[0]: call.kwargs["state"] for call in e.set_state.call_args_list}


def consumption_of(e):
    s = sensors_of(e)
    return {p: s[f"sensor.emulated_grid_consumption_l{p}"] for p in (1, 2, 3)}


def test_the_extra_load_is_spread_equally_over_the_three_phases():
    e = make_emulator({SURPRISE: "3000"})
    e._update_sensors({})
    assert consumption_of(e) == {1: 1800, 2: 1600, 3: 1400}


def test_the_energy_registers_count_the_extra_load():
    e = make_emulator({SURPRISE: "3000"})
    e._update_sensors({})
    imported_kwh = e._energy["import_t1"] + e._energy["import_t2"]
    assert imported_kwh == pytest.approx((1800 + 1600 + 1400) / 1000 * 10 / 3600)


@pytest.mark.parametrize("state", [None, "unknown", "", "oven"])
def test_an_unreadable_value_counts_as_nothing(state):
    e = make_emulator({SURPRISE: state})
    e._update_sensors({})
    assert consumption_of(e) == {1: 800, 2: 600, 3: 400}
    assert e.log.call_count == 0


def test_a_change_is_logged_once():
    states = {SURPRISE: "2500"}
    e = make_emulator(states)
    e._update_sensors({})
    e._update_sensors({})
    assert e.log.call_count == 1
    assert "0 W -> 2500 W" in e.log.call_args.args[0]
    states[SURPRISE] = "0"
    e._update_sensors({})
    assert e.log.call_count == 2
    assert "2500 W -> 0 W" in e.log.call_args.args[0]


def test_the_forced_negative_sensor_leaves_the_extra_load_out():
    e = make_emulator({SURPRISE: "3000", FORCE_NEGATIVE: "on"})
    e._update_sensors({})
    assert consumption_of(e)[1] == 1800
    assert sensors_of(e)["sensor.emulated_grid_net_l1"] == -(500 + 800)


def test_the_seed_is_logged_at_start_so_the_run_can_be_replayed():
    e = object.__new__(GridPvEmulator)
    e.args = {"seed": 47, "world": {"clouds": 1}}
    e.log = MagicMock()
    e.get_state = lambda entity_id: None
    e.set_state = MagicMock()
    e.run_every = MagicMock()
    e.initialize()
    assert e._world.seed == 47
    messages = [call.args[0] for call in e.log.call_args_list]
    assert any("seed 47" in m for m in messages)
    assert "Unknown world settings ignored: ['clouds']" in messages


def test_without_a_seed_one_is_chosen_and_logged():
    e = object.__new__(GridPvEmulator)
    e.args = {}
    e.log = MagicMock()
    e.get_state = lambda entity_id: None
    e.set_state = MagicMock()
    e.run_every = MagicMock()
    e.initialize()
    assert f"seed {e._world.seed}," in e.log.call_args.args[0]


def test_an_event_is_logged_once_when_it_starts():
    oven = Event("oven", T0 + timedelta(minutes=15), power_w=2500, phase=2)
    started = replace(QUIET_TICK, active=(oven,), started=(oven,))
    running = replace(QUIET_TICK, active=(oven,))
    e = make_emulator({}, ticks=(started, running))
    e._update_sensors({})
    e._update_sensors({})
    assert [call.args[0] for call in e.log.call_args_list] == [
        "World: oven 2500 W on L2 for 15.0 min."
    ]


def test_the_pv_sensors_are_the_panels_of_the_world():
    e = make_emulator({}, ticks=(replace(QUIET_TICK, pv_w={1: 1234.4, 3: 0.0}),))
    e._update_sensors({})
    pv = {k: v for k, v in sensors_of(e).items() if "_pv_power_" in k}
    assert pv == {"sensor.emulated_pv_power_1": 1234, "sensor.emulated_pv_power_3": 0}


def test_the_panels_follow_the_settings_and_a_change_is_logged_once(monkeypatch):
    e = make_emulator({})
    del e._current_panels  # the real one
    e._panels_logged = None
    e._pv_panels = [{"peak_wp": 3200, "phases": 1, "connected_to_phase": 1}]
    monkeypatch.setattr("dev_tools.grid_pv_emulator.c.SOLAR_PANELS", [])
    assert e._current_panels() == [Panel(1, 3200, (1,))]
    assert e._current_panels() == [Panel(1, 3200, (1,))]
    assert e.log.call_count == 1
    monkeypatch.setattr(
        "dev_tools.grid_pv_emulator.c.SOLAR_PANELS",
        [
            {
                "power_entity_id": "sensor.emulated_pv_power_1",
                "peak_power_wp": 4321,
                "phases": 3,
            }
        ],
    )
    assert e._current_panels() == [Panel(1, 4321, (1, 2, 3))]
    assert e.log.call_count == 2
    assert e.log.call_args.args[0] == "PV panels: 1: 4321 Wp on L1/L2/L3"
