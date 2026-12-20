"""How V2GLibertyGlobals sets off the forecasting automations: with the
reaction opt-in only, in the background, one run at a time."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, Mock

import pytest

from apps.v2g_liberty import constants as c
from apps.v2g_liberty import fm_client
from apps.v2g_liberty import v2g_globals as globals_module
from apps.v2g_liberty.forecast_automations import EnsureOutcome, ForecastTarget
from apps.v2g_liberty.v2g_globals import V2GLibertyGlobals


class FakeSettings:
    """The object storage of the SettingsManager, without the file."""

    def __init__(self):
        self.objects = {}
        self.writes = 0

    def get_object(self, key, default=None):
        value = self.objects.get(key)
        return value if isinstance(value, (dict, list)) else default

    def store_object(self, key, data):
        self.objects[key] = data
        self.writes += 1


SWITCHED_OFF_KEY = "forecast_automations_switched_off"
TO_SWITCH_OFF_KEY = "forecast_automations_to_switch_off"
RESIDENTIAL_KEY = "fm_residential_load_sensor_ids"


@pytest.fixture
def instance(monkeypatch):
    monkeypatch.setattr(c, "FM_MAINS_CONNECTION_ASSET_ID", 178)
    monkeypatch.setattr(c, "FM_RESIDENTIAL_LOAD_SENSOR_IDS", {2: 584, 1: 583})
    monkeypatch.setattr(
        c,
        "SOLAR_PANELS",
        [
            {
                "id": "sp_1",
                "name": "SolarEdge",
                "fm_asset_id": 179,
                "fm_sensor_id": 512,
            },
            {"id": "sp_2", "name": "Not provisioned yet"},
        ],
    )
    monkeypatch.setattr(c, "HA_LATITUDE", 52.0)
    monkeypatch.setattr(c, "HA_LONGITUDE", 5.0)
    obj = object.__new__(V2GLibertyGlobals)
    obj._V2GLibertyGlobals__log = Mock()
    obj.fm_client_app = MagicMock()
    obj.v2g_settings = FakeSettings()
    obj.hass = AsyncMock()
    obj.hass.run_in.return_value = "retry-timer"
    return obj


class Clock:
    """The time get_local_now gives, moved on by the test."""

    def __init__(self):
        self.now = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

    def advance(self, **kwargs):
        self.now += timedelta(**kwargs)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(globals_module, "get_local_now", lambda: clock.now)
    return clock


async def fire_retry(instance, clock):
    """An hour on, the retry the app planned last."""
    clock.advance(hours=1)
    await instance.hass.run_in.await_args.args[0]({})
    await settle()


def opt_in(monkeypatch, on: bool):
    monkeypatch.setattr(fm_client, "reaction_opt_in_on", lambda: on)


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_without_the_opt_in_nothing_is_set_up(instance, monkeypatch):
    opt_in(monkeypatch, False)
    ensure = AsyncMock()
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()

    ensure.assert_not_awaited()


@pytest.mark.asyncio
async def test_the_house_and_the_provisioned_panels_are_the_targets(
    instance, monkeypatch
):
    opt_in(monkeypatch, True)
    ensure = AsyncMock()
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()

    ensure.assert_awaited_once()
    client, mains, targets, lat, lon, _ = ensure.await_args.args
    assert (client, mains, lat, lon) == (instance.fm_client_app.client, 178, 52.0, 5.0)
    assert targets == [
        ForecastTarget(178, 583, "Residential Load L1", solar=False),
        ForecastTarget(178, 584, "Residential Load L2", solar=False),
        ForecastTarget(179, 512, "SolarEdge", solar=True),
    ]


@pytest.mark.asyncio
async def test_calls_close_together_start_one_run_and_a_late_one_one_more(
    instance, monkeypatch
):
    opt_in(monkeypatch, True)
    release = asyncio.Event()
    runs = []
    at_once = {"now": 0, "most": 0}

    async def slow_ensure(*args, **kwargs):
        runs.append(args)
        at_once["now"] += 1
        at_once["most"] = max(at_once["most"], at_once["now"])
        await release.wait()
        at_once["now"] -= 1
        return EnsureOutcome()

    monkeypatch.setattr(globals_module, "ensure_forecast_automations", slow_ensure)
    soon = instance._V2GLibertyGlobals__ensure_forecast_automations_soon

    soon()
    soon()  # before the first run has started: the same run
    await settle()
    assert len(runs) == 1

    soon()  # while it runs: one more round once it ends, not a second run
    soon()
    await settle()
    release.set()
    await settle()

    assert len(runs) == 2
    assert at_once["most"] == 1
    assert instance._forecast_automations_running is False


@pytest.mark.asyncio
async def test_a_removed_panel_has_its_forecast_switched_off(instance, monkeypatch):
    opt_in(monkeypatch, True)
    switch_off = AsyncMock()
    monkeypatch.setattr(globals_module, "deactivate_forecast_automation", switch_off)

    instance._V2GLibertyGlobals__switch_off_forecast_soon(512, "SolarEdge")
    await settle()

    switch_off.assert_awaited_once()
    assert switch_off.await_args.args[1:4] == (178, 512, "SolarEdge")


@pytest.mark.asyncio
async def test_a_panel_removed_during_a_run_is_switched_off_after_it(
    instance, monkeypatch
):
    # The run may create the panel's automation after the removal; switching
    # off at the same time would find nothing and leave that one running.
    opt_in(monkeypatch, True)
    release = asyncio.Event()
    order = []

    async def slow_ensure(*args, **kwargs):
        order.append("ensure")
        await release.wait()
        return EnsureOutcome()

    async def switch_off(*args, **kwargs):
        order.append("switch off")
        return True

    monkeypatch.setattr(globals_module, "ensure_forecast_automations", slow_ensure)
    monkeypatch.setattr(globals_module, "deactivate_forecast_automation", switch_off)

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()
    instance._V2GLibertyGlobals__switch_off_forecast_soon(512, "SolarEdge")
    await settle()
    assert order == ["ensure"]

    release.set()
    await settle()

    assert order == ["ensure", "switch off"]
    assert instance._forecast_automations_running is False


@pytest.mark.asyncio
async def test_a_panel_removed_and_added_again_ends_up_switched_on(
    instance, monkeypatch
):
    opt_in(monkeypatch, True)
    order = []

    async def ensure(*args, **kwargs):
        order.append("ensure")
        return EnsureOutcome()

    async def switch_off(*args, **kwargs):
        order.append("switch off")
        return True

    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)
    monkeypatch.setattr(globals_module, "deactivate_forecast_automation", switch_off)

    instance._V2GLibertyGlobals__switch_off_forecast_soon(512, "SolarEdge")
    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()

    # Switching off first, so the ensure switches the panel's one back on.
    assert order == ["switch off", "ensure"]


@pytest.mark.asyncio
async def test_the_automations_the_app_switched_off_are_kept_in_the_settings(
    instance, monkeypatch
):
    # A restart between removing a panel and adding it again must not turn
    # the app's own switch-off into a pause it leaves alone.
    opt_in(monkeypatch, True)
    instance.v2g_settings.objects[SWITCHED_OFF_KEY] = [77]
    seen = []

    async def switch_off(*args, switched_off):
        switched_off.add(89)
        return True

    async def ensure(*args, switched_off, last_try=False):
        seen.append(set(switched_off))
        switched_off.discard(77)
        return EnsureOutcome()

    monkeypatch.setattr(globals_module, "deactivate_forecast_automation", switch_off)
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)

    instance._V2GLibertyGlobals__switch_off_forecast_soon(512, "SolarEdge")
    await settle()
    assert instance.v2g_settings.objects[SWITCHED_OFF_KEY] == [77, 89]

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()
    assert seen == [{77, 89}]
    assert instance.v2g_settings.objects[SWITCHED_OFF_KEY] == [89]


@pytest.mark.asyncio
async def test_the_settings_are_only_written_when_the_ids_change(instance, monkeypatch):
    opt_in(monkeypatch, True)
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", AsyncMock())

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()

    assert instance.v2g_settings.writes == 0


@pytest.mark.parametrize("stored", [None, {"89": True}, [89, "90", None]])
@pytest.mark.asyncio
async def test_a_missing_or_odd_stored_value_reads_as_the_ids_it_holds(
    instance, monkeypatch, stored
):
    opt_in(monkeypatch, True)
    if stored is not None:
        instance.v2g_settings.objects[SWITCHED_OFF_KEY] = stored
    ensure = AsyncMock()
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()

    expected = {89} if isinstance(stored, list) else set()
    assert ensure.await_args.kwargs["switched_off"] == expected


@pytest.mark.asyncio
async def test_an_unfinished_run_is_done_again_after_an_hour_a_few_times(
    instance, monkeypatch
):
    """One failed read at start-up waited for the next restart, while the log
    said the automations would wait for the next run."""
    opt_in(monkeypatch, True)
    ensure = AsyncMock(return_value=EnsureOutcome(unfinished=True))
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)
    run_in = instance.hass.run_in

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()
    for _ in range(3):
        assert run_in.await_args.kwargs["delay"] == 3600
        callback = run_in.await_args.args[0]
        await callback({})
        await settle()

    # The first run and three retries; then it stops trying.
    assert ensure.await_count == 4
    assert run_in.await_count == 3
    log = instance._V2GLibertyGlobals__log
    assert "after 3 retries" in log.call_args.args[0]
    assert log.call_args.kwargs.get("level") == "WARNING"


@pytest.mark.asyncio
async def test_a_finished_run_plans_no_retry_and_resets_the_count(
    instance, monkeypatch
):
    opt_in(monkeypatch, True)
    unfinished, finished = EnsureOutcome(unfinished=True), EnsureOutcome()
    ensure = AsyncMock(side_effect=[unfinished, finished, unfinished])
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)
    run_in = instance.hass.run_in

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()
    await run_in.await_args.args[0]({})
    await settle()
    assert run_in.await_count == 1  # the retry finished the run

    # A later failure starts counting from the first retry again.
    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()
    assert run_in.await_count == 2
    assert instance._forecast_retries == 1


@pytest.mark.asyncio
async def test_a_removed_panel_is_switched_off_also_without_the_opt_in(
    instance, monkeypatch
):
    """The opt-in may have been on when the automation was made; once the
    panel is gone from the settings, no later run knows its sensor."""
    opt_in(monkeypatch, False)
    switch_off = AsyncMock(return_value=True)
    ensure = AsyncMock()
    monkeypatch.setattr(globals_module, "deactivate_forecast_automation", switch_off)
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)

    instance._V2GLibertyGlobals__switch_off_forecast_soon(512, "SolarEdge")
    await settle()

    switch_off.assert_awaited_once()
    ensure.assert_not_awaited()
    assert instance.v2g_settings.objects[TO_SWITCH_OFF_KEY] == []


@pytest.mark.asyncio
async def test_a_failed_switch_off_is_kept_and_tried_again(instance, monkeypatch):
    opt_in(monkeypatch, False)
    switch_off = AsyncMock(side_effect=[False, True])
    monkeypatch.setattr(globals_module, "deactivate_forecast_automation", switch_off)
    run_in = instance.hass.run_in

    instance._V2GLibertyGlobals__switch_off_forecast_soon(512, "SolarEdge")
    await settle()
    # Tried once in that run, kept in the settings, and an hour later again.
    assert switch_off.await_count == 1
    assert instance.v2g_settings.objects[TO_SWITCH_OFF_KEY] == [
        {"sensor": 512, "label": "SolarEdge"}
    ]
    assert run_in.await_args.kwargs["delay"] == 3600

    await run_in.await_args.args[0]({})
    await settle()

    assert switch_off.await_count == 2
    assert instance.v2g_settings.objects[TO_SWITCH_OFF_KEY] == []


@pytest.mark.asyncio
async def test_a_switch_off_left_from_before_a_restart_is_done_at_the_next_run(
    instance, monkeypatch
):
    opt_in(monkeypatch, False)
    instance.v2g_settings.objects[TO_SWITCH_OFF_KEY] = [
        {"sensor": 512, "label": "SolarEdge"},
        {"sensor": "odd"},
    ]
    switch_off = AsyncMock(return_value=True)
    monkeypatch.setattr(globals_module, "deactivate_forecast_automation", switch_off)

    # As after provisioning the grid connection at start-up.
    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()

    switch_off.assert_awaited_once()
    assert switch_off.await_args.args[1:4] == (178, 512, "SolarEdge")
    assert instance.v2g_settings.objects[TO_SWITCH_OFF_KEY] == []


WAITING = EnsureOutcome(unfinished=True, waiting_for_station=True)
UNREACHABLE = EnsureOutcome(unfinished=True)


def last_tries(ensure) -> list[bool]:
    return [call.kwargs["last_try"] for call in ensure.await_args_list]


@pytest.mark.asyncio
async def test_the_last_retry_no_longer_waits_for_the_weather_station(
    instance, monkeypatch, clock
):
    opt_in(monkeypatch, True)
    ensure = AsyncMock(return_value=WAITING)
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()
    for _ in range(3):
        await fire_retry(instance, clock)

    assert last_tries(ensure) == [False, False, False, True]


@pytest.mark.asyncio
async def test_panels_saved_one_after_the_other_all_wait_for_the_station(
    instance, monkeypatch, clock
):
    """The stations may not be public yet: that asks for time, not for a
    number of tries. Four panels saved in a few minutes at a first
    installation made the fourth go without irradiance."""
    opt_in(monkeypatch, True)
    ensure = AsyncMock(return_value=WAITING)
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)

    for _ in range(4):
        instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
        await settle()
        clock.advance(minutes=2)

    assert last_tries(ensure) == [False] * 4


@pytest.mark.asyncio
async def test_only_failed_station_lookups_count_towards_the_last_try(
    instance, monkeypatch, clock
):
    """FlexMeasures not reachable for three hours used up the retries, so the
    first real lookup after it was already the last try: a panel went
    without irradiance without ever having waited for the station."""
    opt_in(monkeypatch, True)
    ensure = AsyncMock(side_effect=[UNREACHABLE] * 3 + [WAITING])
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()
    for _ in range(3):
        await fire_retry(instance, clock)

    assert last_tries(ensure) == [False] * 4


@pytest.mark.asyncio
async def test_a_panel_saved_during_the_retries_gets_a_series_of_its_own(
    instance, monkeypatch, clock
):
    """Saved after two retries, the panel would otherwise have had one more
    try and then waited for the next start of the app."""
    opt_in(monkeypatch, True)
    ensure = AsyncMock(side_effect=[UNREACHABLE] * 2 + [WAITING] * 4)
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)
    run_in = instance.hass.run_in

    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
    await settle()
    await fire_retry(instance, clock)
    clock.advance(minutes=10)
    instance._V2GLibertyGlobals__ensure_forecast_automations_soon()  # saved
    await settle()
    fired = 2
    while run_in.await_count > fired:  # each retry the app planned, no more
        fired = run_in.await_count
        await fire_retry(instance, clock)

    assert run_in.await_count == 2 + 3
    assert last_tries(ensure) == [False] * 5 + [True]


@pytest.mark.asyncio
async def test_a_finished_run_starts_the_wait_for_the_station_afresh(
    instance, monkeypatch, clock
):
    opt_in(monkeypatch, True)
    ensure = AsyncMock(side_effect=[WAITING, WAITING, EnsureOutcome(), WAITING])
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)

    for _ in range(4):
        instance._V2GLibertyGlobals__ensure_forecast_automations_soon()
        await settle()
        clock.advance(hours=2)

    # Waiting since the fourth run, not since the first.
    assert instance._station_lookup_failing_since == clock.now - timedelta(hours=2)


def _provisioning(instance, monkeypatch, phases: int, residential: dict):
    """The FlexMeasures side of provisioning the grid connection, with the
    Residential Load sensors of the previous provisioning in place."""
    monkeypatch.setattr(c, "GRID_PHASES", phases)
    monkeypatch.setattr(c, "GRID_CAPACITY_PER_PHASE", 25)
    monkeypatch.setattr(c, "GRID_CONSUMPTION_ENTITIES", ["sensor.l1"])
    monkeypatch.setattr(c, "FM_RESIDENTIAL_LOAD_SENSOR_IDS", residential)
    for name in (
        "FM_GRID_CONSUMPTION_SENSOR_IDS",
        "FM_GRID_PRODUCTION_SENSOR_IDS",
        "FM_AGGREGATE_POWER_SENSOR_ID",
        "FM_AGGREGATE_CONSUMPTION_SENSOR_ID",
        "FM_AGGREGATE_PRODUCTION_SENSOR_ID",
        "FM_EMS_STATUS_SENSOR_ID",
    ):
        monkeypatch.setattr(c, name, getattr(c, name, None), raising=False)
    ids = {"Residential Load L1": 583, "Residential Load L2": 584}
    ids["Residential Load L3"] = 585
    fm = instance.fm_client_app
    fm._charger_asset_id = None
    fm.ensure_asset = AsyncMock(return_value=178)
    fm.ensure_sensor = AsyncMock(side_effect=lambda **kw: ids.get(kw["name"], 1))
    fm.client.update_asset = AsyncMock()
    instance._V2GLibertyGlobals__set_fm_optimisation_context = AsyncMock()


@pytest.mark.asyncio
async def test_provisioning_the_grid_connection_sets_off_the_forecasts(
    instance, monkeypatch
):
    """Only then do the Residential Load sensors exist; without this call the
    house would never get its forecasts, and nothing would say so."""
    opt_in(monkeypatch, True)
    _provisioning(instance, monkeypatch, phases=1, residential={})
    ensure = AsyncMock()
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", ensure)

    await instance._V2GLibertyGlobals__provision_grid_assets()
    await settle()

    ensure.assert_awaited_once()
    assert [t.sensor_id for t in ensure.await_args.args[2]][:1] == [583]


@pytest.mark.asyncio
async def test_from_three_phases_to_one_the_others_forecasts_are_switched_off(
    instance, monkeypatch
):
    opt_in(monkeypatch, True)
    _provisioning(instance, monkeypatch, phases=1, residential={1: 583, 2: 584, 3: 585})
    switch_off = AsyncMock(return_value=True)
    monkeypatch.setattr(globals_module, "deactivate_forecast_automation", switch_off)
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", AsyncMock())

    await instance._V2GLibertyGlobals__provision_grid_assets()
    await settle()

    assert [call.args[2:4] for call in switch_off.await_args_list] == [
        (584, "Residential Load L2"),
        (585, "Residential Load L3"),
    ]


@pytest.mark.asyncio
async def test_a_phase_that_is_gone_is_also_recognised_after_a_restart(
    instance, monkeypatch
):
    """The provisioning right after going to one phase failed and the app
    restarted: the sensors in memory are empty, the stored ones are not."""
    opt_in(monkeypatch, True)
    instance.v2g_settings.objects[RESIDENTIAL_KEY] = {"1": 583, "2": 584, "3": 585}
    _provisioning(instance, monkeypatch, phases=1, residential={})
    switch_off = AsyncMock(return_value=True)
    monkeypatch.setattr(globals_module, "deactivate_forecast_automation", switch_off)
    monkeypatch.setattr(globals_module, "ensure_forecast_automations", AsyncMock())

    await instance._V2GLibertyGlobals__provision_grid_assets()
    await settle()

    assert [call.args[2] for call in switch_off.await_args_list] == [584, 585]
    assert instance.v2g_settings.objects[RESIDENTIAL_KEY] == {"1": 583}
