"""The guard around a schedule request in FMClient.get_new_schedule.

flexmeasures-client 0.9.6 waits for the scheduling job on FlexMeasures 0.33+,
for up to job_polling_timeout per attempt, so a healthy request can now run
for many minutes. The guard that treats a request as lost must allow for
that, and the busy flag must come down on every path, because the guard is
no longer short enough to repair a flag that was left standing.
"""

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty import fm_client as fm_module
from apps.v2g_liberty.fm_client import FMClient
from apps.v2g_liberty.recourse.rules import ReactionSchedule
from flexmeasures_client import FlexMeasuresClient
from flexmeasures_client.exceptions import JobFailedError, JobTimeoutError

TEST_TZ = timezone(timedelta(hours=1))
TEST_NOW = datetime(2026, 2, 22, 12, 0, 0, tzinfo=TEST_TZ)
FIXTURES = Path(__file__).parent / "fixtures" / "fm"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


@pytest.fixture
def fm(monkeypatch):
    monkeypatch.setattr(c, "TZ", TEST_TZ, raising=False)
    monkeypatch.setattr(c, "EVENT_RESOLUTION", timedelta(minutes=5), raising=False)
    hass = AsyncMock()
    hass.log = MagicMock()
    client = FMClient(hass, MagicMock())
    # The real limits matter here, not a mock's.
    client.client = MagicMock(
        request_retry_timeout=200.0,
        job_polling_timeout=600.0,
        # The real client returns the schedule as a dict; so does the mock.
        trigger_and_get_schedule=AsyncMock(
            return_value=_fixture("schedule_without_reaction")
        ),
        # No prices: for nl_generic the request then keeps the price sensor.
        get_sensor_data=AsyncMock(return_value=None),
    )
    client.emit = MagicMock()
    client.wait_for_complete = AsyncMock()
    return client


async def _get(fm):
    with patch("apps.v2g_liberty.fm_client.get_local_now", return_value=TEST_NOW):
        return await fm.get_new_schedule(
            targets=[], current_soc_kwh=20.0, back_to_max_soc=None
        )


@pytest.fixture(autouse=True)
def _reaction_off_until_a_test_says_so(monkeypatch, tmp_path):
    """Each test starts as before any connection: the server's version not
    read, so no opt-in, and no off file. The connection sets the flag
    itself, so monkeypatch restores it after the test."""
    monkeypatch.setattr(fm_module, "_server_takes_reaction", False)
    monkeypatch.setattr(fm_module, "_reaction_refused_at", None)
    monkeypatch.setattr(
        fm_module, "TEST_REACTION_OFF_FILES", (str(tmp_path / "absent_off"),)
    )


def _server_takes_reaction(monkeypatch):
    monkeypatch.setattr(fm_module, "_server_takes_reaction", True)


@pytest.mark.asyncio
async def test_budget_comes_from_the_clients_own_limits():
    """With the client's defaults: the price request, then 5 attempts of
    (3 requests + job wait + one lookup): the first, two retries, the one
    without the opt-in and the one with the price sensors."""
    fm = FMClient(AsyncMock(), MagicMock())
    # A real client, so a change of defaults in a future version shows up here.
    fm.client = FlexMeasuresClient(
        host="localhost:5000", email="a@b.cd", password="x", ssl=False
    )
    try:
        assert fm._FMClient__schedule_request_budget() == 7202
    finally:
        await fm.client.close()


@pytest.mark.asyncio
async def test_a_slow_but_healthy_request_is_not_taken_for_lost(fm):
    """Five minutes in is normal for 0.9.6; the old 116 s bound fired a duplicate."""
    fm.fm_busy_getting_schedule = True
    fm.fm_date_time_last_schedule = TEST_NOW - timedelta(seconds=300)
    inner = AsyncMock()
    with patch.object(fm, "_FMClient__get_new_schedule_while_busy", inner):
        assert await _get(fm) is None
    inner.assert_not_awaited()
    assert fm.fm_busy_getting_schedule is True  # the request in flight keeps it


@pytest.mark.asyncio
async def test_a_request_older_than_the_budget_is_taken_for_lost(fm):
    fm.fm_busy_getting_schedule = True
    budget = fm._FMClient__schedule_request_budget()
    fm.fm_date_time_last_schedule = TEST_NOW - timedelta(seconds=budget + 1)
    inner = AsyncMock(return_value={"values": []})
    with patch.object(fm, "_FMClient__get_new_schedule_while_busy", inner):
        await _get(fm)
    inner.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error", [RuntimeError("bad target"), asyncio.CancelledError()]
)
async def test_busy_flag_comes_down_when_the_request_does_not_finish(fm, error):
    """An exception while building the request, or a cancelled task, used to
    leave the flag up until the guard timed it out — now that is over an hour."""
    with (
        patch.object(
            fm, "_FMClient__get_new_schedule_while_busy", AsyncMock(side_effect=error)
        ),
        pytest.raises(type(error)),
    ):
        await _get(fm)
    assert fm.fm_busy_getting_schedule is False


