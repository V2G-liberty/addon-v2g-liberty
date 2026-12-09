"""The reaction sample recorder: one CSV row per ``reaction_sample`` event,
and next to it one per ``schedule_request`` event. Built with
``object.__new__`` to skip ``hass.Hass.__init__``, like the emulator tests."""

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from dev_tools.reaction_sample_recorder import (
    HEADER,
    REQUEST_HEADER,
    ReactionSampleRecorder,
)

CET = timezone(timedelta(hours=1))
T0 = datetime(2026, 12, 10, 12, 0, tzinfo=CET)


class FakeBus:
    """Enough of the EventBus to count listeners and deliver an event."""

    def __init__(self):
        self.by_event = {"reaction_sample": [], "schedule_request": []}

    @property
    def listeners(self):
        return self.by_event["reaction_sample"]

    def add_event_listener(self, event, f):
        self.by_event[event].append(f)

    def remove_event_listener(self, event, f):
        self.by_event[event].remove(f)

    def emit(self, **kwargs):
        for f in list(self.listeners):
            f(**kwargs)

    def emit_request(self, **kwargs):
        for f in list(self.by_event["schedule_request"]):
            f(**kwargs)


def make_recorder(path, bus=None, **args):
    recorder = object.__new__(ReactionSampleRecorder)
    recorder.args = {"path": str(path), **args}
    recorder.log = MagicMock()
    app = MagicMock()
    app.event_bus = MagicMock() if bus is None else bus
    recorder.get_app = MagicMock(return_value=app)
    recorder.initialize()
    return recorder


def warnings_of(recorder):
    return [
        call.args[0]
        for call in recorder.log.call_args_list
        if call.kwargs.get("level") == "WARNING"
    ]


def test_it_listens_on_the_apps_event_bus(tmp_path):
    bus = MagicMock()
    recorder = make_recorder(tmp_path / "s.csv", bus)
    recorder.get_app.assert_called_once_with("v2g-app")
    bus.add_event_listener.assert_any_call("reaction_sample", recorder.on_sample)
    bus.add_event_listener.assert_any_call(
        "schedule_request", recorder.on_schedule_request
    )
    assert bus.add_event_listener.call_count == 2
    assert warnings_of(recorder) == []


def test_each_sample_is_a_row_under_one_header(tmp_path):
    """With the rule in force on every row (plan, react, reference, the
    band's outer ends); a field an older engine does not send stays empty."""
    path = tmp_path / "s.csv"
    recorder = make_recorder(path)
    recorder.on_sample(
        time=T0,
        phase=1,
        deviation_w=3000,
        raw_w=1400,
        setpoint_w=1400,
        plan_w=4400,
        meter_w=3000,
        charger_w=4400,  # not recorded
        react=1.0,
        reference_w=-4400,
        band_lo_w=1400,
        band_hi_w=7400,
        band_w=((-7400, -1400), (0, 0), (1400, 7400)),
    )
    recorder.on_sample(
        time=T0 + timedelta(seconds=1),
        phase=3,
        deviation_w=5000,
        raw_w=-600,
        setpoint_w=1400,
    )
    assert path.read_text().splitlines() == [
        HEADER,
        (
            "2026-12-10T12:00:00.000+01:00,3000,1400,1400,1,4400,1,-4400,1400,7400,"
            "-7400:-1400|0:0|1400:7400"
        ),
        "2026-12-10T12:00:01.000+01:00,5000,-600,1400,3,,,,,,",
    ]
    assert HEADER.split(",")[5:] == [
        "plan",
        "react",
        "reference",
        "band_lo",
        "band_hi",
        "band",
    ]


def test_a_file_with_the_old_columns_is_rotated_aside_at_start(tmp_path):
    """Rows under a header must match it: a file an older recorder started
    goes to .1, and the new rows start a new file with the new header."""
    path = tmp_path / "s.csv"
    old_rows = (
        "time,surprise,raw_setpoint,clipped_setpoint,phase\n"
        "2026-12-10T11:59:59.000+01:00,3000,1400,1400,1\n"
    )
    path.write_text(old_rows)
    recorder = make_recorder(path)
    recorder.on_sample(time=T0, deviation_w=0, raw_w=4400, setpoint_w=4400)
    assert (tmp_path / "s.csv.1").read_text() == old_rows
    assert path.read_text().splitlines()[0] == HEADER
    assert any("other columns" in call.args[0] for call in recorder.log.call_args_list)


