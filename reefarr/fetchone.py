"""One queued download, in a process of its own: fetch it, hand it to Sonarr, say how it went.

The pump starts one of these per download (`reefarr -c config.yml
fetch-one`, a subcommand --help doesn't list) and kills it by killing its
process group. A process, because a thread can't be stopped: yt-dlp runs
in-process with no deadline, and an abandoned yt-dlp thread goes on writing
the very temp files a retry would reuse. Ending the group ends yt-dlp's
fragment threads and its ffmpeg with it. See pump.py for the other half.

What it writes, and what it doesn't
-----------------------------------
Its own report, .downloads.d/<token>.json, and staging: its temp files, the
rename of the finished one, and download()'s usual sweep of other downloads'
temps older than six hours, which leaves every sibling the payload names in
`protect` alone. Nothing else. Not the ledger, not .notified.json, not the
status, progress, probe or catalogue caches, not .manual.json or
.downloads.json, and it never builds a Notifier. On the loop's side each of
those has one writer at a time: a Runner, or the pump between Runners
(pump.py says why that makes a merge-on-save unnecessary). A child writing
any of them would race a Runner that loaded the same file a minute earlier.
So the child says what happened, and the pump, when it reaps the child, does
the recording: the ledger, the stuck-file notification, the manual grab's
outcome.

The login is resolved here and never received
---------------------------------------------
The payload on stdin is the entry's identity and nothing that could resolve
to a login: a source type and its stored yt-dlp block. A scheduled entry's
options are rebuilt here by sources.resolve_opts, the same code build() uses,
provider layer, source layer and then the login from credentials.get (the
environment or the credential file). A password is never in the queue file,
the payload, argv or a report, so it's never anywhere the web container can
read or `ps` can show. A manual grab gets ytdlopts.resolve of the grab's own
block, which is runner.grab_manual's rule, and no login, but for one: an
address that is exactly a 10 episode's, while config.yml's
manual_grab.tenplay_login is on, gets the 10 login and yt-dlp's
allowed_extractors held to 10's extractor (sources.manual_login), looked up
here the same way.

A login is only resolved for an address on its own provider's site, though.
Inline that can't go wrong: a CuriosityStream candidate's URL is always
VIDEO_URL. A queued entry is a stored record, and the file is hand-editable,
so an entry can say curiositystream and carry the address of any site
check_url accepts. yt-dlp picks the extractor by the address, not by the
type, and an extractor with a login of its own posts whatever username and
password it's given to its own site. That would hand the CuriosityStream
login, which may only exist in the container's environment, to whoever
wrote the file. So an entry of a type with a login whose address isn't that
provider's is refused before anything is resolved (_foreign_address).


Sonarr is asked again at the start, not trusted from the enqueue
----------------------------------------------------------------
An entry can wait hours for its turn behind a provider's gap. In that time
somebody can fill the episode by hand, unmonitor the series, or take it out
of config.yml, and downloading it anyway is a day of somebody else's
bandwidth for a file Sonarr will refuse. So the first thing the child does
with the network is ask Sonarr, with a Sonarr of its own. Nothing here, or
anywhere in the queue, calls a path that adds a series. A manual grab only
needs the series and episode to exist, grab_manual's rule: the grab page
offers "has a file already" on purpose, and a person asked.

The exit code is the contract
-----------------------------
    0   EXIT_OK           downloaded, and the import was tried; the report says how it went
    20  EXIT_FAILED       the download failed
    21  EXIT_REFUSED      nothing was asked of the provider: the payload was unusable,
                          its address isn't on its login's site, or Sonarr (or
                          config.yml) says the episode isn't wanted now
    22  EXIT_NOT_STARTED  nothing was asked of the provider: config.yml couldn't be
                          loaded, or Sonarr couldn't be asked
    other, or negative    a crash, or a signal

The code, not the report, is what the pump believes, because the report is a
file in /config and /config can be full. 21 and 22 are kept apart from 20
because they asked the provider nothing: neither is a failure, and neither
should cost the provider its gap. 21 writes a finished report saying why,
except for an unusable payload, which writes none, since there's no token it
can be trusted to name one with. 22 writes no finished report, so the code
alone decides it: after Sonarr failed to answer the report stays at
"starting", and a config.yml that won't load leaves none at all, since the
report's directory is read from it.

The heartbeat, and last_bytes_at
--------------------------------
The report is rewritten at most every 2 s while bytes arrive, always when the
phase changes, and every 15 s whatever happens, even with nothing arriving.
Those are two different facts. `updated` moving says the process is alive;
`last_bytes_at`, which moves only when downloaded_bytes grows, says the
download is. A download that trickles or stalls is alive with an old
last_bytes_at, and a child that died is neither, so the page can tell a slow
server from a dead process. yt-dlp calls the progress hook from its fragment
threads, and the heartbeat comes from the watchdog's, so every write holds
one lock.

The watchdog: an orphan check and a backstop
--------------------------------------------
A daemon thread that wakes every 5 s.

If the parent changes, the loop that started this download has gone, and
this is an orphan: it kills its own group. Inside docker that never matters,
because a stopped container takes every process with it. Outside docker a
restarted loop would start the same entry again, and two processes writing
one temp stem make a file neither of them finished.

The backstop is for a wedged loop. The pump kills a download at the cap, but
only from its ticks, and a tick waits for whatever the loop is doing, which is
unbounded when a probe hangs (pump.py, the latency bound). So the child kills
its own group at started_at + cap + 15 minutes, which only ever happens when
the loop has failed to for a quarter of an hour, and the pump reads that
death as a cap kill, not a failure, so retry-once-then-skip still holds when
the loop is wedged. It's armed only while download() runs: an import has its
own cap in the pump, and nothing else here can hang for long. The cap is read
again from config.yml at most every 5 minutes, keeping the last value that
loaded, and once more before it fires, because a cap raised to spare one slow
download would be no use if the download killed itself on the old one
regardless. The pump honours a raised cap on its next tick; this honours it
too.

No SIGTERM handler
------------------
None is installed, here or in the loop. The default action, ending the
process, is the one wanted. A handler that raised into yt-dlp would unwind
into ThreadPoolExecutor.shutdown(wait=True), which can wait for ever on a
fragment thread stuck on a silent socket, and the pump would then need its
KILL anyway.
"""

