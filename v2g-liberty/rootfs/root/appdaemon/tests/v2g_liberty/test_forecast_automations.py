"""Tests for the forecasting automations V2G Liberty creates in FlexMeasures."""

from unittest.mock import Mock

import pytest
from flexmeasures_client.exceptions import InsufficientServerVersionError

from apps.v2g_liberty.forecast_automations import (
    AUTOMATION_NAME_MAX,
    EnsureOutcome,
    ForecastTarget,
    automation_name,
    cron_for,
    deactivate_forecast_automation,
    ensure_forecast_automations,
    forecast_sensor_of,
    nearest_irradiance_sensor,
)

MAINS = 178
HOME = (52.37, 4.89)  # a home in the north of the Netherlands

UTRECHT = {
    "id": 10,
    "name": "Weather station Utrecht",
    "generic_asset_type": {"id": 13, "name": "weather station"},
    "latitude": 52.0867,
    "longitude": 5.088,
    "sensors": [{"id": 19, "name": "temperature"}, {"id": 20, "name": "irradiance"}],
}
ANTWERP = {
    "id": 372,
    "name": "Weather station Antwerp",
    "generic_asset_type": {"id": 13, "name": "weather station"},
    "latitude": 51.260197,
    "longitude": 4.402771,
    "sensors": [{"id": 1168, "name": "irradiance"}],
}
MARKET = {
    "id": 27,
    "name": "NL electricity market",
    "generic_asset_type": {"id": 14, "name": "market zone"},
    "latitude": 52.1,
    "longitude": 5.6,
    "sensors": [{"id": 55, "name": "irradiance"}],
}


def house(*sensor_ids):
    return [
        ForecastTarget(MAINS, sid, f"Residential Load L{i}", solar=False)
        for i, sid in enumerate(sensor_ids, start=1)
    ]


def panel(asset_id, sensor_id, name):
    return ForecastTarget(asset_id, sensor_id, name, solar=True)


class FakeClient:
    """The automation calls of the FlexMeasures client, on a dict of
    automations by id. ``details`` gives what get_automation returns."""

    def __init__(self, automations=(), public=(UTRECHT, ANTWERP, MARKET)):
        self.automations = {a["id"]: dict(a) for a in automations}
        self.public = list(public)
        self.created = []
        self.updated = []
        self.next_id = 900
        self.fail_on_sensor = None
        self.list_error = None
        self.lookup_error = None

    async def get_automations(self, asset_id, include_child_assets=True):
        if self.list_error:
            raise self.list_error
        assert asset_id == MAINS and include_child_assets
        return [
            {k: a[k] for k in ("id", "asset", "type", "name", "active")}
            for a in self.automations.values()
        ]

    async def get_automation(self, asset_id, automation_id):
        a = self.automations[automation_id]
        assert a["asset"] == asset_id
        return {**a, "parameters": a.get("parameters", {})}

    async def add_automation(self, **kwargs):
        if kwargs["parameters"]["sensor"] == self.fail_on_sensor:
            raise ValueError("Request failed with status code 422: refused.")
        self.created.append(kwargs)
        self.next_id += 1
        return {"id": self.next_id}

    async def update_automation(self, asset_id, automation_id, **kwargs):
        self.updated.append((asset_id, automation_id, kwargs))
        return {}

    async def request(self, uri, method, params=None):
        assert (uri, method) == ("assets/public", "GET")
        assert "generic_asset_type" in params["fields"]
        if self.lookup_error:
            raise self.lookup_error
        return self.public, 200


def existing(automation_id, asset, sensor, active=True, kind="forecasting"):
    return {
        "id": automation_id,
        "asset": asset,
        "type": kind,
        "name": f"automation {automation_id}",
        "active": active,
        "parameters": {"sensor": sensor},
    }


async def ensure(client, targets, location=HOME, switched_off=None, last_try=False):
    log = Mock()
    await ensure_forecast_automations(
        client,
        MAINS,
        targets,
        *location,
        log,
        switched_off=set() if switched_off is None else switched_off,
        last_try=last_try,
    )
    return log


def infos(log):
    return [c.args[0] for c in log.call_args_list if "level" not in c.kwargs]


def warnings(log):
    return [c.args[0] for c in log.call_args_list if c.kwargs.get("level") == "WARNING"]


