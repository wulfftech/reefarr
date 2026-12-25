"""The download queue's pump: start, pace, cap and reap one child per download.

What's pinned here is the engine on its own, driven the way the loop drives
it: offer() from a Runner, tick() between Runners, stop_all() on the way out.
test_cli pins the loop's side of that: when it ticks, and when it builds,
drains and stops a pump. Every process is a FakeProc handed out by
a FakeSpawn, and both clocks are a FakeClock's, passed in through Pump.open's
seams, never test_cli's clock fixture (which patches the global time module:
the pump's defaults are bound at definition exactly so that can't reach it).
The one real process group is P42, POSIX-only.

The numbers in the test names' docstrings (P1..P42) are the spec's.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import signal
import sys
import time

import pytest

from reefarr import downloads, manualgrab, pump as pump_mod
from reefarr.config import ProviderSpec, QueueSpec
from reefarr.downloads import Offer, Outcome, Report
from reefarr.pump import SIGKILL, SIGTERM, Pump, classify, next_starts

from test_downloads import raw_entry
from test_probecache import make_cfg

NOW = dt.datetime(2026, 9, 27, 12, tzinfo=dt.timezone.utc)
HOUR = 3600
GIB = 1024 ** 3
TAIL = " [WEBDL-480p][AAC 2.0][h264]-"


# ── the seams ────────────────────────────────────────────────────────────


class FakeClock:
    """Both of the pump's clocks. advance() moves them together, as time
    does; jump_wall() moves only the wall clock, as an NTP step does."""

    def __init__(self):
        self._wall = NOW
        self._mono = 5000.0

    def wall(self) -> dt.datetime:
        return self._wall

    def mono(self) -> float:
        return self._mono

    def advance(self, seconds: float) -> None:
        self._wall += dt.timedelta(seconds=seconds)
        self._mono += seconds

    def jump_wall(self, seconds: float) -> None:
        self._wall += dt.timedelta(seconds=seconds)


class FakeProc:
    """One child. Running until something gives it an exit code: exit(), or
    a signal it answers (on_term / on_kill, None to ignore that signal).
    Every signal and the reap go into one journal, so a test can check their
    order; a signal after the reap is an error, as R4 says it must never be."""

    def __init__(self, pid, journal, *, on_term=-15, on_kill=-9, send_raises=None):
        self.pid = pid
        self.journal = journal
        self.on_term = on_term
        self.on_kill = on_kill
        self.send_raises = send_raises
        self.code = None
        self.signals: list[int] = []
        self.sent: list[bytes] = []
        self.reaped = False

    def send(self, payload: bytes) -> None:
        if self.send_raises is not None:
            raise self.send_raises
        self.sent.append(payload)

    def exited(self):
        return self.code

    def signal_group(self, sig: int) -> None:
        self.journal.append(("signal", self.pid, sig))
        if self.reaped:
            raise AssertionError("a reaped child was signalled")
        self.signals.append(sig)
        if self.code is None:
            if sig == SIGTERM and self.on_term is not None:
                self.code = self.on_term
            elif sig == SIGKILL and self.on_kill is not None:
                self.code = self.on_kill

    def reap(self) -> int:
        self.journal.append(("reap", self.pid))
        if self.reaped:
            raise AssertionError("reaped twice")
        self.reaped = True
        return self.code

    def exit(self, code: int) -> None:
        self.code = code

    @property
    def payload(self) -> dict:
        return json.loads(self.sent[0])


class FakeSpawn:
    """Records each argv and hands out FakeProcs, or raises `raises`.
    `options` are passed to every FakeProc it makes."""

    def __init__(self, **options):
        self.argvs: list[list[str]] = []
        self.procs: list[FakeProc] = []
        self.journal: list = []
        self.raises = None
        self.options = options

    def __call__(self, argv):
        self.argvs.append(list(argv))
        if self.raises is not None:
            raise self.raises
        proc = FakeProc(4000 + len(self.procs), self.journal, **self.options)
        self.procs.append(proc)
        return proc

    def keys(self) -> list[str]:
        return [p.payload["key"] for p in self.procs]


def write_report(child_dir, token, phase, final_name=None, outcome=None) -> None:
    """Play the child: write its report as fetchone would."""
    assert downloads.write_report(child_dir, token, Report(
        token=token, phase=phase, final_name=final_name,
        outcome=Outcome(*outcome) if outcome else None))


def child_says(pump, proc, phase, final_name=None, outcome=None) -> None:
    write_report(pump.child_dir, proc.payload["token"], phase, final_name, outcome)


# ── building a queue ─────────────────────────────────────────────────────


def stem_for(episode, source="youtube", season=2) -> str:
    return f"Mr. Men - S{season:02d}E{episode:02d} - Mr. Number {episode}{TAIL}{source}"


_URLS = {
    "youtube": "https://www.youtube.com/watch?v={}",
    "iview": "https://iview.abc.net.au/video/{}",
    "abciview": "https://iview.abc.net.au/video/{}",
    "curiositystream": "https://curiositystream.com/video/{}",
}


def make_offer(episode=5, *, origin="cycle", source="youtube", video_id=None, url=None,
               tvdb=81189, season=2) -> Offer:
    video_id = video_id or f"vid{tvdb}s{season}e{episode}"
    return Offer(
        key=manualgrab.key_for(tvdb, season, episode), tvdb_id=tvdb, season=season,
        episode=episode, series_title="Mr. Men", episode_title=f"Mr. Number {episode}",
        stem=stem_for(episode, source, season), source=source,
        source_type=None if origin == "manual" else source,
        video_id=video_id, url=url or _URLS[source].format(video_id),
        ytdl={}, origin=origin)


def qcfg(tmp_path, *, limit=5, max_hours=24.0, enabled=True, providers=None, **over):
    cfg = make_cfg(tmp_path, queue=QueueSpec(enabled=enabled, limit=limit, max_hours=max_hours),
                   providers=providers or {}, **over)
    cfg.staging_dir.mkdir(parents=True, exist_ok=True)
    return cfg


def no_gap(*names, **extra):
    return {name: ProviderSpec(gap_minutes=0, **extra) for name in names}


def open_pump(cfg, clock, spawn, *, disk=10 ** 12, dry_run_arg=None) -> Pump:
    return Pump.open(cfg, config_path=cfg.staging_dir.parent / "config.yml", verbose=False,
                     dry_run_arg=dry_run_arg, spawn=spawn, now=clock.wall, mono=clock.mono,
                     disk_free=disk if callable(disk) else (lambda path: disk))


def seed(cfg, entries: dict, **top) -> None:
    """Write the queue file as a previous process left it."""
    cfg.downloads_file.parent.mkdir(parents=True, exist_ok=True)
    cfg.downloads_file.write_text(json.dumps({"version": 1, "entries": entries, **top}),
                                  encoding="utf-8")


def on_disk(cfg) -> dict:
    return json.loads(cfg.downloads_file.read_text(encoding="utf-8"))


def iso(when) -> str:
    return when.isoformat(timespec="seconds")


@pytest.fixture
def clock():
    return FakeClock()


@pytest.fixture
def spawn():
    return FakeSpawn()


@pytest.fixture
def store_fails(monkeypatch):
    """Make the queue file's os.replace fail with ENOSPC, test_runrequest's
    way; every other replace (the ledger, the manual file) still works.
    Call it to switch the failure on, and .off() to switch it back."""
    real = os.replace
    state = {"on": False}

    def replace(src, dst, *a, **k):
        if state["on"] and str(dst).endswith(".downloads.json"):
            raise OSError(28, "No space left on device")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(downloads.os, "replace", replace)

    class Switch:
        def __call__(self):
            state["on"] = True

        def off(self):
            state["on"] = False

    return Switch()


def test_a_pump_is_a_queue_a_runner_can_be_handed(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    assert isinstance(open_pump(cfg, clock, spawn), downloads.Queue)
    assert cfg.downloads_file.exists(), "open stores once"


# ── P1: nothing starts that isn't stored first ───────────────────────────


def test_p1_while_the_store_fails_nothing_spawns_but_the_cap_still_bites(tmp_path, clock, spawn,
                                                                          store_fails):
    """Write-ahead: a start that isn't stored can't be recovered after a
    crash, so none happens. The very first tick after the volume fills is
    the one that matters for the T3 store itself; the rest are the start
    step's own hold. And the cap is enforced from memory, never tied to the
    store: an unwritable /config must not be what keeps a download alive."""
    cfg = qcfg(tmp_path, max_hours=1)
    pump = open_pump(cfg, clock, spawn)
    for n in (5, 6, 7):
        assert pump.offer(cfg, make_offer(n)).kind == downloads.QUEUED
    pump.tick(cfg)
    assert len(spawn.procs) == 1

    store_fails()
    clock.advance(30 * 60)       # past the gap: the next start is due
    pump.tick(cfg)
    assert len(spawn.procs) == 1, "the T3 store failed, so nothing may spawn"
    clock.advance(30 * 60)       # and the one-hour cap passes mid-streak
    pump.tick(cfg)
    assert len(spawn.procs) == 1
    assert spawn.procs[0].signals == [SIGTERM]
    for _ in range(18):
        clock.advance(HOUR)
        pump.tick(cfg)
    assert len(spawn.procs) == 1
    assert all(e.state == "waiting" for e in pump.snap.entries.values())

    store_fails.off()
    pump.tick(cfg)
    assert len(spawn.procs) == 2, "once it can store again, it starts again"


def test_p1_the_start_step_holds_while_the_store_is_failing(tmp_path, clock, spawn, store_fails):
    """The step is skipped outright, T4 included: an entry already over its
    cap isn't killed while the store that would record the kill is failing."""
    cfg = qcfg(tmp_path, max_hours=1)
    seed(cfg, {"81189:2:5": raw_entry(started_at=iso(NOW - dt.timedelta(minutes=30)),
                                      interrupted=1)}, last_start={"youtube": iso(NOW)})
    pump = open_pump(cfg, clock, spawn)
    store_fails()
    assert pump.offer(cfg, make_offer(6)).kind == downloads.UNSAVED, "the streak begins"
    clock.advance(HOUR)
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].kills == 0
    store_fails.off()
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].kills == 1