from __future__ import annotations

import datetime as dt
import logging
import math
import os
import signal
import threading
import time
import traceback
from pathlib import Path

from . import downloads, sources, staging, ytdlopts
from .config import Config
from .downloader import download
# the exit-code contract lives with the payload and report, in downloads.py,
# so the pump reading these and this module setting them can't drift apart
from .downloads import EXIT_FAILED, EXIT_NOT_STARTED, EXIT_OK, EXIT_REFUSED
from .sonarr import Sonarr
from .sources import Candidate

log = logging.getLogger(__name__)

# how often the watchdog looks: its parent, the backstop, and the heartbeat
WATCH_SECONDS = 5
# how far past the cap the child waits for the pump before killing itself.
# Long enough that a healthy loop always gets there first, since its ticks
# come seconds apart; short enough that a wedged one costs a quarter of an
# hour past the cap and not another day.
BACKSTOP_GRACE_SECONDS = 15 * 60
# config.yml read for a changed cap no more often than this. A read is cheap,
# but it's the same file the web container is writing, and five minutes is
# nothing against a cap measured in hours.
CAP_REREAD_SECONDS = 5 * 60
# the report while bytes are moving: often enough for the page's meter, and
# no more, because yt-dlp calls the hook far more often than that and the
# file sits on the same volume as config.yml
WRITE_SECONDS = 2
# ...and whatever happens. A sixth of progress.STALE_AFTER_SECONDS, the 90 s
# of silence after which the page stops believing a download strip, so a
# reader that allows anything like that never takes a live child for a dead one
HEARTBEAT_SECONDS = 15

