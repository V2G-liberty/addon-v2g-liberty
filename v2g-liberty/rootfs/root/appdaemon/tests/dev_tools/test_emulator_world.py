"""The emulator's world: PV under a clear sky over Utrecht, a slow drift,
clouds, kettles and ovens, and meter noise, all from one seed. QUIET
switches every error off, so one part can be looked at on its own."""

import math
import random
import statistics
from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from dev_tools.emulator_world import (
    PHASES,
    STANDBY_W,
    Drift,
    ForecastSeries,
    Panel,
    World,
    WorldParams,
    clear_sky_share,
    house_profile_factor,
    mean_cloud_factor,
    panels_from,
)

AMS = ZoneInfo("Europe/Amsterdam")
NOON = datetime(2026, 12, 21, 12, 25, tzinfo=AMS)  # the sun at its highest
NIGHT = datetime(2026, 12, 21, 3, 0, tzinfo=AMS)
BASE = {1: 300.0, 2: 300.0, 3: 300.0}
PANELS = [Panel(1, 4000, (1, 2, 3)), Panel(2, 3500, (2,))]
QUIET = WorldParams(
    pv_drift=0,
    house_drift_w=0,
    clouds_per_hour=0,
    kettles_per_day=0,
    ovens_per_day=0,
    meter_noise_w=0,
)
EVERY_TICK_PER_HOUR = 360  # with a 10 s tick
EVERY_TICK_PER_DAY = 16 * 360  # in the 16 waking hours


def run(world, start, ticks, panels=PANELS, tick_s=10):
    return [
        world.step(start + timedelta(seconds=n * tick_s), tick_s, panels)
        for n in range(ticks)
    ]


def clear_sky_w(peak_wp, tick):
    return peak_wp * 0.85 * tick.clear_sky


def test_the_same_seed_gives_the_same_world():
    first = run(World(BASE, WorldParams(), seed=7), NOON, 500)
    again = run(World(BASE, WorldParams(), seed=7), NOON, 500)
    other = run(World(BASE, WorldParams(), seed=8), NOON, 500)
    assert first == again
    assert first != other


def test_every_tick_makes_the_same_draws_so_a_replay_stays_in_step():
    """A replayed tick on the other side of a threshold (the sun at 5
    degrees, 7:00) must change only that tick, not the rest of the run."""
    busy = WorldParams(
        clouds_per_hour=EVERY_TICK_PER_HOUR,
        kettles_per_day=EVERY_TICK_PER_DAY,
        ovens_per_day=EVERY_TICK_PER_DAY,
    )
    day, night = World(BASE, busy, seed=11), World(BASE, busy, seed=11)
    assert all(t.started for t in run(day, NOON, 50))
    assert not any(t.started for t in run(night, NIGHT, 50))
    assert day._rng.getstate() == night._rng.getstate()


class RecordingDrift:
    def __init__(self):
        self.steps = []

    def step(self, dt_s):
        self.steps.append(dt_s)
        return 0.0


def test_the_drift_moves_by_the_time_since_the_previous_step():
    """After a pause the drift has had the time to forget, as in the world
    outside; the first step counts as one tick."""
    world = World(BASE, QUIET, seed=1)
    world._house_drift = RecordingDrift()
    for seconds in (0, 10, 20, 620):
        world.step(NOON + timedelta(seconds=seconds), 10, [])
    assert world._house_drift.steps == [10, 10, 10, 600]


def test_the_drift_averages_zero_and_forgets_in_about_tau():
    drift = Drift(random.Random(1), tau_s=1200)
    values = [drift.step(10) for _ in range(200_000)]
    assert statistics.fmean(values) == pytest.approx(0, abs=0.15)
    assert statistics.pstdev(values) == pytest.approx(1, abs=0.1)
    lag = 120  # tau, in ticks
    correlation = statistics.correlation(values[:-lag], values[lag:])
    assert correlation == pytest.approx(math.exp(-1), abs=0.1)