@pytest.mark.asyncio
async def test_each_sensor_gets_an_hourly_forecast_the_panels_with_irradiance():
    client = FakeClient()
    await ensure(client, house(583, 584, 585) + [panel(179, 512, "SolarEdge (set 2)")])

    by_sensor = {a["parameters"]["sensor"]: a for a in client.created}
    assert sorted(by_sensor) == [512, 583, 584, 585]
    assert by_sensor[583] == {
        "asset_id": MAINS,
        "name": "Residential Load L1 forecast",
        "cron": "43 * * * *",
        "automation_type": "forecasting",
        "parameters": {"sensor": 583},
        "config": None,
    }
    assert by_sensor[512]["asset_id"] == 179
    assert by_sensor[512]["name"] == "SolarEdge (set 2) forecast"
    # Utrecht is nearer to this home than Antwerp.
    assert by_sensor[512]["config"] == {"future-regressors": [20]}


@pytest.mark.asyncio
async def test_a_sensor_that_already_has_one_is_left_alone():
    client = FakeClient(
        automations=[
            existing(86, MAINS, 583),
            existing(87, MAINS, 584, active=False),
            existing(90, 184, 531),
        ]
    )
    log = await ensure(client, house(583, 584) + [panel(184, 531, "SMA (set1)")])

    assert client.created == []
    # A paused one on the house is someone's choice, not the app's.
    assert client.updated == []
    assert (
        "The forecasting automation 87 of 'Residential Load L2' is paused "
        "on the server; left as it is." in infos(log)
    )
    # The log still shows that the check ran.
    log.assert_called_with(
        "Forecasting automations for 3 sensors: 0 created, "
        "0 switched back on, 2 already there, 1 paused on the server."
    )


@pytest.mark.asyncio
async def test_a_panel_that_returns_gets_the_forecast_the_app_switched_off_back():
    client = FakeClient(automations=[existing(90, 184, 531, active=False)])
    switched_off = {90}
    await ensure(client, [panel(184, 531, "SMA (set1)")], switched_off=switched_off)

    assert client.created == []
    assert client.updated == [(184, 90, {"active": True})]
    # Switched on, so a later pause is no longer the app's own.
    assert switched_off == set()


@pytest.mark.asyncio
async def test_a_panel_forecast_paused_by_someone_else_stays_paused():
    # Seita pauses an automation to stop it; switching it on at every start
    # would leave them only deleting it, which the app then undoes too.
    # 90 is the app's own, of a removed panel: it does not make 89 the app's.
    client = FakeClient(
        automations=[
            existing(89, 179, 512, active=False),
            existing(90, 184, 531, active=False),
        ]
    )
    switched_off = {90}
    log = await ensure(
        client, [panel(179, 512, "SolarEdge (set 2)")], switched_off=switched_off
    )

    assert client.created == []
    assert client.updated == []
    assert switched_off == {90}
    log.assert_called_with(
        "Forecasting automations for 1 sensors: 0 created, "
        "0 switched back on, 0 already there, 1 paused on the server."
    )


@pytest.mark.asyncio
async def test_a_forecast_someone_switched_on_again_is_no_longer_the_apps():
    # Otherwise their later pause would be undone as if it were the app's.
    client = FakeClient(automations=[existing(90, 184, 531)])
    switched_off = {90}
    await ensure(client, [panel(184, 531, "SMA (set1)")], switched_off=switched_off)

    assert client.updated == []
    assert switched_off == set()


@pytest.mark.asyncio
async def test_the_ids_of_deleted_automations_are_forgotten():
    # A removed panel's automation is still on the server, so it stays
    # remembered for when the panel returns; 55 was deleted there.
    client = FakeClient(
        automations=[existing(86, MAINS, 583), existing(90, 184, 531, active=False)]
    )
    switched_off = {55, 90}
    await ensure(client, house(583), switched_off=switched_off)

    assert client.updated == []
    assert switched_off == {90}


@pytest.mark.asyncio
async def test_a_failing_read_forgets_nothing():
    client = FakeClient()
    client.list_error = ValueError("Request failed with status code 500")
    switched_off = {55}
    await ensure(client, house(583), switched_off=switched_off)

    assert switched_off == {55}