@pytest.mark.asyncio
async def test_job_timeout_on_every_attempt_ends_in_no_new_schedule(fm):
    """0.9.6 raises JobTimeoutError when the scheduling job runs out of time.
    The retry loop must treat it like any other failure."""
    fm.client.trigger_and_get_schedule = AsyncMock(
        side_effect=JobTimeoutError("job did not finish in time")
    )

    assert await _get(fm) is None

    assert fm.client.trigger_and_get_schedule.await_count == fm.SCHEDULE_MAX_RETRIES + 1
    fm.emit.assert_called_with(
        "no_new_schedule", "timeouts_on_schedule", error_state=True
    )
    assert fm.fm_busy_getting_schedule is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "password", "error"),
    [
        ("https://ems.example.com", "", "password cannot be empty"),
        ("https://https://ems.example.com", "secret", "should not be included"),
    ],
)
async def test_bad_credentials_at_start_up_are_reported_not_raised(
    monkeypatch, url, password, error
):
    """EmptyPasswordError and WrongHostError do not subclass ValueError. Raised
    out of initialise_and_test_fm_client they escaped kick_off_settings, and the
    app did not start; returned, they become a FlexMeasures connection error."""
    monkeypatch.setattr(c, "TZ", TEST_TZ, raising=False)
    monkeypatch.setattr(c, "FM_BASE_URL", url, raising=False)
    monkeypatch.setattr(c, "FM_ACCOUNT_USERNAME", "user@example.com", raising=False)
    monkeypatch.setattr(c, "FM_ACCOUNT_PASSWORD", password, raising=False)
    fm = FMClient(AsyncMock(), MagicMock())

    result = await fm.initialise_and_test_fm_client()

    assert error in str(result)
    assert fm.client is None


@pytest.mark.asyncio
async def test_a_refused_request_is_remembered_until_the_running_one_is_in(fm):
    """A reservation arrives while a schedule is being fetched. The call it
    triggers is refused, but not forgotten: once the running request is in,
    main_app must be told to ask again, with the reservation in it."""
    release = asyncio.Event()

    async def slow_trigger(**kwargs):
        await release.wait()
        return {
            "values": [0.001],
            "duration": "PT5M",
            "start": "2026-02-22T12:00:00+01:00",
        }

    fm.client.trigger_and_get_schedule = AsyncMock(side_effect=slow_trigger)
    fm.set_fm_connection_status = AsyncMock()

    first = asyncio.create_task(_get(fm))
    while not fm.fm_busy_getting_schedule:
        await asyncio.sleep(0)

    assert await _get(fm) is None  # refused: one is in flight
    assert fm.schedule_request_deferred is True

    release.set()
    assert (await first) is not None
    assert fm.pop_deferred_schedule_request() is True
    assert fm.pop_deferred_schedule_request() is False  # taken once


@pytest.mark.asyncio
async def test_starting_a_request_drops_an_older_deferral(fm):
    """The new request reads the current data, so it covers what the refused
    call wanted; a deferral left behind by a failed request must not cause an
    extra round later."""
    fm.schedule_request_deferred = True
    fm.client.trigger_and_get_schedule = AsyncMock(
        side_effect=JobTimeoutError("job did not finish in time")
    )

    await _get(fm)

    assert fm.schedule_request_deferred is False


@pytest.mark.asyncio
async def test_a_trigger_during_the_reporting_of_an_outcome_is_refused(fm):
    """The busy flag stays up until get_new_schedule returns. It used to be
    cleared before the outcome was reported; a trigger landing in that yield
    then started a second request unrefused, and the finally of the first
    request cleared the second one's flag — the guard was off from there on."""
    fm.client.trigger_and_get_schedule = AsyncMock(
        return_value={
            "values": [0.001],
            "duration": "PT5M",
            "start": "2026-02-22T12:00:00+01:00",
        }
    )
    fm.set_fm_connection_status = AsyncMock()
    seen_during_reporting = {}

    async def trigger_arrives_while_reporting():
        if seen_during_reporting:
            return  # only the first report gets a trigger; the second call reports too
        seen_during_reporting["busy"] = fm.fm_busy_getting_schedule
        seen_during_reporting["result"] = await _get(fm)  # the second call
        seen_during_reporting["deferred"] = fm.schedule_request_deferred

    fm.wait_for_complete = AsyncMock(side_effect=trigger_arrives_while_reporting)

    assert (await _get(fm)) is not None

    assert seen_during_reporting["busy"] is True, (
        "flag must still be up while reporting"
    )
    assert seen_during_reporting["result"] is None, "the second call must be refused"
    assert seen_during_reporting["deferred"] is True, "... and remembered"
    assert fm.client.trigger_and_get_schedule.await_count == 1
    assert fm.fm_busy_getting_schedule is False  # the finally, afterwards


# --- Reaction rules: the read side of the contract -------------------------


@pytest.mark.asyncio
async def test_a_schedule_without_rules_carries_none(fm):
    """Today's response, and that of a server without the feature: the
    schedule goes through unchanged, with no rules."""
    fm.client.trigger_and_get_schedule = AsyncMock(
        return_value=_fixture("schedule_without_reaction")
    )
    schedule = await _get(fm)
    assert schedule["reaction_rules"] is None
    assert schedule["values"] == [0.0044, 0.0044, 0.0, -0.0059]


@pytest.mark.asyncio
async def test_a_schedule_with_rules_carries_them_parsed(fm, monkeypatch):
    monkeypatch.setattr(c, "FM_ACCOUNT_POWER_SENSOR_ID", 65, raising=False)
    fm.client.trigger_and_get_schedule = AsyncMock(
        return_value=_fixture("schedule_with_reaction")
    )
    schedule = await _get(fm)
    rules = schedule["reaction_rules"]
    assert isinstance(rules, ReactionSchedule)
    assert "reaction" not in schedule  # the raw array goes; the repr is short
    assert rules.sensor_id == 65
    assert len(rules.rules) == 4
    assert rules.rules[0].p_w == pytest.approx(4400.0)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("name", "noted"),
    [("schedule_with_reaction", "curve=no"), ("schedule_with_curve", "curve=yes")],
)
async def test_the_log_notes_per_schedule_whether_its_rules_carry_a_curve(
    fm, monkeypatch, caplog, name, noted
):
    """Under a change under review at FlexMeasures every rule carries a
    curve. The log says per schedule whether it does, so the counts of a
    shadow run can be read per FlexMeasures version."""
    monkeypatch.setattr(c, "FM_ACCOUNT_POWER_SENSOR_ID", 65, raising=False)
    fm.client.trigger_and_get_schedule = AsyncMock(return_value=_fixture(name))
    with caplog.at_level(logging.INFO):
        await _get(fm)
    assert "The schedule carries reaction rules: ReactionSchedule(" in caplog.text
    assert f"slots=4, {noted})." in caplog.text