# ── P2-P6: admission ─────────────────────────────────────────────────────


def test_p2_unfinished_counts_waiting_and_running_but_not_a_child_saying_importing(
        tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, limit=3, providers=no_gap("youtube"))
    pump = open_pump(cfg, clock, spawn)
    for n in (5, 6, 7):
        pump.offer(cfg, make_offer(n))
    pump.tick(cfg)
    assert len(spawn.procs) == 3
    assert pump.offer(cfg, make_offer(8)).kind == downloads.FULL

    # read-only, no tick in between: the report alone frees the place
    child_says(pump, spawn.procs[0], "importing", final_name=stem_for(5) + ".mkv")
    assert pump.offer(cfg, make_offer(8)).kind == downloads.QUEUED


@pytest.mark.parametrize("already, verdict", [(4, downloads.QUEUED), (5, downloads.FULL)])
def test_p3_the_limit_is_reached_at_the_limit(tmp_path, clock, spawn, already, verdict):
    cfg = qcfg(tmp_path, limit=5)
    pump = open_pump(cfg, clock, spawn)
    for n in range(already):
        assert pump.offer(cfg, make_offer(10 + n)).kind == downloads.QUEUED
    answer = pump.offer(cfg, make_offer(30))
    assert answer.kind == verdict
    assert answer.limit == 5 and answer.waiting == (already + (verdict == downloads.QUEUED))


def test_p4_a_manual_grab_is_admitted_over_the_limit_and_run_now_is_not(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, limit=1)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    assert pump.offer(cfg, make_offer(6, origin="run-now")).kind == downloads.FULL
    assert pump.offer(cfg, make_offer(7, origin="manual")).kind == downloads.QUEUED


def test_p5_what_an_offer_does_to_an_episode_already_in_the_queue(tmp_path, clock, spawn):
    """A scan never replaces anything. A person does, but only a waiting
    entry, and the kills of the old video only follow the same video."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    first = pump.offer(cfg, make_offer(5)).entry
    first.kills = 1
    first.interrupted = 2

    held = pump.offer(cfg, make_offer(5, video_id="another1"))
    assert held.kind == downloads.HELD and pump.snap.entries[first.key] is first

    same = pump.offer(cfg, make_offer(5, origin="manual", video_id=first.video_id))
    assert same.kind == downloads.QUEUED
    assert same.entry.id != first.id and same.entry.origin == "manual"
    assert (same.entry.kills, same.entry.interrupted) == (1, 2), "the same video keeps its kills"

    other = pump.offer(cfg, make_offer(5, origin="manual", video_id="another2"))
    assert other.kind == downloads.QUEUED
    assert (other.entry.kills, other.entry.interrupted) == (0, 0), "a new video owes nothing"

    pump.tick(cfg)
    assert spawn.keys() == [first.key]
    assert pump.offer(cfg, make_offer(5, origin="manual", video_id="another3")).kind == downloads.HELD
    assert pump.snap.entries[first.key].video_id == "another2"


def test_p5_the_offer_is_refused_as_unusable_when_its_release_name_is_too_long(tmp_path, clock,
                                                                               spawn):
    """The known correction to §D.3: naming.release_name has no limit, so a
    Runner-built offer can carry a name over STEM_BYTES, and it's refused."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    offer = make_offer(5)
    offer.stem = "M" * 250 + TAIL + "youtube"
    assert pump.offer(cfg, offer).kind == downloads.UNUSABLE
    assert pump.snap.entries == {}


def test_p6_an_offer_whose_store_fails_is_taken_back(tmp_path, clock, spawn, store_fails):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    kept = pump.offer(cfg, make_offer(6)).entry
    store_fails()
    assert pump.offer(cfg, make_offer(5)).kind == downloads.UNSAVED
    assert "81189:2:5" not in pump.snap.entries
    assert pump.offer(cfg, make_offer(6, origin="manual", video_id="x1")).kind == downloads.UNSAVED
    assert pump.snap.entries[kept.key] is kept, "a failed replacement leaves the old entry"


# ── P7-P16: pacing ───────────────────────────────────────────────────────


def test_p7_start_order_is_manual_then_run_now_then_cycle_then_age(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, limit=10, providers=no_gap("youtube"))
    pump = open_pump(cfg, clock, spawn)
    for n, origin in ((5, "cycle"), (6, "cycle"), (7, "run-now"), (8, "manual"), (9, "cycle")):
        pump.offer(cfg, make_offer(n, origin=origin))
        clock.advance(1)
    pump.promote("81189:2:9", "run-now")
    assert pump.snap.entries["81189:2:9"].origin == "run-now"
    assert on_disk(cfg)["entries"]["81189:2:9"]["origin"] == "run-now", "promote is stored"
    pump.promote("81189:2:5", "manual")
    assert pump.snap.entries["81189:2:5"].origin == "cycle", "only cycle to run-now"

    pump.tick(cfg)

    assert spawn.keys() == ["81189:2:8", "81189:2:7", "81189:2:9", "81189:2:5", "81189:2:6"]


def test_p8_the_gap_is_start_to_start_and_inclusive(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.offer(cfg, make_offer(6))
    pump.tick(cfg)
    assert len(spawn.procs) == 1

    clock.advance(10 * 60 - 1)
    pump.tick(cfg)
    assert len(spawn.procs) == 1
    clock.advance(1)
    pump.tick(cfg)
    assert len(spawn.procs) == 2, "exactly the gap later, with the first still running"
    assert spawn.procs[0].code is None


def test_p9_providers_are_paced_apart(tmp_path, clock, spawn):
    """A youtube entry held by its gap, and older than the iview one, doesn't
    hold the iview one."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.offer(cfg, make_offer(6))
    pump.tick(cfg)
    clock.advance(60)
    pump.offer(cfg, make_offer(7, source="iview"))
    pump.tick(cfg)
    assert spawn.keys() == ["81189:2:5", "81189:2:7"]


def test_p9_each_provider_is_measured_from_its_own_last_start(tmp_path, clock, spawn):
    """iview's five minutes run from iview's start, not from youtube's more
    recent one."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5, source="iview"))
    pump.offer(cfg, make_offer(6, source="iview"))
    pump.tick(cfg)
    clock.advance(4 * 60)
    pump.offer(cfg, make_offer(7))
    pump.tick(cfg)
    assert spawn.keys() == ["81189:2:5", "81189:2:7"]
    clock.advance(60)
    pump.tick(cfg)
    assert spawn.keys() == ["81189:2:5", "81189:2:7", "81189:2:6"]


def test_p10_one_start_per_provider_per_tick_unless_the_gap_is_zero(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    for n in (5, 6, 7):
        pump.offer(cfg, make_offer(n))
    pump.tick(cfg)
    assert len(spawn.procs) == 1

    cfg0 = qcfg(tmp_path / "zero", providers=no_gap("youtube", max_concurrent=2))
    spawn0 = FakeSpawn()
    pump0 = open_pump(cfg0, clock, spawn0)
    for n in (5, 6, 7):
        pump0.offer(cfg0, make_offer(n))
    pump0.tick(cfg0)
    assert len(spawn0.procs) == 2, "several at once, up to max_concurrent"


def test_p11_curiositystream_runs_one_at_a_time_unless_told_otherwise(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5, source="curiositystream"))
    pump.offer(cfg, make_offer(6, source="curiositystream"))
    pump.tick(cfg)
    clock.advance(31 * 60)
    pump.tick(cfg)
    assert len(spawn.procs) == 1, "the built-in max_concurrent of 1"

    # importing doesn't count: the first is only moving a file now
    child_says(pump, spawn.procs[0], "importing", final_name=stem_for(5, "curiositystream") + ".mp4")
    pump.tick(cfg)
    assert len(spawn.procs) == 2


def test_p11_max_concurrent_two_allows_two(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, providers={"curiositystream": ProviderSpec(max_concurrent=2)})
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5, source="curiositystream"))
    pump.offer(cfg, make_offer(6, source="curiositystream"))
    pump.tick(cfg)
    clock.advance(30 * 60)
    pump.tick(cfg)
    assert len(spawn.procs) == 2


def test_p12_a_provider_switched_off_holds_scheduled_entries_not_manual_ones(tmp_path, clock,
                                                                              spawn):
    cfg = qcfg(tmp_path, providers={"youtube": ProviderSpec(max_per_run=0, gap_minutes=0)})
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.offer(cfg, make_offer(6, origin="run-now"))
    pump.tick(cfg)
    assert spawn.procs == []
    pump.offer(cfg, make_offer(7, origin="manual"))
    pump.tick(cfg)
    assert spawn.keys() == ["81189:2:7"]


def test_p12_a_manual_grab_still_waits_for_its_providers_gap(tmp_path, clock, spawn):
    """What a manual grab is exempt from is the limit and the off switch,
    because a person asked. The gap is about the provider, and the provider
    can't tell a person's request from a scan's: a manual youtube grab a
    minute after a youtube start waits like any other, measured on this
    process's clock here and on the stored stamp after a restart."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    pump.offer(cfg, make_offer(6, origin="manual"))
    clock.advance(60)
    pump.tick(cfg)
    assert spawn.keys() == ["81189:2:5"]

    cfg2 = qcfg(tmp_path / "restarted")
    seed(cfg2, {}, last_start={"youtube": iso(NOW)})
    spawn2 = FakeSpawn()
    pump2 = open_pump(cfg2, clock, spawn2)
    pump2.offer(cfg2, make_offer(6, origin="manual"))
    pump2.tick(cfg2)
    assert spawn2.procs == []


def test_p12_a_manual_grab_waits_for_max_concurrent(tmp_path, clock, spawn):
    """curiositystream allows one download at a time, and a manual grab is
    one more of them to the provider."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5, source="curiositystream"))
    pump.tick(cfg)
    pump.offer(cfg, make_offer(6, source="curiositystream", origin="manual"))
    clock.advance(31 * 60)
    pump.tick(cfg)
    assert spawn.keys() == ["81189:2:5"]


