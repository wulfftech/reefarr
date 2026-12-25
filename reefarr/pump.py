"""The download queue's engine: start, pace, cap and reap one child per download.

downloads.py is the queue's vocabulary: the file, what a valid line of it is,
the questions everybody asks of it. This module is the one thing that changes
it while the loop runs. It holds the file in memory, starts a child process
(fetchone.py) for each waiting entry when that entry's provider may be asked
again, kills a child that runs past the cap, and when a child exits decides
from its exit code, its report and what's in staging what became of it.

Where it runs
-------------
On the loop's own thread, never a thread of its own, and only between Runners:
at the start of a cycle, after the Runner, after the manage scan, after the
cutoff refresh, and on each of _wait's polls. A Runner holds five whole-file
stores it loads once and saves whole at the end, and the pump writes three of
the same kind when it reaps (the staging ledger, .notified.json, .manual.json).
Kept apart in time, there is still exactly one writer of each at any moment,
on one thread, so none of them needs a merge on save. offer() and promote()
are the exception: a Runner calls them, but they write only .downloads.json,
which no Runner holds. Nothing in here ever blocks on Sonarr either, because
the child does both the re-check and the import; a tick costs a few small file
reads, perhaps a fork, and one store.

Memory is the truth
-------------------
The file is read once, in open(). After that every change is made in memory
and written straight through, and the file is a copy: what the web shows and
what a restart recovers from. Nothing is spawned until its `running` state is
stored (write-ahead), so a crash between the two is found at the next start as
an entry with no process behind it, and resumed. And if /config can't be
written, nothing new starts at all, while every child already running is
still capped from memory. That is the one failure that would otherwise turn
into "a download every five seconds", and here it turns into none.

The only process ever signalled is one this loop spawned and has not reaped
-------------------------------------------------------------------------------
No pid is stored anywhere. A pid read back from a file after a restart names
whatever process has the number now. So a restart signals nothing: the old
children died with the container's namespace (or, outside docker, by their
own orphan watchdog), and reconcile just turns their entries back into
waiting ones. Inside one process, the handle is kept until it is reaped, and
while it is unreaped the kernel keeps its pid, and so its process group,
reserved for us. That is what makes the final group-wide SIGKILL at exit safe,
and why that sweep always comes before the reap and never after.

Clocks
------
Two, and both are injected (see Pump.open). `now` is wall-clock UTC: it stamps
what's stored (started_at, last_start) because only a wall time means anything
after a restart. `mono` is time.monotonic: gaps and caps inside one process are
measured on it, so a wall-clock jump can neither shorten a gap nor stretch a
cap. Across a restart the stored UTC stamps take over, clamped by
downloads.load so a stamp from the future holds nothing for long.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from . import downloads, history, manualgrab, staging
# the exit codes are what a child's exit means: see downloads.py, where the
# other end of that contract (fetchone) reads them too
from .downloads import (EXIT_FAILED, EXIT_NOT_STARTED, EXIT_OK, EXIT_REFUSED, Entry, Offer,
                        Snapshot, Verdict, gap_minutes, max_concurrent, priority, read_report)
from .notify import Notifier

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence

log = logging.getLogger(__name__)

# Windows has no SIGKILL, and this module is imported there by the test suite
# even though it only runs children on POSIX. 9 and 15 are the numbers every
# POSIX system uses, and they're only ever compared or passed to a Proc.
SIGKILL = getattr(signal, "SIGKILL", 9)
SIGTERM = getattr(signal, "SIGTERM", 15)

# After TERM, how long a child gets to go quietly before its whole group gets
# KILL. yt-dlp and ffmpeg both exit promptly on TERM when they're healthy; one
# that's still there after ten seconds is stuck somewhere TERM doesn't reach.
KILL_GRACE_SECONDS = 10
# stop_all's poll while it waits out that grace
STOP_POLL_SECONDS = 0.2
# An import is Sonarr moving a file on its own disk, and the child waits for
# it. An hour is far past anything real; past it the child is TERMed and the
# file is left to the staging sweep. Not a kill for the retry rule: the
# download itself finished.
IMPORT_CAP_SECONDS = 3600
# Below this much free space in staging nothing new starts. Several multi-GB
# partials at once is a failure the queue itself creates, and a disk that
# fills mid-download is an ordinary failure for every child on it at once.
MIN_FREE_BYTES = 5 * 1024 ** 3
# Exit 22 is "Sonarr or config.yml wasn't there". Retried after this long, so
# a Sonarr that's down doesn't turn into a spawn every tick.
RETRY_SECONDS = 300


# ── the seam tests replace ───────────────────────────────────────────────


class Proc(Protocol):
    """One child, as the pump handles it. _PosixProc is the real one; the
    tests hand in a fake through Pump.open(spawn=)."""

    pid: int

    def send(self, payload: bytes) -> None:
        """Write the payload to stdin and close it."""

    def exited(self) -> int | None:
        """The exit status without reaping: None while it runs, -N for death
        by signal N."""

    def signal_group(self, sig: int) -> None:
        """Signal the child's whole process group. RuntimeError after reap()."""

    def reap(self) -> int:
        """Wait for it and collect it. The Proc is inert afterwards."""


class _PosixProc:
    """A child in its own session and process group, and the Popen that owns it.

    The Popen stays referenced here for the child's whole life, and this is
    load-bearing. A Popen that is dropped while its process still runs goes on
    subprocess's _active list, and the next Popen anybody makes reaps it
    (subprocess._cleanup). Once it's reaped its pid, which is also its process
    group's id, is free for the kernel to hand to some other process, and a
    later killpg would signal that one. Held here, it's reaped by reap() and
    nothing else.
    """

    def __init__(self, popen: subprocess.Popen):
        self._popen = popen
        self.pid = popen.pid
        self._reaped = False
        # set when waitid finds the pid isn't our child any more: somebody
        # else reaped it, so the number may already be somebody else's
        self._lost = False

    def send(self, payload: bytes) -> None:
        # Under 64 KiB (child_payload refuses anything bigger), which fits in
        # a Linux pipe's buffer: the write can't block on a child that hasn't
        # started reading yet. BrokenPipeError here is the child having died
        # already, and it's the caller's to handle (the process still exists).
        stdin = self._popen.stdin
        try:
            stdin.write(payload)
            stdin.flush()
        finally:
            try:
                stdin.close()
            except OSError:
                pass

    def exited(self) -> int | None:
        if self._reaped:
            return self._popen.returncode
        try:
            # WNOWAIT: look, don't collect. The zombie keeps the pid, and with
            # it the process group, ours until reap() — see signal_group
            info = os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        except ChildProcessError:
            # not our child any more. Nothing may be signalled under its
            # number again; report it as gone, with whatever Popen knows
            return self._lose()
        if info is None:
            return None
        if info.si_code == os.CLD_EXITED:
            return info.si_status
        return -info.si_status          # CLD_KILLED or CLD_DUMPED: the signal

    def signal_group(self, sig: int) -> None:
        if self._reaped:
            raise RuntimeError("a reaped child's process group is never signalled")
        if self._lost:
            return
        try:
            # pgid == pid, because start_new_session made the child its own
            # session and group leader. Unreaped, the leader holds that id, so
            # this can't reach anybody else's group
            os.killpg(self.pid, sig)
        except ProcessLookupError:
            pass            # the whole group has already gone
        except PermissionError:
            # BSD and macOS answer EPERM for a group whose only member is a
            # zombie. Nothing is left in it to signal
            pass

    def reap(self) -> int:
        if not self._reaped and not self._lost:
            try:
                # Wait for the exit, still without collecting it, to find
                # out whether it's ours to collect. Popen.wait() can't be
                # asked: on a pid that isn't our child it swallows ECHILD and
                # calls the exit 0, and 0 is "downloaded" to classify(). That
                # happens when somebody else reaped it (SIGCHLD ignored, a
                # stray os.wait), and not only when exited() saw it first:
                # stop_all reaps a child it has just sent KILL without
                # looking again. Returns at once for a child already exited.
                os.waitid(os.P_PID, self.pid, os.WEXITED | os.WNOWAIT)
            except ChildProcessError:
                self._lose()
        self._reaped = True
        if self._lost:
            return self._popen.returncode
        try:
            return self._popen.wait()
        except ChildProcessError:
            return self._popen.returncode if self._popen.returncode is not None else 1

    def _lose(self) -> int:
        """Somebody else collected it, and its exit status went with them.

        1 stands in: an exit we can't read is judged as an ordinary failure,
        never as the 0 that means a download, and the report and staging
        still count as evidence of one. It's also given to the Popen as its
        returncode, so the Popen thinks the child is over: one that thinks
        it's still running goes on subprocess's _active list when it's
        dropped, and the next _cleanup would waitpid a number that may by
        then belong to another child of ours."""
        self._lost = True
        if self._popen.returncode is None:
            self._popen.returncode = 1
        return self._popen.returncode