@pytest.mark.asyncio
async def test_rules_that_do_not_fit_the_values_are_dropped_not_the_schedule(
    fm, caplog
):
    """One rule for four values breaks the contract. The rules only add to
    the plan, so the schedule is kept and the rules go, with the reason."""
    fm.client.trigger_and_get_schedule = AsyncMock(
        return_value=_fixture("schedule_invalid_length")
    )
    with caplog.at_level(logging.WARNING):
        schedule = await _get(fm)
    assert schedule["reaction_rules"] is None
    assert schedule["values"] == [0.0044, 0.0044, 0.0, -0.0059]
    assert "1 rules for 4 values" in caplog.text


@pytest.mark.asyncio
async def test_a_parser_crash_drops_the_rules_not_the_schedule(fm, monkeypatch, caplog):
    """Not every failure is a contract error. Whatever the parser raises, the
    schedule must still reach main_app."""
    monkeypatch.setattr(
        "apps.v2g_liberty.fm_client.parse_reaction",
        MagicMock(side_effect=TypeError("boom")),
    )
    fm.client.trigger_and_get_schedule = AsyncMock(
        return_value=_fixture("schedule_with_reaction")
    )
    with caplog.at_level(logging.WARNING):
        schedule = await _get(fm)
    assert schedule["reaction_rules"] is None
    assert schedule["values"] == [0.0044, 0.0044, 0.0, -0.0059]
    assert "TypeError: boom" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "server_takes_it, off_file",
    [(False, False), (True, True)],
    ids=["server older than 1.2.0 or not read", "off file present"],
)
async def test_the_trigger_sends_none_of_the_opt_in_fields(
    fm, monkeypatch, tmp_path, server_takes_it, off_file
):
    """A FlexMeasures without the feature rejects `react` with HTTP 422 at the
    trigger, so a server older than 1.2.0, or one whose version was not
    read, gets today's request: no `react`, no operation modes, no house.
    The off file of the test facility does the same on a newer server."""
    if server_takes_it:
        _server_takes_reaction(monkeypatch)
    if off_file:
        off = tmp_path / "fm_reaction_off"
        off.touch()
        monkeypatch.setattr(fm_module, "TEST_REACTION_OFF_FILES", (str(off),))
    monkeypatch.setattr(c, "FM_RESIDENTIAL_LOAD_SENSOR_IDS", {1: 586}, raising=False)
    monkeypatch.setattr(
        c, "SOLAR_PANELS", [{"id": "a", "fm_sensor_id": 1213}], raising=False
    )
    opted_in = _fixture("trigger_request_opt_in")
    (device,) = opted_in["flex-model"]
    await _get(fm)
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs
    for key in ("react", "operation-modes"):
        assert key in device
        assert key not in sent["flex_model"]
    for key in (
        "inflexible-consumption",
        "inflexible-production",
        "site-power-capacity",
    ):
        assert key not in sent["flex_context"]


@pytest.mark.asyncio
async def test_a_server_with_the_feature_gets_react_and_the_modes_in_the_trigger(
    fm, monkeypatch
):
    """On a server of 1.2.0 or newer the trigger carries the opt-in of the
    contract's F1 by default, the modes from the minimum power to the
    charger's maximum."""
    _server_takes_reaction(monkeypatch)
    monkeypatch.setattr(c, "CHARGER_MAX_CHARGE_POWER", 7400, raising=False)
    monkeypatch.setattr(c, "CHARGER_MAX_DISCHARGE_POWER", 7400, raising=False)
    (device,) = _fixture("trigger_request_opt_in")["flex-model"]
    await _get(fm)
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_model"]
    assert sent["react"] is True
    assert sent["operation-modes"] == device["operation-modes"]
    assert sent["power-capacity"] == "7400 W"


@pytest.mark.asyncio
async def test_a_charger_limited_below_the_minimum_gets_a_range_of_its_limit(
    fm, monkeypatch
):
    """A user may limit the charger to 1380 W, below the minimum of 1400 W.
    A range from 1400 W to 1380 W makes no sense to the server; the range is
    then that one power, as idle's is."""
    _server_takes_reaction(monkeypatch)
    monkeypatch.setattr(c, "CHARGER_MAX_CHARGE_POWER", 1380, raising=False)
    monkeypatch.setattr(c, "CHARGER_MAX_DISCHARGE_POWER", 1390, raising=False)
    await _get(fm)
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_model"]
    assert sent["operation-modes"] == [
        {"production-range": ["1390 W", "1390 W"]},
        {"consumption-range": ["0 W", "0 W"]},
        {"consumption-range": ["1380 W", "1380 W"]},
    ]


@pytest.mark.asyncio
async def test_the_opt_in_names_the_inflexible_sensors_in_the_context(fm, monkeypatch):
    """FlexMeasures sums the forecasts of the inflexible sensors into the
    reference: the Residential Load per phase as consumption, each panel's
    power as production. A panel without an FM sensor is left out, and the
    shared context itself is not changed."""
    _server_takes_reaction(monkeypatch)
    shared = {"consumption-price": {"sensor": 58}}
    monkeypatch.setattr(c, "FM_OPTIMISATION_CONTEXT", shared, raising=False)
    monkeypatch.setattr(
        c, "FM_RESIDENTIAL_LOAD_SENSOR_IDS", {3: 588, 1: 586, 2: 587}, raising=False
    )
    monkeypatch.setattr(
        c,
        "SOLAR_PANELS",
        [
            {"id": "a", "fm_sensor_id": 1213},
            {"id": "b", "fm_sensor_id": None},  # not provisioned yet
            {"id": "c", "fm_sensor_id": 1214},
        ],
        raising=False,
    )
    await _get(fm)
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    assert sent["consumption-price"] == {"sensor": 58}
    assert sent["inflexible-consumption"] == [
        {"sensor": 586},
        {"sensor": 587},
        {"sensor": 588},
    ]
    assert sent["inflexible-production"] == [{"sensor": 1213}, {"sensor": 1214}]
    assert shared == {"consumption-price": {"sensor": 58}}