def test_p13_one_temp_stem_never_runs_twice_at_once(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, providers=no_gap("youtube"))
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5, video_id="shared"))
    pump.offer(cfg, make_offer(6, video_id="shared"))
    pump.tick(cfg)
    assert spawn.keys() == ["81189:2:5"], "not two in one pass"
    pump.offer(cfg, make_offer(7, video_id="shared", origin="manual"))
    pump.tick(cfg)
    assert len(spawn.procs) == 1, "nor beside one already running"

    child_says(pump, spawn.procs[0], "finished", outcome=("imported", "done"))
    spawn.procs[0].exit(0)
    pump.tick(cfg)
    assert spawn.keys() == ["81189:2:5", "81189:2:7"]


def test_p14_a_new_pump_honours_the_stored_last_start(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.offer(cfg, make_offer(6))
    pump.tick(cfg)
    assert on_disk(cfg)["last_start"] == {"youtube": iso(NOW)}

    clock.advance(5 * 60)
    spawn2 = FakeSpawn()
    again = open_pump(cfg, clock, spawn2)
    again.tick(cfg)
    assert spawn2.procs == [], "the gap spans the restart"
    clock.advance(5 * 60)
    again.tick(cfg)
    assert spawn2.keys() == ["81189:2:5"], "resumed first: the older one, interrupted"


def test_p15_a_wall_clock_jump_neither_shortens_nor_stretches_a_gap(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    for n in (5, 6, 7):
        pump.offer(cfg, make_offer(n))
    pump.tick(cfg)
    clock.jump_wall(HOUR)
    pump.tick(cfg)
    assert len(spawn.procs) == 1
    clock.advance(10 * 60)
    pump.tick(cfg)
    assert len(spawn.procs) == 2
    clock.jump_wall(-3 * HOUR)
    clock.advance(10 * 60)
    pump.tick(cfg)
    assert len(spawn.procs) == 3


def test_p16_exit_21_gives_the_gap_back(tmp_path, clock, spawn):
    """Nothing was asked of the provider, so the next entry may start in the
    very tick that reaps it."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.offer(cfg, make_offer(6))
    pump.tick(cfg)
    spawn.procs[0].exit(21)
    pump.tick(cfg)
    assert spawn.keys() == ["81189:2:5", "81189:2:6"]
    assert "81189:2:5" not in pump.snap.entries
    assert pump.snap.recent[-1].state == "refused"


def test_p16_exit_21_leaves_a_later_start_alone(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    for n in (5, 6, 7):
        pump.offer(cfg, make_offer(n))
    pump.tick(cfg)
    clock.advance(10 * 60)
    pump.tick(cfg)
    spawn.procs[0].exit(21)
    pump.tick(cfg)
    assert len(spawn.procs) == 2, "the 2nd start's gap still stands"
    assert pump.snap.last_start["youtube"] == NOW + dt.timedelta(minutes=10)


def test_p16_exit_22_waits_five_minutes_and_gives_the_gap_back(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    spawn.procs[0].exit(22)
    pump.tick(cfg)
    entry = pump.snap.entries["81189:2:5"]
    assert entry.state == "waiting" and entry.token is None
    assert entry.not_before == NOW + dt.timedelta(minutes=5)
    assert entry.started_at is None, "nothing was downloaded, so the cap hasn't started"
    assert "youtube" not in pump.snap.last_start

    clock.advance(299)
    pump.tick(cfg)
    assert len(spawn.procs) == 1, "no tight loop"
    clock.advance(1)
    pump.tick(cfg)
    assert len(spawn.procs) == 2


# ── P17-P19: the cap ─────────────────────────────────────────────────────


def test_p17_the_cap_counts_from_the_start_not_the_enqueue(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    clock.advance(5 * HOUR)          # waiting doesn't count
    pump.tick(cfg)
    proc = spawn.procs[0]

    clock.advance(24 * HOUR - 1)
    pump.tick(cfg)
    assert proc.signals == []
    clock.advance(1)
    pump.tick(cfg)
    assert proc.signals == [SIGTERM]


def test_p17_a_wall_clock_jump_doesnt_reach_the_cap(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    clock.jump_wall(25 * HOUR)
    pump.tick(cfg)
    assert spawn.procs[0].signals == []


def test_p18_the_cap_is_read_live(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    proc = spawn.procs[0]
    clock.advance(23 * HOUR)
    pump.tick(cfg)
    cfg.queue.max_hours = 48
    clock.advance(2 * HOUR)
    pump.tick(cfg)
    assert proc.signals == [], "raised before it was reached: spared"
    cfg.queue.max_hours = 12
    pump.tick(cfg)
    assert proc.signals == [SIGTERM], "lowered: stopped at the next tick"


def test_p17_a_resumed_download_keeps_the_time_it_already_used(tmp_path, clock, spawn):
    """A restart keeps started_at, and the resumed child's cap counts from
    it: 20 h before the restart and 4 h after is the whole 24 h. A resume
    that restarted the clock would give a download that trickles a fresh
    day after every restart and every yt-dlp update, and it would never be
    capped at all."""
    cfg = qcfg(tmp_path)
    seed(cfg, {"81189:2:5": raw_entry(state="running", token="0123456789abcdef",
                                      started_at=iso(NOW - dt.timedelta(hours=20)))})
    pump = open_pump(cfg, clock, spawn)
    pump.tick(cfg)
    assert len(spawn.procs) == 1
    assert pump.snap.entries["81189:2:5"].started_at == NOW - dt.timedelta(hours=20)
    clock.advance(4 * HOUR - 1)
    pump.tick(cfg)
    assert spawn.procs[0].signals == []
    clock.advance(1)
    pump.tick(cfg)
    assert spawn.procs[0].signals == [SIGTERM]


def test_p17_a_manual_grab_is_capped_like_any_other(tmp_path, clock, spawn):
    """A manual grab is exempt from the limit and the off switch, because a
    person asked for it. Not from the cap: a person waiting on a download
    that trickles for a day is exactly who the cap is for."""
    cfg = qcfg(tmp_path, max_hours=1)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5, origin="manual"))
    pump.tick(cfg)
    clock.advance(HOUR)
    pump.tick(cfg)
    assert spawn.procs[0].signals == [SIGTERM]


def test_p19_term_then_kill_after_the_grace_then_sweep_then_reap(tmp_path, clock):
    spawn = FakeSpawn(on_term=None)
    cfg = qcfg(tmp_path, max_hours=1)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    proc = spawn.procs[0]
    clock.advance(HOUR)
    pump.tick(cfg)
    assert proc.signals == [SIGTERM]
    clock.advance(9)
    pump.tick(cfg)
    assert proc.signals == [SIGTERM]
    clock.advance(1)
    pump.tick(cfg)
    assert proc.signals == [SIGTERM, SIGKILL]

    pump.tick(cfg)
    assert spawn.journal == [("signal", proc.pid, SIGTERM), ("signal", proc.pid, SIGKILL),
                             ("signal", proc.pid, SIGKILL), ("reap", proc.pid)]
    for _ in range(3):
        clock.advance(60)
        pump.tick(cfg)
    assert [j for j in spawn.journal if j[1] == proc.pid][-1] == ("reap", proc.pid), \
        "never a signal after the reap"
    assert pump.snap.entries["81189:2:5"].kills == 1


def test_a_child_that_finishes_on_its_own_is_swept_before_it_is_reaped(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    proc = spawn.procs[0]
    child_says(pump, proc, "finished", outcome=("imported", "done"))
    proc.exit(0)
    pump.tick(cfg)
    assert spawn.journal == [("signal", proc.pid, SIGKILL), ("reap", proc.pid)]
    assert pump.live() == 0


# ── P20-P27: kills, and everything that isn't one ────────────────────────


DEBRIS = [".tvg-youtube-abc", ".tvg-youtube-abc.part", ".tvg-youtube-abc.part-Frag3",
          ".tvg-youtube-abc.f137.mp4", ".tvg-youtube-abc.temp.mkv", ".tvg-youtube-abc.ytdl"]
KEEP = [".tvg-youtube-abcd.part", ".tvg-youtube-ab.part", stem_for(5) + ".mkv", "notes.txt"]


def seed_over_cap(cfg, entries: dict, **top) -> None:
    """seed(), with youtube's last start just now, so the retry a first kill
    leaves behind can't start in the same tick and hide what the kill did."""
    seed(cfg, entries, last_start={"youtube": iso(NOW)}, **top)


def over_cap_entry(**over) -> dict:
    """A waiting entry for video abc that came back from a restart two days
    into a 24 h cap: T4 kills it at the first tick."""
    return raw_entry(**{"video_id": "abc", "url": "https://www.youtube.com/watch?v=abc",
                        "stem": stem_for(5), "episode": 5,
                        "started_at": iso(NOW - dt.timedelta(hours=48)), "interrupted": 1,
                        **over})


def test_p20_a_kill_deletes_its_own_temp_files_by_exact_name(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    for name in DEBRIS + KEEP:
        (cfg.staging_dir / name).write_bytes(b"x")
    seed_over_cap(cfg, {"81189:2:5": over_cap_entry()})
    pump = open_pump(cfg, clock, spawn)
    pump.tick(cfg)
    assert sorted(p.name for p in cfg.staging_dir.iterdir()) == sorted(KEEP)


def test_p20_nothing_is_deleted_when_another_entry_shares_the_temp_stem(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    for name in DEBRIS:
        (cfg.staging_dir / name).write_bytes(b"x")
    sibling = raw_entry(id="bbbbbbbbbbbbbbbb", episode=6, video_id="abc", stem=stem_for(6),
                        url="https://www.youtube.com/watch?v=abc")
    seed_over_cap(cfg, {"81189:2:5": over_cap_entry(), "81189:2:6": sibling})
    pump = open_pump(cfg, clock, spawn)
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].kills == 1, "precondition: it was killed"
    assert sorted(p.name for p in cfg.staging_dir.iterdir()) == sorted(DEBRIS)


def test_p20_a_symlink_in_the_debris_goes_and_its_target_stays(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    outside = tmp_path / "precious.mkv"
    outside.write_bytes(b"not ours")
    link = cfg.staging_dir / ".tvg-youtube-abc.part"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("this box can't make symlinks")
    seed_over_cap(cfg, {"81189:2:5": over_cap_entry()})
    pump = open_pump(cfg, clock, spawn)
    pump.tick(cfg)
    assert not os.path.lexists(link)
    assert outside.read_bytes() == b"not ours"


def test_p21_the_first_kill_is_a_fresh_retry(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    (cfg.staging_dir / ".tvg-youtube-abc.part").write_bytes(b"x")
    seed_over_cap(cfg, {"81189:2:5": over_cap_entry()})
    pump = open_pump(cfg, clock, spawn)
    pump.tick(cfg)
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.state, entry.kills, entry.started_at, entry.token) == ("waiting", 1, None, None)
    assert not (cfg.staging_dir / ".tvg-youtube-abc.part").exists()
    assert pump.snap.recent[-1].state == "killed"
    assert "trying once more" in pump.snap.recent[-1].detail
    assert on_disk(cfg)["entries"]["81189:2:5"]["kills"] == 1


def test_p21_a_reaped_cap_kill_is_the_same_first_kill(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, max_hours=1)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    clock.advance(HOUR)
    pump.tick(cfg)          # TERM, and the fake dies of it
    pump.tick(cfg)          # reaped: a kill, and the gap has long passed, so the retry starts
    entry = pump.snap.entries["81189:2:5"]
    assert entry.kills == 1 and len(spawn.procs) == 2
    assert entry.started_at == clock.wall(), "the retry's cap counts from its own start"
    assert pump.snap.recent[-1].state == "killed"
    clock.advance(HOUR - 1)
    pump.tick(cfg)
    assert spawn.procs[1].signals == []


def test_p21_a_first_kill_clears_not_before(tmp_path, clock, spawn):
    """An exit 22 leaves not_before behind, and the retry that then runs over
    its cap mustn't carry it: priority sorts on not_before before
    enqueued_at, so a stale one would put the fresh retry in the wrong place
    in the queue."""
    cfg = qcfg(tmp_path, max_hours=1)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    spawn.procs[0].exit(22)
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].not_before is not None
    clock.advance(300)
    pump.tick(cfg)
    assert len(spawn.procs) == 2
    clock.advance(HOUR)
    pump.tick(cfg)                  # TERM for the cap; the fake dies of it
    pump.tick(cfg)                  # reaped: the first kill
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.kills, entry.not_before) == (1, None)


@pytest.mark.parametrize("how", ["restart", "drain"])
def test_p21_a_kill_is_remembered_through_an_interruption(tmp_path, clock, spawn, how):
    """Killed once, retried, then stopped by a restart or a yt-dlp update's
    drain, then killed again: that's two kills, and the video is skipped.
    An interruption that forgot the first would give every video caught by
    the daily update a third try, and a fourth, for ever."""
    cfg = qcfg(tmp_path)
    if how == "restart":
        seed(cfg, {"81189:2:5": raw_entry(state="running", token="0123456789abcdef", kills=1,
                                          started_at=iso(NOW - dt.timedelta(hours=1)))})
        pump = open_pump(cfg, clock, spawn)
    else:
        pump = open_pump(cfg, clock, spawn)
        pump.offer(cfg, make_offer(5)).entry.kills = 1
        pump.tick(cfg)
        pump.stop_all("drain", sleep=lambda s: None)
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.state, entry.interrupted, entry.kills) == ("waiting", 1, 1)
    assert on_disk(cfg)["entries"]["81189:2:5"]["kills"] == 1


def test_p22_the_second_kill_skips_the_video_for_probe_retry_days(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, probe_retry_days=3)
    seed_over_cap(cfg, {"81189:2:5": over_cap_entry(kills=1)})
    pump = open_pump(cfg, clock, spawn)
    pump.tick(cfg)
    assert "81189:2:5" not in pump.snap.entries
    record = pump.snap.dead["youtube:abc"]
    assert record.until == NOW + dt.timedelta(days=3) and record.reason == "killed"
    assert "twice" in pump.snap.recent[-1].detail
    assert on_disk(cfg)["dead"]["youtube:abc"]["reason"] == "killed"


def _to_a_different_local_day(clock) -> None:
    """Moves the wall clock to a minute either side of midnight UTC, whichever
    has a different local date under this box's offset. With no offset the
    two dates can't differ, and there's nothing to tell apart."""
    offset = dt.datetime.now().astimezone().utcoffset()
    if not offset:
        pytest.skip("this box keeps UTC, where the local day and the UTC day are the same")
    clock.jump_wall((11 * 60 + 59) * 60 if offset > dt.timedelta(0) else (12 * 60 + 1) * 60)
    assert clock.wall().astimezone().date() != clock.wall().date(), "the case this is here for"


def test_p22_the_skip_date_a_second_kill_gives_is_the_operators_local_day(tmp_path, clock, spawn):
    """The pump's words go into `recent`, the log and a manual grab's outcome,
    beside the Runner's `killed` row and the page's Skipped videos, which
    both say the local day. Formatted in UTC, the pump's was a day early
    for a kill between local midnight and the offset."""
    _to_a_different_local_day(clock)
    cfg = qcfg(tmp_path, probe_retry_days=3)
    seed_over_cap(cfg, {"81189:2:5": over_cap_entry(kills=1)})
    pump = open_pump(cfg, clock, spawn)
    pump.tick(cfg)
    until = pump.snap.dead["youtube:abc"].until
    assert pump.snap.recent[-1].detail.endswith(until.astimezone().strftime("skipped until %a %d %b"))


def test_p35_the_skip_date_a_cancel_gives_is_the_operators_local_day(tmp_path, clock, spawn):
    _to_a_different_local_day(clock)
    cfg = qcfg(tmp_path, probe_retry_days=4)
    pump = open_pump(cfg, clock, spawn, dry_run_arg=True)
    scheduled = pump.offer(cfg, make_offer(5)).entry
    assert downloads.ask(pump.asks_file, "cancel", scheduled.id, now=clock.wall())
    pump.tick(cfg)
    until = pump.snap.dead[scheduled.dead_key].until
    assert pump.snap.recent[-1].detail == ("cancelled by hand; this video is skipped until "
                                           + until.astimezone().strftime("%a %d %b"))


def test_p22_a_manual_iview_grab_killed_twice_is_keyed_by_provider_and_told(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    manual = over_cap_entry(kills=1, origin="manual", source_type=None, source="abciview",
                            video_id="ZW1234A001S00", stem=stem_for(5, "abciview"),
                            url="https://iview.abc.net.au/video/ZW1234A001S00")
    seed_over_cap(cfg, {"81189:2:5": manual})
    pump = open_pump(cfg, clock, spawn)
    pump.tick(cfg)
    assert list(pump.snap.dead) == ["iview:ZW1234A001S00"]
    outcomes = json.loads(cfg.manual_file.read_text(encoding="utf-8"))["outcomes"]
    assert [o["state"] for o in outcomes] == ["killed"]
    assert outcomes[0]["release"] == stem_for(5, "abciview")


def test_p23_the_childs_own_backstop_is_a_kill_and_an_early_sigkill_is_not(tmp_path, clock, spawn):
    """The loop was wedged and never TERMed it; the child killed itself at cap
    + 15 min. Nothing this pump sent, and it's still a kill. A -9 before the
    cap is the OOM killer's, an ordinary failure."""
    cfg = qcfg(tmp_path, providers=no_gap("youtube"))
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.offer(cfg, make_offer(6))
    pump.tick(cfg)
    late, early = spawn.procs          # 81189:2:5, then 81189:2:6
    early.exit(-9)
    pump.tick(cfg)
    assert "81189:2:6" not in pump.snap.entries
    assert pump.snap.recent[-1].state == "failed"
    assert "signal 9 — out of memory?" in pump.snap.recent[-1].detail

    clock.advance(24 * HOUR + 15 * 60)
    late.exit(-9)
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].kills == 1
    assert pump.snap.recent[-1].state == "killed"


def test_p23_the_backstop_is_judged_on_the_monotonic_clock(tmp_path, clock, spawn):
    """The child's backstop fired at cap + 15 min by its own count, and the
    wall clock was stepped back two hours in the meantime. Measured on the
    wall, the -9 would land before the cap and pass for the OOM killer."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    clock.advance(24 * HOUR + 15 * 60)
    clock.jump_wall(-2 * HOUR)
    spawn.procs[0].exit(-9)
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].kills == 1
    assert pump.snap.recent[-1].state == "killed"


def test_p24_a_report_saying_importing_beats_the_kill(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, max_hours=1)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    clock.advance(HOUR)
    pump.tick(cfg)
    assert spawn.procs[0].signals == [SIGTERM]
    final = cfg.staging_dir / (stem_for(5) + ".mkv")
    final.write_bytes(b"video")
    child_says(pump, spawn.procs[0], "importing", final_name=final.name)
    pump.tick(cfg)
    assert "81189:2:5" not in pump.snap.entries
    assert pump.snap.recent[-1].state == "grabbed"
    assert pump.snap.dead == {}
    ledger = json.loads((cfg.status_cache.with_name(".staging-ledger.json")).read_text("utf-8"))
    assert ledger == {final.name: "youtube:vid81189s2e5"}


def test_p24_a_new_file_in_staging_beats_the_kill(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, max_hours=1)
    stale = cfg.staging_dir / (stem_for(5) + ".mkv")
    stale.write_bytes(b"an earlier wrong match")
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    clock.advance(HOUR)
    pump.tick(cfg)
    stale.unlink()                      # download() replaces the file: a new inode
    fresh = cfg.staging_dir / (stem_for(5) + ".mkv.new")
    fresh.write_bytes(b"the right one")
    os.replace(fresh, stale)
    pump.tick(cfg)
    assert pump.snap.recent[-1].state == "grabbed"
    assert pump.snap.recent[-1].detail == pump_mod.PENDING_DETAIL


def test_p24_a_file_where_there_was_none_at_spawn_beats_the_kill(tmp_path, clock, spawn):
    """The usual case: nothing under the release name when the child
    started (prior None), and a finished file there when it's reaped. It was
    killed a second after its rename, and the download still happened: the
    staging sweep has it, the ledger records it, and it's no kill. As a
    kill it would lose the ledger line, and a second one would skip the very
    video that downloaded."""
    cfg = qcfg(tmp_path, max_hours=1)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].prior is None
    clock.advance(HOUR)
    pump.tick(cfg)                      # TERM for the cap; the fake dies of it
    final = cfg.staging_dir / (stem_for(5) + ".mkv")
    final.write_bytes(b"renamed a second before")
    pump.tick(cfg)
    assert "81189:2:5" not in pump.snap.entries
    assert (pump.snap.recent[-1].state, pump.snap.recent[-1].detail) == \
        ("grabbed", pump_mod.PENDING_DETAIL)
    ledger = json.loads((cfg.status_cache.with_name(".staging-ledger.json")).read_text("utf-8"))
    assert ledger == {final.name: "youtube:vid81189s2e5"}


def test_p24_the_same_old_file_in_staging_is_still_a_kill(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, max_hours=1)
    stale = cfg.staging_dir / (stem_for(5) + ".mkv")
    stale.write_bytes(b"an earlier wrong match")
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    clock.advance(HOUR)
    pump.tick(cfg)
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].kills == 1
    assert pump.snap.recent[-1].state == "killed"
    assert stale.exists(), "a finished file is never debris"


def test_p25_exit_20_is_an_ordinary_failure(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5, video_id="abc"))
    pump.tick(cfg)
    (cfg.staging_dir / ".tvg-youtube-abc.part").write_bytes(b"half")
    spawn.procs[0].exit(20)
    pump.tick(cfg)
    assert "81189:2:5" not in pump.snap.entries
    assert pump.snap.dead == {}
    assert pump.snap.recent[-1].state == "failed"
    assert (cfg.staging_dir / ".tvg-youtube-abc.part").exists(), "a failure keeps its debris"
    assert pump.last_failure("81189:2:5") is not None


def test_p25_a_finished_report_saying_failed_is_the_failure_it_names(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    child_says(pump, spawn.procs[0], "finished", outcome=("failed", "HTTP Error 403"))
    spawn.procs[0].exit(20)
    pump.tick(cfg)
    assert (pump.snap.recent[-1].state, pump.snap.recent[-1].detail) == ("failed", "HTTP Error 403")


@pytest.mark.parametrize("rc, words", [(1, "ended (exit 1)"), (-11, "killed by signal 11")])
def test_p26_a_crash_before_the_cap_is_a_failure_that_says_how(tmp_path, clock, spawn, rc, words):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    spawn.procs[0].exit(rc)
    pump.tick(cfg)
    assert pump.snap.recent[-1].state == "failed"
    assert words in pump.snap.recent[-1].detail
    assert "out of memory" not in pump.snap.recent[-1].detail


def test_p27_an_interrupted_entry_over_its_cap_is_killed_without_a_spawn_once(tmp_path, clock,
                                                                              spawn):
    cfg = qcfg(tmp_path)
    seed_over_cap(cfg, {"81189:2:5": over_cap_entry()})
    pump = open_pump(cfg, clock, spawn)
    pump.tick(cfg)
    assert spawn.procs == []
    assert pump.snap.entries["81189:2:5"].kills == 1
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].kills == 1


def test_p27_the_retry_after_a_kill_owes_nothing_to_the_restarts_before_it(tmp_path, clock, spawn):
    """interrupted counts the restarts that stopped this attempt. The kill
    deletes that attempt's files and the retry starts from nothing, so a
    count carried over would have the Downloading row say "resumed after a
    restart" beside "second try", of a download that resumed nothing."""
    cfg = qcfg(tmp_path)
    seed_over_cap(cfg, {"81189:2:5": over_cap_entry()})
    pump = open_pump(cfg, clock, spawn)
    assert pump.snap.entries["81189:2:5"].interrupted == 1, "precondition: it was interrupted"
    pump.tick(cfg)
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.kills, entry.interrupted) == (1, 0)
    assert on_disk(cfg)["entries"]["81189:2:5"]["interrupted"] == 0