FAILED_DETAIL = "download failed — the log says what yt-dlp refused"
# how much of an exception's text a failed report carries: enough to say what
# went wrong, well inside the reader's downloads.DETAIL_CHARS
_ERROR_CHARS = 300


# ── the report ───────────────────────────────────────────────────────────


def _bytes(value) -> int | None:
    """A byte count from yt-dlp as a whole number, or None. yt-dlp's are ints
    almost always; a float is floored, and anything else isn't a count."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    return None


class Reporter:
    """Writes this child's report, .downloads.d/<token>.json.

    The report held in memory is downloads.Report, and each write goes
    through downloads.write_report, which never raises (a full /config costs
    the detail, never the download) and sanitises every number on the way out.
    Everything that changes it and writes it holds one lock, because yt-dlp
    calls hook() from its fragment threads and the watchdog calls beat() from
    its own: two writers at once would each write the other's half-changed
    report through the same .tmp name. `now` is the wall clock the stamps are
    in, `mono` the one the throttles are measured on.
    """

    def __init__(self, child_dir, token: str, *, now=downloads.utcnow, mono=time.monotonic):
        self._dir = Path(child_dir)
        self._token = token
        self._now = now
        self._mono = mono
        self._lock = threading.Lock()
        self._report = downloads.Report(token=token, phase="starting")
        self._written: float | None = None

    def phase(self, phase: str, *, final_name: str | None = None) -> None:
        """Move to a phase, and write at once: a phase change is never
        throttled, because "importing" is what frees the queue's place."""
        with self._lock:
            self._report.phase = phase
            if final_name is not None:
                self._report.final_name = final_name
            self._write()

    def finish(self, state: str, detail: str) -> None:
        """The last word: phase finished, and how it ended."""
        with self._lock:
            self._report.phase = "finished"
            self._report.outcome = downloads.Outcome(state, detail)
            self._write()

    def hook(self, d) -> None:
        """yt-dlp's progress hook. Called constantly; writes at most every
        WRITE_SECONDS, except the first call, which is the change to
        "downloading". Never raises: an exception out of a progress hook is
        an exception out of the download, and a report is not worth one."""
        try:
            with self._lock:
                self._take(d)
        except Exception:
            log.debug("couldn't take yt-dlp's progress", exc_info=True)

    def _take(self, d) -> None:
        report = self._report
        status = d.get("status")
        if status == "downloading":
            done = _bytes(d.get("downloaded_bytes"))
            total = _bytes(d.get("total_bytes")) or _bytes(d.get("total_bytes_estimate"))
            # only growth moves last_bytes_at. A bv*+ba pair reports each
            # stream from 0, so the drop to the second stream's first count
            # isn't bytes arriving, and a hook repeating the same count
            # (a stalled fragment's retries) isn't either
            if done is not None and done > (report.downloaded_bytes or 0):
                report.last_bytes_at = self._now()
            report.downloaded_bytes = done
            report.total_bytes = total
            report.speed = d.get("speed")
            report.eta = d.get("eta")
            report.percent = done / total * 100 if total and done is not None else None
            if report.phase == "starting":
                report.phase = "downloading"
                self._write()
                return
        elif status == "finished":
            # one stream of perhaps several is done; the next starts at 0
            report.percent, report.speed, report.eta = 100.0, None, 0
        else:
            return
        if self._written is None or self._mono() - self._written >= WRITE_SECONDS:
            self._write()

    def beat(self) -> None:
        """The heartbeat: rewrite the report if nothing has for
        HEARTBEAT_SECONDS, so `updated` goes on moving while no bytes do.
        Called by the watchdog, and between Sonarr's import polls."""
        with self._lock:
            if self._written is None or self._mono() - self._written >= HEARTBEAT_SECONDS:
                self._write()

    def _write(self) -> None:
        # the lock is held by every caller
        self._report.updated = self._now()
        downloads.write_report(self._dir, self._token, self._report)
        self._written = self._mono()