def test_a_clear_sky_on_the_panels():
    """Peak power is rated at 1 kW/m2: a flat panel under the sun at its
    highest gets about that, a panel facing south-west more in the
    afternoon than at the same height in the morning, and none at night."""
    assert clear_sky_share(90, 180, 0, 225) == pytest.approx(1.04, abs=0.01)
    morning = clear_sky_share(10, 150, 21, 225)
    afternoon = clear_sky_share(10, 210, 21, 225)
    assert 0 < morning < afternoon
    assert clear_sky_share(0, 225, 21, 225) == 0
    assert clear_sky_share(-20, 0, 21, 225) == 0


def test_the_sun_of_utrecht_sets_the_pv():
    tick = World(BASE, QUIET, seed=1).step(NOON, 10, PANELS)
    assert tick.elevation_deg == pytest.approx(14.5, abs=0.1)
    # Midwinter noon on 21 degrees south-west: a third of the peak power
    # before losses, where a flat panel would get a quarter.
    assert tick.clear_sky == pytest.approx(0.31, abs=0.02)
    assert tick.pv_w == {
        1: pytest.approx(clear_sky_w(4000, tick)),
        2: pytest.approx(clear_sky_w(3500, tick)),
    }


def test_no_pv_at_night_and_never_more_than_the_sun_allows():
    world = World(BASE, replace(QUIET, pv_drift=1.0), seed=3)
    assert all(t.pv_w == {1: 0.0, 2: 0.0} for t in run(world, NIGHT, 100))
    ticks = run(world, NOON, 2000)
    limits = [4000 * t.clear_sky * 1.05 for t in ticks]
    assert all(t.pv_w[1] <= limit + 1e-9 for t, limit in zip(ticks, limits))
    # The drift reaches the limit now and then, and the limit holds it there.
    assert any(
        t.pv_w[1] == pytest.approx(limit) for t, limit in zip(ticks, limits) if limit
    )


def test_a_panel_follows_its_forecast_and_one_without_the_clear_sky():
    tick = World(BASE, QUIET, seed=1).step(NOON, 10, PANELS, {1: 600.0})
    assert tick.pv_w == {
        1: pytest.approx(600),
        2: pytest.approx(clear_sky_w(3500, tick)),
    }
    assert tick.forecast_w == {1: 600.0}


@pytest.mark.parametrize(
    "when, forecast, expected",
    [
        (NIGHT, 500.0, "nothing"),  # what an old forecast still carries
        (NOON, -50.0, "nothing"),
        (NOON, 10_000.0, "the limit"),
    ],
)
def test_a_forecast_stays_within_what_the_sun_allows(when, forecast, expected):
    tick = World(BASE, QUIET, seed=1).step(when, 10, PANELS, {1: forecast})
    limit = 4000 * tick.clear_sky * 1.05
    assert tick.pv_w[1] == pytest.approx(0 if expected == "nothing" else limit)
    assert tick.forecast_w[1] == pytest.approx(tick.pv_w[1])


def test_on_a_forecast_the_clouds_are_centred():
    """A forecast holds its clouds on average already: under a cloud the PV
    drops below it, between clouds it lies above it, by the clouds' mean."""
    params = replace(QUIET, clouds_per_hour=2)
    tick = World(BASE, params, seed=2).step(NOON, 1800, PANELS, {1: 600.0})  # a cloud
    (cloud,) = tick.started
    assert tick.pv_w[1] == pytest.approx(600 * (1 - cloud.depth) / 0.912, rel=1e-3)
    clear = World(BASE, params, seed=2).step(NOON, 10, PANELS, {1: 600.0})
    assert not clear.started
    assert clear.pv_w[1] == pytest.approx(600 / 0.912, rel=1e-3)


def test_what_the_clouds_leave_on_average():
    assert mean_cloud_factor(0) == 1
    assert mean_cloud_factor(2) == pytest.approx(0.912, abs=0.001)
    assert mean_cloud_factor(4) < mean_cloud_factor(2)


START = datetime(2026, 12, 10, 12, 0, tzinfo=AMS)
FIVE_MINUTES = timedelta(minutes=5)


def series(*values):
    return ForecastSeries(START, FIVE_MINUTES, values)