@pytest.mark.asyncio
async def test_a_failed_switch_on_is_tried_again_next_run():
    client = FakeClient(automations=[existing(90, 184, 531, active=False)])

    async def refuse(*args, **kwargs):
        raise ValueError("Request failed with status code 503")

    client.update_automation = refuse
    switched_off = {90}
    log = await ensure(
        client, [panel(184, 531, "SMA (set1)")], switched_off=switched_off
    )

    assert switched_off == {90}
    assert len(warnings(log)) == 1


@pytest.mark.asyncio
async def test_a_panel_with_an_active_forecast_besides_a_paused_one_is_left_alone():
    client = FakeClient(
        automations=[existing(90, 184, 531), existing(95, 184, 531, active=False)]
    )
    await ensure(client, [panel(184, 531, "SMA (set1)")])

    assert client.created == []
    assert client.updated == []


@pytest.mark.asyncio
async def test_other_kinds_of_automation_do_not_count():
    client = FakeClient(automations=[existing(5, MAINS, 583, kind="reporting")])
    await ensure(client, house(583))

    assert [a["parameters"]["sensor"] for a in client.created] == [583]


@pytest.mark.parametrize(
    "public, location",
    [
        ((UTRECHT, ANTWERP), (None, None)),  # no home location in HA
        ((UTRECHT, ANTWERP), (0.0, 0.0)),  # HA's location left unset
        ((UTRECHT, ANTWERP), (59.91, 10.75)),  # Oslo: Utrecht is ~900 km away
    ],
    ids=["no-location", "unset-location", "too-far"],
)
@pytest.mark.asyncio
async def test_without_a_station_the_panel_forecast_goes_without_irradiance(
    public, location
):
    """Trying again changes neither, so the panel does not wait; but the
    log says so out loud, as the forecast is the poorer for it."""
    client = FakeClient(public=public)
    log = await ensure(client, [panel(179, 512, "SolarEdge (set 2)")], location)

    assert [a["config"] for a in client.created] == [None]
    assert len(warnings(log)) == 1
    # (0, 0) is a location left unset, not one far from every station.
    expected = "km away" if location[0] else "No home location"
    assert expected in warnings(log)[0]


@pytest.mark.asyncio
async def test_all_of_the_netherlands_is_within_reach_of_a_station():
    client = FakeClient()
    # Delfzijl, the farthest from Utrecht and Antwerp: ~185 km.
    await ensure(client, [panel(179, 512, "SolarEdge (set 2)")], (53.33, 6.92))

    assert [a["config"] for a in client.created] == [{"future-regressors": [20]}]


@pytest.mark.parametrize(
    "error, public",
    [
        (TimeoutError("no answer"), (UTRECHT, ANTWERP)),
        (None, None),  # an empty answer is no "no station"
        (None, []),  # no station at all: perhaps not public yet
        (None, [MARKET]),  # assets, but no weather station among them
    ],
    ids=["request-fails", "empty-answer", "empty-list", "no-station"],
)
@pytest.mark.asyncio
async def test_a_failed_station_lookup_postpones_the_new_panel_forecasts(error, public):
    # The regressor cannot be added later, so creating it now without one
    # would leave the panel without irradiance for good.
    client = FakeClient(automations=[existing(90, 184, 531, active=False)])
    client.public = public
    client.lookup_error = error
    log = await ensure(
        client,
        house(583)
        + [panel(179, 512, "SolarEdge (set 2)"), panel(184, 531, "SMA (set1)")],
        switched_off={90},
    )

    # The house goes on; a returning panel needs no lookup to be switched on.
    assert [a["parameters"]["sensor"] for a in client.created] == [583]
    assert client.updated == [(184, 90, {"active": True})]
    assert len(warnings(log)) == 1
    assert "next run" in warnings(log)[0]
    log.assert_called_with(
        "Forecasting automations for 3 sensors: 1 created, "
        "1 switched back on, 0 already there, 1 postponed."
    )


@pytest.mark.asyncio
async def test_the_stations_are_only_looked_up_for_a_panel_without_a_forecast():
    client = FakeClient(automations=[existing(89, 179, 512)])
    client.request = Mock(side_effect=AssertionError("no lookup expected"))
    await ensure(client, house(583) + [panel(179, 512, "SolarEdge (set 2)")])

    assert [a["parameters"]["sensor"] for a in client.created] == [583]