@pytest.mark.parametrize("used, kills", [(24 * HOUR, 1), (24 * HOUR - 1, 0)])
def test_p27_an_entry_exactly_at_its_cap_is_over_it(tmp_path, clock, spawn, used, kills):
    """T4's boundary is the running cap's: exactly max_hours used is the
    whole cap, whether it ran out while the child ran or while the box was
    off. A second short of it is not."""
    cfg = qcfg(tmp_path)
    seed_over_cap(cfg, {"81189:2:5": over_cap_entry(
        started_at=iso(NOW - dt.timedelta(seconds=used)))})
    pump = open_pump(cfg, clock, spawn)
    pump.tick(cfg)
    assert spawn.procs == []
    assert pump.snap.entries["81189:2:5"].kills == kills


def test_p27_replaying_a_kill_whose_store_was_lost_counts_it_once(tmp_path, clock, spawn,
                                                                  monkeypatch):
    """The kill's store fails (a crash would do the same): the file still
    holds the attempt over its cap. The next process applies T4 again, and
    the kill is counted from the file, once."""
    cfg = qcfg(tmp_path)
    seed_over_cap(cfg, {"81189:2:5": over_cap_entry()})
    pump = open_pump(cfg, clock, spawn)
    # break the store only after open's, so T4's is the one that fails
    calls = []
    with monkeypatch.context() as patched:
        patched.setattr(downloads, "store", lambda path, snap: (calls.append(path), False)[1])
        pump.tick(cfg)
    assert calls, "precondition: the kill's store was tried and failed"
    assert on_disk(cfg)["entries"]["81189:2:5"]["kills"] == 0

    again = open_pump(cfg, clock, spawn)
    again.tick(cfg)
    assert again.snap.entries["81189:2:5"].kills == 1
    assert on_disk(cfg)["entries"]["81189:2:5"]["kills"] == 1
    assert spawn.procs == []


