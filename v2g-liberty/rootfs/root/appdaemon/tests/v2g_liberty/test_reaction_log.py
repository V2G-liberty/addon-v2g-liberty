"""Tests for the reaction log: the counting of switches, writes, deviation,
other mode and coverage from the engine's samples, the posting to
FlexMeasures, and FMClient.post_reaction_data."""

import asyncio
import csv
import os
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from apps.v2g_liberty import constants as c
from apps.v2g_liberty.fm_client import FMClient
from apps.v2g_liberty.recourse.reaction_log import (
    COVERAGE,
    DEVIATION,
    HOLD_MAX_S,
    OTHER_MODE,
    POST_DELAY_S,
    RETRY_AFTER_S,
    SWITCH,
    WRITE,
    ReactionLog,
    ReactionLogSender,
    mode_of,
)

T0 = datetime(2026, 12, 23, 17, 0, tzinfo=UTC)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def feed(log: ReactionLog, samples):
    """``samples``: (seconds, setpoint_w, plan_w)."""
    for seconds, setpoint_w, plan_w in samples:
        log.add_sample(at(seconds), setpoint_w, plan_w)


class TestModeOf:
    @pytest.mark.parametrize("power, mode", [(1500, 1), (0, 0), (-1400, -1), (0.0, 0)])
    def test_mode(self, power, mode):
        assert mode_of(power) == mode


class TestSwitches:
    def test_the_start_of_a_stretch_and_every_change_of_mode(self):
        log = ReactionLog()
        feed(
            log,
            [(0, 0, 0), (1, 0, 0), (2, 1500, 0), (3, 1500, 0), (4, 0, 0), (5, 0, 0)],
        )
        switches, _ = log.take_events()
        assert switches == [(at(0), 0), (at(2), 1), (at(4), 0)]

    def test_a_flicker_within_a_second_is_no_switch(self):
        """The half-updated sum between two phases' updates lasts
        milliseconds: only the last sample of a second counts."""
        log = ReactionLog()
        feed(
            log,
            [(0, 0, 0), (1.1, -1500, 0), (1.2, 0, 0), (2, 0, 0), (3, 0, 0)],
        )
        switches, _ = log.take_events()
        assert switches == [(at(0), 0)]

    def test_a_half_updated_sum_across_a_second_boundary_is_no_switch(self):
        """Two phases jump in opposite directions 40 ms apart, just before
        the second's end: the sum is constant but for those 40 ms."""
        log = ReactionLog()
        samples = []
        for s in range(60):
            samples += [(s + 0.98, -1500, 0), (s + 1.02, 0, 0)]
        feed(log, samples)
        switches, writes = log.take_events()
        assert switches == [(at(1.02), 0)]
        assert writes == [(at(1.02), 0.0)]

    def test_the_last_second_waits_for_the_next(self):
        log = ReactionLog()
        feed(log, [(0, 0, 0), (1, -1500, 0)])
        switches, _ = log.take_events()
        assert switches == [(at(0), 0)]

    def test_a_gap_longer_than_the_hold_starts_a_new_stretch(self):
        log = ReactionLog()
        gap = HOLD_MAX_S + 1
        feed(log, [(0, 0, 0), (1, 0, 0), (1 + gap, 0, 0), (2 + gap, 0, 0)])
        switches, writes = log.take_events()
        assert switches == [(at(0), 0), (at(1 + gap), 0)]
        assert writes == [(at(0), 0.0), (at(1 + gap), 0.0)]

    def test_events_are_taken_once(self):
        log = ReactionLog()
        feed(log, [(0, 0, 0), (1, 0, 0)])
        assert log.take_events()[0]
        assert log.take_events() == ([], [])


class TestWrites:
    def test_a_write_once_the_setpoint_moved_the_step(self):
        log = ReactionLog()
        feed(
            log,
            [
                (0, 1500, 1500),
                (1, 1650, 1500),  # 150 W: no write
                (2, 1700, 1500),  # 200 W from the last write
                (3, 1750, 1500),  # 50 W from the last write
                (4, 1200, 1500),  # 500 W
                (5, 1200, 1500),
            ],
        )
        _, writes = log.take_events()
        assert writes == [(at(0), 1.5), (at(2), 1.7), (at(4), 1.2)]