REFUSED = ValueError(
    "Request failed with status code 422: "
    "{'json': {'flex-model': {'react': ['Unknown field.']}}}"
)
OPT_IN_KEYS = ("react", "operation-modes")
OPT_IN_CONTEXT_KEYS = (
    "inflexible-consumption",
    "inflexible-production",
    "site-power-capacity",
)


def _with_the_house(monkeypatch):
    _server_takes_reaction(monkeypatch)
    monkeypatch.setattr(
        c, "FM_OPTIMISATION_CONTEXT", {"consumption-price": {"sensor": 58}}
    )
    monkeypatch.setattr(c, "FM_RESIDENTIAL_LOAD_SENSOR_IDS", {1: 586}, raising=False)
    monkeypatch.setattr(
        c, "SOLAR_PANELS", [{"id": "a", "fm_sensor_id": 1213}], raising=False
    )


def _carries_the_opt_in(call) -> bool:
    model, context = call.kwargs["flex_model"], call.kwargs["flex_context"]
    keys = [k for k in OPT_IN_KEYS if k in model]
    keys += [k for k in OPT_IN_CONTEXT_KEYS if k in context]
    assert keys in ([], [*OPT_IN_KEYS, *OPT_IN_CONTEXT_KEYS]), keys
    return bool(keys)


@pytest.mark.asyncio
async def test_a_refused_opt_in_is_asked_again_at_once_without_it(
    fm, monkeypatch, caplog
):
    """A server of 1.2.0 or newer may still refuse the opt-in: a build from
    before the feature, a sensor it does not know, a later change of the
    contract. The request then goes again at once without it, so the user
    gets a schedule as before, and the opt-in stays off for an hour."""
    _with_the_house(monkeypatch)
    fm.client.trigger_and_get_schedule = AsyncMock(
        side_effect=[REFUSED, _fixture("schedule_without_reaction")]
    )
    with caplog.at_level(logging.WARNING):
        schedule = await _get(fm)

    assert schedule is not None
    first, second = fm.client.trigger_and_get_schedule.await_args_list
    assert _carries_the_opt_in(first)
    assert not _carries_the_opt_in(second)
    assert second.kwargs["flex_context"]["consumption-price"] == {"sensor": 58}
    assert (
        second.kwargs["flex_model"]["power-capacity"]
        == first.kwargs["flex_model"]["power-capacity"]
    )
    fm.hass.sleep.assert_not_awaited()
    assert "refused the schedule request with the reaction opt-in" in caplog.text
    assert "'react': ['Unknown field.']" in caplog.text
    assert "opt-in stays off for an hour" in caplog.text
    with patch("apps.v2g_liberty.fm_client.get_local_now", return_value=TEST_NOW):
        assert fm_module.reaction_opt_in_on() is False

    await _get(fm)
    assert not _carries_the_opt_in(fm.client.trigger_and_get_schedule.await_args)


@pytest.mark.asyncio
async def test_an_hour_after_a_refusal_the_opt_in_is_tried_again(
    fm, monkeypatch, caplog
):
    """The version is read again only at a restart or a save of the
    FlexMeasures settings, often weeks away. A refusal that passes (a
    deploy on the server) or a misreading must not last that long."""
    _with_the_house(monkeypatch)
    fm.client.trigger_and_get_schedule = AsyncMock(
        side_effect=[REFUSED, _fixture("schedule_without_reaction")]
    )
    await _get(fm)

    fm.client.trigger_and_get_schedule = AsyncMock(
        return_value=_fixture("schedule_without_reaction")
    )
    await _get_at(fm, TEST_NOW + timedelta(minutes=59))
    assert not _carries_the_opt_in(fm.client.trigger_and_get_schedule.await_args)

    with caplog.at_level(logging.INFO):
        await _get_at(fm, TEST_NOW + timedelta(hours=1))
    assert _carries_the_opt_in(fm.client.trigger_and_get_schedule.await_args)
    assert "the schedule trigger carries it again" in caplog.text
    assert fm_module._reaction_refused_at is None


@pytest.mark.asyncio
async def test_reading_the_version_forgets_a_refusal(fm, monkeypatch):
    """A save of the FlexMeasures settings, for another account say, starts
    afresh: the version decides, not a refusal by the previous server."""
    _with_the_house(monkeypatch)
    fm_module._set_reaction_refused_at(TEST_NOW)
    with patch("apps.v2g_liberty.fm_client.get_local_now", return_value=TEST_NOW):
        assert fm_module.reaction_opt_in_on() is False
        await _read_reaction_support(fm, takes=True)
        assert fm_module.reaction_opt_in_on() is True


@pytest.mark.asyncio
async def test_the_request_without_the_opt_in_keeps_all_its_attempts(fm, monkeypatch):
    """Asking again without the opt-in is not counted as a retry, so it is
    never worse than the request every server takes."""
    _with_the_house(monkeypatch)
    timeout = JobTimeoutError("job did not finish in time")
    fm.client.trigger_and_get_schedule = AsyncMock(
        side_effect=[REFUSED, timeout, timeout, _fixture("schedule_without_reaction")]
    )
    assert await _get(fm) is not None
    calls = fm.client.trigger_and_get_schedule.await_args_list
    assert len(calls) == 1 + fm.SCHEDULE_MAX_RETRIES + 1
    assert [_carries_the_opt_in(call) for call in calls] == [True, False, False, False]