@pytest.mark.asyncio
async def test_a_server_without_automations_is_no_failure():
    client = FakeClient()
    client.list_error = InsufficientServerVersionError("server of 1.1.0 or above")
    log = await ensure(client, house(583))

    assert client.created == []
    assert warnings(log) == []


@pytest.mark.asyncio
async def test_one_refusal_does_not_stop_the_others():
    client = FakeClient()
    client.fail_on_sensor = 584
    log = await ensure(client, house(583, 584, 585))

    assert [a["parameters"]["sensor"] for a in client.created] == [583, 585]
    assert len(warnings(log)) == 1
    assert "Residential Load L2" in warnings(log)[0]
    log.assert_called_with(
        "Forecasting automations for 3 sensors: 2 created, "
        "0 switched back on, 0 already there, 1 failed."
    )


@pytest.mark.asyncio
async def test_a_failing_read_creates_nothing():
    # Creating without knowing what exists could double Seita's automations.
    client = FakeClient()
    client.list_error = ValueError("Request failed with status code 500")
    log = await ensure(client, house(583))

    assert client.created == []
    assert len(warnings(log)) == 1


@pytest.mark.asyncio
async def test_nothing_happens_before_the_grid_connection_is_provisioned():
    client = FakeClient()
    await ensure_forecast_automations(
        client, None, house(583), *HOME, Mock(), switched_off=set()
    )

    assert client.created == []


@pytest.mark.asyncio
async def test_a_removed_panel_has_its_forecast_switched_off():
    client = FakeClient(automations=[existing(89, 179, 512), existing(86, MAINS, 583)])
    switched_off = {90}
    await deactivate_forecast_automation(
        client, MAINS, 512, "SolarEdge (set 2)", Mock(), switched_off=switched_off
    )

    assert client.updated == [(179, 89, {"active": False})]
    # Remembered, so the app switches it on again when the panel returns.
    assert switched_off == {89, 90}


@pytest.mark.asyncio
async def test_switching_off_without_an_automation_does_nothing():
    # Already inactive: paused by someone else, so not the app's to switch
    # on when the panel returns.
    client = FakeClient(automations=[existing(89, 179, 512, active=False)])
    log = Mock()
    switched_off = set()
    await deactivate_forecast_automation(
        client, MAINS, 512, "SolarEdge (set 2)", log, switched_off=switched_off
    )
    client.list_error = ValueError("Request failed with status code 500")
    await deactivate_forecast_automation(
        client, MAINS, 512, "SolarEdge (set 2)", log, switched_off=switched_off
    )

    assert client.updated == []
    assert switched_off == set()
    assert len(warnings(log)) == 1


@pytest.mark.asyncio
async def test_a_refused_switch_off_is_not_remembered():
    client = FakeClient(automations=[existing(89, 179, 512)])

    async def refuse(*args, **kwargs):
        raise ValueError("Request failed with status code 503")

    client.update_automation = refuse
    log = Mock()
    switched_off = set()
    await deactivate_forecast_automation(
        client, MAINS, 512, "SolarEdge (set 2)", log, switched_off=switched_off
    )

    assert switched_off == set()
    assert len(warnings(log)) == 1


def test_the_nearest_station_wins_by_distance():
    # A home in Zeeuws-Vlaanderen is nearer to Antwerp than to Utrecht.
    found = nearest_irradiance_sensor([UTRECHT, ANTWERP, MARKET], 51.30, 3.80)

    assert (found.sensor_id, found.station) == (1168, "Weather station Antwerp")
    assert 40 < found.distance_km < 45


def test_a_station_without_coordinates_or_irradiance_is_passed_over():
    no_coordinates = {**ANTWERP, "latitude": None}
    no_irradiance = {**UTRECHT, "sensors": [{"id": 19, "name": "temperature"}]}

    assert nearest_irradiance_sensor([no_coordinates, no_irradiance], *HOME) is None