# ── the watchdog ─────────────────────────────────────────────────────────


def _kill_group() -> None:
    """SIGKILL to this process's whole group: yt-dlp, its fragment threads and
    any ffmpeg it started. Nothing after this line runs.

    The group is this process's own because the pump starts it with
    start_new_session=True, so it leads a group of one download. Started any
    other way (by hand, from a script with no job control) it may share its
    caller's group, and killing that would kill the caller; then it kills only
    itself. POSIX only, and looked up here rather than at import, because the
    module has to import on the Windows box the tests run on, which has
    neither os.killpg nor SIGKILL.
    """
    if os.getpgrp() == os.getpid():
        os.killpg(0, signal.SIGKILL)
    else:
        os.kill(os.getpid(), signal.SIGKILL)


def _load_cap(config_path) -> float | None:
    """queue.max_hours as config.yml says it now, or None if the file won't
    load. Config.load, so it's held to the same bounds the loop holds it to."""
    try:
        return Config.load(config_path).queue.max_hours
    except (SystemExit, Exception) as exc:  # noqa: B014 — SystemExit isn't an Exception
        log.debug("couldn't re-read the cap from %s: %s", config_path, exc)
        return None


class Watchdog:
    """The orphan check and the backstop (module docstring), on a daemon thread.

    check() is one look, and everything it needs is handed in: the clocks,
    getppid, the killer and the cap reader, so a test drives it without a
    thread, without a real clock, and without ever sending a signal. `ppid`
    is the parent as main() saw it first thing, before the payload was read,
    so a parent that dies during start-up still reads as a change.
    """

    def __init__(self, config_path, started_at, cap_hours: float, *, ppid: int,
                 now=downloads.utcnow, mono=time.monotonic, getppid=os.getppid,
                 kill=_kill_group, load_cap=_load_cap, beat=None,
                 interval: float = WATCH_SECONDS):
        self._config_path = config_path
        self._started_at = started_at
        self._cap = cap_hours
        self._ppid = ppid
        self._now = now
        self._mono = mono
        self._getppid = getppid
        self._kill = kill
        self._load_cap = load_cap
        self._beat = beat
        self._interval = interval
        self._cap_read = mono()
        self._stopped = threading.Event()
        self.armed = False

    def arm(self) -> None:
        """The backstop is live from here: download() is about to run. Its
        deadline still counts from started_at, not from this."""
        self.armed = True

    def disarm(self) -> None:
        """download() has returned, one way or another. The import after it
        has its own cap in the pump."""
        self.armed = False

    @property
    def cap_hours(self) -> float:
        return self._cap

    def _deadline(self) -> dt.datetime:
        return (self._started_at + dt.timedelta(hours=self._cap)
                + dt.timedelta(seconds=BACKSTOP_GRACE_SECONDS))

    def _reread(self, mono: float) -> None:
        cap = self._load_cap(self._config_path)
        # the last good value stays when the file won't load: a half-saved
        # config.yml must not be read as "no cap" or as a new one
        if isinstance(cap, (int, float)) and not isinstance(cap, bool) \
                and math.isfinite(cap) and cap > 0:
            self._cap = cap
        self._cap_read = mono

    def check(self) -> str | None:
        """One look. What it killed for ("orphan", "backstop"), or None.
        With the real killer nothing returns from a kill; a test's does."""
        if self._getppid() != self._ppid:
            log.warning("the fetch loop that started this download has gone; stopping it")
            self._kill()
            return "orphan"
        if not self.armed:
            return None
        mono = self._mono()
        # at the deadline, once more whatever the interval, so a cap raised in
        # the last five minutes still counts; if it was raised the deadline
        # moves away and this stops asking
        if mono - self._cap_read >= CAP_REREAD_SECONDS or self._now() >= self._deadline():
            self._reread(mono)
        if self._now() >= self._deadline():
            log.warning("still downloading %d minutes past its %sh cap, and the fetch loop "
                        "hasn't stopped it; stopping itself",
                        BACKSTOP_GRACE_SECONDS // 60, self._cap)
            self._kill()
            return "backstop"
        return None

    def start(self) -> None:
        threading.Thread(target=self._loop, name="fetch-one watchdog", daemon=True).start()

    def stop(self) -> None:
        self._stopped.set()

    def _loop(self) -> None:
        while not self._stopped.wait(self._interval):
            # each in its own try: a watchdog that died of its own bug would
            # leave the download with no backstop and no heartbeat, silently
            try:
                self.check()
            except Exception:
                log.debug("the watchdog's check failed", exc_info=True)
            if self._beat is not None:
                try:
                    self._beat()
                except Exception:
                    log.debug("the heartbeat failed", exc_info=True)


# ── the log ──────────────────────────────────────────────────────────────


class _Label(logging.Filter):
    """Puts "[S02E05 youtube:jMC66Cq9Hd4] " in front of every line.

    Every child's lines land in the one container log beside the loop's and
    each other's, and without this nothing says which download a yt-dlp error
    belongs to. A filter on each handler rather than a new format, so the
    format stays whatever _log_setup made it. A record passes through every
    handler, so the mark on it keeps a second handler from labelling it twice.
    The label is an SxxEyy and two HANDLE-checked names, so it holds no "%"
    for the record's own formatting to trip on.
    """

    def __init__(self, label: str):
        super().__init__()
        self.label = label

    def filter(self, record: logging.LogRecord) -> bool:
        if not getattr(record, "tvg_labelled", False):
            record.msg = f"{self.label} {record.msg}"
            record.tvg_labelled = True
        return True


def _label_log(payload: downloads.Payload, handlers=None) -> None:
    label = _Label(f"[{payload.ident} {payload.source}:{payload.video_id}]")
    for handler in (logging.getLogger().handlers if handlers is None else handlers):
        handler.addFilter(label)


# ── the child ────────────────────────────────────────────────────────────


def _recheck(cfg, payload: downloads.Payload, sonarr) -> str | None:
    """Why Sonarr, or config.yml, says this entry shouldn't be downloaded
    now, or None to go ahead. An exception from Sonarr goes to the caller.

    runner._run_series's rules for a scheduled entry, and grab_manual's for a
    manual one: a person pointed that grab at an episode that may have a file
    already, and it's theirs to replace. The reasons go on the page, so they
    say what changed rather than what the code checked.
    """
    series = sonarr.series_by_tvdb(payload.tvdb_id)
    if series is None:
        return "Sonarr no longer has that series"
    title = series.get("title") or payload.series_title
    scheduled = payload.origin != "manual"
    if scheduled:
        if not any(spec.tvdb_id == payload.tvdb_id for spec in cfg.series):
            return f"{title} isn't in config.yml any more"
        if not series.get("monitored", True):
            return f"{title} is unmonitored in Sonarr"
    ep = next((e for e in sonarr.episodes(series["id"])
               if e.season == payload.season and e.number == payload.episode), None)
    if ep is None:
        return f"Sonarr has no {payload.ident} for {title}"
    if scheduled:
        if ep.has_file:
            return "Sonarr has it now"
        if not ep.monitored:
            return f"{payload.ident} is unmonitored in Sonarr"
    return None


def _foreign_address(payload: downloads.Payload) -> str | None:
    """Why this entry's address can't be given its type's login, or None.

    Only a type that has a login is held to its host (module docstring).
    One without has nothing to leak: the stored and provider blocks are
    player_client and format and nothing else, and a hand-written manual
    entry can already point anywhere check_url allows. Holding every type to
    its host would also make iview's shareUrl, an address ABC's API hands
    back rather than one this code builds, a reason to refuse every iview
    download the day ABC moves it. A manual entry has no type and passes
    here: the one login it can have, a 10 episode's, is held to its whole
    address by sources.manual_login instead (_options). The host test is
    downloads.provider_for's, so the rule
    for "on curiositystream.com" is the one the pacing uses; a type given a
    login whose host provider_for doesn't know is refused every time, which
    is the safe way for that omission to show.

    A type that says which addresses its extractor takes (Source.LOGIN_URL)
    is held to that too: an address on the right host that its extractor
    doesn't take (a port, a trailing dot, a page that isn't an episode) goes
    to yt-dlp's generic extractor, and the login would go with it.
    """
    return downloads.login_refusal(payload.source_type, payload.url)


def _options(cfg, payload: downloads.Payload) -> dict:
    """The yt-dlp options, resolved here from what was safe to send.

    Scheduled: sources.resolve_opts, exactly as build() would have hung them
    on the source, login included. Manual: the grab's own block and nothing
    under it, as runner.grab_manual does it (no provider layer), so a pasted
    CuriosityStream address behaves as it always has. Over it, only the 10
    login, and only for an address that is exactly a 10 episode's while
    config.yml's manual_grab.tenplay_login is on (sources.manual_login).
    That is decided here, from the entry's address and the config.yml this
    child has just loaded: the entry carries no type and nothing else that
    could say it, so a hand edit of .downloads.json gets the login only the
    way a paste does, with a 10 episode's address, and a switch turned off
    since the paste is off for this download.
    """
    if payload.origin == "manual":
        return ytdlopts.merge(ytdlopts.resolve(payload.ytdl), sources.manual_login(cfg, payload.url))
    return sources.resolve_opts(payload.source_type, payload.ytdl, cfg.credentials_file,
                                cfg.provider(payload.source_type).ytdl)


def run(cfg, payload: downloads.Payload, *, sonarr, download, import_file,
        reporter: Reporter, watchdog: Watchdog) -> int:
    """Everything after start-up: the first report, the re-check with Sonarr,
    the options, the download and the import. The exit code.

    Everything with a side effect is handed in, so a test runs the whole of
    it with no network, no yt-dlp and no signals. main() hands in the real
    ones.
    """
    reporter.phase("starting")

    # before Sonarr is asked anything: it's the entry that's wrong, and no
    # answer from Sonarr would make it right
    foreign = _foreign_address(payload)
    if foreign:
        log.warning("not downloading it: %s", foreign)
        reporter.finish("refused", foreign)
        return EXIT_REFUSED

    try:
        refused = _recheck(cfg, payload, sonarr)
    except Exception as exc:
        # how it failed and what to check, never requests' message, which
        # quotes the URL it asked. Imported here: manage is the loop's, and
        # this is the one thing the child needs from it
        from .manage import _sonarr_failed

        log.warning("couldn't ask Sonarr about it, so nothing was downloaded: %s",
                    _sonarr_failed(exc))
        return EXIT_NOT_STARTED
    if refused:
        log.info("not downloading it: %s", refused)
        reporter.finish("refused", refused)
        return EXIT_REFUSED

    try:
        opts = _options(cfg, payload)
    except (SystemExit, Exception) as exc:  # noqa: B014 — _cls refuses with SystemExit
        # the payload was checked by the file's rules, so this is a provider
        # block in config.yml that loaded and still won't resolve. Nothing was
        # asked of the provider, and trying again won't change the answer
        log.warning("its yt-dlp options can't be used: %s", exc)
        reporter.finish("refused", "its yt-dlp options in config.yml can't be used")
        return EXIT_REFUSED

    cand = Candidate(source=payload.source, id=payload.video_id, url=payload.url, ytdl_opts=opts,
                     half=payload.half)
    # what keeping one story of a half-hour came to, for the finished report:
    # only asked for where there is a story to keep (see downloader.download)
    said: list[str] = []
    halving = {"notes": said} if cand.half is not None else {}
    watchdog.arm()
    try:
        path = download(cand, cfg.staging_dir, payload.stem, cfg,
                        progress_hook=reporter.hook, keep_stems=payload.protect, **halving)
    except Exception as exc:
        # yt-dlp's text, which may carry anything it was given, the login
        # included: redacted whole before it's logged or reported, and cut
        # only afterwards, so the cut can't leave half a password showing.
        # No traceback with it, since a traceback prints the message again;
        # the frames alone go to debug, for a crash in this code
        text = ytdlopts.redact(f"{type(exc).__name__}: {exc}", opts)[:_ERROR_CHARS]
        log.error("the download stopped with an error: %s", text)
        log.debug("where: %s", "".join(traceback.format_tb(exc.__traceback__)))
        reporter.finish("failed", f"the download stopped with an error: {text}")
        return EXIT_FAILED
    finally:
        watchdog.disarm()
    if path is None:
        reporter.finish("failed", FAILED_DETAIL)
        return EXIT_FAILED

    # before the import, and this is what frees the entry's place in the
    # queue: Sonarr's import asks the provider nothing, and it can queue
    # behind Sonarr's own disk work for many minutes
    reporter.phase("importing", final_name=path.name)
    try:
        outcome = import_file(sonarr, path, cfg.sonarr_staging_dir, tick=reporter.beat)
    except Exception as exc:
        # staging.import_file lets sonarr.scan() raise. Inline that ends the
        # cycle; here the file is downloaded and in staging, and the next
        # full cycle's sweep hands it to Sonarr, so it's pending, not lost
        log.warning("couldn't hand %s to Sonarr (%s); the staging sweep will",
                    path.name, type(exc).__name__)
        outcome = staging.Import("pending", f"Sonarr couldn't be reached ({type(exc).__name__}); "
                                            "the staging sweep hands it over")
    reporter.finish(outcome.state, "; ".join([outcome.detail, *said]))
    return EXIT_OK


def _read_capped(stream, cap: int) -> bytes:
    """At most `cap` bytes of stdin, however much is on offer. Looped, since
    a raw stream's read may return less than asked before the end. b"" for a
    stdin that isn't there or won't read, which parse_payload refuses."""
    chunks: list[bytes] = []
    size = 0
    try:
        while size < cap:
            chunk = stream.read(cap - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    except Exception as exc:
        log.debug("couldn't read the payload: %s", exc)
        return b""
    return b"".join(chunks)


def main(config_path, stdin) -> int:
    """`reefarr fetch-one`: the payload on stdin, the exit code back.

    Start-up, then run(): the parent as it is before anything else happens,
    the payload, config.yml, the log's label and the watchdog. `stdin` is
    the binary stream; __main__ passes sys.stdin.buffer. The config is loaded
    here, once, from the live file, never passed in as a snapshot, and a
    broken one is exit 22 rather than a traceback: __main__ dispatches here
    before its own Config.load for exactly that reason.
    """
    parent = os.getppid()

    payload = downloads.parse_payload(_read_capped(stdin, downloads.MAX_PAYLOAD_BYTES))
    if isinstance(payload, str):
        log.error("fetch-one: not starting: %s", payload)
        return EXIT_REFUSED

    try:
        cfg = Config.load(config_path)
    except (SystemExit, Exception) as exc:  # noqa: B014 — SystemExit isn't an Exception
        # Config.load's refusals say where and never what (see NotYaml), the
        # same text the loop logs when it can't re-read the file
        log.error("fetch-one: config.yml couldn't be loaded (%s); nothing was downloaded", exc)
        return EXIT_NOT_STARTED

    _label_log(payload)
    reporter = Reporter(downloads.child_dir_for(cfg.downloads_file), payload.token)
    watchdog = Watchdog(config_path, payload.started_at, cfg.queue.max_hours, ppid=parent,
                        beat=reporter.beat)
    watchdog.start()
    return run(cfg, payload, sonarr=Sonarr(cfg.sonarr_url, cfg.sonarr_api_key),
               download=download, import_file=staging.import_file,
               reporter=reporter, watchdog=watchdog)