@pytest.mark.asyncio
async def test_a_refusal_that_is_not_the_opt_ins_leaves_it_on(fm, monkeypatch, caplog):
    """A 400 for the state of charge, say, fails without the opt-in too. Then
    the opt-in was not the cause, and switching it off would leave it off
    unnoticed until the next connection, which may be weeks away."""
    _with_the_house(monkeypatch)
    out_of_range = ValueError(
        "Request failed with status code 400: soc-at-start is out of range"
    )
    fm.client.trigger_and_get_schedule = AsyncMock(side_effect=out_of_range)
    with caplog.at_level(logging.INFO):
        assert await _get(fm) is None

    calls = fm.client.trigger_and_get_schedule.await_args_list
    assert len(calls) == 1 + fm.SCHEDULE_MAX_RETRIES + 1
    assert [_carries_the_opt_in(call) for call in calls] == [True, False, False, False]
    assert "failed without the reaction opt-in too" in caplog.text
    assert "stays off" not in caplog.text
    assert fm_module.reaction_opt_in_on() is True

    fm.client.trigger_and_get_schedule = AsyncMock(
        return_value=_fixture("schedule_without_reaction")
    )
    await _get(fm)
    assert _carries_the_opt_in(fm.client.trigger_and_get_schedule.await_args)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        ValueError("Request failed with status code 500: Internal Server Error"),
        JobTimeoutError("job did not finish in time"),
        JobFailedError("job failed"),
        ConnectionError("Error occurred while communicating with the API"),
        ValueError("Request failed with status code 401: Unauthorized"),
        ValueError("Request failed with status code 403: Forbidden"),
        ValueError("Request failed with status code 409: Conflict"),
        ValueError("Request failed with status code 429: Too many requests"),
        json.JSONDecodeError("Expecting value", "<html>", 0),
    ],
    ids=[
        "server error",
        "job timeout",
        "job failed",
        "connection",
        "unauthorised",
        "forbidden",
        "conflict",
        "rate limit",
        "body not json",
    ],
)
async def test_a_failure_that_is_no_refusal_keeps_the_opt_in(fm, monkeypatch, error):
    """These say nothing about the fields: an ordinary retry, opt-in kept.
    The client's call covers the job lookup and the fetch of the schedule
    too, so only a 400 or 422 counts as a refusal of the fields."""
    _with_the_house(monkeypatch)
    fm.client.trigger_and_get_schedule = AsyncMock(
        side_effect=[error, _fixture("schedule_without_reaction")]
    )
    assert await _get(fm) is not None
    calls = fm.client.trigger_and_get_schedule.await_args_list
    assert [_carries_the_opt_in(call) for call in calls] == [True, True]
    assert fm_module.reaction_opt_in_on() is True


@pytest.mark.asyncio
async def test_an_answer_with_a_list_of_errors_counts_as_a_refusal(fm, monkeypatch):
    """The client raises the errors of such an answer without the status, so
    it may be a refusal of the fields: asked again without the opt-in."""
    _with_the_house(monkeypatch)
    errors = ValueError("flex-model: unknown field 'react'")
    fm.client.trigger_and_get_schedule = AsyncMock(
        side_effect=[errors, _fixture("schedule_without_reaction")]
    )
    assert await _get(fm) is not None
    calls = fm.client.trigger_and_get_schedule.await_args_list
    assert [_carries_the_opt_in(call) for call in calls] == [True, False]


@pytest.mark.asyncio
async def test_without_the_opt_in_a_refusal_is_retried_as_before(fm, caplog):
    """Nothing to leave out: the usual attempts, then no new schedule."""
    fm.client.trigger_and_get_schedule = AsyncMock(side_effect=REFUSED)
    with caplog.at_level(logging.WARNING):
        assert await _get(fm) is None
    assert fm.client.trigger_and_get_schedule.await_count == fm.SCHEDULE_MAX_RETRIES + 1
    assert "reaction opt-in" not in caplog.text
    fm.emit.assert_called_with(
        "no_new_schedule", "timeouts_on_schedule", error_state=True
    )


@pytest.mark.asyncio
async def test_the_inflexible_sensors_are_logged_once_not_per_request(
    fm, monkeypatch, tmp_path, caplog
):
    """The set is the same for every request, so it is logged when it
    changes; without the opt-in there is nothing to log."""
    monkeypatch.setattr(c, "FM_RESIDENTIAL_LOAD_SENSOR_IDS", {1: 586}, raising=False)
    monkeypatch.setattr(c, "SOLAR_PANELS", [], raising=False)
    with caplog.at_level(logging.INFO):
        await _get(fm)
        assert "inflexible sensors" not in caplog.text
        _server_takes_reaction(monkeypatch)
        await _get(fm)
        await _get(fm)
    assert caplog.text.count("flex_context inflexible sensors") == 1


@pytest.mark.asyncio
async def test_without_the_house_the_panels_are_not_sent_either(
    fm, monkeypatch, tmp_path
):
    """After a start the first schedule request comes before the grid
    connection is provisioned, so the Residential Load sensors are not known
    yet while the panels are. The panels alone would make a reference of the
    sun without the house: nothing is sent, and the reference stays 0."""
    _server_takes_reaction(monkeypatch)
    monkeypatch.setattr(c, "FM_RESIDENTIAL_LOAD_SENSOR_IDS", {}, raising=False)
    monkeypatch.setattr(
        c, "SOLAR_PANELS", [{"id": "a", "fm_sensor_id": 1213}], raising=False
    )
    await _get(fm)
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs
    # Nor the site capacity: the connection's phases and amperes may still be
    # the defaults, not the user's.
    for key in (
        "inflexible-consumption",
        "inflexible-production",
        "site-power-capacity",
    ):
        assert key not in sent["flex_context"]
    assert sent["flex_model"]["react"] is True  # the rest of the opt-in goes