class TestIntervalFigures:
    def test_a_full_interval_away_from_the_plan(self):
        log = ReactionLog()
        feed(log, [(s, 1500, 0) for s in range(300)])
        figures = log.close(at(0))
        assert figures.coverage_pct == 100.0
        assert figures.other_mode_pct == 100.0
        assert figures.deviation_kwh == pytest.approx(0.125)  # 1.5 kW for 5 min

    def test_following_the_plan(self):
        log = ReactionLog()
        feed(log, [(s, -2000, -2000) for s in range(300)])
        figures = log.close(at(0))
        assert figures.coverage_pct == 100.0
        assert figures.other_mode_pct == 0.0
        assert figures.deviation_kwh == 0.0

    def test_same_mode_other_power_counts_as_deviation_only(self):
        log = ReactionLog()
        feed(log, [(s, 3000, 2000) for s in range(300)])
        figures = log.close(at(0))
        assert figures.other_mode_pct == 0.0
        assert figures.deviation_kwh == pytest.approx(
            1000 * 300 / 3600 / 1000, abs=1e-4
        )

    def test_a_sample_holds_for_at_most_the_hold(self):
        """One sample, then silence: it covers HOLD_MAX_S, not the rest."""
        log = ReactionLog()
        feed(log, [(0, 0, 0), (1, 0, 0)])
        figures = log.close(at(0))
        assert figures.coverage_pct == pytest.approx(
            round(100 * (1 + HOLD_MAX_S) / 300, 1)
        )

    def test_no_samples_no_coverage(self):
        assert ReactionLog().close(at(300)).coverage_pct == 0.0

    def test_close_starts_the_next_interval_from_zero(self):
        log = ReactionLog()
        feed(log, [(s, 1500, 0) for s in range(300)])
        log.close(at(0))
        feed(log, [(s, 0, 0) for s in range(300, 600)])
        figures = log.close(at(300))
        assert figures.coverage_pct == 100.0
        assert figures.other_mode_pct == 0.0
        assert figures.deviation_kwh == 0.0

    def test_seconds_after_the_boundary_count_for_the_next_interval(self):
        """The data monitor closes an interval a moment after its end."""
        log = ReactionLog()
        feed(log, [(s, 1500, 0) for s in range(305)])
        assert log.close(at(0)).deviation_kwh == pytest.approx(0.125)
        feed(log, [(s, 1500, 0) for s in range(305, 600)])
        assert log.close(at(300)).deviation_kwh == pytest.approx(0.125)

    def test_a_skipped_interval_is_not_added_to_the_next(self):
        """After a restart at 17:01 the data monitor skips the short first
        interval; 17:05 must hold only its own five minutes."""
        log = ReactionLog()
        feed(log, [(s, 1500, 0) for s in range(60, 600)])
        figures = log.close(at(300))
        assert figures.deviation_kwh == pytest.approx(0.125)
        assert figures.coverage_pct == 100.0
        assert figures.other_mode_pct == 100.0

    def test_an_interval_never_closed_is_dropped(self):
        log = ReactionLog()
        feed(log, [(s, 1500, 0) for s in range(600)])
        log.close(at(300))
        assert log.close(at(0)).coverage_pct == 0.0

    def test_a_meter_with_more_than_four_updates_a_second_counts(self):
        """No sample stands SETTLE_S, so every MAX_UNSETTLED_S the newest
        counts all the same."""
        log = ReactionLog()
        for i in range(1525):
            log.add_sample(T0 + timedelta(milliseconds=200 * i), 1500, 0)
        figures = log.close(at(0))
        assert figures.coverage_pct >= 99.0
        assert figures.deviation_kwh == pytest.approx(0.125, rel=0.01)
        switches, _ = log.take_events()
        assert switches == [(T0 + timedelta(milliseconds=1800), 1)]