# ── P28-P31: reconcile, and what a finished child leaves ─────────────────


def test_p28_reconcile_signals_nothing_and_resumes(tmp_path, clock, spawn, monkeypatch):
    calls = []
    monkeypatch.setattr(os, "kill", lambda *a: calls.append(("kill", a)), raising=False)
    monkeypatch.setattr(os, "killpg", lambda *a: calls.append(("killpg", a)), raising=False)
    cfg = qcfg(tmp_path)
    started = iso(NOW - dt.timedelta(hours=3))
    seed(cfg, {"81189:2:5": raw_entry(state="running", token="0123456789abcdef",
                                      started_at=started, interrupted=2, pid=1,
                                      prior=None)})
    pump = open_pump(cfg, clock, spawn)
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.state, entry.token, entry.interrupted) == ("waiting", None, 3)
    assert entry.started_at == NOW - dt.timedelta(hours=3)
    assert calls == [] and spawn.procs == []
    assert "pid" not in on_disk(cfg)["entries"]["81189:2:5"]


def test_p29_reconcile_finishes_a_finished_report_once(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    token = "0123456789abcdef"
    final = cfg.staging_dir / (stem_for(5, "abciview") + ".mkv")
    final.write_bytes(b"video")
    manual = raw_entry(state="running", token=token, started_at=iso(NOW), origin="manual",
                       source_type=None, source="abciview", video_id="ZW1234A001S00",
                       stem=stem_for(5, "abciview"),
                       url="https://iview.abc.net.au/video/ZW1234A001S00")
    seed(cfg, {"81189:2:5": manual})
    write_report(downloads.child_dir_for(cfg.downloads_file), token, "finished",
                 final_name=final.name, outcome=("pending", "Sonarr couldn't be reached"))
    pump = open_pump(cfg, clock, spawn)
    assert pump.snap.entries == {}
    assert pump.snap.recent[-1].state == "grabbed"
    assert not (pump.child_dir / f"{token}.json").exists(), "deleted after the store"
    ledger = json.loads(cfg.status_cache.with_name(".staging-ledger.json").read_text("utf-8"))
    assert ledger == {final.name: "abciview:ZW1234A001S00"}

    open_pump(cfg, clock, spawn)
    outcomes = json.loads(cfg.manual_file.read_text(encoding="utf-8"))["outcomes"]
    assert [o["state"] for o in outcomes] == ["grabbed"], "once, not once per open"


def test_p29_reconcile_hands_an_interrupted_import_to_the_sweep(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    token = "0123456789abcdef"
    seed(cfg, {"81189:2:5": raw_entry(state="importing", token=token, started_at=iso(NOW))})
    write_report(downloads.child_dir_for(cfg.downloads_file), token, "importing",
                 final_name=stem_for(5) + ".mkv")
    pump = open_pump(cfg, clock, spawn)
    assert pump.snap.entries == {}
    assert (pump.snap.recent[-1].state, pump.snap.recent[-1].detail) == \
        ("grabbed", pump_mod.RESTART_DETAIL)


def test_an_unknown_prior_leaves_only_the_report_as_evidence(tmp_path, clock, spawn):
    """A hand edit that dropped `prior`: a finished file under the release
    name proves nothing, because nobody knows whether it was there before
    the attempt started. The entry resumes rather than being called done."""
    cfg = qcfg(tmp_path)
    (cfg.staging_dir / (stem_for(5) + ".mkv")).write_bytes(b"whose?")
    raw = raw_entry(state="running", token="0123456789abcdef", started_at=iso(NOW),
                    stem=stem_for(5))
    del raw["prior"]
    seed(cfg, {"81189:2:5": raw})
    pump = open_pump(cfg, clock, spawn)
    assert pump.snap.entries["81189:2:5"].state == "waiting"
    assert pump.snap.recent == []


def test_a_report_saying_importing_needs_its_own_release_name(tmp_path, clock, spawn):
    """read_report only believes a final_name that's the entry's own stem
    plus a media suffix; anything else leaves the entry downloading, holding
    its place and under the download cap."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    child_says(pump, spawn.procs[0], "importing", final_name="../../etc/passwd.mkv")
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].state == "running"


class FakeNotifier:
    made: list = []

    def __init__(self, cfg):
        self.saws = []
        self.flushed = False
        FakeNotifier.made.append(self)

    def saw(self, filename, outcome, **kw):
        self.saws.append((filename, outcome.state, kw))

    def flush(self):
        self.flushed = True


@pytest.mark.parametrize("dry", [False, True])
def test_p30_a_stuck_import_is_recorded_and_notified_except_in_dry_run(tmp_path, clock, spawn,
                                                                        monkeypatch, dry):
    FakeNotifier.made = []
    monkeypatch.setattr(pump_mod, "Notifier", FakeNotifier)
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    final = cfg.staging_dir / (stem_for(5) + ".mkv")
    final.write_bytes(b"video")
    child_says(pump, spawn.procs[0], "finished", final_name=final.name,
               outcome=("stuck", "Sonarr says: not an upgrade"))
    spawn.procs[0].exit(0)
    cfg.dry_run = dry
    pump.tick(cfg)
    assert pump.snap.recent[-1].state == "unimported"
    assert pump.snap.recent[-1].detail == f"{final.name}: Sonarr says: not an upgrade"
    ledger = json.loads(cfg.status_cache.with_name(".staging-ledger.json").read_text("utf-8"))
    assert final.name in ledger
    if dry:
        assert not any(n.flushed for n in FakeNotifier.made)
    else:
        (notifier,) = FakeNotifier.made
        assert notifier.saws == [(final.name, "stuck", {"found_by": "import", "series": "Mr. Men",
                                                        "episode": "S02E05", "tvdb_id": 81189})]
        assert notifier.flushed


def test_p31_an_imported_download_leaves_no_report_and_no_ledger_line(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    token = spawn.procs[0].payload["token"]
    child_says(pump, spawn.procs[0], "finished", final_name=stem_for(5) + ".mkv",
               outcome=("imported", f"{stem_for(5)}.mkv -> sonarr"))
    spawn.procs[0].exit(0)
    pump.tick(cfg)
    assert pump.snap.recent[-1].state == "grabbed"
    assert list(pump.child_dir.iterdir()) == []
    assert not cfg.status_cache.with_name(".staging-ledger.json").exists()
    assert token not in cfg.downloads_file.read_text(encoding="utf-8")


def test_exit_0_with_no_report_is_downloaded_not_failed(tmp_path, clock, spawn):
    """The child couldn't write its report (/config full) but exit 0 says it
    downloaded and tried the import. The staging sweep can have it."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    spawn.procs[0].exit(0)
    pump.tick(cfg)
    assert pump.snap.recent[-1].state == "grabbed"


# ── P32-P33: starting a child ────────────────────────────────────────────


def test_p32_a_spawn_that_raises_leaves_the_entry_waiting(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    spawn.raises = OSError(11, "Resource temporarily unavailable")
    pump.tick(cfg)
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.state, entry.token, entry.started_at) == ("waiting", None, None)
    assert pump.live() == 0
    assert pump.snap.last_start["youtube"] == NOW, "the gap is kept: no retry at once"
    assert on_disk(cfg)["entries"]["81189:2:5"]["state"] == "waiting"
    spawn.raises = None
    pump.tick(cfg)
    assert spawn.procs == []
    clock.advance(10 * 60)
    pump.tick(cfg)
    assert len(spawn.procs) == 1


def test_p32_a_child_that_dies_before_its_payload_is_killed_and_reaped(tmp_path, clock):
    spawn = FakeSpawn(send_raises=BrokenPipeError(32, "Broken pipe"))
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    (proc,) = spawn.procs
    assert spawn.journal == [("signal", proc.pid, SIGKILL), ("reap", proc.pid)]
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.state, entry.token) == ("waiting", None)
    assert pump.live() == 0


def test_p32_off_posix_the_real_spawn_refuses(monkeypatch):
    monkeypatch.delattr(os, "killpg", raising=False)
    with pytest.raises(NotImplementedError):
        pump_mod.spawn_child([sys.executable, "-c", "pass"])


def test_p33_no_login_url_or_id_reaches_argv_and_no_login_the_payload(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn, dry_run_arg=False)
    entry = pump.offer(cfg, make_offer(5, source="curiositystream")).entry
    entry.ytdl["password"] = "hunter2"
    entry.ytdl_opts = {"password": "hunter2", "username": "me@example.com"}
    pump.tick(cfg)
    (argv,) = spawn.argvs
    assert argv[:3] == [sys.executable, "-m", "reefarr"]
    assert argv[-1] == "fetch-one" and argv[3:5] == ["-c", str(cfg.staging_dir.parent / "config.yml")]
    text = " ".join(argv)
    for secret in ("hunter2", "me@example.com", entry.url, entry.video_id, entry.token):
        assert secret not in text
    payload = spawn.procs[0].sent[0].decode("utf-8")
    assert "hunter2" not in payload and "me@example.com" not in payload
    assert spawn.procs[0].payload["token"] == entry.token


def test_a_childs_payload_protects_every_other_active_entry(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5, video_id="first"))
    pump.offer(cfg, make_offer(6, video_id="second"))
    pump.tick(cfg)
    assert spawn.procs[0].payload["protect"] == [".tvg-youtube-second"]