@pytest.mark.asyncio
async def test_without_solar_panels_there_is_no_inflexible_production(
    fm, monkeypatch, tmp_path
):
    _server_takes_reaction(monkeypatch)
    monkeypatch.setattr(c, "FM_RESIDENTIAL_LOAD_SENSOR_IDS", {1: 586}, raising=False)
    monkeypatch.setattr(c, "SOLAR_PANELS", [], raising=False)
    await _get(fm)
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    assert sent["inflexible-consumption"] == [{"sensor": 586}]
    assert "inflexible-production" not in sent


# The prices of the generic Dutch contract: the app fetches the bare prices and
# sends them with markup and VAT, feeding in bare from 2027 on.
PRICE_CONTEXT = {
    "consumption-price": {"sensor": 14},
    "production-price": {"sensor": 14},
}


@pytest.fixture
def nl_generic(monkeypatch):
    monkeypatch.setattr(c, "ELECTRICITY_PROVIDER", "nl_generic", raising=False)
    monkeypatch.setattr(c, "OPTIMISATION_MODE", "price", raising=False)
    monkeypatch.setattr(c, "FM_PRICE_CONSUMPTION_SENSOR_ID", 14, raising=False)
    monkeypatch.setattr(c, "FM_OPTIMISATION_CONTEXT", dict(PRICE_CONTEXT))
    monkeypatch.setattr(c, "PRICE_RESOLUTION_MINUTES", 15, raising=False)
    monkeypatch.setattr(c, "CURRENCY", "EUR", raising=False)
    monkeypatch.setattr(c, "ENERGY_PRICE_VAT", 21, raising=False)
    monkeypatch.setattr(c, "ENERGY_PRICE_MARKUP_PER_KWH", 15.0, raising=False)
    monkeypatch.setattr(c, "ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH", 0, raising=False)


async def _get_at(fm, now):
    with patch("apps.v2g_liberty.fm_client.get_local_now", return_value=now):
        return await fm.get_new_schedule(
            targets=[], current_soc_kwh=20.0, back_to_max_soc=None
        )


@pytest.mark.asyncio
async def test_nl_generic_sends_the_price_of_taking_from_the_grid(fm, nl_generic):
    fm.client.get_sensor_data = AsyncMock(return_value={"values": [10.0, None, 12.0]})
    await _get_at(fm, datetime(2027, 1, 5, 12, 7, tzinfo=TEST_TZ))

    fetched = fm.client.get_sensor_data.await_args.kwargs
    assert fetched["sensor_id"] == 14
    # From the start of the quarter, one quarter longer than the schedule.
    assert fetched["start"] == "2027-01-05T12:00:00+01:00"
    assert fetched["duration"] == "P1DT3H15M"
    assert fetched["resolution"] == "PT15M"
    assert fetched["unit"] == "cEUR/kWh"

    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    # (10 + 15) x 1.21 = 30.25 ct/kWh; (12 + 15) x 1.21 = 32.67 ct/kWh.
    assert sent["consumption-price"] == [
        {
            "start": "2027-01-05T12:00:00+01:00",
            "end": "2027-01-05T12:15:00+01:00",
            "value": "302.5 EUR/MWh",
        },
        {
            "start": "2027-01-05T12:15:00+01:00",
            "end": "2027-01-05T12:30:00+01:00",
            "value": "302.5 EUR/MWh",
        },
        {
            "start": "2027-01-05T12:30:00+01:00",
            "end": "2027-01-05T12:45:00+01:00",
            "value": "326.7 EUR/MWh",
        },
    ]
    # Feeding in keeps the bare price of the sensor.
    assert sent["production-price"] == {"sensor": 14}
    # The shared context is left as it was.
    assert c.FM_OPTIMISATION_CONTEXT == PRICE_CONTEXT


@pytest.mark.asyncio
async def test_after_2027_a_feed_in_payment_sends_feeding_in_as_a_series(
    fm, nl_generic, monkeypatch
):
    """The sensor gives the bare price only; a fee per kWh fed in comes off it,
    without VAT."""
    monkeypatch.setattr(c, "ENERGY_PRICE_FEED_IN_PAYMENT_PER_KWH", -2.53)
    fm.client.get_sensor_data = AsyncMock(return_value={"values": [10.0, -5.0]})
    await _get_at(fm, datetime(2027, 1, 5, 12, 7, tzinfo=TEST_TZ))

    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    # 10 - 2.53 = 7.47 ct/kWh; -5 - 2.53 = -7.53 ct/kWh.
    assert [s["value"] for s in sent["production-price"]] == [
        "74.7 EUR/MWh",
        "-75.3 EUR/MWh",
    ]
    assert [s["value"] for s in sent["consumption-price"]] == [
        "302.5 EUR/MWh",
        "121.0 EUR/MWh",
    ]
    assert c.FM_OPTIMISATION_CONTEXT == PRICE_CONTEXT


@pytest.mark.asyncio
async def test_before_2027_both_prices_carry_markup_and_vat(fm, nl_generic):
    """Net metering offsets a kWh fed in against a kWh taken at the full
    price, so a kWh lost to charging and discharging costs the full price
    too. With bare prices the plan would cycle on differences that cost the
    user money."""
    fm.client.get_sensor_data = AsyncMock(return_value={"values": [10.0]})
    await _get(fm)
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    # (10 + 15) x 1.21 = 30.25 ct/kWh.
    assert [s["value"] for s in sent["consumption-price"]] == ["302.5 EUR/MWh"]
    assert [s["value"] for s in sent["production-price"]] == ["302.5 EUR/MWh"]
    assert c.FM_OPTIMISATION_CONTEXT == PRICE_CONTEXT