def spawn_child(argv: list[str]) -> Proc:
    """Start a child the way the queue needs one: its own session and process
    group (so yt-dlp's fragment threads and its ffmpeg go with it when the
    group is killed), stdin a pipe for the payload, stdout and stderr the
    loop's own so its lines reach the container log. Not a pipe the loop
    reads: a full one would block the child and make it look stalled.

    POSIX only. Windows has neither killpg nor waitid, and a child that can't
    be killed as a group is not one to start: NotImplementedError, which the
    pump treats as any other failure to spawn.
    """
    if not (hasattr(os, "killpg") and hasattr(os, "waitid")):
        raise NotImplementedError("the download queue's children need os.killpg and os.waitid")
    popen = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=None, stderr=None,
                             start_new_session=True, close_fds=True)
    return _PosixProc(popen)


def _disk_free(path) -> int:
    return shutil.disk_usage(path).free


# ── classifying an exit (pure) ───────────────────────────────────────────


# What classify() can decide. The terminal ones are also the event `recent`
# records (downloads.EVENTS); retry and interrupted put the entry back to
# waiting, and kill is T10 or T11 depending on the entry's kills so far.
GRABBED = "grabbed"
UNIMPORTED = "unimported"
FAILED = "failed"
REFUSED = "refused"
KILL = "killed"
RETRY = "retry"
INTERRUPTED = "interrupted"

# the wording for the outcomes a report may not have carried a detail for
PENDING_DETAIL = "downloaded; not confirmed imported — the staging sweep hands it over"
CUT_SHORT_DETAIL = "the import was cut short — the staging sweep hands it to Sonarr"
RESTART_DETAIL = "import interrupted by a restart; the staging sweep hands it to Sonarr"


@dataclass(frozen=True)
class Transition:
    """classify()'s answer: what to do with the entry, which row of the state
    machine that is (for the log and the tests), and the detail for `recent`."""

    kind: str
    rule: str
    detail: str


def _signal_words(rc: int) -> str:
    words = f"the download process was killed by signal {-rc}"
    # the kernel's OOM killer sends 9, and a 9 we didn't send before the cap
    # is most often that; saying so saves somebody an hour
    return words + (" — out of memory?" if -rc == SIGKILL else "")


def classify(entry: Entry, rc: int | None, cause: str | None, report, evidence,
             elapsed: float, cap: float) -> Transition:
    """What an ended attempt came to. Pure; the first row that matches wins.

    `rc` is the exit status (None at reconcile, where there's no process),
    `cause` why the pump signalled it ("cap", "import-cap", "drain", "exit",
    "restart" for reconcile, None if it never did), `report` the child's
    report as read_report gave it, `evidence` the staged file that proves a
    download (§F.5, or None), and `elapsed`/`cap` in seconds.

    1. A finished report whose token is the entry's says what happened, and
       that's the answer whatever the exit code.
    2. Anything that says the download itself finished is the file handed to
       the staging sweep, never a kill or a failure: a report that got as far
       as importing, an entry the pump already saw importing, a finished file
       in staging that wasn't there at spawn, or exit 0 (downloaded and the
       import attempted, with a report that couldn't be written). A child
       killed a second after its rename still produced the file.
    3. 21 and 22: nothing was asked of the provider.
    4. A cap kill. Either the pump TERMed it for the cap, or it died of SIGKILL
       nobody here sent after the cap had passed: that's the child's own
       backstop, which fires when the loop was too wedged to kill it. An OOM
       kill that lands after the cap reads the same way, and that's the right
       answer anyway: it had its whole cap.
    5. The pump stopped it for a drain, an exit or a restart: interrupted,
       to resume later.
    6. Anything else is an ordinary failure: a crash, a signal we didn't send,
       an exit 20 whose report was lost. Not a kill: see _kill for why only
       the cap counts toward skipping a video.
    """
    if (report is not None and report.token == entry.token and report.phase == "finished"
            and report.outcome is not None):
        state, detail = report.outcome.state, report.outcome.detail
        if state == "imported":
            return Transition(GRABBED, "T8", detail or "imported")
        if state == "pending":
            return Transition(GRABBED, "T8", "downloaded; " + (detail or "not confirmed imported yet"))
        if state == "stuck":
            return Transition(UNIMPORTED, "T8", detail or "Sonarr won't import it")
        if state == "failed":
            return Transition(FAILED, "T12", detail or "download failed — the log says what yt-dlp refused")
        return Transition(REFUSED, "T13", detail or "refused before anything was downloaded")

    importing = (entry.state == "importing"
                 or (report is not None and report.token == entry.token
                     and report.phase == "importing"))
    if importing or evidence is not None or rc == EXIT_OK:
        if cause == "import-cap":
            return Transition(GRABBED, "T16", CUT_SHORT_DETAIL)
        if cause == "restart" and entry.state == "importing":
            return Transition(GRABBED, "T16", RESTART_DETAIL)
        return Transition(GRABBED, "T9", PENDING_DETAIL)

    if rc == EXIT_REFUSED:
        return Transition(REFUSED, "T13", "refused before anything was asked of the provider")
    if rc == EXIT_NOT_STARTED:
        return Transition(RETRY, "T14", "couldn't load config.yml or reach Sonarr; "
                                        "trying again in 5 minutes")

    if cause == "cap" or (cause is None and rc == -SIGKILL and elapsed >= cap):
        return Transition(KILL, "T10", "went over the cap")

    if cause in ("drain", "exit", "restart"):
        return Transition(INTERRUPTED, "T15", f"stopped for {cause}; resumes where it left off")

    if rc == EXIT_FAILED:
        detail = "download failed — the log says what yt-dlp refused"
    elif rc is not None and rc < 0:
        detail = _signal_words(rc)
    else:
        detail = f"the download process ended (exit {rc})"
    return Transition(FAILED, "T12", detail)