def test_a_forecast_from_the_fm_client():
    response = {
        "start": "2026-12-10T12:00:00+01:00",
        "values": [600, None, 700.5],
        "resolution": "PT5M",
        "unit": "W",
    }
    assert ForecastSeries.from_response(response, FIVE_MINUTES) == series(
        600.0, None, 700.5
    )


@pytest.mark.parametrize(
    "response",
    [
        None,  # the client failed
        {"values": [600]},
        {"start": "2026-12-10T12:00:00", "values": [600]},  # no time zone
        {"start": "2026-12-10T12:00:00+01:00", "values": []},
        {"start": "2026-12-10T12:00:00+01:00", "values": ["x"]},
        {"start": "2026-12-10T12:00:00+01:00", "values": [600], "resolution": "PT15M"},
    ],
)
def test_an_unusable_response_gives_no_forecast(response):
    assert ForecastSeries.from_response(response, FIVE_MINUTES) is None


@pytest.mark.parametrize(
    "minutes, expected",
    [
        (2.5, 600),  # the middle of the first slot
        (5, 650),  # between the middles
        (6.25, 675),
        (12.5, 700),  # the last slot has no neighbour after it
        (14, 700),
        (0, 600),
        (-1, None),  # before the series
        (15, None),  # after it
    ],
)
def test_the_forecast_between_the_middles_of_the_slots(minutes, expected):
    value = series(600.0, 700.0, 700.0).value_at(START + timedelta(minutes=minutes))
    assert value == (None if expected is None else pytest.approx(expected))


def test_a_slot_without_a_forecast_has_none_and_its_neighbour_its_own():
    forecast = series(600.0, None, 700.0)
    assert forecast.value_at(START + timedelta(minutes=7)) is None
    assert forecast.value_at(START + timedelta(minutes=4)) == 600
    assert forecast.value_at(START + timedelta(minutes=11)) == 700


def test_a_panel_feeds_its_own_phases():
    tick = World(BASE, QUIET, seed=1).step(NOON, 10, PANELS)
    third = tick.pv_w[1] / 3
    assert tick.pv_by_phase == {
        1: pytest.approx(third),
        2: pytest.approx(third + tick.pv_w[2]),
        3: pytest.approx(third),
    }
    assert sum(tick.pv_by_phase.values()) == pytest.approx(sum(tick.pv_w.values()))


def test_a_cloud_takes_20_to_80_percent_of_the_pv_for_1_to_10_minutes():
    world = World(BASE, replace(QUIET, clouds_per_hour=EVERY_TICK_PER_HOUR), seed=2)
    tick = world.step(NOON, 10, PANELS)
    (cloud,) = tick.started
    assert cloud.kind == "cloud"
    assert timedelta(minutes=1) <= cloud.ends_at - NOON <= timedelta(minutes=10)
    clear = clear_sky_w(4000, tick)
    assert tick.pv_w[1] == pytest.approx(clear * (1 - cloud.depth))
    assert 0.2 * clear <= clear - tick.pv_w[1] <= 0.8 * clear


def test_clouds_only_with_the_sun_up():
    params = replace(QUIET, clouds_per_hour=EVERY_TICK_PER_HOUR)
    assert not any(t.started for t in run(World(BASE, params, seed=5), NIGHT, 100))
    assert all(t.started for t in run(World(BASE, params, seed=5), NOON, 100))


def test_an_appliance_runs_on_one_phase_until_it_ends():
    params = replace(QUIET, ovens_per_day=EVERY_TICK_PER_DAY)
    world = World(BASE, params, seed=4)
    tick = world.step(NOON, 10, [])
    (oven,) = tick.started
    assert oven.kind == "oven"
    assert 2000 <= oven.power_w <= 3000
    assert timedelta(minutes=10) <= oven.ends_at - NOON <= timedelta(minutes=30)
    assert tick.house_w == {
        p: pytest.approx(300 + (oven.power_w if p == oven.phase else 0)) for p in PHASES
    }
    world.params = QUIET  # no new ones
    assert oven in world.step(oven.ends_at - timedelta(seconds=1), 10, []).active
    assert world.step(oven.ends_at, 10, []).house_w == {p: 300 for p in PHASES}