@pytest.mark.asyncio
async def test_a_failed_reading_uses_what_lies_ahead_of_the_last_good_one(
    fm, nl_generic, caplog
):
    """Otherwise that one schedule would plan as under net metering, at the
    bare price."""
    fm.client.get_sensor_data = AsyncMock(
        return_value={"values": [10.0, 11.0, 12.0, 13.0]}
    )
    await _get_at(fm, datetime(2027, 1, 5, 12, 7, tzinfo=TEST_TZ))

    fm.client.get_sensor_data = AsyncMock(return_value=None)
    with caplog.at_level(logging.WARNING):
        await _get_at(fm, datetime(2027, 1, 5, 12, 37, tzinfo=TEST_TZ))

    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    # From the 12:30 slot on: (12 + 15) x 1.21 and (13 + 15) x 1.21.
    assert sent["consumption-price"] == [
        {
            "start": "2027-01-05T12:30:00+01:00",
            "end": "2027-01-05T12:45:00+01:00",
            "value": "326.7 EUR/MWh",
        },
        {
            "start": "2027-01-05T12:45:00+01:00",
            "end": "2027-01-05T13:00:00+01:00",
            "value": "338.8 EUR/MWh",
        },
    ]
    assert "Prices from the last good reading: 2 slots" in caplog.text


@pytest.mark.asyncio
async def test_a_refused_price_series_is_asked_again_with_the_sensors(
    fm, nl_generic, caplog
):
    """A server older than 1.2.0 gets no opt-in, and there the series are the
    only new fields. If it refuses them, every attempt with them would fail
    and the user would get no schedule at all."""
    fm.client.get_sensor_data = AsyncMock(return_value={"values": [10.0]})
    fm.client.trigger_and_get_schedule = AsyncMock(
        side_effect=[REFUSED, _fixture("schedule_without_reaction")]
    )
    with caplog.at_level(logging.WARNING):
        assert await _get(fm) is not None

    first, second = fm.client.trigger_and_get_schedule.await_args_list
    assert isinstance(first.kwargs["flex_context"]["consumption-price"], list)
    assert isinstance(first.kwargs["flex_context"]["production-price"], list)
    assert second.kwargs["flex_context"]["consumption-price"] == {"sensor": 14}
    assert second.kwargs["flex_context"]["production-price"] == {"sensor": 14}
    fm.hass.sleep.assert_not_awaited()
    assert "refused the schedule request with the price series" in caplog.text

    # Not remembered: the next request tries the series again.
    fm.client.trigger_and_get_schedule = AsyncMock(
        return_value=_fixture("schedule_without_reaction")
    )
    await _get(fm)
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    assert isinstance(sent["consumption-price"], list)


@pytest.mark.asyncio
async def test_with_the_opt_in_a_refusal_drops_the_opt_in_before_the_series(
    fm, nl_generic, monkeypatch
):
    """A server of 1.2.0 or newer takes the series; a refusal there is the
    opt-in's first. Only when the request without it is refused too do the
    sensors take the place of the series. Then the opt-in may not have been
    the cause, so it stays on."""
    _with_the_house(monkeypatch)
    monkeypatch.setattr(c, "FM_OPTIMISATION_CONTEXT", dict(PRICE_CONTEXT))
    fm.client.get_sensor_data = AsyncMock(return_value={"values": [10.0]})
    fm.client.trigger_and_get_schedule = AsyncMock(
        side_effect=[REFUSED, REFUSED, _fixture("schedule_without_reaction")]
    )
    assert await _get(fm) is not None

    calls = fm.client.trigger_and_get_schedule.await_args_list
    assert [_carries_the_opt_in(call) for call in calls] == [True, False, False]
    prices = [call.kwargs["flex_context"]["consumption-price"] for call in calls]
    assert [isinstance(price, list) for price in prices] == [True, True, False]
    with patch("apps.v2g_liberty.fm_client.get_local_now", return_value=TEST_NOW):
        assert fm_module.reaction_opt_in_on() is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider", "mode"),
    [("nl_tibber", "price"), ("nl_generic", "emission")],
)
async def test_other_contracts_and_emission_mode_keep_the_sensor(
    fm, nl_generic, monkeypatch, provider, mode
):
    monkeypatch.setattr(c, "ELECTRICITY_PROVIDER", provider, raising=False)
    monkeypatch.setattr(c, "OPTIMISATION_MODE", mode, raising=False)
    await _get(fm)
    fm.client.get_sensor_data.assert_not_awaited()
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    assert sent["consumption-price"] == {"sensor": 14}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fetched",
    [None, {"values": []}, {"values": [None, None]}, Exception("timeout")],
)
async def test_without_prices_nl_generic_keeps_the_sensor(
    fm, nl_generic, caplog, fetched
):
    """FlexMeasures then plans with the bare price, as before; the request
    itself still goes out."""
    if isinstance(fetched, Exception):
        fm.client.get_sensor_data = AsyncMock(side_effect=fetched)
    else:
        fm.client.get_sensor_data = AsyncMock(return_value=fetched)
    with caplog.at_level(logging.WARNING):
        schedule = await _get_at(fm, datetime(2027, 1, 5, 12, 7, tzinfo=TEST_TZ))
    assert schedule is not None
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    assert sent["consumption-price"] == {"sensor": 14}
    assert sent["production-price"] == {"sensor": 14}
    assert "No prices from sensor 14" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phases, amperes, capacity",
    [
        (3, 25, "17250 W"),
        (1, 40, "9200 W"),
        (3, 35, "24150 W"),
        (3.0, 25, "17250 W"),
        (3, 25.5, "17595 W"),
    ],
)
async def test_the_opt_in_sends_the_site_capacity_with_the_house(
    fm, monkeypatch, tmp_path, phases, amperes, capacity
):
    """Without it the planner does not know the connection's limit at all:
    the phases times the amperes per phase at 230 V. Whatever saving the grid
    connection accepts is sent, so 3.0 phases count as 3."""
    _server_takes_reaction(monkeypatch)
    monkeypatch.setattr(c, "FM_RESIDENTIAL_LOAD_SENSOR_IDS", {1: 586}, raising=False)
    monkeypatch.setattr(c, "SOLAR_PANELS", [], raising=False)
    monkeypatch.setattr(c, "GRID_PHASES", phases, raising=False)
    monkeypatch.setattr(c, "GRID_CAPACITY_PER_PHASE", amperes, raising=False)
    await _get(fm)
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    assert sent["site-power-capacity"] == capacity


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "phases, amperes",
    [(None, 25), (3, None), (0, 25), (3, 0), (2, 25), (True, 25)],
)
async def test_a_capacity_flexmeasures_cannot_read_is_left_out(
    fm, monkeypatch, tmp_path, phases, amperes
):
    """It would refuse the whole request, and the schedule with it. Only 1 or
    3 phases, as when the grid connection is saved; True is not 1 phase."""
    _server_takes_reaction(monkeypatch)
    monkeypatch.setattr(c, "FM_RESIDENTIAL_LOAD_SENSOR_IDS", {1: 586}, raising=False)
    monkeypatch.setattr(c, "SOLAR_PANELS", [], raising=False)
    monkeypatch.setattr(c, "GRID_PHASES", phases, raising=False)
    monkeypatch.setattr(c, "GRID_CAPACITY_PER_PHASE", amperes, raising=False)
    await _get(fm)
    sent = fm.client.trigger_and_get_schedule.await_args.kwargs["flex_context"]
    assert "site-power-capacity" not in sent
    assert sent["inflexible-consumption"] == [{"sensor": 586}]


