"""The download queue's three files, against every hostile shape the matrix has.

.downloads.json (the queue itself), .downloads-asks.json (the web's cancels and
forgives, an inbox the unauthenticated page writes) and each child's report under
.downloads.d/. All three are written to be read as hostile (a
field that fails its shape reads as nothing, and a file that won't read is an
empty queue with a note), so this is the matrix run over readers that already
claim the property, to see that the claim holds for every value it has and not
only the ones that were thought of. See hostile.py.

The queue file is read by the pump in the fetch loop, which runs as root and
whose tick must never raise, and by the web on every page that draws the strip.
"""

from __future__ import annotations

import types

from hostile import Family, assert_holds, is_int, is_number, run_matrix
from test_hostile_caches import _get_ok, _text
from test_pump import FakeClock, FakeSpawn, open_pump, qcfg
from test_queue_web import _dead, _entry, _event, _report, _write_queue, queue  # noqa: F401
from test_web import _FakeSonarr, web_client  # noqa: F401  (queue is built on it)
from reefarr import downloads

RUNNING, WAITING = "81189:2:5", "81189:2:6"


def _ago(**delta):
    import datetime as dt
    return downloads.utcnow() - dt.timedelta(**delta)


# ── the queue file ───────────────────────────────────────────────────────────


def _write_queue_file(path):
    q = types.SimpleNamespace(path=path)
    running = _entry(RUNNING, state="running")
    # the story of two a 10 download keeps (halves.keep_half)
    running.half = 2
    waiting = _entry(WAITING)
    other = _entry("81189:2:7", video="abcdefghijk")
    _write_queue(q, running, waiting,
                 recent=[_event(running, "grabbed", "imported it"), _event(waiting, "failed", "no")],
                 dead=[_dead(other, "killed"), _dead(_entry("81189:2:8", video="zzzzzzzzzzz"), "cancelled")],
                 last_start={"youtube": _ago(minutes=3)}, holding="waiting for youtube's gap",
                 admitting=True)


def _read_queue_file(path):
    now = downloads.utcnow()
    snap = downloads.load(path, now, owner=False)
    view = downloads.read_view(path, now, retry_days=7)
    return {"snapshot": snap, "view": view}


def _queue_contract(out) -> None:
    snap = out["snapshot"]
    assert snap.unreadable is None or isinstance(snap.unreadable, str)
    for key, entry in snap.entries.items():
        assert isinstance(key, str) and entry.state in downloads.STATES
        for name in ("tvdb_id", "season", "episode", "kills", "interrupted"):
            assert is_int(getattr(entry, name)), f"{name} {getattr(entry, name)!r}"
        for name in ("series_title", "episode_title", "stem", "url", "source", "video_id"):
            assert isinstance(getattr(entry, name), str), name
        # 1, 2 or nothing, and never a bool: the child keeps that story
        assert entry.half is None or (type(entry.half) is int and entry.half in (1, 2)), f"half {entry.half!r}"
    for event in snap.recent:
        assert isinstance(event.detail, str)
    assert out["view"] is not None


def _queue_use(out, path, tmp_path) -> None:
    """The loop's side: a pump opened over the file, ticked (which spawns, reaps,
    enforces the cap and stores), and stopped. Never raises, by its own promise."""
    clock = FakeClock()
    clock._wall = downloads.utcnow()
    cfg = qcfg(tmp_path)
    assert cfg.downloads_file == path
    pump = open_pump(cfg, clock, FakeSpawn())
    pump.tick(cfg)
    pump.stop_all("exit", sleep=lambda seconds: None)
    downloads.has_active(path)


def _queue_touches(doc, path) -> set:
    """The parts an edit can change. A file that is not version 1 is refused
    whole, by design: it is a format this build does not know, and reading some
    of it would be guessing."""
    everything = ({f"entry:{k}" for k in doc.get("entries", {})}
                  | {f"dead:{k}" for k in doc.get("dead", {})})
    if path[0] == "version":
        return everything
    if len(path) == 1:
        return {"entries": {f"entry:{k}" for k in doc.get("entries", {})},
                "dead": {f"dead:{k}" for k in doc.get("dead", {})}}.get(path[0], set())
    return {"entries": {f"entry:{path[1]}"}, "dead": {f"dead:{path[1]}"}}.get(path[0], set())


def test_the_queue_file_survives_the_matrix(queue, tmp_path):  # noqa: F811
    path = queue.path
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    fam = Family(
        name="download queue", path=path,
        write=lambda: _write_queue_file(path),
        read=_read_queue_file,
        check=_queue_contract,
        use=lambda out: _queue_use(out, path, tmp_path),
        pages=lambda: _get_ok(queue.client, "/", "/grab", "/progress.json"),
        snapshot=lambda out: repr(out["view"]) + repr(out["snapshot"]),
        parts=lambda out: {**{f"entry:{k}": e for k, e in out["snapshot"].entries.items()},
                           **{f"dead:{k}": d for k, d in out["snapshot"].dead.items()}},
        touches=_queue_touches,
        keyed=lambda parent: parent in (("entries",), ("dead",)),
        # a second entry, dead record and event are neighbours for the first's edits to leave alone
        deep=lambda p: p not in {("entries", WAITING), ("dead", "youtube:zzzzzzzzzzz"), ("recent", 1)},
        use_snapshot=lambda out: repr(out["snapshot"]),
    )
    assert_holds(run_matrix(fam))