def test_kettles_are_about_2_kw_for_2_to_3_minutes():
    params = replace(QUIET, kettles_per_day=EVERY_TICK_PER_DAY)
    (kettle,) = World(BASE, params, seed=6).step(NOON, 10, []).started
    assert kettle.kind == "kettle"
    assert 1800 <= kettle.power_w <= 2200
    assert timedelta(minutes=2) <= kettle.ends_at - NOON <= timedelta(minutes=3)


def test_no_kettle_or_oven_at_night():
    params = replace(
        QUIET, kettles_per_day=EVERY_TICK_PER_DAY, ovens_per_day=EVERY_TICK_PER_DAY
    )
    assert not any(t.started for t in run(World(BASE, params, seed=6), NIGHT, 100))


def test_the_house_drift_moves_the_phases_together():
    tick = World(BASE, replace(QUIET, house_drift_w=400), seed=10).step(NOON, 10, [])
    assert tick.house_w[1] == tick.house_w[2] == tick.house_w[3] != 300


def test_the_house_never_drops_below_its_standby_load():
    world = World(BASE, replace(QUIET, house_drift_w=3000), seed=8)
    ticks = run(world, NIGHT, 5000, panels=[])
    assert min(t.house_w[p] for t in ticks for p in PHASES) == STANDBY_W


def test_meter_noise_stays_within_its_bound():
    world = World(BASE, replace(QUIET, meter_noise_w=50), seed=9)
    noise = [t.house_w[p] - 300 for t in run(world, NOON, 1000, []) for p in PHASES]
    assert -50 <= min(noise) < -45
    assert 45 < max(noise) <= 50


@pytest.mark.parametrize(
    "hour, factor",
    [(3, 0.5), (6, 1.0), (8, 1.5), (12, 1.0), (18, 1.5), (22, 1.0), (23, 0.5)],
)
def test_the_house_follows_its_day_profile(hour, factor):
    assert house_profile_factor(NOON.replace(hour=hour, minute=0)) == factor


APPS_YAML_PANELS = [
    {"peak_wp": 3200, "phases": 1, "connected_to_phase": 1},
    {"peak_wp": 3600, "phases": 1, "connected_to_phase": 2},
]


def test_without_settings_the_apps_yaml_panels_are_emulated():
    assert panels_from(APPS_YAML_PANELS, []) == [
        Panel(1, 3200, (1,)),
        Panel(2, 3600, (2,)),
    ]


def test_a_setting_that_reads_an_emulated_sensor_sets_that_panel():
    """So the meter and the settings agree: a three-phase panel in the
    settings is split over the three phases, whatever apps.yaml says; a
    panel on another sensor is no business of the emulator."""
    settings = [
        {
            "power_entity_id": "sensor.emulated_pv_power_1",
            "peak_power_wp": 4321,
            "phases": 3,
            "fm_sensor_id": 1213,
        },
        {
            "power_entity_id": "sensor.victron_pv",
            "peak_power_wp": 5000,
            "phases": 1,
            "connected_to_phase": 3,
        },
        {
            "power_entity_id": "sensor.emulated_pv_power_3",
            "peak_power_wp": 2000,
            "phases": 1,
            "connected_to_phase": 3,
        },
    ]
    assert panels_from(APPS_YAML_PANELS, settings) == [
        Panel(1, 4321, (1, 2, 3), fm_sensor_id=1213),
        Panel(2, 3600, (2,)),
        Panel(3, 2000, (3,)),
    ]


def test_a_setting_without_a_peak_power_keeps_that_of_apps_yaml():
    settings = [
        {"power_entity_id": "sensor.emulated_pv_power_2", "phases": 1},
    ]
    assert panels_from(APPS_YAML_PANELS, settings)[1] == Panel(2, 3600, (1,))


def test_world_settings_from_apps_yaml():
    params, unknown = WorldParams.from_args({"pv_drift": "0.3", "clouds": 2})
    assert params == replace(WorldParams(), pv_drift=0.3)
    assert unknown == ["clouds"]
    assert WorldParams.from_args(None) == (WorldParams(), [])