# ── which waiting entries may start (pure) ───────────────────────────────


def next_starts(entries: Iterable[Entry], last_start: Mapping[str, dt.datetime],
                mono_starts: Mapping[str, float], cfg, now: dt.datetime,
                mono: float) -> list[Entry]:
    """The waiting entries to start now, in the order to start them.

    `entries` is every active entry (waiting, running and importing: the
    running ones are what the concurrency cap and the temp-stem check count).
    `last_start` is the stored UTC stamp per provider, and `mono_starts` the
    monotonic time of each provider's last start made by *this* process. A
    provider in `mono_starts` is measured on the monotonic clock, so a
    wall-clock jump inside one process moves no gap; one only in
    `last_start` was last started before a restart, and the stored stamp is
    all there is.

    Walks the waiting entries in priority order and skips one when:

    1. its not_before is still ahead (exit 22's five minutes);
    2. its provider is switched off (providers.<p>.max_per_run: 0) and it was
       scheduled. The off switch has to hold entries admitted before it was
       flipped, or it only stops new ones; a manual grab is a person, exempt
       from max_per_run in both directions, as it always was;
    3. that provider already has max_concurrent downloading. Importing ones
       don't count: Sonarr moving a file asks the provider nothing;
    4. the gap hasn't passed, start to start, with exactly `gap` later
       allowed. Start to start, not finish to start: a download that trickles
       for a day would otherwise hold its whole provider for a day;
    5. its temp stem is a running entry's, or one already picked this pass.
       Two episodes queued from one video would otherwise write one .part.

    Skipping never stops the walk: a youtube entry held by its gap doesn't
    hold the iview one behind it. Each pick moves this pass's own copy of the
    provider's last start and counts, so with a gap above 0 a provider gets
    at most one start per call, and with a gap of 0 as many as its
    max_concurrent (and the queue's limit, which bounds what's waiting at all).
    """
    entries = list(entries)
    downloading = Counter(e.provider for e in entries if e.state == "running")
    stems = {e.temp_stem for e in entries if e.state == "running"}
    wall = dict(last_start)
    monos = dict(mono_starts)
    picked: list[Entry] = []
    for entry in sorted((e for e in entries if e.state == "waiting"), key=priority):
        provider = entry.provider
        if entry.not_before is not None and entry.not_before > now:
            continue
        if entry.origin != "manual" and cfg.provider(provider).max_per_run == 0:
            continue
        most = max_concurrent(cfg, provider)
        if most is not None and downloading[provider] >= most:
            continue
        gap = gap_minutes(cfg, provider) * 60
        if provider in monos:
            if mono - monos[provider] < gap:
                continue
        elif provider in wall:
            if (now - wall[provider]).total_seconds() < gap:
                continue
        if entry.temp_stem in stems:
            continue
        picked.append(entry)
        downloading[provider] += 1
        stems.add(entry.temp_stem)
        monos[provider] = mono
        wall[provider] = now
    return picked


# ── the pump ─────────────────────────────────────────────────────────────


@dataclass
class Live:
    """One spawned child the pump hasn't reaped yet, and what it needs to
    judge and undo that start. Memory only: none of this is ever stored."""

    proc: Proc
    token: str
    provider: str
    spawn_mono: float
    # the cap's clock: seconds already used when this child started (a resume
    # carries its earlier time), plus the monotonic time since
    elapsed_at_spawn: float
    # what this start replaced, so exits 21 and 22 can give the gap back and
    # put started_at back as it was: neither asked the provider anything
    prev_last_start: dt.datetime | None
    prev_mono: float | None
    prev_started_at: dt.datetime | None
    cause: str | None = None            # why we TERMed it, if we did
    term_mono: float | None = None
    killed: bool = False                # the grace ran out and KILL was sent
    import_mono: float | None = None    # when it was first seen importing