# Whether the server takes the opt-in is read from its version at connecting.


def test_a_release_candidate_of_1_2_0_counts_as_1_2_0():
    """Production ran 1.2.0rc6 when the opt-in became the default; the
    client compares release generations, so a candidate of 1.2.0 takes it
    and 1.1.2 does not."""
    from flexmeasures_client.client import _server_version_at_least

    minimum = fm_module.REACTION_MIN_SERVER_VERSION
    assert _server_version_at_least("1.2.0rc6", minimum)
    assert _server_version_at_least("1.2.1", minimum)
    assert not _server_version_at_least("1.1.2", minimum)
    assert not _server_version_at_least(None, minimum)


async def _read_reaction_support(fm, takes=None, version="1.2.0rc6", error=None):
    fm.client.server_version = version
    fm.client.server_version_at_least = AsyncMock(return_value=takes, side_effect=error)
    await fm._FMClient__read_reaction_support()


@pytest.mark.asyncio
async def test_a_server_of_1_2_0_switches_the_opt_in_on(fm, caplog):
    with caplog.at_level(logging.INFO):
        await _read_reaction_support(fm, takes=True)
    fm.client.server_version_at_least.assert_awaited_once_with("1.2.0")
    assert fm_module.reaction_opt_in_on()
    assert "FlexMeasures 1.2.0rc6: the schedule trigger carries react" in caplog.text


@pytest.mark.asyncio
async def test_an_older_server_switches_it_off_again(fm, caplog):
    """A reconnect, for instance to another server, reads the version anew."""
    await _read_reaction_support(fm, takes=True)
    with caplog.at_level(logging.INFO):
        await _read_reaction_support(fm, takes=False, version="1.1.2")
    assert not fm_module.reaction_opt_in_on()
    assert fm_module.reaction_opt_in_fields() == {}
    assert "FlexMeasures 1.1.2 is older than 1.2.0" in caplog.text


@pytest.mark.asyncio
async def test_a_version_that_cannot_be_read_counts_as_too_old(fm, caplog):
    await _read_reaction_support(fm, takes=True)
    with caplog.at_level(logging.WARNING):
        await _read_reaction_support(fm, error=ConnectionError("down"))
    assert not fm_module.reaction_opt_in_on()
    assert "Could not read the FlexMeasures version" in caplog.text


@pytest.mark.asyncio
async def test_the_off_file_keeps_it_off_on_a_new_server(
    fm, monkeypatch, tmp_path, caplog
):
    off = tmp_path / "fm_reaction_off"
    off.touch()
    monkeypatch.setattr(fm_module, "TEST_REACTION_OFF_FILES", (str(off),))
    with caplog.at_level(logging.INFO):
        await _read_reaction_support(fm, takes=True)
    assert not fm_module.reaction_opt_in_on()
    assert "fm_reaction_off present" in caplog.text


@pytest.mark.asyncio
async def test_a_successful_connection_reads_whether_the_server_takes_the_opt_in(
    monkeypatch,
):
    """The one line that switches this release's opt-in on for an
    installation: without it every request would go as in 0.9.1, and
    nothing would look wrong."""
    monkeypatch.setattr(c, "TZ", TEST_TZ, raising=False)
    monkeypatch.setattr(c, "FM_BASE_URL", "https://ems.example.com", raising=False)
    monkeypatch.setattr(c, "FM_ACCOUNT_USERNAME", "user@example.com", raising=False)
    monkeypatch.setattr(c, "FM_ACCOUNT_PASSWORD", "secret", raising=False)
    monkeypatch.setattr(c, "FM_ASSET_NAME", "charger", raising=False)
    client = MagicMock(
        access_token="token",
        server_version="1.2.0",
        get_access_token=AsyncMock(),
        server_version_at_least=AsyncMock(return_value=True),
        get_assets=AsyncMock(return_value=[]),
        get_user=AsyncMock(return_value={"id": 1}),
        close=AsyncMock(),
    )
    fm = FMClient(AsyncMock(), MagicMock())
    fm.set_fm_connection_status = AsyncMock()
    with patch("flexmeasures_client.FlexMeasuresClient", return_value=client):
        result = await fm.initialise_and_test_fm_client()

    assert result == "Successfully connected"
    client.server_version_at_least.assert_awaited_once_with("1.2.0")
    assert fm_module.reaction_opt_in_on() is True