# ── the inbox ────────────────────────────────────────────────────────────────

CANCEL_ID = "0123456789abcdef"
FORGIVE_KEY = "youtube:vid1"


def _write_asks(path):
    assert downloads.ask(path, "cancel", CANCEL_ID)
    assert downloads.ask(path, "cancel", "fedcba9876543210")
    assert downloads.ask(path, "forgive", FORGIVE_KEY)
    assert downloads.ask(path, "forgive", "youtube:vid2")


def _asks_contract(asks) -> None:
    for group in (asks.cancel, asks.forgive):
        assert isinstance(group, frozenset)
        assert all(isinstance(i, str) and len(i) <= 200 for i in group)
    assert all(downloads.ask_ok("cancel", i) for i in asks.cancel)
    assert all(downloads.ask_ok("forgive", i) for i in asks.forgive)


def _asks_use(asks, path) -> None:
    """The pump's take_asks claims and clears, and the page's ask() adds."""
    claimed = downloads.take_asks(path)
    _asks_contract(claimed)
    assert not downloads.pending_asks(path), "a claimed ask must not be claimed again"
    assert downloads.ask(path, "cancel", CANCEL_ID)
    assert CANCEL_ID in downloads.pending_asks(path).cancel


def test_the_inbox_survives_the_matrix(tmp_path):
    path = tmp_path / ".downloads-asks.json"
    fam = Family(
        name="download asks", path=path,
        write=lambda: _write_asks(path),
        read=downloads.pending_asks,
        check=_asks_contract,
        use=lambda asks: _asks_use(asks, path),
        parts=lambda asks: {**{f"cancel:{i}": True for i in asks.cancel},
                            **{f"forgive:{i}": True for i in asks.forgive}},
        touches=lambda doc, p: ({f"{p[0]}:{i}" for i in doc[p[0]]} if len(p) == 1
                                else {f"{p[0]}:{p[1]}"}),
        keyed=lambda parent: parent in (("cancel",), ("forgive",)),
        names=True,
        cap=downloads.MAX_ASKS_BYTES,
    )
    assert_holds(run_matrix(fam))


# ── a child's report ─────────────────────────────────────────────────────────


PART_NAMES = ("downloaded_bytes", "total_bytes", "speed", "eta", "percent", "final_name", "outcome",
              "phase")


def _report_family(tmp_path):
    entry = _entry(RUNNING, state="running")
    child_dir = downloads.child_dir_for(tmp_path / ".downloads.json")
    path = child_dir / f"{entry.token}.json"

    def write():
        q = types.SimpleNamespace(child_dir=child_dir)
        _report(q, entry, phase="importing", percent=43.2)
        # the outcome and the final name are the report's last words
        assert downloads.write_report(child_dir, entry.token, downloads.Report(
            token=entry.token, phase="finished", updated=downloads.utcnow(),
            last_bytes_at=downloads.utcnow(), downloaded_bytes=1000, total_bytes=2000, speed=12.5,
            eta=3, percent=100.0, final_name=entry.stem + ".mkv",
            outcome=downloads.Outcome("imported", "imported it")))

    def contract(report) -> None:
        if report is None:
            return
        assert report.phase in downloads.PHASES
        for name in ("downloaded_bytes", "total_bytes"):
            n = getattr(report, name)
            assert n is None or (is_int(n) and n >= 0), f"{name} {n!r}"
        for name in ("speed", "eta", "percent"):
            n = getattr(report, name)
            assert n is None or (is_number(n) and n >= 0), f"{name} {n!r}"
        assert report.percent is None or report.percent <= 100
        assert _text(report.final_name)
        assert report.outcome is None or (report.outcome.state in downloads.OUTCOMES
                                          and isinstance(report.outcome.detail, str))

    return Family(
        name="download report", path=path,
        write=write,
        read=lambda p: downloads.read_report(p.parent, entry.token, entry),
        check=contract,
        parts=lambda report: ({} if report is None else
                              {name: getattr(report, name) for name in PART_NAMES}),
        # a report whose token is not its file's, or with no phase, says nothing at all
        touches=lambda doc, p: (set(PART_NAMES) if p[0] in ("token", "phase") else {p[0]}),
        cap=downloads.MAX_REPORT_BYTES,
    )


def test_a_childs_report_survives_the_matrix(tmp_path):
    assert_holds(run_matrix(_report_family(tmp_path)))