class TestClockChange:
    """The engine passes local times; across a change of the clock every
    interval must still hold its own five minutes."""

    AMSTERDAM = ZoneInfo("Europe/Amsterdam")

    @pytest.mark.parametrize(
        "utc_start",
        [
            datetime(2026, 10, 25, 0, 0, tzinfo=UTC),  # 03:00 summer -> 02:00 winter
            datetime(2027, 3, 28, 0, 0, tzinfo=UTC),  # 02:00 winter -> 03:00 summer
        ],
    )
    def test_every_interval_holds_its_own_five_minutes(self, utc_start):
        log = ReactionLog()
        fed = 0
        for k in range(24):
            interval_start = utc_start + timedelta(minutes=5 * k)
            while fed <= 300 * (k + 1) + 5:
                t = (utc_start + timedelta(seconds=fed)).astimezone(self.AMSTERDAM)
                log.add_sample(t, 1500, 0)
                fed += 1
            figures = log.close(interval_start.astimezone(self.AMSTERDAM))
            assert figures.deviation_kwh == pytest.approx(0.125), interval_start
            assert figures.coverage_pct == 100.0, interval_start
        switches, writes = log.take_events()
        assert len(switches) == 1
        assert len(writes) == 1


# ── The sender ───────────────────────────────────────────────────────────

IDS = {SWITCH: 1, WRITE: 2, DEVIATION: 3, OTHER_MODE: 4, COVERAGE: 5}
TIMESTAMP = T0.isoformat()


@pytest.fixture
def sleep():
    """asyncio.sleep in the reaction log, returning at once."""
    with patch(
        "apps.v2g_liberty.recourse.reaction_log.asyncio.sleep", new=AsyncMock()
    ) as mock:
        yield mock


@pytest.fixture
def sender(sleep):
    hass = MagicMock()
    event_bus = MagicMock()
    s = ReactionLogSender(hass, event_bus)
    s.fm_client_app = MagicMock()
    s.fm_client_app.post_reaction_data = AsyncMock(return_value="ok")
    with patch.object(c, "FM_REACTION_LOG_SENSOR_IDS", dict(IDS)):
        yield s


def sample(sender, seconds, setpoint_w, plan_w):
    sender._on_sample(time=at(seconds), setpoint_w=setpoint_w, plan_w=plan_w, phase=1)


def posted(sender):
    """{sensor_id: kwargs} of the posts made; the last one per sensor."""
    return {
        call.args[0]: call.kwargs
        for call in sender.fm_client_app.post_reaction_data.await_args_list
    }


def posts_to(sender, sensor_id):
    """The kwargs of every post made to ``sensor_id``, in order."""
    return [
        call.kwargs
        for call in sender.fm_client_app.post_reaction_data.await_args_list
        if call.args[0] == sensor_id
    ]


def stamp(minutes: int) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat()


async def conclude(sender, minutes):
    """Conclude the intervals that start ``minutes`` after T0, and let the
    posting of each hour finish."""
    for m in minutes:
        await sender._on_interval_concluded(timestamp=stamp(m))
        await asyncio.gather(*list(sender._post_tasks))


HOUR = range(0, 60, 5)