# ── P34-P36: the import cap, cancel, forgive ─────────────────────────────


def test_p34_an_import_past_an_hour_is_stopped_and_left_to_the_sweep(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    proc = spawn.procs[0]
    child_says(pump, proc, "importing", final_name=stem_for(5) + ".mkv")
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].state == "importing"
    assert on_disk(cfg)["entries"]["81189:2:5"]["state"] == "importing"
    clock.advance(pump_mod.IMPORT_CAP_SECONDS - 1)
    pump.tick(cfg)
    assert proc.signals == []
    clock.advance(1)
    # the report is gone by the time it's reaped: the entry's own state is
    # what says the download finished
    (pump.child_dir / f"{proc.payload['token']}.json").unlink()
    pump.tick(cfg)
    assert proc.signals == [SIGTERM]
    pump.tick(cfg)
    assert (pump.snap.recent[-1].state, pump.snap.recent[-1].detail) == \
        ("grabbed", pump_mod.CUT_SHORT_DETAIL)
    assert pump.snap.dead == {}


def test_p34_the_import_cap_counts_from_the_import_not_the_spawn(tmp_path, clock, spawn):
    """Two hours downloading, then the child says it's importing: its hour
    starts now. Counted from the spawn it would be TERMed at once, an
    import that had barely begun cut short."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    clock.advance(2 * HOUR)
    child_says(pump, spawn.procs[0], "importing", final_name=stem_for(5) + ".mkv")
    pump.tick(cfg)
    pump.tick(cfg)
    assert spawn.procs[0].signals == []
    clock.advance(pump_mod.IMPORT_CAP_SECONDS)
    pump.tick(cfg)
    assert spawn.procs[0].signals == [SIGTERM]


def test_p35_cancel(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, probe_retry_days=4)
    pump = open_pump(cfg, clock, spawn)
    running = pump.offer(cfg, make_offer(7, origin="manual")).entry
    pump.tick(cfg)
    assert spawn.keys() == [running.key]
    scheduled = pump.offer(cfg, make_offer(5)).entry
    manual = pump.offer(cfg, make_offer(6, origin="manual")).entry
    for entry in (scheduled, manual, running):
        assert downloads.ask(pump.asks_file, "cancel", entry.id, now=NOW)
    pump.tick(cfg)

    assert scheduled.key not in pump.snap.entries
    assert pump.snap.dead[scheduled.dead_key].reason == "cancelled"
    assert pump.snap.dead[scheduled.dead_key].until == NOW + dt.timedelta(days=4)
    assert manual.key not in pump.snap.entries
    assert manual.dead_key not in pump.snap.dead
    outcomes = json.loads(cfg.manual_file.read_text(encoding="utf-8"))["outcomes"]
    assert [o["state"] for o in outcomes] == ["cancelled"]
    assert pump.snap.entries[running.key].state == "running", "a running entry isn't cancelled"
    assert [e.state for e in pump.snap.recent] == ["cancelled", "cancelled"]
    assert on_disk(cfg)["dead"][scheduled.dead_key]["reason"] == "cancelled"


def test_p35_an_old_cancel_never_reaches_a_newer_entry_for_the_same_episode(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn, dry_run_arg=True)
    old = pump.offer(cfg, make_offer(5, origin="manual")).entry
    assert downloads.ask(pump.asks_file, "cancel", old.id, now=NOW)
    pump.tick(cfg)
    newer = pump.offer(cfg, make_offer(5, origin="manual")).entry
    # the web writes the claimed cancel back, as a racing save can
    assert downloads.ask(pump.asks_file, "cancel", old.id, now=NOW)
    pump.tick(cfg)
    assert pump.snap.entries[newer.key] is newer


def test_p36_forgive_lifts_a_skip(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    seed(cfg, {}, dead={"youtube:abc": {"until": iso(NOW + dt.timedelta(days=2)),
                                        "reason": "killed", "key": "81189:2:5"}})
    pump = open_pump(cfg, clock, spawn)
    assert "youtube:abc" in pump.excluded_videos()
    assert downloads.ask(pump.asks_file, "forgive", "youtube:abc", now=NOW)
    pump.tick(cfg)
    assert pump.snap.dead == {}
    assert on_disk(cfg)["dead"] == {}


def test_expired_dead_records_are_pruned(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    seed(cfg, {}, dead={"youtube:abc": {"until": iso(NOW + dt.timedelta(hours=1)),
                                        "reason": "killed", "key": "81189:2:5"}})
    pump = open_pump(cfg, clock, spawn)
    clock.advance(HOUR)
    pump.tick(cfg)
    assert on_disk(cfg)["dead"] == {}


# ── P37-P40: drain, queue off, and the holds ─────────────────────────────


def test_p37_a_drain_starts_nothing_and_stop_all_interrupts(tmp_path, clock):
    spawn = FakeSpawn(on_term=None)
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.offer(cfg, make_offer(6))
    pump.tick(cfg)
    proc = spawn.procs[0]
    started = pump.snap.entries["81189:2:5"].started_at

    pump.begin_drain(deadline=clock.mono() + Pump.REFRESH_DRAIN_SECONDS)
    clock.advance(10 * 60)
    pump.tick(cfg)
    assert len(spawn.procs) == 1 and pump.snap.holding == "yt-dlp update"
    assert not pump.drain_done()
    clock.advance(Pump.REFRESH_DRAIN_SECONDS)
    assert pump.drain_done(), "the deadline ends it"

    slept = []
    pump.stop_all("drain", sleep=lambda s: (slept.append(s), clock.advance(s)))
    assert proc.signals == [SIGTERM, SIGKILL, SIGKILL]
    assert len(slept) == int(pump_mod.KILL_GRACE_SECONDS / pump_mod.STOP_POLL_SECONDS)
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.state, entry.token, entry.started_at, entry.interrupted) == \
        ("waiting", None, started, 1)
    assert entry.kills == 0
    assert pump.live() == 0 and pump.drain_done()
    pump.end_drain()
    pump.tick(cfg)
    assert pump.snap.holding == ""


def test_p37_the_drains_own_kill_past_the_cap_is_an_interruption(tmp_path, clock):
    """A child that ignores TERM is KILLed by stop_all after the grace, and
    by then it's past its cap. That SIGKILL is the pump's own, sent for the
    drain; the backstop arm of the cap rule is for a SIGKILL nobody here
    sent. Read as a cap kill, a yt-dlp update would cost a stubborn download
    one of its two tries."""
    spawn = FakeSpawn(on_term=None)
    cfg = qcfg(tmp_path, max_hours=1)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    clock.advance(HOUR - 5)
    pump.stop_all("drain", sleep=lambda s: clock.advance(s))
    assert spawn.procs[0].signals[:2] == [SIGTERM, SIGKILL]
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.state, entry.kills, entry.interrupted) == ("waiting", 0, 1)
    assert pump.snap.recent == []


def test_p37_a_drain_is_done_as_soon_as_nothing_is_live(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    pump.begin_drain(deadline=clock.mono() + 1800)
    assert not pump.drain_done()
    spawn.procs[0].exit(0)
    pump.tick(cfg)
    assert pump.drain_done()


def test_stop_all_with_children_that_go_quietly_doesnt_wait(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    slept = []
    pump.stop_all("exit", sleep=slept.append)
    assert slept == [] and pump.live() == 0
    assert pump.snap.entries["81189:2:5"].state == "waiting"


def test_p38_with_the_queue_off_what_it_holds_still_runs_until_empty(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, enabled=False)
    seed(cfg, {"81189:2:5": raw_entry()})
    pump = open_pump(cfg, clock, spawn)
    assert not pump.admitting(cfg)
    assert not pump.empty(), "a waiting entry keeps a draining pump alive"
    pump.tick(cfg)
    assert len(spawn.procs) == 1
    assert not pump.empty()
    child_says(pump, spawn.procs[0], "finished", outcome=("imported", "done"))
    spawn.procs[0].exit(0)
    pump.tick(cfg)
    assert pump.empty()
    assert on_disk(cfg)["admitting"] is False


@pytest.mark.parametrize("free, holding", [(5 * GIB - 1, "low disk: 5.4 GB free in staging"),
                                           (5 * GIB, "")])
def test_p39_low_disk_holds_starts(tmp_path, clock, spawn, free, holding):
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn, disk=free)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    assert pump.snap.holding == holding
    assert len(spawn.procs) == (0 if holding else 1)
    assert on_disk(cfg)["holding"] == holding


def test_p39_a_disk_gate_that_cant_read_doesnt_close(tmp_path, clock, spawn):
    def broken(path):
        raise OSError(5, "I/O error")

    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn, disk=broken)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    assert pump.snap.holding == "" and len(spawn.procs) == 1


@pytest.mark.parametrize("arg, config", [(True, False), (None, True)])
def test_p40_dry_run_starts_nothing(tmp_path, clock, spawn, arg, config):
    cfg = qcfg(tmp_path, dry_run=config)
    pump = open_pump(cfg, clock, spawn, dry_run_arg=arg)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    assert spawn.procs == [] and pump.snap.holding == "dry run"


def test_p40_the_command_lines_no_dry_run_beats_config(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, dry_run=True)
    pump = open_pump(cfg, clock, spawn, dry_run_arg=False)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    assert len(spawn.procs) == 1


# ── P41: orphan reports ──────────────────────────────────────────────────


def test_p41_reconcile_deletes_only_orphan_reports(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    child_dir = downloads.child_dir_for(cfg.downloads_file)
    child_dir.mkdir(parents=True)
    orphans = ["0123456789abcdef.json", "fedcba9876543210.json.tmp"]
    # the upper-case one differs from both orphans in more than case: Windows
    # and macOS file names are case-blind, and it would be the same file
    keep = ["ABCDEF0123456789.json", "0123456789abcdef.json.bak", "notes.txt",
            "0123456789abcde.json"]
    for name in orphans + keep:
        (child_dir / name).write_text("{}", encoding="utf-8")
    (child_dir / "aaaaaaaaaaaaaaaa.json").mkdir()
    open_pump(cfg, clock, spawn)
    assert sorted(p.name for p in child_dir.iterdir()) == sorted(keep + ["aaaaaaaaaaaaaaaa.json"])


def test_p41_a_symlink_named_like_a_report_is_left_alone(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path)
    child_dir = downloads.child_dir_for(cfg.downloads_file)
    child_dir.mkdir(parents=True)
    target = tmp_path / "target.json"
    target.write_text("{}", encoding="utf-8")
    try:
        (child_dir / "0123456789abcdef.json").symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("this box can't make symlinks")
    open_pump(cfg, clock, spawn)
    assert os.path.lexists(child_dir / "0123456789abcdef.json") and target.exists()


def test_reports_of_live_children_survive_a_store(tmp_path, clock, spawn):
    cfg = qcfg(tmp_path, providers=no_gap("youtube"))
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.offer(cfg, make_offer(6))
    pump.tick(cfg)
    child_says(pump, spawn.procs[1], "downloading")
    spawn.procs[0].exit(20)
    pump.tick(cfg)
    assert [p.name for p in pump.child_dir.iterdir()] == [f"{spawn.procs[1].payload['token']}.json"]


# ── staging that can't be read ──────────────────────────────────────────


@pytest.fixture
def staging_fails(monkeypatch):
    """Make staging.staged raise, the way listing a staging mount with a
    stale NFS handle does (ESTALE by default). Call it to switch the failure
    on, with another exception if wanted, and .off() to switch it back."""
    import errno

    from reefarr import staging
    real = staging.staged
    state = {"raise": None}

    def staged(staging_dir, stem):
        if state["raise"] is not None:
            raise state["raise"]
        return real(staging_dir, stem)

    monkeypatch.setattr(staging, "staged", staged)

    class Switch:
        def __call__(self, exc=None):
            state["raise"] = exc or OSError(errno.ESTALE, "Stale file handle")

        def off(self):
            state["raise"] = None

    return Switch()


def test_a_reap_that_cant_judge_the_exit_sends_the_entry_back_to_waiting(tmp_path, clock, spawn,
                                                                        staging_fails):
    """The child has been reaped and forgotten when staging turns out to be
    unreadable. Left running, the entry would have no process behind it and
    nothing would ever look at it again: it would hold youtube's one
    download slot, and neither it nor anything behind it would start again.
    Back to waiting instead, as reconcile does, with the time it used kept,
    and with no gap in the way it resumes in the same tick."""
    cfg = qcfg(tmp_path, max_hours=1, providers=no_gap("youtube", max_concurrent=1))
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    first = spawn.procs[0]
    started = pump.snap.entries["81189:2:5"].started_at
    old_token = first.payload["token"]

    first.exit(20)
    staging_fails()
    pump.tick(cfg)
    staging_fails.off()
    entry = pump.snap.entries["81189:2:5"]
    assert first.reaped
    assert len(spawn.procs) == 2 and pump.live() == 1, "resumed, with a child behind it"
    assert (entry.state, entry.interrupted, entry.started_at) == ("running", 1, started)
    assert entry.token not in (None, old_token)
    assert entry.prior == downloads.PRIOR_UNKNOWN, "staging still couldn't be listed at spawn"
    assert on_disk(cfg)["entries"]["81189:2:5"]["token"] == entry.token


def test_a_drain_that_cant_judge_an_exit_sends_the_entry_back_to_waiting(tmp_path, clock,
                                                                         staging_fails):
    spawn = FakeSpawn(on_term=None)
    cfg = qcfg(tmp_path, providers=no_gap("youtube", max_concurrent=1))
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    staging_fails()
    pump.stop_all("drain", sleep=lambda s: clock.advance(s))
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.state, entry.token, entry.interrupted) == ("waiting", None, 1)
    assert pump.live() == 0 and pump.empty() is False
    assert on_disk(cfg)["entries"]["81189:2:5"]["state"] == "waiting"


def test_a_judgement_that_fails_after_moving_the_entry_on_leaves_it_where_it_went(
        tmp_path, clock, spawn, monkeypatch):
    """The fallback is for an entry still marked running. A cap kill that
    had already sent its entry back to waiting as a fresh retry when
    something after it raised is left as the kill made it, not counted as
    an interruption on top."""
    cfg = qcfg(tmp_path, max_hours=1)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    clock.advance(HOUR)
    pump.tick(cfg)                      # TERM for the cap; the fake dies of it
    real = downloads.add_event
    calls = []

    def add_event(snap, event):
        calls.append(event)
        if len(calls) == 1:
            raise RuntimeError("after the kill had done its work")
        return real(snap, event)

    monkeypatch.setattr(downloads, "add_event", add_event)
    pump.tick(cfg)
    assert calls, "precondition: the kill got as far as its event"
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.kills, entry.interrupted) == (1, 0)


def test_a_staging_that_cant_be_listed_at_spawn_leaves_only_the_report_as_evidence(
        tmp_path, clock, spawn, staging_fails):
    """The start goes ahead, with prior unknown rather than None. None would
    say nothing was there, and the stale file that was there all along
    would pass at the reap for the download this attempt never finished."""
    cfg = qcfg(tmp_path, max_hours=1)
    (cfg.staging_dir / (stem_for(5) + ".mkv")).write_bytes(b"an earlier wrong match")
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    staging_fails()
    pump.tick(cfg)
    staging_fails.off()
    assert len(spawn.procs) == 1
    assert pump.snap.entries["81189:2:5"].prior == downloads.PRIOR_UNKNOWN
    assert on_disk(cfg)["entries"]["81189:2:5"]["prior"] == downloads.PRIOR_UNKNOWN
    clock.advance(HOUR)
    pump.tick(cfg)                      # TERM for the cap; the fake dies of it
    pump.tick(cfg)
    assert pump.snap.entries["81189:2:5"].kills == 1
    assert pump.snap.recent[-1].state == "killed"


def test_a_start_that_raises_before_its_store_changes_nothing(tmp_path, clock, spawn,
                                                              staging_fails):
    """Whatever escapes a start before its store, the entry is as it was.
    One left waiting with a started_at would have that stored, and its cap
    would run down on a download that never started: three hours of this
    and T4 would kill it without a spawn, twice, and skip the video."""
    cfg = qcfg(tmp_path, max_hours=1, providers=no_gap("youtube"))
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    staging_fails(RuntimeError("something nobody expected"))
    for _ in range(3):
        pump.tick(cfg)
        entry = pump.snap.entries["81189:2:5"]
        assert (entry.state, entry.started_at, entry.token) == ("waiting", None, None)
        clock.advance(HOUR)
    assert on_disk(cfg)["entries"]["81189:2:5"]["started_at"] is None
    staging_fails.off()
    pump.tick(cfg)
    entry = pump.snap.entries["81189:2:5"]
    assert (entry.state, entry.kills, len(spawn.procs)) == ("running", 0, 1)
    assert pump.snap.recent == []


def test_a_ledger_that_cant_see_staging_doesnt_stop_the_download_counting(tmp_path, clock,
                                                                          spawn, staging_fails,
                                                                          monkeypatch):
    """The ledger line is a nicety (losing one costs a re-download), so a
    stat of staging that fails while writing it mustn't fail the whole
    reap: the child said it imported, and imported is what it was."""
    cfg = qcfg(tmp_path)
    pump = open_pump(cfg, clock, spawn)
    pump.offer(cfg, make_offer(5))
    staging_fails()                     # prior unknown: the reap won't list staging
    pump.tick(cfg)
    staging_fails.off()
    final = stem_for(5) + ".mkv"
    real = pump_mod.Path.is_file

    def is_file(self):
        if self.name == final:
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(pump_mod.Path, "is_file", is_file)
    child_says(pump, spawn.procs[0], "finished", final_name=final,
               outcome=("imported", "imported by Sonarr"))
    spawn.procs[0].exit(0)
    pump.tick(cfg)
    assert "81189:2:5" not in pump.snap.entries
    assert (pump.snap.recent[-1].state, pump.snap.recent[-1].detail) == \
        ("grabbed", "imported by Sonarr")


# ── classify, pure ───────────────────────────────────────────────────────


def _running(**over):
    return downloads.validate_entry("81189:2:5", raw_entry(state="running", token="0123456789abcdef",
                                                           started_at=iso(NOW), **over), NOW)


@pytest.mark.parametrize("state, kind, rule", [
    ("imported", "grabbed", "T8"), ("pending", "grabbed", "T8"), ("stuck", "unimported", "T8"),
    ("failed", "failed", "T12"), ("refused", "refused", "T13")])
def test_classify_a_finished_report_wins_over_everything(state, kind, rule):
    entry = _running()
    report = Report(token=entry.token, phase="finished", outcome=Outcome(state, "why"))
    t = classify(entry, -SIGKILL, "cap", report, None, 10 ** 6, 3600)
    assert (t.kind, t.rule) == (kind, rule)


def test_classify_a_finished_report_for_another_token_is_ignored():
    entry = _running()
    report = Report(token="ffffffffffffffff", phase="finished", outcome=Outcome("imported", ""))
    assert classify(entry, 1, None, report, None, 0, 3600).kind == "failed"


def test_classify_rows_in_order():
    entry = _running()
    assert classify(entry, 21, None, None, None, 0, 3600).rule == "T13"
    assert classify(entry, 22, "cap", None, None, 0, 3600).rule == "T14"
    assert classify(entry, -15, "cap", None, None, 0, 3600).kind == "killed"
    assert classify(entry, -SIGKILL, None, None, None, 3600, 3600).kind == "killed"
    assert classify(entry, -SIGKILL, None, None, None, 3599, 3600).kind == "failed"
    assert classify(entry, -15, "drain", None, None, 0, 3600).kind == "interrupted"
    assert classify(entry, None, "restart", None, None, 0, 3600).kind == "interrupted"
    assert classify(entry, -15, "import-cap", None, None, 0, 3600).kind == "failed"


# ── next_starts, pure ────────────────────────────────────────────────────


def test_next_starts_is_pure(tmp_path):
    cfg = qcfg(tmp_path)
    a = downloads.validate_entry("81189:2:5", raw_entry(), NOW)
    last, monos = {"youtube": NOW - dt.timedelta(minutes=10)}, {}
    before = (dict(last), dict(monos), a.state)
    assert next_starts([a], last, monos, cfg, NOW, 0.0) == [a]
    assert (dict(last), dict(monos), a.state) == before


# ── P42: a real process group, POSIX only ────────────────────────────────


_CHILD = """
import subprocess, sys, time
sleeper = subprocess.Popen(["sleep", "300"])
with open(sys.argv[1], "w") as fh:
    fh.write(str(sleeper.pid))
