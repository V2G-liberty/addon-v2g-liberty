"""Records the reaction engine's verdict per meter sample to a CSV a probe
can follow live.

Dev-only: stripped from the add-on image with the rest of dev_tools. The
recorder listens to ``reaction_sample`` on V2G Liberty's event bus, reached
through the app object, and appends one row per sample::

    time,surprise,raw_setpoint,clipped_setpoint,phase,plan,react,reference,band_lo,band_hi,band

``time`` is ISO 8601 with offset and milliseconds (when the engine evaluated
the sample), the powers are W, ``phase`` is the phase whose sample it was.
``plan``, ``react``, ``reference``, the band's outer ends ``band_lo`` and
``band_hi`` and the whole ``band`` are the rule in force for that sample, so
every row can be read on its own, whichever schedule was in force then, and
the rounding into the band can be checked from it: ``band`` lists the ranges
without commas, ``lo:hi`` joined by ``|``, for example
``-11000:-1400|0:0|1400:11000``, the gaps between them the dead zone. The
first four column
names are those of Seita's probe, which follows the file with
``--deviation-csv FILE --surprise-unit W --follow`` and ignores the rest;
the engine's own name for the second column is deviation. A file still
headed by an older set of columns is rotated aside at start, so one file
never mixes two layouts; the numbered files of a run may therefore differ in
their columns, and a reader joining them reads each file's own header. Each
row is flushed, and the file is opened per row, so a file removed to start
afresh comes back with its header at the next sample. A path that cannot be
written gives one warning and no further attempts.

A three-phase meter gives a row per phase per second, the other two phases
still at their previous values, so keep the last phase for one complete row
per second. About 1 MB per hour on a one-second meter, only while the
engine has rules. The file is rotated like a log file: at ``max_bytes`` the
full file becomes ``.1``, older ones shift up, and at most ``max_files`` of
them are kept, so a forgotten run on a pre-production host is bounded
(100 MB by default). The live file keeps its name and starts afresh with
its header. A follower that reopens the file by name keeps following (tail
-F does; tail -f stays on the renamed .1). Seita's probe reopens it on every
poll and reads a shorter file from its start, so it carries on, missing only
the rows written between its last poll and the rotation; those are in .1.
The row is written on the
event loop, in the engine's own publish call; a slow disk shows up as a
slow engine, acceptable for a dev tool. In the dev container
``/config/logs`` is the repository's ``v2g-liberty/logs/`` folder.

Next to it, in the same folder, ``schedule_requests.csv`` gets one row per
request for a schedule (the app's ``schedule_request`` event), so the samples
can be read against the plans that came and why they were asked for::

    sent,reason,outcome,arrived,schedule_start,rules

``sent`` and ``arrived`` are ISO 8601 with offset and milliseconds;
``arrived`` is when a schedule came in, and its first slot is
``schedule_start``. ``reason`` is what asked for the request: ``timer`` (the
15-minute refresh), ``significant_soc_change``, ``settings_change``,
``initialise`` and so on, a comma in it written as a semicolon. ``outcome``
says what came of it: ``schedule`` (it came in and was put in force, so a new
plan and its rules hold, usually within a second of ``arrived``),
``rejected`` (it came in and was turned away, for instance because the charge
mode had changed or the car had gone; nothing changed), ``error`` (processing
it raised; not known), ``none`` (sent, and no schedule came of it),
``not_sent`` (the FlexMeasures client was not ready) or ``waiting`` (not
sent, another request was in flight; the request that follows it has the
reason ``deferred_schedule_request``). ``rules`` is 1 when the schedule
carries reaction rules, 0 when not, whatever came of it. A row is written
when its request is over, so a request refused meanwhile stands above the one
that was in flight: sort on ``sent`` for the order in which they were made.
The same rotation and the same promise about a path that cannot be written
apply, per file.
"""

import os

import appdaemon.plugins.hass.hassapi as hass

EVENT = "reaction_sample"
HEADER = (
    "time,surprise,raw_setpoint,clipped_setpoint,phase,"
    "plan,react,reference,band_lo,band_hi,band"
)
DEFAULT_PATH = "/config/logs/reaction_samples.csv"
REQUEST_EVENT = "schedule_request"
REQUEST_HEADER = "sent,reason,outcome,arrived,schedule_start,rules"
REQUEST_FILE = "schedule_requests.csv"
DEFAULT_MAX_BYTES = 1_000_000
DEFAULT_MAX_FILES = 100
V2G_APP = "v2g-app"