class Pump:
    """The download queue while the loop runs. Implements downloads.Queue.

    Built with open(), which reads the file, reconciles it and stores once.
    tick(cfg) does one round of work and never raises. offer() and promote()
    are the Runner's way in. stop_all() is for exit paths only.
    """

    # how long a yt-dlp update waits for live downloads before it stops them
    REFRESH_DRAIN_SECONDS = 1800

    def __init__(self, cfg, *, config_path, verbose: bool, dry_run_arg: bool | None,
                 spawn: Callable[[list[str]], Proc], now: Callable[[], dt.datetime],
                 mono: Callable[[], float], disk_free: Callable[[object], int]):
        self._cfg = cfg
        self._config_path = str(config_path)
        self._verbose = bool(verbose)
        self._dry_run_arg = dry_run_arg
        self._spawn = spawn
        self._now = now
        self._mono = mono
        self._disk_free = disk_free
        self.path = Path(cfg.downloads_file)
        self.child_dir = downloads.child_dir_for(self.path)
        self.asks_file = downloads.asks_file_for(self.path)
        self.snap = Snapshot()
        self._live: dict[str, Live] = {}
        # each provider's last start made by this process, on the monotonic
        # clock, and the token of the child that made it (so exit 21/22 only
        # gives the gap back when no later start has moved it since)
        self._mono_start: dict[str, float] = {}
        self._starter: dict[str, str] = {}
        self.draining = False
        self._drain_deadline: float | None = None
        self._store_ok = True
        self._ledger_warned = False
        # reports of entries that have ended, deleted once the store that
        # ends them has been written: deleted first, a crash in between
        # would leave nothing to replay the outcome from
        self._reports_to_delete: set[str] = set()

    # ── lifecycle ─────────────────────────────────────────────────────────

    @classmethod
    def open(cls, cfg, *, config_path, verbose: bool = False, dry_run_arg: bool | None = None,
             spawn: Callable[[list[str]], Proc] = spawn_child,
             now: Callable[[], dt.datetime] = downloads.utcnow,
             mono: Callable[[], float] = time.monotonic,
             disk_free: Callable[[object], int] = _disk_free) -> Pump:
        """Read the file, reconcile what the last process left, store once.

        The defaults are bound when this method is defined, at import, so a
        test that patches the global time module afterwards (test_cli's clock
        fixture does) can never drive the pump by accident. Tests that mean
        to drive it pass their own clocks.
        """
        pump = cls(cfg, config_path=config_path, verbose=verbose, dry_run_arg=dry_run_arg,
                   spawn=spawn, now=now, mono=mono, disk_free=disk_free)
        now_ = pump._now()
        pump.snap = downloads.load(pump.path, now_, retry_days=cfg.probe_retry_days, owner=True)
        pump._reconcile(cfg, now_)
        if pump._store(cfg):
            pump._delete_orphan_reports()
        return pump

    def _reconcile(self, cfg, now: dt.datetime) -> None:
        """What a restart found: entries the file says are running or
        importing, and no process behind any of them.

        Nothing is looked up or signalled. When the container's init exits the
        kernel kills everything in its PID namespace, and outside docker each
        child's watchdog kills its own group within seconds of its parent
        going, so every one of these is already dead. A pid field in the file
        is ignored by downloads.load in any case. Each entry is judged the way
        a reap would judge it, with cause "restart": its report if it finished,
        the staging sweep if it got as far as a file, otherwise back to waiting
        with started_at kept (the cap carries on counting) and its temp files
        kept, so yt-dlp resumes from the .part.
        """
        for entry in list(self.snap.entries.values()):
            if entry.state not in ("running", "importing"):
                continue
            try:
                report = read_report(self.child_dir, entry.token, entry)
                evidence = self._evidence(cfg, entry)
                transition = classify(entry, None, "restart", report, evidence, 0.0,
                                      self._cap(cfg))
                self._finish(cfg, entry, transition, live=None, report=report,
                             evidence=evidence, now=now)
            except Exception:
                log.exception("download queue: couldn't reconcile %s; it goes back to waiting",
                              entry.key)
                self._interrupt(entry)

    def _delete_orphan_reports(self) -> None:
        """Report files no entry owns: left by a child whose entry has ended,
        or by a crash. Only regular files named exactly like a report (or one
        mid-write); anything else in the directory is somebody else's."""
        in_use = {e.token for e in self.snap.entries.values() if e.token}
        try:
            names = os.listdir(self.child_dir)
        except OSError:
            return
        for name in names:
            if not downloads.REPORT_NAME.fullmatch(name) or name[:16] in in_use:
                continue
            path = self.child_dir / name
            try:
                if stat.S_ISREG(os.lstat(path).st_mode):
                    os.unlink(path)
            except OSError as exc:
                log.debug("download queue: couldn't delete the old report %s: %s", name, exc)

    def close(self) -> None:
        """Let go of the pump. The loop drops it only once it's empty, so this
        stops nothing in practice; if anything were still live, it is stopped
        as on any other exit path rather than left unreaped."""
        if self._live:
            self.stop_all("exit")

    # ── the Queue a Runner asks ──────────────────────────────────────────

    def admitting(self, cfg) -> bool:
        return downloads.enabled(cfg)

    def partition(self, tvdb_id: int, wanted: Sequence) -> tuple[list, list]:
        return downloads.partition(self.snap, tvdb_id, wanted)

    def excluded_videos(self) -> frozenset[str]:
        return downloads.excluded_videos(self.snap, self._now())

    def dead_for(self, key: str):
        return downloads.dead_for(self.snap, key, self._now())

    def temp_stems(self) -> frozenset[str]:
        return downloads.temp_stems(self.snap)

    def owned_stems(self) -> frozenset[str]:
        return downloads.owned_stems(self.snap)

    def entry_for(self, key: str) -> Entry | None:
        return downloads.entry_for(self.snap, key)

    def last_failure(self, key: str):
        return downloads.last_failure(self.snap, key)

    def _counts(self, cfg) -> dict:
        tally = downloads.tally(self.snap)
        return {"waiting": tally["waiting"],
                "downloading": tally["running"] + tally["importing"],
                "limit": cfg.queue.limit}

    def offer(self, cfg, offer: Offer) -> Verdict:
        """Admit a match, or say why not. Stored before it answers.

        The entry is built through validate_entry, the file's own rules, so a
        match that couldn't be written down (a release name over STEM_BYTES,
        say) is `unusable` rather than admitted into memory and dropped by
        the next open. An episode already in the queue keeps its place: a
        running or importing one is never touched, and a waiting one is only
        replaced by a person (a manual grab), never by a scan that happened to
        match it again. A replacement keeps kills, started_at and interrupted
        only when it's the same video; a different video is a fresh attempt
        and owes nothing to the old one's cap or kills. The limit binds
        everything but a manual grab, which a person is waiting on.
        """
        self._cfg = cfg
        now = self._now()
        entry = downloads.entry_from_offer(offer, now, secrets.token_hex(8))
        if entry is None:
            return Verdict(downloads.UNUSABLE, **self._counts(cfg))
        existing = self.snap.entries.get(entry.key)
        if existing is not None:
            if existing.state != "waiting" or offer.origin != "manual":
                return Verdict(downloads.HELD, entry=existing, **self._counts(cfg))
            if (existing.source, existing.video_id) == (entry.source, entry.video_id):
                entry.kills = existing.kills
                entry.started_at = existing.started_at
                entry.interrupted = existing.interrupted
        elif (offer.origin != "manual"
              and downloads.unfinished(self.snap, self.child_dir) >= cfg.queue.limit):
            return Verdict(downloads.FULL, **self._counts(cfg))
        self.snap.entries[entry.key] = entry
        if not self._store(cfg):
            # admitted only if it's written down: an entry in memory alone
            # would start, and a crash would forget it had
            if existing is not None:
                self.snap.entries[entry.key] = existing
            else:
                del self.snap.entries[entry.key]
            return Verdict(downloads.UNSAVED, **self._counts(cfg))
        log.info("download queue: queued %s %s (%s:%s, %s)", entry.series_title, entry.ident,
                 entry.source, entry.video_id, entry.origin)
        return Verdict(downloads.QUEUED, entry=entry, **self._counts(cfg))

    def promote(self, key: str, origin: str) -> None:
        """A Run now that finds its episode already waiting from a scan moves
        it up to Run now's tier: the operator's "Run now goes to the front".
        Only upwards, and only from cycle to run-now: a manual entry is a
        different kind of entry (no source type, no provider login), not a
        higher rank of the same one."""
        entry = self.snap.entries.get(key)
        if entry is None or entry.state != "waiting" or entry.origin != "cycle" or origin != "run-now":
            return
        entry.origin = "run-now"
        if not self._store(self._cfg):
            entry.origin = "cycle"

    # ── one tick ─────────────────────────────────────────────────────────

    def tick(self, cfg) -> None:
        """One round: reap, observe, enforce, asks, tidy, start, store.

        Never raises into the loop: each step is its own try, so a bug or a
        bad file in one costs that step this tick and nothing else. Reaping
        and enforcing come first because they're what keep the cap bounded;
        starting comes last because it's the one that can wait.
        """
        self._cfg = cfg
        dirty = False
        for step in (self._reap_step, self._observe_step, self._enforce_step,
                     self._asks_step, self._tidy_step, self._start_step):
            try:
                dirty = step(cfg) or dirty
            except Exception:
                log.exception("download queue: the %s step failed; carrying on",
                              step.__name__.strip("_").replace("_step", ""))
        try:
            # a failing store is retried every tick, changed or not: it's the
            # only way the queue learns /config can be written again
            if dirty or not self._store_ok:
                self._store(cfg)
        except Exception:
            log.exception("download queue: the store failed; carrying on")

    def _reap_step(self, cfg) -> bool:
        changed = False
        for key, live in list(self._live.items()):
            try:
                rc = live.proc.exited()
            except Exception:
                log.exception("download queue: couldn't check the child for %s", key)
                continue
            if rc is None:
                continue
            self._reap(cfg, key, live, rc)
            changed = True
        return changed

    def _reap(self, cfg, key: str, live: Live, rc: int) -> None:
        """One exited child: sweep its group, reap it, judge it, act on it.

        The sweep is one more SIGKILL to the whole group, sent while the
        leader is still an unreaped zombie holding the group's id, so it can
        only reach processes of ours: it's for an ffmpeg that outlived
        yt-dlp. After reap() the handle is dropped and never signalled again.
        """
        try:
            live.proc.signal_group(SIGKILL)
        except Exception:
            log.debug("download queue: the exit sweep for %s failed", key, exc_info=True)
        try:
            rc = live.proc.reap()
        except Exception:
            log.exception("download queue: couldn't reap the child for %s", key)
        del self._live[key]
        entry = self.snap.entries.get(key)
        if entry is None or entry.token != live.token:
            return
        # From here the child is gone and forgotten, so whatever goes wrong
        # judging it, the entry mustn't stay running: nothing would ever
        # look at it again until a restart. The reap and enforce steps walk
        # only the live children, so it would sit there holding its place
        # in the limit, its provider's concurrency and its temp stem, and
        # the page would show a download that isn't happening. Reading the
        # report or listing staging is where it goes wrong in practice (a
        # stale NFS handle, a staging dir somebody chmodded), and the answer
        # is reconcile's: back to waiting to resume, started_at kept, so the
        # cap still counts what the attempt has used.
        try:
            now = self._now()
            report = read_report(self.child_dir, live.token, entry)
            evidence = self._evidence(cfg, entry)
            elapsed = live.elapsed_at_spawn + (self._mono() - live.spawn_mono)
            transition = classify(entry, rc, live.cause, report, evidence, elapsed,
                                  self._cap(cfg))
            log.info("download queue: %s %s ended (exit %s): %s, %s", entry.series_title,
                     entry.ident, rc, transition.rule, transition.detail)
            self._finish(cfg, entry, transition, live=live, report=report, evidence=evidence,
                         now=now)
        except Exception:
            log.exception("download queue: couldn't tell how %s %s ended; it goes back to "
                          "waiting", entry.series_title, entry.ident)
            # only if _finish didn't get as far as moving it on: an entry it
            # already ended or sent back to waiting is left as it put it
            if self.snap.entries.get(key) is entry and entry.state in ("running", "importing"):
                self._interrupt(entry)

    def _observe_step(self, cfg) -> bool:
        """T6: a child that says it's importing gives up its place in the
        limit, and from here the import cap applies instead of the download
        cap. Only with a final_name read_report believes: the entry's own
        release name plus a media suffix."""
        changed = False
        for key, live in self._live.items():
            entry = self.snap.entries.get(key)
            if entry is None or entry.state != "running":
                continue
            report = read_report(self.child_dir, live.token, entry)
            if report is not None and report.phase == "importing" and report.final_name:
                entry.state = "importing"
                live.import_mono = self._mono()
                changed = True
        return changed

    def _enforce_step(self, cfg) -> bool:
        """T7: the caps, on the monotonic clock, from memory only.

        The download cap is read from the cfg each tick is handed, which
        between cycles is config.yml as it is now (the loop's _wait re-reads
        it when it changes), so raising max_hours spares a download that's
        running and lowering it kills at the next tick. The pump itself
        never reads the file: a tick from a stale cfg is the caller's to
        prevent. elapsed is the time used before this child started
        plus the monotonic time since, so a wall-clock jump moves nothing.
        Nothing here needs the store: an unwritable /config must never be
        what keeps a download alive past its cap.
        """
        cap = self._cap(cfg)
        for key, live in self._live.items():
            entry = self.snap.entries.get(key)
            if entry is None:
                continue
            mono = self._mono()
            if live.cause is None:
                if entry.state == "running":
                    elapsed = live.elapsed_at_spawn + (mono - live.spawn_mono)
                    if elapsed >= cap:
                        log.warning("download queue: %s %s (%s:%s) is over the %s cap; stopping it",
                                    entry.series_title, entry.ident, entry.source,
                                    entry.video_id, _hours(cfg))
                        self._term(live, "cap")
                elif (entry.state == "importing" and live.import_mono is not None
                      and mono - live.import_mono >= IMPORT_CAP_SECONDS):
                    log.warning("download queue: %s %s has been importing for an hour; "
                                "leaving it to the staging sweep", entry.series_title, entry.ident)
                    self._term(live, "import-cap")
            elif not live.killed and mono - live.term_mono >= KILL_GRACE_SECONDS:
                live.proc.signal_group(SIGKILL)
                live.killed = True
        return False

    def _term(self, live: Live, cause: str) -> None:
        live.cause = cause
        live.term_mono = self._mono()
        live.proc.signal_group(SIGTERM)

    def _asks_step(self, cfg) -> bool:
        """The web's cancels and forgives (§C.7).

        A cancel names an entry by its random id, and only a waiting entry is
        cancelled: a running one is a download the web can't see the inside
        of, and stopping it would be a kill in all but name. A scheduled
        entry's video goes in the dead memory as "cancelled", or the next
        hourly scan would match it again and the button would have done
        nothing; "Try it again" (a forgive) is the way back. A manual entry
        was one person's paste and has nothing to skip; its grab is told it
        was cancelled instead.
        """
        asks = downloads.take_asks(self.asks_file)
        if not asks:
            return False
        now = self._now()
        changed = False
        by_id = {e.id: e for e in self.snap.entries.values()}
        for entry_id in asks.cancel:
            entry = by_id.get(entry_id)
            if entry is None:
                continue
            if entry.state != "waiting":
                log.info("download queue: not cancelling %s %s: it's %s", entry.series_title,
                         entry.ident, entry.state)
                continue
            if entry.origin == "manual":
                detail = "cancelled on the Manual grab page"
            else:
                record = downloads.remember_dead(self.snap, entry, "cancelled", now,
                                                 cfg.probe_retry_days)
                detail = ("cancelled by hand; this video is skipped until "
                          f"{downloads.skip_day(record.until)}")
            log.info("download queue: cancelled %s %s", entry.series_title, entry.ident)
            self._end(cfg, entry, "cancelled", detail, now)
            changed = True
        for video in asks.forgive:
            if self.snap.dead.pop(video, None) is not None:
                log.info("download queue: %s may be matched again", video)
                changed = True
        return changed

    def _tidy_step(self, cfg) -> bool:
        return downloads.prune(self.snap, self._now())

    def _hold(self, cfg) -> str:
        """Why nothing starts, for the page; "" when starts may happen."""
        if self._dry(cfg):
            return "dry run"
        if self.draining:
            return "yt-dlp update"
        try:
            free = self._disk_free(cfg.staging_dir)
        except Exception as exc:
            # a gate that can't be read doesn't close: the guard failing is
            # not the disk filling, and blocking on it would strand the queue
            log.debug("download queue: couldn't read free space in staging: %s", exc)
            return ""
        if free < MIN_FREE_BYTES:
            return f"low disk: {free / 1e9:.1f} GB free in staging"
        return ""

    def _start_step(self, cfg) -> bool:
        """T4 and T3: kill what's already over its cap, start what may start.

        Skipped entirely in dry run, while draining for a yt-dlp update, while
        staging is low on space and while the store is failing. For the first
        three the reason is what the page shows as `holding`. The fourth can't
        be shown there: `holding` reaches the page only through the file that
        can't be written, so the log is where it's said, once per streak (see
        _store). An entry that came back from a
        restart already past its cap is killed here, at its first chance to
        start, without a spawn (T4): the box was off for longer than the cap,
        and this is that attempt's kill.
        """
        changed = False
        hold = self._hold(cfg)
        if self.snap.holding != hold:
            self.snap.holding = hold
            changed = True
        if hold:
            return changed
        if not self._store_ok and not self._store(cfg):
            return changed
        now = self._now()
        cap = self._cap(cfg)
        for entry in list(self.snap.entries.values()):
            if (entry.state == "waiting" and entry.started_at is not None
                    and (now - entry.started_at).total_seconds() >= cap):
                log.warning("download queue: %s %s (%s:%s) went over the %s cap while it "
                            "wasn't running", entry.series_title, entry.ident, entry.source,
                            entry.video_id, _hours(cfg))
                self._kill(cfg, entry, now)
                changed = True
        if changed and not self._store(cfg):
            return changed
        for entry in next_starts(self.snap.entries.values(), self.snap.last_start,
                                 self._mono_start, cfg, now, self._mono()):
            if not self._start(cfg, entry, now):
                break
        return changed

    def _start(self, cfg, entry: Entry, now: dt.datetime) -> bool:
        """T3, and T3a if the child can't be started or can't be told what to
        do. False when the write-ahead store failed, which stops this tick's
        starts: every later one would fail the same way.
        """
        provider = entry.provider
        # Looked at before anything is changed. Everything between the first
        # change below and the store is undone if the store fails, and none
        # of it can raise; a listing of staging can, and one that escaped
        # from the middle would leave a waiting entry carrying a started_at
        # for a start that never happened. The next store would write it,
        # and the cap would then run down on a download nobody started.
        prior = self._identity(cfg, entry)
        before = (entry.started_at, entry.prior)
        prev_last = self.snap.last_start.get(provider)
        prev_mono = self._mono_start.get(provider)
        entry.started_at = entry.started_at or now
        entry.token = secrets.token_hex(8)
        entry.prior = prior
        entry.state = "running"
        self.snap.last_start[provider] = now
        if not self._store(cfg):
            entry.state, entry.token = "waiting", None
            entry.started_at, entry.prior = before
            if prev_last is None:
                self.snap.last_start.pop(provider, None)
            else:
                self.snap.last_start[provider] = prev_last
            return False
        mono = self._mono()
        self._mono_start[provider] = mono
        self._starter[provider] = entry.token
        elapsed = max(0.0, (now - entry.started_at).total_seconds())
        live = Live(proc=None, token=entry.token, provider=provider, spawn_mono=mono,
                    elapsed_at_spawn=elapsed, prev_last_start=prev_last, prev_mono=prev_mono,
                    prev_started_at=before[0])
        # every other active entry's temp files, waiting ones included: an
        # interrupted entry's .part is what it resumes from, and the child's
        # stale cleanup would otherwise take it for dead
        protect = {e.temp_stem for e in self.snap.entries.values() if e is not entry}
        try:
            payload = downloads.child_payload(entry, protect)
        except ValueError as exc:
            log.warning("download queue: can't start %s %s: %s", entry.series_title, entry.ident, exc)
            self._unstart(cfg, entry, before)
            return True
        argv = [sys.executable, "-m", "reefarr", "-c", self._config_path,
                *(["-v"] if self._verbose else []), "fetch-one"]
        try:
            proc = self._spawn(argv)
        except Exception as exc:
            # no process exists, so there's nothing to reap. last_start is
            # kept: a fork that failed for want of memory shouldn't be
            # retried the moment the tick comes round again
            log.warning("download queue: couldn't start a download for %s %s: %s",
                        entry.series_title, entry.ident, exc)
            self._unstart(cfg, entry, before)
            return True
        # registered before the write, so whatever happens next this handle
        # is one the pump knows it has to reap
        live.proc = proc
        self._live[entry.key] = live
        try:
            proc.send(payload)
        except Exception as exc:
            # the process exists (it died, most likely while importing), so
            # it's killed and reaped here rather than leaked unreaped
            log.warning("download queue: the download for %s %s died before it was told "
                        "what to fetch: %s", entry.series_title, entry.ident, exc)
            try:
                proc.signal_group(SIGKILL)
            except Exception:
                log.debug("download queue: couldn't kill a child that wouldn't listen",
                          exc_info=True)
            try:
                proc.reap()
            except Exception:
                log.exception("download queue: couldn't reap a child that wouldn't listen")
            del self._live[entry.key]
            self._unstart(cfg, entry, before)
            return True
        log.info("download queue: started %s %s (%s:%s)", entry.series_title, entry.ident,
                 entry.source, entry.video_id)
        return True

    def _unstart(self, cfg, entry: Entry, before) -> None:
        """T3a: back to waiting as it was, the gap kept. started_at goes back
        too: nothing was downloaded, and a fork that fails for a day mustn't
        use up the cap and end in a kill."""
        entry.state, entry.token = "waiting", None
        entry.started_at, entry.prior = before
        self._store(cfg)

    # ── what happens to an ended attempt ─────────────────────────────────

    def _finish(self, cfg, entry: Entry, t: Transition, *, live: Live | None, report,
                evidence: Path | None, now: dt.datetime) -> None:
        """Act on classify()'s answer. The side effects run in a fixed order
        (ledger, notify, manual record, then the store the caller makes, then
        the report deleted), so a crash anywhere replays from the report and
        each step is safe to run twice: the ledger record is idempotent,
        notify de-duplicates by name and mtime, and a manual record may be
        written twice, which was chosen over losing it."""
        if entry.token:
            self._reports_to_delete.add(entry.token)
        if t.kind in (GRABBED, UNIMPORTED):
            name = (report.final_name if report is not None and report.final_name
                    else evidence.name if evidence is not None else None)
            self._record_ledger(cfg, entry, name)
            if t.kind == UNIMPORTED:
                self._notify_stuck(cfg, entry, name, t.detail)
            detail = f"{name}: {t.detail}" if t.kind == UNIMPORTED and name else t.detail
            self._end(cfg, entry, t.kind, detail, now)
        elif t.kind == FAILED:
            # an ordinary failure: kills untouched, no dead memory, and its
            # temp files kept, since they age out in 6 h once nothing
            # protects them and the next scan's retry may resume from them
            self._end(cfg, entry, FAILED, t.detail, now)
        elif t.kind == REFUSED:
            self._give_gap_back(entry, live)
            self._end(cfg, entry, REFUSED, t.detail, now)
        elif t.kind == RETRY:
            self._give_gap_back(entry, live)
            entry.state, entry.token, entry.prior = "waiting", None, None
            entry.not_before = now + dt.timedelta(seconds=RETRY_SECONDS)
            if live is not None:
                entry.started_at = live.prev_started_at
        elif t.kind == KILL:
            self._kill(cfg, entry, now)
        else:
            self._interrupt(entry)

    def _interrupt(self, entry: Entry) -> None:
        """T15: back to waiting to resume. started_at kept (the cap is for the
        attempt, and a restart doesn't start a new one), temp files kept."""
        entry.state, entry.token = "waiting", None
        entry.interrupted = min(entry.interrupted + 1, downloads.INTERRUPTED_MAX)

    def _give_gap_back(self, entry: Entry, live: Live | None) -> None:
        """Exits 21 and 22 asked the provider nothing, so the start they made
        isn't charged to the gap: last_start goes back to what it was, unless
        a later start of the same provider has moved it since. Reconcile has
        no Live and so nothing to give back; a restart costs one gap."""
        if live is None or self._starter.get(live.provider) != live.token:
            return
        if live.prev_last_start is None:
            self.snap.last_start.pop(live.provider, None)
        else:
            self.snap.last_start[live.provider] = live.prev_last_start
        if live.prev_mono is None:
            self._mono_start.pop(live.provider, None)
        else:
            self._mono_start[live.provider] = live.prev_mono
        self._starter.pop(live.provider, None)

    def _kill(self, cfg, entry: Entry, now: dt.datetime) -> None:
        """T10 or T11: a cap kill, from a reap or from T4.

        Only a kill by the cap counts toward "retry once, then skip". It's the
        one failure that holds a place for a whole day, which is what the dead
        memory is there to stop; an ordinary failure ends in seconds, and is
        mostly transient. The first kill retries from the start with its temp
        files deleted, so the retry is a genuinely fresh attempt with its own
        cap; the second ends the entry and skips the video for
        probe_retry_days under provider:video_id, so the next scan picks a
        different upload of the episode if one matches.
        """
        self._delete_debris(cfg, entry)
        hours = _hours(cfg)
        if entry.kills >= 1:
            record = downloads.remember_dead(self.snap, entry, "killed", now, cfg.probe_retry_days)
            detail = f"went over the {hours} cap twice; skipped until {downloads.skip_day(record.until)}"
            log.warning("download queue: %s %s (%s) %s", entry.series_title, entry.ident,
                        record.video, detail)
            self._end(cfg, entry, KILL, detail, now)
            return
        detail = f"went over the {hours} cap; trying once more from the start"
        log.warning("download queue: %s %s (%s:%s) %s", entry.series_title, entry.ident,
                    entry.source, entry.video_id, detail)
        entry.state, entry.kills = "waiting", 1
        entry.started_at = entry.token = entry.not_before = None
        entry.prior = None
        # the restarts that stopped the attempt just killed were that
        # attempt's; the retry resumes nothing, so it has none yet
        entry.interrupted = 0
        downloads.add_event(self.snap, downloads.event_for(entry, KILL, detail, now))

    def _delete_debris(self, cfg, entry: Entry) -> None:
        """A killed entry's own temp files, by exact name, and nothing else.

        The temp stem itself and every name that starts with it plus a dot:
        .part, .part-FragN, .ytdl, .fNNN.*, .temp.*. Not a prefix glob:
        ".tvg-youtube-abc" must not take ".tvg-youtube-abcd.part". A finished
        file never starts with .tvg-. Only regular files and symlinks, and a
        symlink is unlinked without being followed. Nothing at all when
        another active entry shares the temp stem (a second episode queued
        from one video): those files are its to resume from.
        """
        stem = entry.temp_stem
        if any(e is not entry and e.temp_stem == stem for e in self.snap.entries.values()):
            return
        directory = Path(cfg.staging_dir)
        try:
            names = os.listdir(directory)
        except OSError:
            return
        for name in names:
            if name != stem and not name.startswith(stem + "."):
                continue
            path = directory / name
            try:
                mode = os.lstat(path).st_mode
                if stat.S_ISREG(mode) or stat.S_ISLNK(mode):
                    os.unlink(path)
            except OSError as exc:
                log.debug("download queue: couldn't delete %s: %s", name, exc)

    def _end(self, cfg, entry: Entry, state: str, detail: str, now: dt.datetime) -> None:
        """An entry's last transition: the manual grab told, the download history
        added to, the entry removed, the event recorded. The caller's store makes
        the last two so.

        The history is written here and at once (history.note, which never
        raises), not by the store: it is a file of its own, which the Runner
        writes too. A crash before the store replays the reap and this with it,
        which is a second event for the same download; the page counts episodes,
        not events, so the count is the same."""
        if entry.origin == "manual":
            try:
                manualgrab.record(cfg.manual_file, {
                    "url": entry.url, "series_title": entry.series_title,
                    "season": entry.season, "episode": entry.episode,
                    "episode_title": entry.episode_title, "release": entry.stem,
                    "state": state, "detail": detail, "key": entry.key,
                })
            except Exception:
                log.exception("download queue: couldn't record the manual grab's outcome")
        # a cancel is somebody's own choice, not a download ending, and has no
        # outcome there (history.outcome_of)
        outcome = history.outcome_of(state)
        if outcome is not None:
            history.note(history.path_for(cfg), tvdb_id=entry.tvdb_id, series_title=entry.series_title,
                         season=entry.season, number=entry.episode, episode_title=entry.episode_title,
                         outcome=outcome, source=entry.source, origin=entry.origin,
                         detail=detail, now=now)
        self.snap.entries.pop(entry.key, None)
        downloads.add_event(self.snap, downloads.event_for(entry, state, detail, now))

    def _record_ledger(self, cfg, entry: Entry, name: str | None) -> None:
        """Which video the file in staging came from, so the next Run's reuse
        check and the sweep know it's this video and not a same-named stranger.
        Only if the file is still there: an imported one has left, and
        Ledger.save forgets absent names anyway. Guarded, because
        a ledger record is a nicety (Ledger reads an undecodable file as empty, and
        this then writes over it), and losing one costs a re-download, never a
        wrong import.
        The is_file() is inside the guard too: it's a stat of staging, which
        can fail on its own, and a ledger line isn't worth failing a reap."""
        if not name:
            return
        try:
            if not (Path(cfg.staging_dir) / name).is_file():
                return
            ledger = staging.Ledger(staging.ledger_path(cfg))
            ledger.record(name, f"{entry.source}:{entry.video_id}")
            ledger.save(Path(cfg.staging_dir))
        except Exception as exc:
            level = logging.DEBUG if self._ledger_warned else logging.WARNING
            self._ledger_warned = True
            log.log(level, "download queue: couldn't record %s in the staging ledger: %s", name, exc)

    def _notify_stuck(self, cfg, entry: Entry, name: str | None, detail: str) -> None:
        """A stuck import, told the way a Runner tells one. Not in dry run,
        which sends nothing. Never overlaps a Runner's flush (R2), and
        .notified.json is loaded at flush time, so there's no clobber. The cfg
        it is ticked with carries the loop's memory of what a store that can't
        be saved has missed (notify.Notified), so what this sends is not sent
        again by the next cycle's sweep."""
        if not name or self._dry(cfg):
            return
        try:
            notifier = Notifier(cfg)
            notifier.saw(name, staging.Import("stuck", detail), found_by="import",
                         series=entry.series_title, episode=entry.ident, tvdb_id=entry.tvdb_id)
            notifier.flush()
        except Exception:
            log.exception("download queue: couldn't send the stuck-import notification")

    # ── drain and exit ───────────────────────────────────────────────────

    def begin_drain(self, deadline: float) -> None:
        """A yt-dlp update is waiting: start nothing until the live children
        finish or `deadline` (on this pump's monotonic clock) passes. pip
        mustn't run under a live yt-dlp, which imports its modules lazily."""
        self.draining = True
        self._drain_deadline = deadline

    def drain_done(self) -> bool:
        return (not self._live or self._drain_deadline is None
                or self._mono() >= self._drain_deadline)

    def end_drain(self) -> None:
        self.draining = False
        self._drain_deadline = None

    def live(self) -> int:
        """How many children are running (unreaped)."""
        return len(self._live)

    def empty(self) -> bool:
        """Nothing queued and nothing running: a pump the loop can drop."""
        return not self.snap.entries and not self._live

    def stop_all(self, cause: str, *, sleep: Callable[[float], None] = time.sleep) -> None:
        """The blocking form of a stop, for exit paths only: TERM every child,
        poll every 0.2 s for up to 10 s, KILL what's left, then sweep and reap
        each one and judge it as a reap would. A child stopped this way is
        interrupted (T15), back to waiting with started_at and its temp files
        kept, unless it had already finished or been capped. Never raises.

        `sleep` is bound when this is defined, like open()'s clocks. The wait
        is counted in polls rather than measured, so it ends after 50 of them
        whatever any clock says.
        """
        cfg = self._cfg
        for live in self._live.values():
            try:
                if live.proc.exited() is None:
                    if live.cause is None:
                        live.cause = cause
                        live.term_mono = self._mono()
                    live.proc.signal_group(SIGTERM)
            except Exception:
                log.exception("download queue: couldn't stop a child")
        for _ in range(int(KILL_GRACE_SECONDS / STOP_POLL_SECONDS)):
            if all(self._exited(live) for live in self._live.values()):
                break
            sleep(STOP_POLL_SECONDS)
        for live in self._live.values():
            if not self._exited(live):
                try:
                    live.proc.signal_group(SIGKILL)
                    live.killed = True
                except Exception:
                    log.exception("download queue: couldn't kill a child")
        for key, live in list(self._live.items()):
            try:
                # -SIGKILL only stands in until reap() returns the real
                # status. Every child has either exited or been sent KILL
                # by now, so reap() waits on an exit already on its way
                self._reap(cfg, key, live, -SIGKILL)
            except Exception:
                log.exception("download queue: couldn't finish stopping %s", key)
                self._live.pop(key, None)
        try:
            self._store(cfg)
        except Exception:
            log.exception("download queue: the store after stopping failed")

    @staticmethod
    def _exited(live: Live) -> bool:
        try:
            return live.proc.exited() is not None
        except Exception:
            return True

    # ── small things ─────────────────────────────────────────────────────

    def _dry(self, cfg) -> bool:
        # the command line's --dry-run when given, else config.yml's, the
        # Runner's own rule; read each time, so a config edit counts
        if self._dry_run_arg is not None:
            return bool(self._dry_run_arg)
        return bool(getattr(cfg, "dry_run", False))

    @staticmethod
    def _cap(cfg) -> float:
        return float(cfg.queue.max_hours) * 3600

    def _identity(self, cfg, entry: Entry):
        """What's in staging under the entry's release name at spawn, so the
        reap can tell a file this attempt produced from one that was there
        already: the finished file's identity, None when there's no such
        file, or PRIOR_UNKNOWN when staging couldn't be listed.

        Unknown is the honest answer to a listing that failed, and it's the
        one that can't mislead: the reap then takes only the child's report
        as evidence. None would say "nothing was there", and a stale file
        that was there all along would pass for this attempt's download."""
        try:
            path = staging.staged(Path(cfg.staging_dir), entry.stem)
        except OSError as exc:
            log.warning("download queue: couldn't look in staging before starting %s %s (%s); "
                        "only its report will say whether it downloaded",
                        entry.series_title, entry.ident, exc)
            return downloads.PRIOR_UNKNOWN
        return None if path is None else _file_identity(path)

    def _evidence(self, cfg, entry: Entry) -> Path | None:
        """The staged file that proves this attempt downloaded, or None.

        A finished file under the release name whose identity isn't the one
        recorded at spawn. download() unlinks the old file and renames the new
        one into place, so a finished download is always a new inode; no clock
        is compared, so a staging mount on another machine's clock can't fool
        it. An unknown `prior` (a hand edit, or a staging that couldn't be
        listed at spawn) means only the report counts.

        A listing that fails here raises rather than answering None: "no
        evidence" would be a guess, and a wrong one turns a finished download
        into a kill. The reap sends the entry back to waiting instead."""
        if entry.prior == downloads.PRIOR_UNKNOWN:
            return None
        path = staging.staged(Path(cfg.staging_dir), entry.stem)
        if path is None:
            return None
        if entry.prior is not None and _file_identity(path) == tuple(entry.prior):
            return None
        return path

    def _store(self, cfg) -> bool:
        """Write the whole snapshot through, and keep the once-per-streak log
        of an unwritable /config. Reports of ended entries are deleted only
        after the store that ends them."""
        self.snap.updated = self._now()
        self.snap.admitting = downloads.enabled(cfg)
        ok = downloads.store(self.path, self.snap)
        if ok:
            if not self._store_ok:
                log.info("download queue: %s saved again", self.path)
            self._store_ok = True
            # every token here belonged to an attempt that has ended, and a
            # new attempt always draws a fresh one, so none can be live
            for token in list(self._reports_to_delete):
                self._delete_report(token)
            self._reports_to_delete.clear()
        else:
            if self._store_ok:
                log.warning("download queue: can't save %s (is /config full or read-only?) — "
                            "starting nothing new until it can; running downloads carry on",
                            self.path)
            self._store_ok = False
        return ok

    def _delete_report(self, token: str) -> None:
        try:
            path = downloads.report_path(self.child_dir, token)
        except ValueError:
            return
        for victim in (path, path.with_name(path.name + ".tmp")):
            try:
                os.unlink(victim)
            except FileNotFoundError:
                pass
            except OSError as exc:
                log.debug("download queue: couldn't delete the report %s: %s", victim.name, exc)


def _file_identity(path: Path) -> tuple[int, int] | None:
    """(st_ino, st_mtime_ns), or None if it has gone since it was listed.
    lstat, so a link is judged as itself, not as whatever it points at."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return (st.st_ino, st.st_mtime_ns)


def _hours(cfg) -> str:
    return f"{float(cfg.queue.max_hours):g}h"