def test_a_file_with_the_current_columns_is_kept_at_start(tmp_path):
    path = tmp_path / "s.csv"
    path.write_text(HEADER + "\n2026-12-10T11:59:59.000+01:00,0,4400,4400,1,,,,,,\n")
    make_recorder(path).on_sample(time=T0, deviation_w=0, raw_w=4400, setpoint_w=4400)
    assert not (tmp_path / "s.csv.1").exists()
    assert len(path.read_text().splitlines()) == 3


def test_a_removed_file_comes_back_with_its_header(tmp_path):
    """Deleting the file to start afresh, with the app running, is fine."""
    path = tmp_path / "s.csv"
    recorder = make_recorder(path)
    recorder.on_sample(time=T0, deviation_w=0, raw_w=4400, setpoint_w=4400)
    path.unlink()
    recorder.on_sample(time=T0, deviation_w=0, raw_w=4400, setpoint_w=4400)
    lines = path.read_text().splitlines()
    assert lines[0] == HEADER
    assert len(lines) == 2


def test_an_unwritable_path_warns_once_and_gives_up(tmp_path):
    recorder = make_recorder(tmp_path / "missing" / "s.csv")
    recorder.on_sample(time=T0, deviation_w=0, raw_w=0, setpoint_w=0)
    recorder.on_sample(time=T0, deviation_w=0, raw_w=0, setpoint_w=0)
    warnings = warnings_of(recorder)
    assert len(warnings) == 1
    assert "Could not write" in warnings[0]


def test_without_an_event_bus_it_warns_and_records_nothing(tmp_path):
    recorder = object.__new__(ReactionSampleRecorder)
    recorder.args = {"path": str(tmp_path / "s.csv")}
    recorder.log = MagicMock()
    recorder.get_app = MagicMock(return_value=MagicMock(spec=[]))  # no event_bus
    recorder.initialize()
    assert len(warnings_of(recorder)) == 1


def test_a_restart_of_the_recorder_leaves_one_listener(tmp_path):
    """AppDaemon restarts the recorder on its own when its config or module
    changes, while v2g-app and its bus live on: terminate() must take the
    old listener off, or every sample is written twice."""
    path = tmp_path / "s.csv"
    bus = FakeBus()
    first = make_recorder(path, bus)
    first.terminate()
    second = make_recorder(path, bus)
    assert bus.listeners == [second.on_sample]
    assert bus.by_event["schedule_request"] == [second.on_schedule_request]
    bus.emit(time=T0, phase=1, deviation_w=0, raw_w=4400, setpoint_w=4400)
    assert len(path.read_text().splitlines()) == 2  # header and one row


def test_terminate_without_a_bus_is_harmless(tmp_path):
    recorder = object.__new__(ReactionSampleRecorder)
    recorder.args = {"path": str(tmp_path / "s.csv")}
    recorder.log = MagicMock()
    recorder.get_app = MagicMock(return_value=MagicMock(spec=[]))
    recorder.initialize()
    recorder.terminate()


def test_the_file_is_rotated_at_max_bytes_and_the_oldest_dropped(tmp_path):
    """Like a rotating log: the full file becomes .1, older ones shift up,
    at most max_files are kept; the live file starts afresh with its header,
    under the same name, so a follower keeps following."""
    bus = FakeBus()
    path = tmp_path / "s.csv"
    recorder = make_recorder(path, bus, max_bytes=150, max_files=2)
    for n in range(12):  # a header and a row are ~100 bytes together
        bus.emit(
            time=T0 + timedelta(seconds=n),
            deviation_w=-5000 - n,
            raw_w=5000,
            setpoint_w=5000,
            phase=1,
        )
    rotated = sorted(p.name for p in tmp_path.iterdir())
    assert rotated == ["s.csv", "s.csv.1", "s.csv.2"]  # never a .3
    for name in rotated:
        lines = (tmp_path / name).read_text().splitlines()
        assert lines[0] == HEADER
        assert len(lines) >= 2
    # The newest rows are in the live file, the oldest kept are in .2, and
    # the very oldest were dropped with the rotation beyond max_files.
    newest = path.read_text().splitlines()[-1]
    assert newest.endswith(",-5011,5000,5000,1,,,,,,")
    assert any("Rotated" in call.args[0] for call in recorder.log.call_args_list)