@pytest.mark.parametrize(
    "details, sensor",
    [
        ({"parameters": {"sensor": 583}}, 583),
        ({"parameters": {"sensor": {"id": 583}}}, 583),
        ({"parameters": {}, "output-sensors": [583]}, 583),
        ({"parameters": {}, "output-sensors": [{"id": 583}]}, 583),
        ({"parameters": {}, "output-sensors": [583, 584]}, None),
        ({}, None),
    ],
)
def test_the_forecast_sensor_is_read_from_the_details(details, sensor):
    assert forecast_sensor_of(details) == sensor


def test_names_and_minutes():
    assert automation_name("SMA (set1)") == "SMA (set1) forecast"
    assert len(automation_name("x" * 100)) == AUTOMATION_NAME_MAX
    assert cron_for(583) == "43 * * * *"
    assert cron_for(584) == "44 * * * *"
    assert cron_for(60) == "0 * * * *"


@pytest.mark.parametrize(
    "error, public",
    [(TimeoutError("no answer"), (UTRECHT, ANTWERP)), (None, [])],
    ids=["request-fails", "no-station"],
)
@pytest.mark.asyncio
async def test_on_the_last_try_a_panel_no_longer_waits_for_the_station(error, public):
    """A lookup that keeps failing (a refusal, stations that never become
    public) would otherwise leave the panel without a forecast for good."""
    client = FakeClient(public=public)
    client.lookup_error = error
    log = await ensure(client, [panel(179, 512, "SolarEdge (set 2)")], last_try=True)

    assert [a["config"] for a in client.created] == [None]
    assert len(warnings(log)) == 1
    assert "delete one in FlexMeasures" in warnings(log)[0]
    log.assert_called_with(
        "Forecasting automations for 1 sensors: 1 created, "
        "0 switched back on, 0 already there."
    )


@pytest.mark.parametrize(
    "setup, done",
    [
        (lambda client: None, True),  # switched off
        (lambda client: client.automations.clear(), True),  # nothing to switch off
        (
            lambda client: setattr(
                client,
                "list_error",
                InsufficientServerVersionError("server of 1.1.0 or above"),
            ),
            True,
        ),
        (
            lambda client: setattr(
                client, "list_error", ValueError("Request failed with status code 500")
            ),
            False,
        ),
    ],
    ids=["switched-off", "none-there", "no-automations", "read-fails"],
)
@pytest.mark.asyncio
async def test_a_switch_off_says_whether_it_is_done(setup, done):
    """The caller keeps one that is not done, to try again."""
    client = FakeClient(automations=[existing(89, 179, 512)])
    setup(client)
    result = await deactivate_forecast_automation(
        client, MAINS, 512, "SolarEdge (set 2)", Mock(), switched_off=set()
    )

    assert result is done


@pytest.mark.asyncio
async def test_a_switch_off_without_a_connection_is_not_done():
    result = await deactivate_forecast_automation(
        None, MAINS, 512, "SolarEdge (set 2)", Mock(), switched_off=set()
    )

    assert result is False


def _unreadable(client):
    client.list_error = ValueError("Request failed with status code 500")


def _one_refused(client):
    client.fail_on_sensor = 584


def _no_station(client):
    client.lookup_error = TimeoutError("no answer")


def _no_automations_on_server(client):
    client.list_error = InsufficientServerVersionError("server of 1.1.0 or above")


@pytest.mark.parametrize(
    "setup, outcome",
    [
        (lambda client: None, EnsureOutcome()),
        (_unreadable, EnsureOutcome(unfinished=True)),
        (_one_refused, EnsureOutcome(unfinished=True)),
        (_no_station, EnsureOutcome(unfinished=True, waiting_for_station=True)),
        (_no_automations_on_server, EnsureOutcome()),
    ],
    ids=["all-made", "read-fails", "one-refused", "lookup-fails", "no-automations"],
)
@pytest.mark.asyncio
async def test_the_run_says_whether_it_is_unfinished(setup, outcome):
    """The caller tries an unfinished run again later; a server that has no
    automations will not get them by trying again. Only a panel waiting for
    the station counts towards its last try."""
    client = FakeClient()
    setup(client)
    result = await ensure_forecast_automations(
        client,
        MAINS,
        house(583, 584) + [panel(179, 512, "SolarEdge (set 2)")],
        *HOME,
        Mock(),
        switched_off=set(),
    )

    assert result == outcome