class TestSender:
    pytestmark = pytest.mark.asyncio

    async def test_initialize_listens_to_samples_and_intervals(self, sender):
        await sender.initialize()
        events = [
            call.args[0] for call in sender.event_bus.add_event_listener.call_args_list
        ]
        assert events == ["reaction_sample", "interval_concluded"]

    async def test_nothing_is_posted_within_the_hour(self, sender):
        for s in range(600):
            sample(sender, s, 1500, 0)
        await conclude(sender, range(0, 55, 5))
        sender.fm_client_app.post_reaction_data.assert_not_awaited()

    async def test_the_hour_is_posted_once_its_last_interval_is_concluded(self, sender):
        for s in range(3600):
            sample(sender, s, 1500 if 150 <= s < 300 else 0, 0)
        await conclude(sender, HOUR)
        posts = posted(sender)
        assert set(posts) == {1, 2, 3, 4, 5}
        assert sender.fm_client_app.post_reaction_data.await_count == 5
        for sensor_id in (3, 4, 5):
            assert posts[sensor_id]["start"] == TIMESTAMP
            assert posts[sensor_id]["duration"] == "PT60M"
        assert posts[3]["values"] == [pytest.approx(0.0625)] + [0.0] * 11
        assert posts[4]["values"] == [50.0] + [0.0] * 11
        assert posts[5]["values"] == [100.0] * 12
        assert posts[1]["events"] == [(at(0), 0), (at(150), 1), (at(300), 0)]
        assert posts[2]["events"] == [(at(0), 0.0), (at(150), 1.5), (at(300), 0.0)]
        assert posts[1]["uom"] == "dimensionless" and posts[2]["uom"] == "kW"

    async def test_the_next_hour_starts_empty(self, sender):
        for s in range(3600):
            sample(sender, s, 0, 0)
        await conclude(sender, HOUR)
        sender.fm_client_app.post_reaction_data.reset_mock()
        await conclude(sender, range(60, 120, 5))
        posts = posted(sender)
        # No events: those of the first hour went with it. The last sample
        # holds a little into the next hour, then nothing is covered.
        assert set(posts) == {3, 4, 5}
        assert posts[5]["start"] == stamp(60)
        assert posts[5]["values"][0] > 0
        assert posts[5]["values"][1:] == [0.0] * 11

    async def test_without_coverage_only_coverage(self, sender):
        """0 kWh and 0 % would read as following the plan."""
        await conclude(sender, HOUR)
        assert set(posted(sender)) == {5}
        assert posted(sender)[5]["values"] == [0.0] * 12

    async def test_deviation_and_other_mode_only_for_the_covered_intervals(
        self, sender
    ):
        for s in range(1800, 3600):
            sample(sender, s, 1500, 0)
        await conclude(sender, HOUR)
        for sensor_id in (3, 4):
            [post] = posts_to(sender, sensor_id)
            assert post["start"] == stamp(30)
            assert post["duration"] == "PT30M"
            assert len(post["values"]) == 6
        assert posted(sender)[5]["values"] == [0.0] * 6 + [100.0] * 6

    async def test_a_skipped_interval_splits_the_post(self, sender):
        await conclude(sender, [m for m in HOUR if m != 20])
        first, second = posts_to(sender, 5)
        assert (first["start"], first["duration"]) == (stamp(0), "PT20M")
        assert len(first["values"]) == 4
        assert (second["start"], second["duration"]) == (stamp(25), "PT35M")
        assert len(second["values"]) == 7

    async def test_an_hour_whose_last_interval_was_skipped_goes_with_the_next(
        self, sender
    ):
        await conclude(sender, range(0, 55, 5))
        sender.fm_client_app.post_reaction_data.assert_not_awaited()
        await conclude(sender, [60])
        [post] = posts_to(sender, 5)
        assert post["start"] == stamp(0) and len(post["values"]) == 11
        # The interval at 60 waits for the end of its own hour.
        sender.fm_client_app.post_reaction_data.reset_mock()
        await conclude(sender, range(65, 120, 5))
        [post] = posts_to(sender, 5)
        assert post["start"] == stamp(60) and len(post["values"]) == 12

    async def test_local_timestamps_post_on_the_whole_hour(self, sender):
        amsterdam = ZoneInfo("Europe/Amsterdam")
        for m in HOUR:
            await sender._on_interval_concluded(
                timestamp=(T0 + timedelta(minutes=m)).astimezone(amsterdam).isoformat()
            )
            await asyncio.gather(*list(sender._post_tasks))
        [post] = posts_to(sender, 5)
        assert post["start"] == "2026-12-23T18:00:00+01:00"

    async def test_nothing_without_sensors(self, sender):
        with patch.object(c, "FM_REACTION_LOG_SENSOR_IDS", {}):
            sample(sender, 0, 0, 0)
            sample(sender, 1, 0, 0)
            await conclude(sender, HOUR)
        sender.fm_client_app.post_reaction_data.assert_not_awaited()
        # The events of that hour are gone, not posted later.
        await conclude(sender, range(60, 120, 5))
        assert set(posted(sender)) == {5}

    async def test_a_refusal_stops_the_log_until_the_next_start(self, sender):
        sender.fm_client_app.post_reaction_data.return_value = "refused"
        await conclude(sender, HOUR)
        assert sender.fm_client_app.post_reaction_data.await_count == 1
        await conclude(sender, range(60, 120, 5))
        assert sender.fm_client_app.post_reaction_data.await_count == 1

    async def test_the_hour_waits_a_delay_drawn_per_start(self, sender, sleep):
        low, high = POST_DELAY_S
        assert low <= sender._post_delay_s <= high
        await conclude(sender, HOUR)
        sleep.assert_awaited_once_with(sender._post_delay_s)
        delays = {
            ReactionLogSender(MagicMock(), MagicMock())._post_delay_s for _ in range(2)
        }
        assert len(delays) == 2

    async def test_concluding_does_not_wait_for_the_posting(self, sender):
        """An interval concluded while the hour is still being posted, as
        with a slow server, takes its own place."""
        gate = asyncio.Event()

        async def slow(*args, **kwargs):
            await gate.wait()
            return "ok"

        sender.fm_client_app.post_reaction_data.side_effect = slow
        for m in range(0, 55, 5):
            await sender._on_interval_concluded(timestamp=stamp(m))
        await sender._on_interval_concluded(timestamp=stamp(60))  # 55 skipped
        await asyncio.sleep(0)  # the hour's post starts and waits
        await sender._on_interval_concluded(timestamp=stamp(65))
        assert [start for _, start, _ in sender._unposted] == [
            T0 + timedelta(minutes=60),
            T0 + timedelta(minutes=65),
        ]
        gate.set()
        await asyncio.gather(*list(sender._post_tasks))

    async def test_a_failed_post_is_tried_once_more_later(self, sender, sleep):
        post = sender.fm_client_app.post_reaction_data
        post.side_effect = ["failed", "ok"]
        sender._log = MagicMock()
        await conclude(sender, HOUR)
        first, second = post.await_args_list
        assert first == second
        assert [call.args[0] for call in sleep.await_args_list] == [
            sender._post_delay_s,
            RETRY_AFTER_S,
        ]
        assert not [
            call for call in sender._log.call_args_list if call.kwargs.get("level")
        ]

    async def test_only_the_failed_posts_are_tried_again(self, sender):
        for s in range(3600):
            sample(sender, s, 0, 0)
        post = sender.fm_client_app.post_reaction_data
        post.side_effect = ["ok", "failed", "ok", "ok", "ok", "ok"]
        await conclude(sender, HOUR)
        assert [call.args[0] for call in post.await_args_list] == [5, 3, 4, 1, 2, 3]

    async def test_a_refusal_on_the_second_try_stops_the_log(self, sender):
        post = sender.fm_client_app.post_reaction_data
        post.side_effect = ["failed", "refused"]
        await conclude(sender, range(0, 120, 5))
        assert post.await_count == 2

    async def test_a_failure_is_logged_once_an_hour_and_goes_on(self, sender):
        sender.fm_client_app.post_reaction_data.return_value = "failed"
        sender._log = MagicMock()
        await conclude(sender, range(0, 120, 5))
        # Each hour's post, and once more.
        assert sender.fm_client_app.post_reaction_data.await_count == 4
        warnings = [
            call
            for call in sender._log.call_args_list
            if call.kwargs.get("level") == "WARNING"
        ]
        assert len(warnings) == 1