def test_a_failed_rotation_at_start_warns_once_and_records_nothing(
    tmp_path, monkeypatch
):
    """An old file that cannot be rotated aside (a folder that cannot be
    written) must not break the app's start: one warning, no recording."""
    path = tmp_path / "s.csv"
    path.write_text("time,surprise,raw_setpoint,clipped_setpoint,phase\n")

    def refuse(src, dst):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("dev_tools.reaction_sample_recorder.os.replace", refuse)
    recorder = make_recorder(path)  # does not raise
    recorder.on_sample(time=T0, deviation_w=0, raw_w=4400, setpoint_w=4400)
    recorder.on_sample(time=T0, deviation_w=0, raw_w=4400, setpoint_w=4400)
    assert len(warnings_of(recorder)) == 1
    assert "not recording" in warnings_of(recorder)[0]
    assert path.read_text() == "time,surprise,raw_setpoint,clipped_setpoint,phase\n"


def requests_of(tmp_path):
    return (tmp_path / "schedule_requests.csv").read_text().splitlines()


def test_each_schedule_request_is_a_row_next_to_the_samples(tmp_path):
    """When it was sent, what asked for it, what came of it, when the
    schedule arrived and when it starts; a request that brought nothing or
    was not sent keeps its row."""
    bus = FakeBus()
    make_recorder(tmp_path / "s.csv", bus)
    bus.emit_request(
        sent_at=T0,
        reason="timer",
        outcome="schedule",
        arrived_at=T0 + timedelta(seconds=4, milliseconds=250),
        schedule_start="2026-12-10T12:00:00+01:00",
        has_rules=True,
    )
    bus.emit_request(
        sent_at=T0 + timedelta(minutes=1),
        reason="significant_soc_change",
        outcome="waiting",
        arrived_at=None,
        schedule_start=None,
        has_rules=False,
    )
    bus.emit_request(
        sent_at=T0 + timedelta(minutes=2),
        reason="changed Amber price, emission\ns",
        outcome="none",
    )
    assert requests_of(tmp_path) == [
        REQUEST_HEADER,
        (
            "2026-12-10T12:00:00.000+01:00,timer,schedule,"
            "2026-12-10T12:00:04.250+01:00,2026-12-10T12:00:00+01:00,1"
        ),
        "2026-12-10T12:01:00.000+01:00,significant_soc_change,waiting,,,0",
        "2026-12-10T12:02:00.000+01:00,changed Amber price; emission s,none,,,0",
    ]
    assert REQUEST_HEADER == "sent,reason,outcome,arrived,schedule_start,rules"
    assert not (tmp_path / "s.csv").exists()  # no sample, no samples file


def test_the_requests_file_can_be_put_elsewhere(tmp_path):
    bus = FakeBus()
    make_recorder(tmp_path / "s.csv", bus, requests_path=str(tmp_path / "r.csv"))
    bus.emit_request(sent_at=T0, reason="timer", outcome="none")
    assert (tmp_path / "r.csv").read_text().splitlines()[0] == REQUEST_HEADER
    assert not (tmp_path / "schedule_requests.csv").exists()


def test_an_unwritable_requests_file_does_not_stop_the_samples(tmp_path):
    """Each file keeps its own promise: one warning for the path that
    cannot be written, and the other file carries on."""
    bus = FakeBus()
    recorder = make_recorder(
        tmp_path / "s.csv", bus, requests_path=str(tmp_path / "missing" / "r.csv")
    )
    bus.emit_request(sent_at=T0, reason="timer", outcome="none")
    bus.emit_request(sent_at=T0, reason="timer", outcome="none")
    bus.emit(time=T0, phase=1, deviation_w=0, raw_w=4400, setpoint_w=4400)
    assert len(warnings_of(recorder)) == 1
    assert "r.csv" in warnings_of(recorder)[0]
    assert len((tmp_path / "s.csv").read_text().splitlines()) == 2