class ReactionSampleRecorder(hass.Hass):
    def initialize(self):
        self._path = str(self.args.get("path", DEFAULT_PATH))
        self._requests_path = str(
            self.args.get(
                "requests_path", os.path.join(os.path.dirname(self._path), REQUEST_FILE)
            )
        )
        self._max_bytes = int(self.args.get("max_bytes", DEFAULT_MAX_BYTES))
        self._max_files = int(self.args.get("max_files", DEFAULT_MAX_FILES))
        self._failed = set()  # the paths that could not be written
        self._bus = getattr(self.get_app(V2G_APP), "event_bus", None)
        if self._bus is None:
            self.log(f"{V2G_APP} has no event bus; not recording.", level="WARNING")
            return
        self._set_aside_an_older_layout(self._path, HEADER)
        self._set_aside_an_older_layout(self._requests_path, REQUEST_HEADER)
        self._bus.add_event_listener(EVENT, self.on_sample)
        self._bus.add_event_listener(REQUEST_EVENT, self.on_schedule_request)
        self.log(
            f"Recording reaction samples to {self._path} and schedule requests "
            f"to {self._requests_path}."
        )

    def _set_aside_an_older_layout(self, path: str, expected: str):
        """A file headed by other columns (an older recorder) is rotated
        aside, so the rows below a header always match it."""
        try:
            with open(path, encoding="utf-8") as f:
                header = f.readline().rstrip("\n")
        except OSError:
            return  # no file yet, or unreadable: the next write tells
        if header and header != expected:
            self.log(f"{path} has other columns ({header}); rotating it aside.")
            try:
                self._rotate(path)
            except OSError as e:
                # The promise of an unwritable path: one warning, no recording.
                self._failed.add(path)
                self.log(
                    f"Could not rotate {path} aside: {e}; not recording this run.",
                    level="WARNING",
                )

    def terminate(self):
        """AppDaemon restarts this app on its own when its config or module
        changes, while v2g-app and its bus live on: the old listeners must
        go, or every row is written twice."""
        if self._bus is not None:
            self._bus.remove_event_listener(EVENT, self.on_sample)
            self._bus.remove_event_listener(REQUEST_EVENT, self.on_schedule_request)
            self._bus = None

    def on_sample(
        self,
        time,
        deviation_w,
        raw_w,
        setpoint_w,
        phase="",
        plan_w="",
        react="",
        reference_w="",
        band_lo_w="",
        band_hi_w="",
        band_w=(),
        **_,
    ):
        """One row, flushed. The event's meter and charger powers are not
        recorded; a field an older engine does not send stays empty."""
        if isinstance(react, float):
            react = f"{react:g}"  # 1.0 -> 1, 0.5 -> 0.5
        row = (
            f"{_iso(time)},"
            f"{deviation_w},{raw_w},{setpoint_w},{phase},"
            f"{plan_w},{react},{reference_w},{band_lo_w},{band_hi_w},"
            f"{'|'.join(f'{lo}:{hi}' for lo, hi in band_w)}\n"
        )
        self._append(self._path, HEADER, row)

    def on_schedule_request(
        self,
        sent_at,
        reason="",
        outcome="",
        arrived_at=None,
        schedule_start=None,
        has_rules=False,
        **_,
    ):
        """One row per request for a schedule, flushed."""
        arrived = "" if arrived_at is None else _iso(arrived_at)
        reason = str(reason).replace(",", ";").replace("\n", " ")
        row = (
            f"{_iso(sent_at)},{reason},{outcome},{arrived},"
            f"{schedule_start or ''},{1 if has_rules else 0}\n"
        )
        self._append(self._requests_path, REQUEST_HEADER, row)

    def _append(self, path: str, header: str, row: str):
        """The row at the end of the file, under its header in a new file.
        A path that cannot be written gives one warning and no more tries."""
        if path in self._failed:
            return
        try:
            self._rotate_if_full(path)
            with open(path, "a", encoding="utf-8") as f:
                if f.tell() == 0:
                    f.write(header + "\n")
                f.write(row)
        except OSError as e:
            self._failed.add(path)
            self.log(
                f"Could not write {path}: {e}; not recording this run.",
                level="WARNING",
            )

    def _rotate_if_full(self, path: str):
        """At max_bytes the file becomes .1, .1 becomes .2 and so on; the
        oldest beyond max_files is dropped. Like a rotating log handler."""
        try:
            size = os.path.getsize(path)
        except FileNotFoundError:
            return
        if size < self._max_bytes:
            return
        self._rotate(path, size)

    def _rotate(self, path: str, size: int | None = None):
        """The file becomes .1, .1 becomes .2 and so on; the oldest beyond
        max_files is dropped."""
        if size is None:
            size = os.path.getsize(path)
        for number in range(self._max_files - 1, 0, -1):
            older = f"{path}.{number}"
            if os.path.exists(older):
                os.replace(older, f"{path}.{number + 1}")
        os.replace(path, f"{path}.1")
        self.log(
            f"Rotated {path} at {size / 1_000_000:.1f} MB; "
            f"keeping at most {self._max_files} older files."
        )


def _iso(moment) -> str:
    return moment.isoformat(timespec="milliseconds")