def read_csv(path):
    with open(path, newline="") as file:
        return list(csv.reader(file))


# ── FMClient.post_reaction_data ──────────────────────────────────────────


@pytest.fixture
def fm():
    hass = AsyncMock()
    hass.log = MagicMock()
    with patch("apps.v2g_liberty.fm_client.isodate"):
        client = FMClient(hass, MagicMock())
    client.client = AsyncMock()
    client.set_fm_connection_status = AsyncMock()
    client.emit = MagicMock()
    return client


class TestPostReactionData:
    pytestmark = pytest.mark.asyncio

    async def test_values_go_as_json(self, fm):
        result = await fm.post_reaction_data(
            3, uom="kWh", start=TIMESTAMP, duration="PT5M", values=[0.1]
        )
        assert result == "ok"
        kwargs = fm.client.post_sensor_data.await_args.kwargs
        assert kwargs["values"] == [0.1] and kwargs["unit"] == "kWh"
        assert kwargs["await_ingestion"] is False

    async def test_events_go_as_a_csv_file(self, fm):
        rows = []

        async def capture(**kwargs):
            rows.extend(read_csv(kwargs["file_path"]))

        fm.client.post_sensor_data.side_effect = capture
        result = await fm.post_reaction_data(
            1,
            uom="dimensionless",
            events=[(at(0), 0), (at(2), 1)],
        )
        assert result == "ok"
        assert rows == [
            ["event_start", "event_value"],
            [at(0).isoformat(timespec="milliseconds"), "0"],
            [at(2).isoformat(timespec="milliseconds"), "1"],
        ]
        kwargs = fm.client.post_sensor_data.await_args.kwargs
        assert kwargs["belief_time_measured_instantly"] is True
        assert "unit" not in kwargs  # already in the sensor's unit

    async def test_the_file_is_removed(self, fm, tmp_path):
        paths = []

        async def capture(**kwargs):
            paths.append(kwargs["file_path"])

        fm.client.post_sensor_data.side_effect = capture
        await fm.post_reaction_data(
            1,
            uom="dimensionless",
            events=[(at(0), 0)],
        )
        assert paths and not os.path.exists(paths[0])

    @pytest.mark.parametrize(
        "message, result",
        [
            ("Request failed with status code 422", "refused"),
            ("Request failed with status code 403", "refused"),
            ("Request failed with status code 401", "failed"),
            ("Request failed with status code 429", "failed"),
            ("Request failed with status code 500", "failed"),
            ("Request failed with status code 202", "ok"),
            ("Cannot connect to host", "failed"),
        ],
    )
    async def test_classification(self, fm, message, result):
        fm.client.post_sensor_data.side_effect = ValueError(message)
        assert (
            await fm.post_reaction_data(
                3, uom="kWh", start=TIMESTAMP, duration="PT5M", values=[0.1]
            )
            == result
        )

    async def test_no_warning_for_the_user(self, fm):
        fm.client.post_sensor_data.side_effect = ValueError(
            "Request failed with status code 403"
        )
        await fm.post_reaction_data(
            3, uom="kWh", start=TIMESTAMP, duration="PT5M", values=[0.1]
        )
        fm.emit.assert_not_called()
        fm.set_fm_connection_status.assert_not_awaited()

    async def test_without_a_client(self, fm):
        fm.client = None
        assert (
            await fm.post_reaction_data(
                3, uom="kWh", start=TIMESTAMP, duration="PT5M", values=[0.1]
            )
            == "failed"
        )


class TestClientUploadErrorFilter:
    def test_the_clients_upload_errors_are_dropped(self):
        import logging

        from apps.v2g_liberty.fm_client import _WithoutUploadErrors

        f = _WithoutUploadErrors()

        def record(msg):
            return logging.LogRecord(
                "flexmeasures_client.client", logging.ERROR, "", 0, msg, None, None
            )

        assert not f.filter(record("Error uploading file /tmp/x.csv: 500"))
        assert not f.filter(record("Error parsing response: <html>"))
        assert f.filter(record("Request failed with status code 500"))
        assert any(
            isinstance(x, _WithoutUploadErrors)
            for x in logging.getLogger("flexmeasures_client.client").filters
        )