sys.stdin.read()
time.sleep(20)
"""


def _gone(pid: int, within: float) -> bool:
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_p42_stop_all_takes_the_whole_process_group(tmp_path):
    """A real child in its own session, with a grandchild (sleep 300) in the
    same group, the way yt-dlp's ffmpeg is. TERM to the group ends both;
    os.kill in place of killpg, or no start_new_session, leaves the
    grandchild running. The child also sleeps a while after its payload so a
    missing session costs this test seconds, not a hang."""
    if not (hasattr(os, "killpg") and hasattr(os, "waitid")):
        pytest.skip("process groups and waitid are POSIX-only")
    pidfile = tmp_path / "sleeper.pid"
    procs = []

    def real_spawn(argv):
        proc = pump_mod.spawn_child([sys.executable, "-c", _CHILD, str(pidfile)])
        procs.append(proc)
        return proc

    cfg = qcfg(tmp_path)
    pump = Pump.open(cfg, config_path=tmp_path / "config.yml", spawn=real_spawn,
                     disk_free=lambda p: 10 ** 12)
    pump.offer(cfg, make_offer(5))
    pump.tick(cfg)
    (proc,) = procs
    deadline = time.monotonic() + 10
    while not (pidfile.exists() and pidfile.read_text()) and time.monotonic() < deadline:
        time.sleep(0.05)
    sleeper = int(pidfile.read_text())
    assert proc.exited() is None

    began = time.monotonic()
    pump.stop_all("exit")
    assert time.monotonic() - began < 5
    assert _gone(proc.pid, 5), "the child"
    assert _gone(sleeper, 5), "its grandchild, in the same group"
    assert pump.snap.entries["81189:2:5"].state == "waiting"


def test_p42_exited_looks_without_reaping(tmp_path):
    """waitid with WNOWAIT: the zombie keeps its pid, and so the group stays
    ours to signal, until reap()."""
    if not (hasattr(os, "killpg") and hasattr(os, "waitid")):
        pytest.skip("process groups and waitid are POSIX-only")
    proc = pump_mod.spawn_child([sys.executable, "-c", "import sys; sys.stdin.read(); sys.exit(3)"])
    proc.send(b"{}")
    deadline = time.monotonic() + 10
    while proc.exited() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert proc.exited() == 3
    assert proc.exited() == 3, "looking twice still finds it"
    os.kill(proc.pid, 0)            # still there: a zombie, unreaped
    proc.signal_group(SIGKILL)      # the exit sweep, safe on our own zombie
    assert proc.reap() == 3
    with pytest.raises(RuntimeError):
        proc.signal_group(SIGKILL)


def test_p42_exited_reports_a_signal_as_negative(tmp_path):
    if not (hasattr(os, "killpg") and hasattr(os, "waitid")):
        pytest.skip("process groups and waitid are POSIX-only")
    proc = pump_mod.spawn_child([sys.executable, "-c", "import time; time.sleep(30)"])
    proc.send(b"")
    proc.signal_group(signal.SIGTERM)
    deadline = time.monotonic() + 10
    while proc.exited() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert proc.exited() == -signal.SIGTERM
    assert proc.reap() == -signal.SIGTERM


@pytest.fixture
def sigchld_ignored():
    """SIGCHLD set to SIG_IGN, so the kernel collects every child the moment
    it exits and no wait of ours ever finds one: the way a child gets
    reaped by somebody else. Put back afterwards whatever happens."""
    if not (hasattr(os, "killpg") and hasattr(os, "waitid")):
        pytest.skip("process groups and waitid are POSIX-only")
    old = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    yield
    signal.signal(signal.SIGCHLD, old)


def test_p42_a_child_somebody_else_reaped_is_never_exit_0(sigchld_ignored):
    """It exited 20, and its status went with whoever collected it.
    Popen.wait() would call that 0, and 0 is "downloaded" to classify(): a
    failed download recorded as grabbed. The status we can't read is 1, an
    ordinary failure, from exited() and from reap() both."""
    proc = pump_mod.spawn_child([sys.executable, "-c", "import sys; sys.stdin.read(); sys.exit(20)"])
    proc.send(b"{}")
    deadline = time.monotonic() + 10
    while proc.exited() is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert proc.exited() == 1
    proc.signal_group(SIGKILL)      # the exit sweep: a lost number is never signalled
    assert proc.reap() == 1
    assert proc._popen.returncode == 1, "the Popen knows it's over, so it's never polled again"


def test_p42_a_child_reaped_without_a_look_first_is_never_exit_0(sigchld_ignored):
    """stop_all's way: KILL, then reap() straight away, with no exited() in
    between to notice somebody else collected it. reap() has to find that
    out for itself."""
    proc = pump_mod.spawn_child([sys.executable, "-c", "import time; time.sleep(30)"])
    proc.send(b"")
    assert proc.exited() is None
    proc.signal_group(SIGKILL)
    assert proc.reap() == 1
