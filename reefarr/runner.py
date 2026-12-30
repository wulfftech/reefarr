"""The loop. Ask Sonarr what's missing, go find it, hand it back."""

from __future__ import annotations

import contextlib
import datetime as dt
import functools
import logging
import re
import statistics
import traceback
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from . import addresses, downloads, history, matcher, naming, nearmiss, providers, staging, statefile, ytdlopts
from .addresses import network_failure, without_secrets
from .cataloguecache import CatalogueCache, catalogue_key, listing_digest, slots_of
from .config import Config, SeriesSpec, SourceSpec
from .downloader import download, temp_stem
from .manualgrab import HANDLE, key_for
from .notify import Notifier
from .notify import redact as redact_webhook
from .probecache import ProbeCache, cache_key
from .progress import Progress
from .sonarr import Episode, Sonarr, has_ended
from .sources import YTDL_KEY, Candidate, build, manual_login, resolve_opts
from .sources.base import (apply_probe, mask_address, masked_traceback, probe_or_reason, said_on_a_row,
                           says_drm, unusable_phrase)
from .statuscache import StatusStore

log = logging.getLogger(__name__)

# What separates an episode from a promo clip, when config.yml doesn't say.
#
# A fixed floor can't work across a library: an ABC panel show runs half an hour
# and xkcd's What If? runs three minutes, so any single number is either letting
# promos through for one or rejecting every episode of the other (it was 600s,
# and it rejected all 43 episodes of What If?). The listing already tells us what
# "normal length" means on that source, so ask it.
#
# Half the listing's *lower quartile*, not of its median. The median describes
# the middle of a catalogue, and a catalogue can be very wide: Tom Scott's runs
# from 3 to 32 minutes, so anything anchored on his ~19min median rejects his
# genuinely short videos (250s, 210s, 275s all failed a median-derived floor).
# The quartile tracks the short end, which is the end this is trying to draw a
# line under. Either way the result lands nowhere near episode length on
# purpose — a promo is 5-10x shorter than the thing it advertises, and the
# threshold only has to land somewhere in that gap.
_DERIVED_FRACTION = 0.5
# Never derive something so low a short slips through, nor stricter than the old
# fixed default — capping at 600 means this can only ever turn a false rejection
# into a pass, never invent a new rejection.
_DERIVED_FLOOR_MIN = 60
_DERIVED_FLOOR_MAX = 600
# below this many known durations a median is just noise, so fall back instead
_DERIVED_MIN_SAMPLES = 5
DEFAULT_MIN_DURATION = 600


def _dead_video_of(plan: "Plan", ep: Episode):
    """The known-dead video (Plan.dead_videos) that is this episode's by the free keys
    (its exact title, or its hint), as (candidate, retried on, reason), or None. A
    video the passes never saw because a probe failure is cached for it was the
    episode's all along, and its row said "no source has it" for probe_retry_days."""
    dead = [c for c, _, _ in plan.dead_videos]
    hit = matcher.cheap_match(ep, dead) if dead else None
    if hit is None:
        return None
    return next(row for row in plan.dead_videos if row[0] is hit[0])


def _slot_of(grab: dict) -> str | None:
    """manualgrab.key_for of a grab's series, season and episode, or None where the
    grab's numbers aren't whole numbers (it is a hand-editable file)."""
    tvdb, season, number = grab.get("tvdb_id"), grab.get("season"), grab.get("episode")
    if not all(type(v) is int for v in (tvdb, season, number)):
        return None
    return key_for(tvdb, season, number)


def _grab_failed(exc: Exception, opts: dict | None = None) -> str:
    """A failed manual grab as the grab page's "Recently" says it, a page with no
    login. A network error is its type and status (network_failure): requests'
    message is Sonarr's address, and an InvalidURL's is the whole sonarr.url,
    login included. Anything else keeps its message, with any address in it
    replaced whole, because what went wrong is what the reader is there for,
    unless the login in `opts` (a 10 episode's, see grab_manual) is in it,
    when it is withheld whole (ytdlopts.redact), checked against the text as
    it was before it was tidied and cut."""
    said = network_failure(exc)
    if said:
        return said
    try:
        raw = str(exc)
    except Exception:  # noqa: BLE001 — an exception whose text can't be read is its type
        raw = ""
    message = addresses.ADDRESS.sub("<url>", " ".join(raw.split()))
    kind = type(exc).__name__
    return ytdlopts.redact(
        statefile.cut(f"{kind}: {message}" if message else kind, statefile.REASON_CHARS), opts, raw)


def _derive_floor(candidates: list[Candidate]) -> int | None:
    """A minimum-duration floor inferred from one source's listing, or None when
    the listing doesn't carry enough durations to say anything honest.
    """
    durations = sorted(c.duration for c in candidates if c.duration)
    if len(durations) < _DERIVED_MIN_SAMPLES:
        return None
    quartile = statistics.quantiles(durations, n=4)[0]
    return int(min(max(round(quartile * _DERIVED_FRACTION), _DERIVED_FLOOR_MIN), _DERIVED_FLOOR_MAX))


def _source_named(sources: list[SourceSpec], n: int) -> str:
    """What a "no source has it" row, and the log line beside each thing it says
    about a source, call the nth of a series' sources, counting from 0.

    Its label, or its type where it has none, as SourceSpec.label has it, shown
    the way a row shows a title (nearmiss.on_a_row): one line, no control or
    format character, cut at nearmiss.ROW_CHARS. A label is a field on the
    series form, which any page on the LAN can post to and which keeps it as
    posted but for its ends, and a line of config.yml anybody can write. The row
    is kept in the status cache, drawn on the tracked-series page and printed as
    a line of the one-shot report, and the log is read a line at a time, so a
    line break, an escape or a right-to-left override in a label would split a
    report line or start a log line of its own. A label with nothing left once
    that is done is no label, and the type names the source.

    Where another of the series' sources reads the same, this one's place in
    `sources:` goes in front, counted from 1 as Config.load's refusals count it
    (config._called): "source 2 (youtube)". Two sources of one type with no label
    read the same: a playlist and a channel added on the series form with Label
    left blank, or two CuriosityStream collections the Manage shows scan added
    (manage.source_entry writes no label). A row that said "youtube stopped at
    its catalogue_limit" twice wouldn't say which limit to raise, and the log
    line beside it wouldn't either. What is compared is the name as shown, so
    two labels that differ only in what the row leaves out of them are numbered
    too. A name no other source has is the name and nothing more.
    """

    def shown(source: SourceSpec) -> str:
        # str(), because a type is only held to the source types there are when
        # its source is built (sources.build), and a later source's hasn't been
        return nearmiss.on_a_row(str(source.label)) or str(source.type)

    name = shown(sources[n])
    if sum(shown(source) == name for source in sources) > 1:
        return f"source {n + 1} ({name})"
    return name


# ── how the download queue's times read in a Result ─────────────────────────
#
# The same thresholds as the web's _magnitude, kept in step by hand rather than
# imported: the web package brings Flask with it, and the loop has no business
# importing a page to say "2h". Floored, not rounded, the way people say it.


def _ago(when, now) -> str:
    """'2h ago', or 'just now' under a minute. None is 'just now' too: a
    running entry always has a start (downloads._entry makes sure), so a None
    here is a stand-in's, and a wrong number would be worse than a vague one.
    The distance either way, as the web's is: the queue file's stamps come
    from the loop's clock and are read on the same one, so a stamp in the
    future is a few seconds of skew, not something to print as negative."""
    if when is None:
        return "just now"
    seconds = abs((now - when).total_seconds())
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)}m ago"
    if seconds < 172800:  # under two days, hours still read better than "1d"
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 86400)}d ago"


def _clock(when) -> str:
    """'14:02' in this container's timezone, which is the operator's: the
    same wall clock the log lines are stamped with."""
    return when.astimezone().strftime("%H:%M")


def _handle(value) -> bool:
    """A source or video id the queue can use as half a file name. fullmatch,
    because HANDLE ends in "$", which match() lets a trailing newline past."""
    return isinstance(value, str) and HANDLE.fullmatch(value) is not None


@dataclass
class Result:
    series: str
    season: int
    number: int
    episode_title: str
    # grabbed | dry-run | no-match | rejected | parse-mismatch | unimported | failed | budget
    # unimported: downloaded fine, but Sonarr wouldn't take the file — see staging.py
    # and, only with a download queue attached (Runner's queue=, see downloads.py):
    # queued | downloading | queue-full | killed
    # queued: in the queue, waiting for its turn, and nothing more has happened yet
    # downloading: the queue's child has it now, or has it and Sonarr is importing
    # queue-full: matched and checked, but the queue had no place; the next scan asks
    # again, so it's a wait like budget and not a problem
    # killed: the only match went over the download cap twice and is skipped for a while
    # Every one of these has to be in __main__._STATUS_ORDER, or the one-shot
    # report leaves it out without a word; test_queue_runner walks this file for them.
    status: str
    strategy: str = ""
    detail: str = ""
    release: str = ""
    # A failed row whose episode this Run handed to the download queue again
    # (_enqueue says why it's a failure and not queued). The word alone
    # doesn't say the queue has it, and the tracked-series page has to know,
    # to show the retry's ending once there is one (web._summarize).
    requeued: bool = False

    @property
    def ident(self) -> str:
        return f"{self.series} S{self.season:02d}E{self.number:02d}"


@dataclass
class Plan:
    assignments: dict[int, tuple[Candidate, str]] = field(default_factory=dict)
    # how many candidates every source between them actually listed. zero means
    # nothing was ever looked at, which is a different problem to "looked and
    # found nothing" — see _fulfil, and the bare-channel-URL trap in youtube.py.
    listed: int = 0
    # (name, why) of every source whose listing couldn't be read (Source.unread), the
    # name as _source_named gives it: an episode nothing matched may be in one of these
    unread: list[tuple[str, str]] = field(default_factory=list)
    # highest floor any one source's listing justified. the max, not the mean:
    # a channel *search* listing is full of unrelated short clips and would drag
    # a clean playlist's floor down with it.
    duration_floor: int | None = None
    # each listed video's own source's floor, by (source, id), where that listing
    # justified one: what floor_per_source applies instead of the highest above,
    # so a long-form source doesn't raise the floor on a short-form one's videos
    source_floors: dict[tuple[str, str], int] = field(default_factory=dict)
    # the fuzzy bar this series is held to: its own fuzzy_threshold, or config.yml's
    fuzzy_threshold: float = 0.82
    # whether the fuzzy pass refuses a title whose words differ: the series' own
    # fuzzy_words_veto, or config.yml's (matcher.words_differ)
    words_veto: bool = False
    # every listed video a cached probe failure keeps out of the passes, as
    # (candidate, the day the failure is retried, what yt-dlp said or None), so a
    # row of an episode whose video it was can say so (_no_source_has_it)
    dead_videos: list[tuple[Candidate, dt.date, str | None]] = field(default_factory=list)
    # Sonarr's runtime for the series, in minutes, where it knows one: what a
    # title_strip suggestion is checked against (nearmiss._too_short), and what
    # max_runtime_ratio counts in (_too_long)
    runtime: int | None = None
    # (name, catalogue_limit) of every source whose listing came back exactly
    # as long as its catalogue_limit, in the order they were listed, the name
    # as _source_named gives it. Such a listing may have stopped there with
    # more behind it, so "no source has it" is only true of the part that was
    # read: see _no_source_has_it.
    full_listings: list[tuple[str, int]] = field(default_factory=list)
    # What a "no source has it" row says came nearest, worked out once the
    # passes are over and read by nothing that decides anything: see
    # _near_misses. By episode id, the nearest title left in the listings that
    # holds the episode's whole title, as a row shows it, and its score. And
    # every title_strip that would make several of those episodes exact
    # titles, as (the source's name, as _source_named gives it, literal, the
    # title_strip the source has, as config.yml has it, which the literal goes
    # after, {episode id: the title it would make that episode's exact title,
    # as a row shows it}).
    nearest: dict[int, tuple[str, float]] = field(default_factory=dict)
    title_strips: list[tuple[str, str, str | list[str] | None, dict[int, str]]] = field(default_factory=list)


class _AskedOfSonarr:
    """A Sonarr client whose every request is made under `asking`: for handing
    to something that does more than talk to Sonarr, so that only what it asks
    of Sonarr is Sonarr's to fail.

    staging.import_file is the one. It scans, follows the command and asks why
    a file was refused, and it also asks the disk whether the file has gone and
    runs a callback that writes the progress strip. A staging mount that goes
    stale raises out of that disk check, and marking the whole call would end
    the cycle for every series behind on a failure Sonarr never had. What it
    lacks is still lacking: an attribute the client doesn't have raises
    AttributeError here too, which is how import_file tells a stand-in without
    import_rejections from one that has it.
    """

    def __init__(self, sonarr, asking: Callable[[], contextlib.AbstractContextManager[None]]):
        self._sonarr = sonarr
        self._asking = asking

    def __getattr__(self, name: str):
        ask = getattr(self._sonarr, name)
        if not callable(ask):
            return ask

        def asked(*args, **kwargs):
            with self._asking():
                return ask(*args, **kwargs)
        return asked


class Runner:
    def __init__(self, cfg: Config, sonarr: Sonarr, dry_run: bool | None = None, verify_parse: bool = True,
                 *, queue: downloads.Queue | None = None, origin: str = "cycle"):
        self.cfg = cfg
        # every run takes this config's placeholder_titles, so a list taken off
        # config.yml between cycles is gone at the next one
        naming.use_placeholders(getattr(cfg, "placeholder_titles", ()))
        # The download queue, when there is one: the Pump in interval mode, or
        # a read-only downloads.View beside a queue file nothing here can run,
        # which is a one-shot run's, and the loop's while a pump it wanted
        # couldn't be opened (__main__._read_only_queue).
        # None is no queue at all, and then every branch below that mentions
        # it is skipped and the Run is exactly what it was before the queue
        # existed. cmd_run passes these two only when a pump or view exists,
        # so a caller that has never heard of them never has to.
        #
        # The Pump outlives every Runner. Its downloads run in processes of
        # their own and carry on after a Run has ended, and it is never ticked
        # while a Runner exists (pump.py, "Where it runs", says why: a Runner
        # saves its caches and the staging ledger whole at the end, from what
        # it loaded at the start, and the pump writes the ledger,
        # .notified.json and .manual.json when it reaps). So everything this
        # class does with a queue goes through offer(), promote() and the
        # read-only questions, and none of those writes anything but
        # .downloads.json, which no Runner holds.
        self.queue = queue
        # Who is asking, as an offer tells the queue: "cycle" for a scan,
        # "run-now" for somebody's button press, which starts ahead of a scan's
        # in the queue's order (downloads.RANK). run() moves _origin between
        # the two as it pops series; _base_origin is what it goes back to.
        self._base_origin = origin
        self._origin = origin
        self.sonarr = sonarr
        self.dry_run = cfg.dry_run if dry_run is None else dry_run
        self.verify_parse = verify_parse
        self.budget = cfg.max_per_run
        # ...and one counter per provider that asked for its own, spent
        # alongside the global one rather than instead of it. A provider with no
        # block of its own never appears here and is bounded only by self.budget,
        # which is exactly today's behaviour. See config.ProviderSpec.
        self.provider_budget = {
            name: spec.max_per_run
            for name, spec in (cfg.providers or {}).items()
            if spec.max_per_run is not None
        }
        self.cache = ProbeCache(cfg.probe_cache)
        self.catalogue = CatalogueCache(cfg.catalogue_cache)
        self.status = StatusStore(cfg.status_cache)
        self.progress = Progress(cfg.progress_file)
        # beside the status cache — staging.ledger_path says why
        self.ledger = staging.Ledger(staging.ledger_path(cfg))
        # set by a full cycle's sweep; None means "this run didn't look", which
        # must not wipe what the last full cycle found
        self.stuck_in_staging: list[dict] | None = None
        # one POST per newly stuck file and one when it leaves — off unless
        # notify.enabled and NOTIFY_WEBHOOK_URL are both set. Built per Runner,
        # so a notify.enabled toggled in config.yml counts from the next cycle.
        self.notifier = Notifier(cfg)
        # what the last request to Sonarr raised. run() compares by identity
        # to tell it from a series' own failure; see _asking_sonarr.
        self._sonarr_failure: Exception | None = None
        self.probes_used = 0     # real network probes only — cache hits are free
        self.probes_skipped = 0  # candidates left unprobed once the cap below was hit

    # ── entry point ───────────────────────────────────────────────────────

    def run(self, only_tvdb: int | None = None, pending=None,
            only_episodes: list[tuple[int, int]] | None = None) -> list[Result]:
        """Every configured series, or just one.

        `pending` is asked between series for tvdb ids somebody has requested
        out of band — the web UI's "Run now" (see runrequest.py). Those jump the
        queue and run next rather than waiting for the cycle to finish, which on
        a seven-series library is the difference between a few seconds and five
        minutes. They run inside this same Runner on purpose: a second Runner
        would carry its own copy of the caches, and whichever saved last would
        quietly throw away the other's work.

        `only_episodes`, with only_tvdb, is Fetch this now: just those (season,
        number) of the series are fetched, from a plan of everything it is
        missing (_run_series), and only their rows of the status cache are
        written over (StatusStore.merge), so the series' other rows say what
        the last run of it said.
        """
        results: list[Result] = []
        scheduled = [
            spec for spec in self.cfg.series
            if only_tvdb is None or spec.tvdb_id == only_tvdb
        ]
        if only_tvdb is not None and not scheduled:
            # an empty result list reads downstream as "nothing missing", which
            # is a very different thing from "that series has no sources
            # configured" and sends the reader looking in the wrong place
            log.warning("tvdb %s has no config.yml entry — nothing to run", only_tvdb)
            return []
        queued: list[SeriesSpec] = []
        # The first series to raise, and how many did. One series' failure
        # is that series' row and a log line, and the cycle goes on to the
        # rest; the run fails at the end, with this (see below).
        first_failure: tuple[SeriesSpec, Exception] | None = None
        failures = 0
        self.progress.start_run(self.budget)
        finished = False
        try:
            if only_tvdb is None and not self.dry_run:
                # a full cycle — including the first after a restart — starts by
                # giving anything left in staging another go, before any series
                # decides it still needs downloading. A dry run skips it: a sweep
                # sends real scans.
                self._sweep_staging()
            while scheduled or queued:
                # a series asked for by hand can come round twice in one cycle.
                # that's the request being honoured, not a bug — somebody
                # pressing the button after it ran wants it run again.
                if queued:
                    spec = queued.pop(0)
                    # somebody pressed Run now for this one, so what it finds
                    # goes to the front of the download queue, and anything of
                    # it already waiting there is moved up (see _run_series)
                    self._origin = "run-now"
                else:
                    spec = scheduled.pop(0)
                    # back to what this Runner was built as: a Run-now Runner
                    # stays run-now, a cycle's goes back to being a scan
                    self._origin = self._base_origin
                try:
                    # the episodes only where asked, so a run of the series is the
                    # call it always was
                    series_results, skip_reason = (
                        self._run_series(spec, only_episodes)
                        if only_episodes and spec.tvdb_id == only_tvdb else self._run_series(spec))
                except Exception as exc:
                    # Exception and not BaseException: ctrl-c and a deliberate
                    # exit end the run, they are not a series failing. Raised
                    # out of here, one series with an option its source can't
                    # use (a title_regex that isn't a pattern) or a bug in its
                    # source ends the cycle, and cmd_run repeats the cycle at
                    # that same series until config.yml is hand-edited: every
                    # series after it starves.
                    if exc is self._sonarr_failure:
                        # Not a series failing: a request to Sonarr failed, and
                        # every series behind would put its own to the same
                        # Sonarr. A refused connection answers at once, but a
                        # hung one costs the client's whole timeout each time,
                        # a library of 22 series 11 minutes where one wait was
                        # 30 seconds, and every series would be drawn as
                        # `failed: ConnectionError` over the rows of its last
                        # good run. So it ends the cycle where it always did,
                        # as itself, and those rows stay as they are.
                        raise
                    failures += 1
                    if first_failure is None:
                        first_failure = (spec, exc)
                    series_results, skip_reason = [], self._series_failed(spec, exc)
                results.extend(series_results)
                if only_episodes and spec.tvdb_id == only_tvdb and skip_reason is None:
                    self.status.merge(spec.tvdb_id, series_results, only_episodes)
                else:
                    self.status.record(spec.tvdb_id, series_results, skip_reason)
                if pending is not None:
                    queued.extend(self._requested(pending))
            if first_failure is not None:
                # The run still fails, with that exception itself and not a
                # wrapper: cmd_run backs off on it, a one-shot run exits
                # non-zero on it, a Run now logs it. Raised before `finished`,
                # so the saves below are made and none of them replaces it.
                if failures > 1:
                    log.error("%d series raised this run — failing it with the first, tvdb %s's",
                              failures, first_failure[0].tvdb_id)
                raise first_failure[1]
            finished = True
        finally:
            # save even when the run blew up halfway. sonarr going down shouldn't
            # throw away probes we already paid for — that's how the storm restarts.
            if self.probes_skipped:
                # a silent cap looks identical to "we checked everything" in the logs —
                # say so, and by how much, or the next re-probe-storm goes unnoticed too
                log.info(
                    "max_probes_per_run=%d reached — %d candidate(s) went unprobed this run",
                    self.cfg.max_probes_per_run, self.probes_skipped,
                )
            # Each on its own, so one that fails doesn't skip the rest. /config
            # full, or its mount gone read-only, fails every one of them, and the
            # first used to end this block where it stood: no status, no ledger,
            # the strip left on the last grab, and no notification, so a stuck
            # file went unannounced for exactly as long as nobody was looking.
            unsaved = [exc for exc in (
                self._saving("the probe cache", self.cache.save),
                self._saving("the catalogue cache", self._save_catalogue),
                self._saving("the status cache", self._save_status),
                self._saving("the staging ledger", lambda: self.ledger.save(self.cfg.staging_dir)),
                # whatever happened, this Run is downloading nothing now — say so,
                # or the UI goes on showing the last grab until the staleness
                # window expires. The download queue's downloads may well still
                # be going, but they aren't this file's to report: each child
                # writes its own report under .downloads.d, and the web reads
                # those beside this one (see progress.py)
                self._saving("the progress strip", self.progress.idle),
            ) if exc is not None]
            if not self.dry_run:
                # last, and it never raises: being told about a stuck file is worth
                # less than anything saved above, and after idle() so the UI isn't
                # left on the last grab while a dead webhook times out. A dry run
                # sends nothing, "cleared" included. See notify.py.
                self.notifier.flush()
            # ...and a save that failed still fails the run, as it always did, so
            # the loop backs off and a one-shot run exits non-zero. Not over the
            # run's own error, though, which is the one that says what went wrong
            if unsaved and finished:
                raise unsaved[0]
        return results

    def _saving(self, what: str, save) -> Exception | None:
        """One of run()'s saves at the end, logged and handed back if it fails."""
        try:
            save()
        except Exception as exc:
            log.error("couldn't save %s: %s. The run's other saves are still made", what, exc)
            return exc
        return None

    def _series_failed(self, spec: SeriesSpec, exc: Exception) -> str:
        """What a series that raised is called, in the log and as its row on
        the tracked-series page: run() records it as the row's skip_reason,
        which is where the page already draws a series that was not searched.

        The exception's type and message on one line, cut to
        statefile.REASON_CHARS by statefile.cut, with an ellipsis where it was
        cut. The page has no login, so the message is held back wherever it can
        carry something that page must not draw:

          * A network error is its type and, if something answered, the HTTP
            status, and never its message: requests quotes the URL it asked
            (addresses.network_failure).
          * Anything else keeps its message, minus the two secrets it could
            carry. One that contains the stored login is withheld and the type
            is still said (ytdlopts.redact, the rule yt-dlp's own error text is
            held to). The webhook address is replaced with "<webhook>" wherever
            it is spelt, and the rest of the message stays (notify.redact, which
            knows that urllib3 prints only the path of a refused request, and
            that for Home Assistant the path is the secret). Both are made on
            the whole message, before it is tidied or cut, so neither can leave
            half a secret showing or hide a run of spaces from it.

        The log line says more than the row does, because the log is the
        operator's own and has to say which host a series failed on: it carries
        the redacted message of a network error too, with each address in it cut
        to scheme, host and path (addresses.without_secrets), so the userinfo, the
        query and the fragment never reach it either.

        Runs inside run()'s handler, so it does not raise: a message that
        can't be made into text is just its type.

        No traceback with it, because a traceback prints the message again. The
        frames go to debug, and the first series to raise is raised by run()
        for cmd_run to log in full.
        """
        try:
            message = str(exc)
        except Exception:
            message = ""
        for opts in self._logins(spec):
            message = ytdlopts.redact(message, opts)
        message = redact_webhook(message, self.cfg.notify.url)
        kind = type(exc).__name__
        detail = f"{kind}: {message}" if message else kind
        # The row is the page's and says only the type of a network error; the log
        # is the operator's own and says the message, with each address in it cut
        # to its host and path, so a series that failed on a host can be told from
        # one that failed on another. Redaction ran on the whole message first.
        said = network_failure(exc) or detail
        text = statefile.cut(" ".join(said.split()), statefile.REASON_CHARS)
        logged = statefile.cut(" ".join(without_secrets(detail).split()), statefile.REASON_CHARS)
        log.error("tvdb %s: the series raised %s — the cycle carries on with the rest", spec.tvdb_id, logged)
        log.debug("where: %s", "".join(traceback.format_tb(exc.__traceback__)))
        return f"failed: {text}"

    def _logins(self, spec: SeriesSpec) -> list[dict]:
        """The yt-dlp options each of a series' sources runs under, login
        included, for redact() to look in. Resolved here because _plan is the
        only place the built sources exist, and what ended a series can be
        anywhere in it. A source that can't be resolved (the fault may be in
        its own block, or its type: the registry refuses an unknown one with a
        SystemExit) has no login to leak and is left out."""
        found = []
        for source in spec.sources:
            try:
                found.append(resolve_opts(source.type, source.options.get(YTDL_KEY),
                                          self.cfg.credentials_file, self.cfg.provider(source.type).ytdl))
            except (Exception, SystemExit):  # noqa: B014 — SystemExit isn't an Exception
                continue
        return found

    def _save_status(self) -> None:
        if self.stuck_in_staging is not None:
            # only what's still there: _fulfil may have got one imported since
            self.status.record_staging([
                row for row in self.stuck_in_staging
                if (self.cfg.staging_dir / row["file"]).exists()
            ])
        self.status.save()

    def _save_catalogue(self) -> None:
        # every configured series, not only the one a Run now ran: the rest are kept
        self.catalogue.keep_slots(slots_of(self.cfg.series))
        self.catalogue.save()

    def _sweep_staging(self) -> None:
        """See staging.sweep. A sweep that falls over is logged, not raised: the
        run it precedes is the thing that matters, and if Sonarr is down that run
        will say so on its own.

        With a download queue attached, the release names its children own
        (running or importing) are left out of both the look and the sweep. A
        child renames its file into staging and then asks Sonarr for it itself;
        a sweep that scanned the same file would be a second scan of it and a
        second notification about it, from a Run that didn't download it. With
        no queue the keyword isn't passed at all, so the calls are today's.
        """
        skip = {} if self.queue is None else {"skip": self.queue.owned_stems()}
        if not staging.leftovers(self.cfg.staging_dir, **skip):
            self.stuck_in_staging = []
            return
        # shows as its own line in the web UI's progress strip, rather than the
        # last cycle's "idle" while this waits on Sonarr
        self.progress.start_series("staging sweep")
        try:
            outcomes = staging.sweep(
                self.sonarr, self.cfg.staging_dir, self.cfg.sonarr_staging_dir,
                tick=lambda path: self.progress.stage(f"handing {path.name} back to Sonarr"),
                **skip,
            )
        except Exception:
            log.exception("the staging sweep failed — carrying on with the run")
            return
        # staging.sweep has already logged each one, with its reason
        self.stuck_in_staging = [
            {"file": path.name, "detail": outcome.detail}
            for path, outcome in outcomes if outcome.state == "stuck"
        ]
        # told now, not handed over at the end of the run: _fulfil can put a
        # different file under the same name before then, or find the same one
        # mid-import, and the notifier goes by whichever look came last
        for path, outcome in outcomes:
            self.notifier.saw(path.name, outcome, found_by="sweep")

    def _requested(self, pending) -> list[SeriesSpec]:
        """Whatever `pending` handed back, as config entries. Ids that aren't in
        config.yml are dropped here — a run only ever covers what's configured,
        and silently doing nothing with a claimed request is worse than saying so.
        """
        out = []
        for tvdb_id in pending() or []:
            spec = next((s for s in self.cfg.series if s.tvdb_id == tvdb_id), None)
            if spec is None:
                log.warning("run requested for tvdb %s, which is not in config.yml", tvdb_id)
                continue
            log.info("run requested for tvdb %s — jumping the queue", tvdb_id)
            out.append(spec)
        return out

    @contextlib.contextmanager
    def _asking_sonarr(self) -> Iterator[None]:
        """Around one request to Sonarr: whatever it raises is noted on the way
        out, for run() to tell from a series' own failure.

        Told by where it was raised and not by what it is. Sonarr's client
        raises requests' errors as they come and a KeyError or a ValueError
        for an answer it can't read, and a source raises requests errors of
        its own: no type says whose an exception is. It is noted by identity
        and passes through as itself, so cmd_run's backoff, a one-shot run's
        exit and every frame between here and run() see what they saw.

        Around the request and nothing else: what the request's caller does
        around it (import_file asking the disk) is not Sonarr's, and gets
        _AskedOfSonarr. Noting a request whose caller then absorbs the error
        is harmless, because only an exception that reaches run() is compared.

        Only what a series' run asks. run_manual and the staging sweep have
        handlers of their own, and _parse_check absorbs its own failures.
        """
        try:
            yield
        except Exception as exc:
            self._sonarr_failure = exc
            raise

    def _run_series(self, spec: SeriesSpec,
                    only_episodes: list[tuple[int, int]] | None = None) -> tuple[list[Result], str | None]:
        """Returns (results, skip_reason) — skip_reason is set instead of ever
        touching wanted() when the series was never actually searched at all.
        """
        with self._asking_sonarr():
            series = self.sonarr.series_by_tvdb(spec.tvdb_id)
        if series is None:
            log.warning("tvdb %s is in the config but not in Sonarr — skipping", spec.tvdb_id)
            return [], "not in sonarr"

        title = series["title"]
        self.progress.start_series(title)
        # per-episode monitored is checked inside wanted() below, but an unmonitored
        # series doesn't reliably cascade that to every episode row — check it here
        # too, so turning a series off in sonarr is enough on its own, no config edit
        if not series.get("monitored", True):
            log.info("%s: unmonitored in sonarr — skipping", title)
            return [], "unmonitored in sonarr"
        with self._asking_sonarr():
            wanted = self.sonarr.wanted(series["id"], spec.seasons, spec.seasons_from,
                                            spec.ignore_air_date, has_ended(series))
        # Fetch this now: those episodes and no others are fetched, and only
        # while Sonarr still wants them (one grabbed since the press is not
        # fetched again). Every missing episode is still planned: a video is
        # kept from the wrong episode by the right one taking it, and "The
        # Heist, Part 2" is Part 1's best title where Part 2 isn't in the plan.
        asked = {tuple(e) for e in only_episodes} if only_episodes else None
        missing = [ep for ep in wanted if asked is None or (ep.season, ep.number) in asked]
        if not missing:
            log.info("%s: nothing missing", title)
            return [], None

        log.info("%s: %d episode(s) missing", title, len(missing))
        self.progress.stage(f"{len(missing)} missing")
        # The whole series, files and all, for the one question the wanted
        # episodes can't answer: whether a video that claims a number is really
        # named for a different episode (matcher.numbering_match). wanted() is
        # only what Sonarr is missing, and the episode a video is named after
        # is usually one it already has. Handed over as a function and not
        # fetched here, because a channel that names its episodes claims no
        # numbers and would pay one more Sonarr request per series per cycle
        # for nothing; _plan asks only once a listing states a number a wanted
        # episode is waiting on, and the cache makes it once however many
        # sources do.
        def episodes() -> list[Episode]:
            # asked lazily from inside _plan, between the calls that raise a
            # source's errors, so it is marked here where it is made and not
            # guessed at where run() catches it
            with self._asking_sonarr():
                return self.sonarr.episodes(series["id"])
        whole_series = functools.cache(episodes)
        if self.queue is None:
            plan = self._plan(spec, wanted, title, whole_series, series.get("runtime"))
            return [self._fulfil(spec, title, ep, plan) for ep in missing], None

        # Before anything is listed, probed or planned: an episode the download
        # queue already holds has its video chosen and its place taken, and
        # matching it again could only pick a second video for the one episode,
        # or spend a probe on a question that's already answered. It gets a
        # Result from the queue's own entry instead, and the plan is made for
        # the rest. With nothing left, no source is even listed.
        held, wanted = self.queue.partition(spec.tvdb_id, wanted)
        mine = {ep.id for ep in missing}
        held = [(ep, entry) for ep, entry in held if ep.id in mine]
        from_queue: dict[int, Result] = {}
        for ep, entry in held:
            # Run now goes to the front, including for an episode a scan put
            # in the queue earlier and that is still waiting its turn. Only a
            # waiting scan's: a running one has already started, and a manual
            # one is ahead of Run now already.
            if self._origin == "run-now" and entry.state == "waiting" and entry.origin == "cycle":
                self.queue.promote(entry.key, "run-now")
            from_queue[ep.id] = self._held(
                dict(series=title, season=ep.season, number=ep.number, episode_title=ep.title), entry)
        if held:
            log.info("%s: %d already in the download queue", title, len(held))
        if len(held) == len(missing):
            return [from_queue[ep.id] for ep in missing], None
        plan = self._plan(spec, wanted, title, whole_series, series.get("runtime"))
        # in Sonarr's order, as a Run without a queue reports them
        return [from_queue[ep.id] if ep.id in from_queue else self._fulfil(spec, title, ep, plan)
                for ep in missing], None

    def _cap(self) -> str:
        """The download cap as a Result words it: '24h', '1.5h'."""
        return f"{self.cfg.queue.max_hours:g}h"

    def _held(self, base: dict, entry: downloads.Entry) -> Result:
        """What an episode the download queue holds reports, from its entry."""
        now = downloads.utcnow()
        if entry.state == "waiting":
            detail = f"in the download queue since {_ago(entry.enqueued_at, now)}"
            if entry.kills == 1:
                # said, because this is the one that stalled once already, and
                # the next thing that can happen to it is the skip
                detail += f", second try after being killed at {self._cap()}"
            return Result(**base, status="queued", detail=detail, release=entry.stem)
        if entry.state == "importing":
            return Result(**base, status="downloading", detail="downloaded; Sonarr is importing it",
                          release=entry.stem)
        return Result(**base, status="downloading",
                      detail=f"downloading since {_ago(entry.started_at, now)} (of {self._cap()})",
                      release=entry.stem)

    # ── matching ──────────────────────────────────────────────────────────

    def _plan(self, spec: SeriesSpec, wanted: list[Episode], series_title: str | None = None,
              episodes: Callable[[], list[Episode]] | None = None, runtime: int | None = None) -> Plan:
        """`episodes` fetches the series' whole episode list, and is only called
        when numbering_match needs it. None (tests, one-off callers) matches on
        the wanted episodes alone. `runtime` is Sonarr's for the series, in
        minutes, which a title_strip suggestion (nearmiss._too_short) and
        max_runtime_ratio (_too_long) read, and no pass that matches does."""
        plan = Plan()
        plan.runtime = runtime
        # the series' own fuzzy_threshold where it sets one (SeriesSpec.fuzzy_threshold)
        own = getattr(spec, "fuzzy_threshold", None)
        plan.fuzzy_threshold = own if own is not None else self.cfg.fuzzy_threshold
        own_veto = getattr(spec, "fuzzy_words_veto", None)
        plan.words_veto = own_veto if own_veto is not None else self._words_veto()
        # the series' own, and there is no config.yml-wide one (SeriesSpec.placeholder_numbering_veto)
        placeholder_veto = getattr(spec, "placeholder_numbering_veto", False) is True
        used: set[str] = set()
        # "source:id" of every video the download queue has in hand, and every
        # one it has given up on for now. Asked once per plan: the queue can
        # change between series, as this Run's own offers land in it. Empty
        # with no queue, and then nothing below is left out on its account.
        in_queue = self.queue.excluded_videos() if self.queue is not None else frozenset()

        # A premiere that hasn't aired is what an episode's row says while nothing
        # that can be grabbed exists, and it is never probed, so it is not in the
        # pool any pass that picks a video to grab chooses from. Each source
        # matches its premieres against the episodes still open and parks the
        # result here; the plan takes what is parked only once every source has
        # been looked at, so a video that can be grabbed, from this source or a
        # later one, beats it. A premiere that took the episode's slot in
        # whichever pass found it first would leave the aired copy beside it (a
        # re-premiere, a teaser next to the full upload) or in the next source
        # untried, with the row saying "waiting".
        #
        # How much a premiere holds depends on how it was matched. A free match
        # (an id, an exact title, a number the listing printed) is the strongest
        # key there is, and stronger than a date or a fuzzy score: 'Part 5' the
        # premiere and 'Part 4' aired the day before are both close enough in
        # title and date for those passes to hand 'Part 4' the slot, and that
        # grabs the wrong episode. So an episode a premiere holds this way is not
        # offered to any source's date or fuzzy pass, as an exact match on a
        # video that can be grabbed ends the search.
        # Only a free match on a video that can be grabbed, here or in a later
        # source, takes it back. A premiere only a fuzzy title names holds nothing,
        # and a free-key premiere in a later source replaces it and holds: for the
        # episode it was guessed at, or (fuzzy_match picks the best video per
        # episode, not the best episode per video) for the one it names. Of two
        # free-key premieres the first stays, and it is the one the row names.
        parked: dict[int, tuple[Candidate, str]] = {}
        held: set[int] = set()
        # each source as it was left: its name (_source_named), what its
        # exact-title pass is handed, taken or not (the listing less the
        # known-dead, the download queue's and the premieres), what its passes
        # could still have chosen when they were done, and whether the listing
        # stopped at its catalogue_limit. Read once matching is over, for the
        # rows of what is left unmatched: see _near_misses.
        left_over: list[tuple[SourceSpec, str, list[Candidate], list[Candidate], bool]] = []

        for n, source_spec in enumerate(spec.sources):
            outstanding = [e for e in wanted if e.id not in plan.assignments]
            if not outstanding:
                break

            ytdl_defaults = self.cfg.provider(source_spec.type).ytdl
            source = build(source_spec.type, source_spec.options, self.cfg.credentials_file, ytdl_defaults)
            limit = int(source_spec.options.get("catalogue_limit", self.cfg.catalogue_limit))
            ttl_hours = float(source_spec.options.get("catalogue_ttl_hours", self.cfg.catalogue_ttl_hours))
            # each entry has a slot of its own (a second entry with the same label is
            # numbered after it), and the listing in it is served only to the settings
            # it was listed with: see cataloguecache
            cat_key = catalogue_key(spec.tvdb_id, source_spec.label,
                                    1 + sum(s.label == source_spec.label for s in spec.sources[:n]))
            listed_with = listing_digest(source_spec.type, source_spec.options, limit, ytdl_defaults)
            # what a row and the log lines beside it call this source
            named = _source_named(spec.sources, n)
            candidates = self.catalogue.lookup(cat_key, ttl_hours, listed_with)
            if candidates is None:
                self.progress.stage(f"listing {named}")
                candidates = source.enumerate(limit)
                listed_raw = getattr(source, "listed_raw", None)
                if ttl_hours > 0 and candidates:  # never cache an empty/failed listing
                    self.catalogue.store(cat_key, candidates, listed_with, listed_raw)
                cached_tag = ""
            else:
                listed_raw = self.catalogue.listed_raw(cat_key)
                cached_tag = " [cached]"
            if not candidates:
                # a source that lists nothing is nearly always a broken extractor or
                # a URL that doesn't point where its owner thinks it does — loud, not
                # chatty, because it looks identical to "nothing missing" downstream
                log.warning("  %s: 0 candidate(s)%s — nothing to match against", named, cached_tag)
                why = getattr(source, "unread", "")
                if why:
                    plan.unread.append((named, why))
                continue

            # from here on every candidate carries its source's yt-dlp options.
            # It has to travel on the candidate: a match found in pass 1 can come
            # from any source in the list, and by the time _fulfil probes and
            # downloads it, the source object is long gone and all that is left
            # is a URL. Stamped here rather than inside enumerate() because a
            # listing served from the catalogue cache never goes near enumerate().
            #
            # ytdl_stored is the same source's own block in the shape config.yml
            # stores it — no provider layer, no login. It is what can be written
            # down and resolved again somewhere else, which ytdl_opts can't be:
            # that one holds a paid source's password.
            # build() above has already run clean() over this block (resolve
            # does), so a bad one never gets this far.
            #
            # _enqueue is what reads it: an offer to the download queue carries
            # this block, the queue file stores it, and the child that downloads
            # resolves it again with its own copy of the login.
            stored = ytdlopts.clean(source_spec.options.get(YTDL_KEY))
            # source.ytdl_opts holds the login of a source that needs one, and a
            # candidate's address can come from the catalogue cache, a file
            # anyone can edit. One the login can't go to is left out here, before
            # anything probes or downloads it with that login (the same rule the
            # download child holds a queued entry to: downloads.login_refusal).
            if (source.ytdl_opts or {}).get("password"):
                kept = [c for c in candidates if downloads.login_refusal(source_spec.type, c.url) is None]
                if len(kept) < len(candidates):
                    log.warning("  %s: %d listed address(es) aren't ones its login may go to; left out",
                                named, len(candidates) - len(kept))
                candidates = kept
            for cand in candidates:
                cand.ytdl_opts = source.ytdl_opts
                cand.ytdl_stored = stored

            # a source whose seasons are years ("2026") states its numbers in them,
            # and Sonarr counts its seasons: restated in Sonarr's numbers here, after
            # the catalogue cache has its copy, so the cache keeps what the source
            # listed. The source's own year_seasons, or its provider's default
            # (providers.toml). Sonarr's whole list where there is one: see
            # matcher.seasons_by_year
            year_seasons = source_spec.options.get("year_seasons")
            if year_seasons is None:
                year_seasons = getattr(providers.get(source_spec.type), "year_seasons", False)
            if year_seasons is True:
                restated = matcher.seasons_by_year(
                    candidates, episodes() if episodes is not None else wanted)
                log.info("  %s: %d number(s) stated by year restated in Sonarr's seasons",
                         named, restated)
            # and one that numbers a date-titled show its own way, where the source says to go
            # by the day: after the years, whose restated numbers are then already right
            if source_spec.options.get("match_by_day") is True:
                restated = matcher.numbers_by_day(
                    candidates, episodes() if episodes is not None else wanted,
                    cut=(listed_raw if listed_raw is not None else len(candidates)) >= limit)
                log.info("  %s: %d number(s) restated in Sonarr's by their day", named, restated)

            plan.listed += len(candidates)
            floor = _derive_floor(candidates)
            if floor is not None and (plan.duration_floor is None or floor > plan.duration_floor):
                plan.duration_floor = floor
            if floor is not None:
                for cand in candidates:
                    plan.source_floors[(cand.source, cand.id)] = floor

            # a video we already know is private, age-gated or deleted is not a
            # candidate for anything. leave it out of every pass — otherwise fuzzy
            # matching pairs it with an episode, burns the episode's only slot, and
            # reports "failed" every run from here to eternity.
            #
            # Not a premiere that hasn't aired, though. A failure cached for one
            # (an older version probed them, was told "Premieres in 2 days" and
            # wrote that down as a verdict for probe_retry_days) is not the
            # video's own site refusing it, and it must not keep out the very
            # candidate that is about to become the episode. It is deleted, not
            # just stepped over: ignored only while the listing says upcoming,
            # the same entry would be a dead video again the morning after it
            # airs, for what is left of a week counted from the day it was
            # written. See _waiting.
            dead: set[str] = set()
            dead_drm = 0
            for c in candidates:
                key = cache_key(c.source, c.id, c.ytdl_opts)
                if self._is_premiere(c):
                    self.cache.forget_failure(key)
                entry = self.cache.lookup(key, self.cfg.probe_retry_days)
                if entry is not None and entry.get("failed"):
                    dead.add(c.id)
                    dead_drm += says_drm(self.cache.reason(entry))
                    plan.dead_videos.append((
                        c, dt.date.fromisoformat(entry["probed"]) + dt.timedelta(days=self.cfg.probe_retry_days),
                        self.cache.reason(entry)))
            if dead:
                # Of the dead, the ones yt-dlp called DRM protected, said so:
                # they are the one kind of dead video that is the design working
                # and not a broken extractor or a deleted upload.
                drm_tag = f" ({dead_drm} DRM protected)" if dead_drm else ""
                log.info("  %s: %d candidate(s), %d known-dead%s%s", named, len(candidates),
                         len(dead), drm_tag, cached_tag)
            else:
                log.info("  %s: %d candidate(s)%s", named, len(candidates), cached_tag)

            # A source lists no more than the catalogue_limit it is asked for
            # (yt-dlp's playlistend on YouTube, where 0 is no limit at all; iview
            # and CuriosityStream cut what their APIs return), so a listing
            # exactly that long may have stopped there with more behind it, and
            # an episode further in reads "no source has it" every cycle. "May":
            # a playlist of exactly that many videos looks the same. It is said
            # and nothing else: nothing listed, matched, cached or probed depends
            # on it. A listing from the catalogue cache counts too: the cache
            # serves a listing only to the settings it was listed with, this
            # catalogue_limit among them (cataloguecache.listing_digest), so it
            # was read at this same limit. Every video in the listing counts, the
            # known-dead above, the download queue's below and the premieres
            # too: the limit cut the listing, not what the passes may choose from.
            # Counted before a source left anything out (Source.listed_raw): a YouTube
            # channel search cut at its limit that had playlists in it comes back short.
            if (listed_raw if listed_raw is not None else len(candidates)) == limit:
                log.warning("  %s: stopped at its catalogue_limit of %d and may have more further in. To "
                            "look further, raise catalogue_limit on this source, with catalogue_ttl_hours so "
                            "a deep listing isn't read again every cycle", named, limit)
                plan.full_listings.append((named, limit))

            # The queue's videos are left out of every pass as well, for two
            # reasons. One downloading for an episode already must not be
            # matched to a second episode as well: that would be two children
            # on the one temp file. One in the dead memory went over the cap
            # twice or was cancelled by hand, and matching it again is how it
            # would come straight back. Counted on a line of their own, not in
            # the known-dead count above: those were refused by the video's own
            # site, these by this program, and the fixes are in different
            # places. They join the same set only after that line is logged, so
            # that every pass's free() leaves them out without a second check.
            queue_held = {c.id for c in candidates if f"{c.source}:{c.id}" in in_queue}
            if queue_held:
                log.info("  %s: %d excluded by the download queue", named, len(queue_held))
                dead.update(queue_held)

            # what every pass that picks a video to grab chooses from. A premiere
            # is not in it: a probe of one can only fail ("Premieres in 2 days"),
            # and a failure is written down for probe_retry_days from today, a
            # week past the day it airs; and one that matched first would keep the
            # aired copy beside it from being tried. See _waiting, and `parked`
            # above.
            def free() -> list[Candidate]:
                return [c for c in candidates
                        if c.id not in used and c.id not in dead and not self._is_premiere(c)]

            def take(ep: Episode, hit: tuple[Candidate, str] | None) -> None:
                if hit is None:
                    return
                plan.assignments[ep.id] = hit
                used.add(hit[0].id)
                # what was parked for the episode is nobody's wait now, and its
                # premiere is free for another episode to be parked on
                parked.pop(ep.id, None)

            # this source's premieres, and what a premiere may be parked for. It
            # takes no video out of the pool (the same one can be what two
            # sources' listings say), but one premiere is one episode's wait.
            # A guess is offered what nothing is parked on. A free-key claim is
            # offered what no episode holds, so it takes a video from a guess,
            # this episode's or a neighbour's (see park), and never from a
            # hold: two episodes' claims on one video are the first one's. The
            # episode a video is parked for is still offered it, though: a
            # playlist and the channel it came from list one video, and when
            # only the second has a title_strip its title is the one that
            # matches, and turns the guess into a hold. Both read `parked` each
            # time, so what a hold displaced or a playable video took back is
            # free again with nothing to clear.
            premieres = [c for c in candidates if c.id not in dead and self._is_premiere(c)]

            def guessable() -> list[Candidate]:
                spoken_for = {c.id for c, _ in parked.values()}
                return [c for c in premieres if c.id not in spoken_for]

            def claimable() -> list[Candidate]:
                held_videos = {c.id for ep_id, (c, _) in parked.items() if ep_id in held}
                return [c for c in premieres if c.id not in held_videos]

            # the episodes no premiere holds: what a free-key park may fill, and
            # replace a guess on, and what the date and fuzzy passes may still
            # reach for. A hold is never replaced, a guess is.
            def unheld() -> list[Episode]:
                return [e for e in wanted if e.id not in plan.assignments and e.id not in held]

            # the episodes with no premiere at all, which is all a guess may
            # fill: one guess does not replace another.
            def unparked() -> list[Episode]:
                return [e for e in wanted if e.id not in plan.assignments and e.id not in parked]

            def park(ep: Episode, hit: tuple[Candidate, str] | None, hold: bool) -> None:
                if hit is None:
                    return
                if hold:
                    # the video is this episode's wait, so it is not another's
                    # guess as well. claimable() has already kept it off the
                    # holds, and what is left parked on it can only be a guess.
                    for other in [o for o, (c, _) in parked.items()
                                  if c.id == hit[0].id and o != ep.id]:
                        del parked[other]
                    held.add(ep.id)
                parked[ep.id] = hit  # over a guess, if there was one: see `parked`

            def park_held(ep: Episode, hit: tuple[Candidate, str] | None) -> None:
                park(ep, hit, True)

            # pass 1 — free matches. ID hints and exact titles cost no requests.
            for ep in outstanding:
                take(ep, matcher.cheap_match(ep, free()))

            # pass 1b — a number the source printed, on a title that names the
            # show. Also free, and it goes before the date pass on purpose: a
            # re-upload channel's upload date says nothing about a broadcast ten
            # years earlier, so there is nothing for a date to add here and
            # plenty for it to get wrong. See matcher.numbering_match.
            #
            # Handed Sonarr's whole list too, so a video whose own title names
            # an episode Sonarr already has isn't taken for the wanted one its
            # number happens to name. Fetched only when the listing states a
            # number one of these episodes is waiting on: numbering_match pays
            # for the list only in that case, and so does this.
            def waited_on(cand: Candidate, waiting: set) -> bool:
                claim = matcher.claimed_numbering(cand, series_title)
                try:
                    return claim in waiting
                except TypeError:
                    # A number that can't be hashed is not one of the pairs in
                    # `waiting`, and numbering_match's == says the same of it.
                    # Nothing this program lists states one: CuriosityStream's
                    # and 10's numbers are tuples of two ints, the catalogue
                    # cache reads the ones it kept back as tuples, no other
                    # source states a number, and numbering.parse returns a
                    # tuple. But
                    # Candidate.numbering is a field anything can set, and an
                    # exception out of here is caught by run(), which records
                    # the whole series as failed, grabs none of its episodes,
                    # and fails the run.
                    return False

            def numbered(eps: list[Episode], pool: Callable[[], list[Candidate]],
                         keep: Callable[[Episode, tuple[Candidate, str] | None], None]) -> None:
                waiting = {(e.season, e.number) for e in eps}
                whole = None
                if episodes is not None and any(waited_on(c, waiting) for c in pool()):
                    whole = episodes()
                for ep in eps:
                    keep(ep, matcher.numbering_match(ep, pool(), series_title,
                                                     listing=candidates, episodes=whole,
                                                     fuzzy_threshold=plan.fuzzy_threshold,
                                                     placeholder_veto=placeholder_veto))

            numbered([e for e in outstanding if e.id not in plan.assignments], free, take)

            # pass 1c — the same two free keys, against the premieres, for what
            # 1 and 1b left open. Only now, so a playable video that is a free
            # match itself (here, and in a later source) has already had the
            # episode. What matches is parked and holds its episode: see `parked`.
            # An episode an earlier source only guessed at is still open to this
            # pass, and what matches here replaces the guess. So does a video
            # another episode's guess is parked on: see park.
            if premieres:
                for ep in unheld():
                    park_held(ep, matcher.cheap_match(ep, claimable()))
                numbered(unheld(), claimable, park_held)

            # pass 2 — the good one. needs a probe per candidate to learn upload_date,
            # so it only runs when something is genuinely still missing. most of these
            # candidates were already probed last run (or the one before, or the one
            # before that) — check the cache before spending a request on a video that
            # hasn't changed, and stop probing altogether once max_probes_per_run is hit.
            outstanding = unheld()
            if outstanding:
                for cand in free():
                    # a listing that already told us the date (iview's API does)
                    # has nothing left to learn from a probe at this stage — the
                    # probe before download still happens, in _fulfil
                    if cand.resolved or cand.air_date is not None:
                        continue
                    key = cache_key(cand.source, cand.id, cand.ytdl_opts)
                    cached = self.cache.lookup(key, self.cfg.probe_retry_days)
                    if cached is not None:
                        self.cache.hydrate(cand, cached)
                        continue
                    if self.probes_used >= self.cfg.max_probes_per_run:
                        self.probes_skipped += 1
                        continue
                    self.probes_used += 1
                    # in here is where a run goes quiet for a minute at a time,
                    # so this is the stage that most needs to keep saying so
                    self.progress.stage(f"probing {self.probes_used}/{self.cfg.max_probes_per_run}")
                    if source.resolve(cand):
                        self.cache.record_success(key, cand)
                    else:
                        # resolve() leaves what yt-dlp said on the candidate
                        # (a fake source that only returns None leaves the
                        # default, and that records a failure with no reason).
                        # This is where a date-pass DRM refusal is said, in the
                        # log below and the known-dead count next scan, and not
                        # on an episode's row: the candidate isn't matched to
                        # any episode yet, and this one never will be, so a note
                        # on some episode's no-match would be a guess at which.
                        self.cache.record_failure(key, cand.probe_failure)
                        if says_drm(cand.probe_failure):
                            log.info("  %s: DRM protected, refused: %s", named, cand)
                        dead.add(cand.id)  # don't let a later pass match what just failed
                for ep in outstanding:
                    # anything with a date can be date-matched, whether the date
                    # came from a probe or straight off the listing
                    take(ep, matcher.date_match(ep, [c for c in free() if c.air_date is not None],
                                                refuse_ties=self.cfg.refuse_date_ties))

            # pass 3 — fuzzy titles, because YouTube uploaders can't leave a title alone
            self.progress.stage(f"matching titles against {named}")
            for ep in unheld():
                take(ep, matcher.fuzzy_match(ep, free(), plan.fuzzy_threshold, plan.words_veto))

            # last — a premiere that only a fuzzy title names, for an episode
            # nothing above could match and no earlier source has parked one for.
            # A guess, so it holds nothing (a later source's dated copy takes the
            # episode from it), and like the others it is never probed or
            # date-matched: its date would come from a probe.
            for ep in unparked():
                park(ep, matcher.fuzzy_match(ep, guessable(), plan.fuzzy_threshold, plan.words_veto), False)

            left_over.append((source_spec, named,
                              [c for c in candidates if c.id not in dead and not self._is_premiere(c)],
                              free(), len(candidates) == limit))

        for ep_id, hit in parked.items():
            plan.assignments.setdefault(ep_id, hit)
        self._near_misses(plan, wanted, left_over, used)
        return plan

    def _near_misses(self, plan: Plan, wanted: list[Episode],
                     left_over: list[tuple[SourceSpec, str, list[Candidate], list[Candidate], bool]],
                     used: set[str]) -> None:
        """What the rows of the episodes left unmatched say came nearest. Words
        and nothing else: no match, probe, cache entry or download depends on it.
        See nearmiss.py. Called once the parked premieres are in
        plan.assignments, because an episode a premiere holds is waiting for it,
        and its row says that and not "no source has it".

        From what the passes left over: what each source's passes could still
        have chosen when they were done (not taken, not known-dead or the
        download queue's, not a premiere), less what a later source took. Every
        fuzzy pass had all of that to choose from, so every score here is under
        fuzzy_threshold, and a title another episode took is never this one's
        nearest.

        A title_strip is worked out per source, and only for a YouTube source
        without a title_regex. The others take no title_strip. And
        YoutubeSource._clean takes a title the pattern matches from its group
        and never strips it, and strips one it doesn't match, but a listing
        doesn't keep which was which, so there is no telling which of its
        titles a title_strip would reach. Nor for a listing that stopped at its
        catalogue_limit, because the literal that makes the most exact titles
        in part of a channel need not be the one that does in all of it. The
        official Mr Men channel read 40 deep, the default, holds none of the
        classic episodes, and the best literal there,
        " - Mr. Men Little Miss Mini Adventures", makes five shorts of another
        show (two and a half minutes each) exact titles for classic episodes.
        Read to its end, "Mr Men, " makes 26. The row of such a listing already
        says to read it further.
        """
        unmatched = [ep for ep in wanted if ep.id not in plan.assignments]
        if not unmatched:
            return
        left = [(source_spec, named, pool, [c for c in free if c.id not in used], cut)
                for source_spec, named, pool, free, cut in left_over]
        for ep_id, (cand, score) in nearmiss.nearest(unmatched, [c for _, _, _, free, _ in left for c in free]).items():
            plan.nearest[ep_id] = (nearmiss.on_a_row(cand.title), score)
        for source_spec, named, pool, free, cut in left:
            if cut or source_spec.type != "youtube" or source_spec.options.get("title_regex"):
                continue
            found = nearmiss.title_strip_for(unmatched, pool, free, plan.runtime)
            if found is None:
                continue
            literal, fixes = found
            has = source_spec.options.get("title_strip")
            log.info("  %s: a title_strip of %r%s would make %d of the %d unmatched episodes exact titles",
                     named, literal, nearmiss.after_the_one_it_has(has), len(fixes), len(unmatched))
            plan.title_strips.append((named, literal, has,
                                      {ep_id: nearmiss.on_a_row(cand.title) for ep_id, cand in fixes.items()}))

    # ── doing the thing ───────────────────────────────────────────────────

    def _drift(self, strategy: str) -> matcher.Drift | None:
        """How far the dates may disagree before confirm() rejects, given how the
        match was made. None means work it out from the candidate alone.

        An exact title match is the strongest key either source offers, and it
        beats both dates involved. Sonarr's comes from TVDB, whose dates for a
        web series are whatever a volunteer entered — every Tom Scott episode is
        logged exactly 7 days before its upload. Ours is only when the video was
        posted. Two videos sharing a title character for character is the rare
        case; a wobbly TVDB date is the normal one.

        The window is asymmetric because the two directions aren't the same
        claim. A video posted *after* the broadcast is just catch-up — iview
        publishes 2019 episodes with this year's date on them, and any cap at
        all rejects every one of those, so there isn't one. A video posted long
        *before* the episode aired can't be that episode, so that side keeps its
        limit.

        A stated season/episode number gets the same treatment, and needs it
        more. The channels that print numbering are re-upload channels, so the
        upload date is years after the broadcast by definition — Junior Vets is
        a 2015 show posted in the 2020s. Without this the key would match
        correctly and then be rejected on a date nobody ever claimed was a
        broadcast date, which is the whole failure it exists to fix.

        Fuzzy title matches deliberately get none of this. Fuzzy is already the
        last resort, and a narrow date window is the only thing still standing
        between it and matching the wrong episode.
        """
        if strategy not in ("title-exact", "numbering"):
            return None
        return matcher.Drift(earlier=self.cfg.title_match_drift_days, later=None)

    def _budget_spent(self, provider: str) -> str | None:
        """Why this grab can't happen yet, or None if it can.

        Both counters have to allow it, and the message says which one refused.
        "max_per_run=20 reached" and "curiositystream: max_per_run=3 reached"
        are different situations with different fixes, and reporting the wrong
        one sends somebody to change the wrong number.
        """
        if self.budget <= 0:
            return f"max_per_run={self.cfg.max_per_run} reached"
        remaining = self.provider_budget.get(provider)
        if remaining is not None and remaining <= 0:
            return f"{provider}: max_per_run={self.cfg.provider(provider).max_per_run} reached"
        return None

    def _spend(self, provider: str) -> None:
        """One off both counters, and the strip told. Spent by an inline
        download that worked, or an offer the queue took: never by a refusal,
        which fetched nothing and added nothing."""
        self.budget -= 1
        if provider in self.provider_budget:
            self.provider_budget[provider] -= 1
        self.progress.set_budget(self.budget)

    def _keep(self) -> dict:
        """download()'s keep_stems, when a queue is attached: every active
        entry's temp stem. An inline download cleans up stale temp files as it
        starts, and a queued entry's idle .part (waiting its turn, or a
        sibling's .fNNN half way through a merge) looks exactly like one.
        Empty with no queue, so the call is today's, keyword and all."""
        return {} if self.queue is None else {"keep_stems": self.queue.temp_stems()}

    @staticmethod
    def _halving(cand: Candidate, said: list[str]) -> dict:
        """download()'s notes, for a candidate that keeps one story of a
        half-hour (Candidate.half): what the cut came to goes on the row. Empty
        for any other, so the call is today's, keyword and all."""
        return {} if cand.half is None else {"notes": said}

    def _skipped(self, base: dict, record: downloads.DeadRecord) -> Result:
        """No match, and the queue remembers giving up on one for this episode.

        A kill is a problem to look at, not a quiet no-match: the only upload
        there is stalls, and somebody may know of another. A cancel is
        somebody's own choice, so it stays a no-match and only says why.
        """
        day = downloads.skip_day(record.until)
        if record.reason == "killed":
            return Result(**base, status="killed",
                          detail=f"{record.video} went over the {self._cap()} cap twice and was "
                                 f"stopped; skipped until {day}. Another upload that "
                                 f"matches before then is used, or paste one on Manual grab.")
        return Result(**base, status="no-match",
                      detail=f"the only match ({record.video}) was skipped by hand until {day}")

    def _enqueue(self, spec: SeriesSpec, title: str, ep: Episode, cand: Candidate,
                 strategy: str, stem: str, base: dict) -> Result:
        """Hand a match to the download queue, and say what it answered.

        The offer is built from the candidate's stored yt-dlp block, never its
        resolved options: those carry a paid source's login, and Offer has no
        field that could hold them. The source type is the candidate's
        source, which is what a scheduled candidate's source always is; one
        that isn't a registered type fails the queue's check as unusable
        rather than being admitted under somebody else's login and pacing.

        The budget is spent only when the offer is taken. Full, unsaved and
        unusable added nothing, so they cost nothing, and "held" can't happen
        after the partition, bar a race nothing in one Run can make.
        """
        key = key_for(spec.tvdb_id, ep.season, ep.number)
        verdict = self.queue.offer(self.cfg, downloads.Offer(
            key=key, tvdb_id=spec.tvdb_id, season=ep.season, episode=ep.number,
            series_title=title, episode_title=ep.title or "", stem=stem,
            source=cand.source, source_type=cand.source, video_id=cand.id, url=cand.url,
            ytdl=dict(cand.ytdl_stored), origin=self._origin, half=cand.half,
        ))
        found = dict(base, strategy=strategy, release=stem)
        if verdict.kind == downloads.QUEUED:
            self._spend(cand.source)
            log.info("  %s: into the download queue", stem)
            failure = self.queue.last_failure(key)
            if failure is not None:
                # Its last try failed, and here it is again. Reported as a
                # failure rather than as queued, or a download that fails the
                # same way every hour would sit in the waiting pile for ever
                # looking like progress.
                when = f" {_clock(failure.at)}" if failure.at is not None else ""
                why = f": {failure.detail}" if failure.detail else ""
                return Result(**found, status="failed", detail=f"last try failed{when}{why}; queued again",
                              requeued=True)
            return Result(**found, status="queued",
                          detail=f"in the download queue ({verdict.waiting} waiting, "
                                 f"{verdict.downloading} downloading)")
        if verdict.kind == downloads.FULL:
            return Result(**found, status="queue-full",
                          detail=f"the download queue is full ({verdict.waiting + verdict.downloading} "
                                 f"of {verdict.limit}); the next scan tries again")
        if verdict.kind == downloads.HELD:
            if verdict.entry is not None:
                return self._held(base, verdict.entry)
            return Result(**found, status="queued", detail="in the download queue already")
        if verdict.kind == downloads.UNUSABLE:
            # A release name over downloads.STEM_BYTES, most likely: a long
            # enough episode title makes one, and the queue won't keep a name
            # the filesystem might not. Every scan says so until it's dealt with.
            log.warning("  %s: the download queue refused it as unusable", stem)
            return Result(**found, status="failed",
                          detail="the match's address or file name isn't one the download queue will keep")
        if verdict.kind == downloads.UNSAVED:
            log.warning("  %s: the download queue couldn't be saved, so it wasn't queued", stem)
            return Result(**found, status="failed",
                          detail="couldn't save the download queue (/config full or read-only?)")
        # an answer downloads.VERDICTS doesn't have: a bug in the queue, and
        # nothing was spent, so it's a failure that says so rather than a guess
        log.error("  %s: the download queue answered %r", stem, verdict.kind)
        return Result(**found, status="failed",
                      detail=f"the download queue gave an answer this doesn't know ({verdict.kind!r})")

    def _words_veto(self) -> bool:
        return bool(getattr(self.cfg, "fuzzy_words_veto", False))

    @staticmethod
    def _duration_floor(spec: SeriesSpec, plan: Plan, cand: Candidate | None = None,
                        per_source: bool = False) -> tuple[int, str]:
        """The clip/episode cutoff for this series, and where it came from.

        config.yml always wins — a number somebody typed on purpose is a
        judgement about their show, not a guess to be second-guessed.

        With per_source (config.yml's floor_per_source) a video is held to the
        floor its own source's listing justified, where it justified one. Off,
        every video is held to the highest any source justified, so a series with
        a full-episode playlist and a channel of shorts has the shorts' videos
        held to the episodes' floor.
        """
        if spec.min_duration is not None:
            return spec.min_duration, "min_duration"
        own = plan.source_floors.get((cand.source, cand.id)) if per_source and cand is not None else None
        if own is not None:
            return own, "derived from its own source's listing"
        if plan.duration_floor is not None:
            return plan.duration_floor, "derived from the source listing"
        return DEFAULT_MIN_DURATION, "default"

    @staticmethod
    def _too_long(ep: Episode, cand: Candidate, runtime, ratio: float | None) -> str | None:
        """Why this video is too long to be `ep`, or None: over `ratio` times the
        running time Sonarr lists (config.yml's max_runtime_ratio, None for off).

        A title or a number can be on a compilation as much as on an episode, and
        the clip floor only refuses what is short. Held to the longer of the
        episode's own runtime and its series', because each is wrong in its own
        direction: a double episode's series runtime is half of it, and TVDB has
        episodes down as a minute or two that aren't. Where Sonarr has neither, or
        the video has no length, there is nothing to hold it to.
        """
        minutes = max((m for m in (ep.runtime, runtime) if isinstance(m, (int, float))
                       and not isinstance(m, bool) and m > 0), default=None)
        if ratio is None or minutes is None or cand.duration is None or cand.duration <= ratio * minutes * 60:
            return None
        return (f"{cand.duration}s is over {ratio:g} times the {minutes:g} min "
                f"Sonarr lists (max_runtime_ratio)")

    @staticmethod
    def _is_premiere(cand: Candidate) -> bool:
        """A candidate that is waited for and not probed. One that is already
        resolved (the listing carried everything a probe would) is not: there is
        nothing to ask, so the flag has nothing to spare it."""
        return cand.upcoming and not cand.resolved

    @staticmethod
    def _waiting(base: dict, cand: Candidate, strategy: str) -> Result:
        """A match that is a premiere which hasn't aired: not probed, not failed.

        A probe of one can only fail, and a failed probe is remembered for
        probe_retry_days from the day it failed. That is a verdict on a video
        that has no verdict yet, and it would still stand a week after the
        premiere aired. So nothing is asked and nothing is written, and the
        first run after it airs finds a video like any other and probes it
        normally.

        "no-match", which the pages already count as a wait and not a problem
        (web._WAITING_STATUSES), so it doesn't turn a row red or add a status
        every table has to learn. The detail carries the word "premiere".

        The flag is believed for a good deal, and it is worth saying how much.
        Candidate.upcoming comes off a channel's own listing (or a
        catalogue-cache file anyone can edit, which is why it is read back only
        as a real True), and while it is set the video is not probed and not
        grabbed. It never reaches the cache as a verdict, the queue or a
        filename, but it does decide that one video waits. A listing that goes
        on calling a cancelled premiere upcoming keeps that video waiting for as
        long as it does, and a listing served from the catalogue cache is as
        old as its TTL, so a premiere that has aired since waits that long too.
        Nothing that can be grabbed by a free match is held up by it, though: a
        premiere is matched only after every source's free passes have had their
        turn at a video that can be grabbed (see `parked` in _plan). What it does
        hold, against every source's date and fuzzy passes, is the episode its
        title or number names, because a neighbouring episode aired a day before
        is a worse answer than a wait. That includes a cancelled premiere left
        listed: the episode's real upload under another title stays unmatched
        for as long as the flag does. Nothing bounds it. The scheduled time is
        in only some of the listings yt-dlp reads, and a date can't tell that
        upload from the neighbour the hold is there to stop. `title_strip` is
        the way out: it makes the upload an exact title, which beats a premiere.
        The row says so, because it is all the operator sees of a stuck one.
        """
        name = f"{cand.title!r}" if cand.title else cand.id
        return Result(**base, status="no-match", strategy=strategy,
                      detail=f"matched {name} ({cand.source} {cand.id}), a premiere that hasn't "
                             f"aired yet; not probed. If it never airs, set title_strip on the "
                             f"source so the aired copy matches by title")

    @staticmethod
    def _probe_failed(cand: Candidate, reason: object, cached: bool = False) -> str:
        """What a failed probe is called on the run's rows.

        "probe failed" is what an operator reads as a broken extractor, and one
        failure in particular is not: iview and CuriosityStream have yt-dlp say
        outright that the video is DRM protected, drop every format and raise.
        That is the DRM refusal working, so it says so. Every other failure,
        including one with no reason (a cache written before reasons were kept,
        or a reason nobody could read), stays "probe failed".

        On YouTube it goes on to say which player client was asked and what that
        client said, because the request is the thing to look at and a bare
        failure says nothing about it. Measured on a channel of older uploads:
        under the default client every video read "This video is not available",
        which sends you looking at the video, and `player_client: android` on
        the source fixed all of them. When what it said is one of the "nothing
        usable came back" answers (sources.base.unusable_phrase) the row also
        says another player client may work, and where the setting is.

        The client is read off cand.ytdl_opts, which is what the probe (or, for
        a cached row, the cache key) was made under, so the row cannot name a
        client the probe did not ask. A cached row can only say what the file
        kept, and that is the fixed phrase of the "nothing usable" family and
        nothing else (probecache.record_failure): a private video's own text
        is never written down, so its cached row names the client and stops.

        Only the wording. The row is `failed` either way, the failure is cached
        for probe_retry_days either way, and nothing here asks yt-dlp for a
        format it withheld or chooses a client. See sources.base.says_drm.
        """
        if says_drm(reason):
            return "DRM protected (cached)" if cached else "DRM protected"
        head = "probe failed (cached)" if cached else "probe failed"
        if cand.source != "youtube":
            # a player client is a YouTube idea. iview's and CuriosityStream's
            # failures are about their own APIs and logins, and "the default
            # client said" on one would send the operator looking at the wrong
            # setting.
            return head
        client = ytdlopts.player_client(cand.ytdl_opts)
        who = ("the default client" if not client
               else f"player client{'s' if ',' in client else ''} {client}")
        # a cached reason is only ever the phrase; and one that is not text or
        # not from this family is nothing, whatever a hand-edited file holds
        said = (unusable_phrase(reason) if cached else said_on_a_row(reason, cand.ytdl_opts))
        text = f'{head}: {who} said "{said}"' if said else f"{head}: asked {who}"
        if unusable_phrase(reason):
            # A hook for the other half of this (the youtube source trying
            # android itself when the default yields nothing) would sit here.
            # It is not built: it changes what every YouTube series downloads
            # with, so for now the row only points at the setting.
            other = ("try a different player_client on the source" if client and "android" in client.split(",")
                     else "set player_client: android on the source")
            text += f"; another player client may work: {other}"
        return text

    def _no_source_has_it(self, plan: Plan, ep: Episode) -> str:
        """The detail of an episode no source matched, when the sources did list
        something. The one place it is put together.

        Each source whose listing stopped at its catalogue_limit is named, with
        the limit and the way out: the episode may be further in than that
        listing was read, and then "no source has it" is only true of the part
        that was looked at. Short, because the tracked-series page and the
        one-shot report show it on every such episode of the series, and the
        status cache keeps no more than statuscache.DETAIL_CHARS of it. The rest
        of the way out, catalogue_ttl_hours so a deep listing isn't read again
        every cycle, is in the log line from _plan. A source is named as
        _source_named names it, here and below.

        Then what came nearest in what was read, from _near_misses: the nearest
        title that holds the episode's whole title, with its score against
        fuzzy_threshold, and each title_strip that would make this episode and
        some others exact titles, by the name of the source it would go on.
        "Would make", and not "set title_strip to": it is what to take out of
        the titles as they are listed now, on top of any title_strip the source
        already has, so where it has one the row says the literal goes after it,
        as the last item of a list (nearmiss.after_the_one_it_has). With each,
        the title it would make this episode's exact title, unless that is the
        nearest title the row has just named. The title a title_strip makes
        exact carries the literal, which pulls its score down, so the nearest
        can be another video: where a channel lists
        "Mr Happy (Full Episode)" and a short of another show, "Mr. Happy - Mr.
        Men Little Miss Mini Adventures", the full episode is the nearest and
        " - Mr. Men Little Miss Mini Adventures" makes the short exact. The
        title it makes exact is the one to look at before setting it.
        """
        dead = _dead_video_of(plan, ep)
        if dead is not None:
            cand, until, reason = dead
            # the right video was found and refused, which "no source has it" hid:
            # said the way a cached probe failure reads on a matched row
            said = said_on_a_row(reason) if reason else None
            return statefile.cut(f"its video {cand.id} is known-dead until {until.isoformat()}"
                                 + (f": {said}" if said else ""), statefile.REASON_CHARS)
        detail = "no source has it"
        for source, limit in plan.full_listings:
            detail += (f"; {source} stopped at its catalogue_limit of {limit} and may have more further "
                       "in: raise it to look further")
        named = None  # the nearest title, as the row shows it
        near = plan.nearest.get(ep.id)
        if near is not None:
            named, score = near
            detail += (f"; nearest listed title {named!r} scored {nearmiss.score_on_a_row(score)} against "
                       f"fuzzy_threshold {plan.fuzzy_threshold:g}")
        for source, literal, has, fixes in plan.title_strips:
            if ep.id in fixes:
                detail += (f"; a title_strip of {literal!r} on {source}{nearmiss.after_the_one_it_has(has)} would "
                           f"make {len(fixes)} of these exact titles")
                if fixes[ep.id] != named:
                    detail += f", this one {fixes[ep.id]!r}"
        return detail

    def _fulfil(self, spec: SeriesSpec, title: str, ep: Episode, plan: Plan) -> Result:
        base = dict(series=title, season=ep.season, number=ep.number, episode_title=ep.title)

        hit = plan.assignments.get(ep.id)
        if hit is None:
            if plan.unread and (self.queue is None or self.queue.dead_for(
                    key_for(spec.tvdb_id, ep.season, ep.number)) is None):
                # a source that answered in a way nobody could read is a fault to look
                # at, not a wait: "no-match" would leave it among the episodes that
                # just aren't out yet
                return Result(**base, status="failed",
                              detail="; ".join(f"{name} couldn't be listed: {why}" for name, why in plan.unread))
            if not plan.listed:
                # "no source has it" is a lie when no source listed anything to have —
                # say which it is, or a wrong source URL looks exactly like a show
                # nobody has uploaded (see youtube.py's channel_url)
                return Result(**base, status="no-match", detail="every source listed 0 candidates — check the source URL")
            if self.queue is not None:
                record = self.queue.dead_for(key_for(spec.tvdb_id, ep.season, ep.number))
                if record is not None:
                    return self._skipped(base, record)
            return Result(**base, status="no-match", detail=self._no_source_has_it(plan, ep))

        cand, strategy = hit
        if self._is_premiere(cand):
            return self._waiting(base, cand, strategy)
        if not cand.resolved:
            # probe by URL, not via the source that found it — a cheap match in pass 1
            # can come from any source in the list, not just the first one
            key = cache_key(cand.source, cand.id, cand.ytdl_opts)
            cached = self.cache.lookup(key, self.cfg.probe_retry_days)
            if cached is not None:
                if cached.get("failed"):
                    return Result(**base, status="failed", strategy=strategy,
                                  detail=self._probe_failed(cand, self.cache.reason(cached), cached=True))
                self.cache.hydrate(cand, cached)
            else:
                info, reason = probe_or_reason(cand.url, cand.ytdl_opts)
                if info is None:
                    self.cache.record_failure(key, reason)
                    return Result(**base, status="failed", strategy=strategy,
                                  detail=self._probe_failed(cand, reason))
                apply_probe(cand, info)
                self.cache.record_success(key, cand)

        # spec.check_air_date is off unless this series asked for it, so `drift`
        # is usually moot — it stays because the two say different things: one is
        # whether the date is evidence at all, the other is how much slack to
        # give it once it is. See SeriesSpec.check_air_date.
        reason = matcher.confirm(ep, cand, self._drift(strategy),
                                 check_air_date=spec.check_air_date)
        if reason:
            return Result(**base, status="rejected", strategy=strategy, detail=reason)

        floor, floor_source = self._duration_floor(spec, plan, cand,
                                                   getattr(self.cfg, "floor_per_source", False))
        if cand.duration is not None and cand.duration < floor:
            return Result(
                **base,
                status="rejected",
                strategy=strategy,
                # name the number and where it came from: the old message said only
                # "is a clip, not an episode", which is unarguable-sounding right up
                # until the floor is the thing that's wrong
                detail=f"{cand.duration}s is under the {floor}s floor ({floor_source})",
            )
        too_long = self._too_long(ep, cand, plan.runtime, getattr(self.cfg, "max_runtime_ratio", None))
        if too_long:
            return Result(**base, status="rejected", strategy=strategy, detail=too_long)

        # not ep.season/ep.number — on a scene-mapped series those are not the
        # numbers Sonarr's parser expects to read. See Episode.release_numbers.
        rel_season, rel_number = ep.release_numbers
        stem = naming.release_name(
            title, rel_season, rel_number, ep.title,
            cand.height, cand.vcodec, cand.acodec, cand.source,
        )

        if self.verify_parse:
            problem = self._parse_check(stem, ep)
            if problem:
                # the episode title is the part of a release name most likely to
                # confuse a parser — it's free text, and Sonarr reads things like
                # "Episode 11", "Part 3" or a stray "1x04" in it as numbering that
                # overrides the SxxExx we put there on purpose. It's also the part
                # Sonarr needs least: it matches on SxxExx and renames to its own
                # scheme on import. So ask again without it before giving up.
                bare = naming.release_name(
                    title, rel_season, rel_number, ep.title,
                    cand.height, cand.vcodec, cand.acodec, cand.source,
                    include_title=False,
                )
                if bare != stem and self._parse_check(bare, ep) is None:
                    log.info("  %s: dropped the episode title, Sonarr reads the name correctly without it", ep.title)
                    stem = bare
                else:
                    return Result(**base, status="parse-mismatch", strategy=strategy,
                                  detail=problem, release=stem)

        if self.dry_run:
            return Result(**base, status="dry-run", strategy=strategy,
                          detail=str(cand), release=stem)

        # this exact release already in staging means an earlier run downloaded it
        # and Sonarr never took it. If the ledger says it came from this very
        # candidate, hand it over instead of fetching it again — the download would
        # only replace a file with an identical one, and it costs no budget. The
        # name alone isn't proof: a wrong earlier match can share it (see Ledger),
        # and then downloading is right, because download() replaces the file.
        source_key = f"{cand.source}:{cand.id}"
        # what keeping one story of a half-hour came to, for the row (see _halving)
        said: list[str] = []
        path = staging.staged(self.cfg.staging_dir, stem)
        if path is not None and not self.ledger.came_from(path.name, source_key):
            log.info("  %s is in staging but not from this match — downloading this one over it", path.name)
            path = None
        if path is not None:
            log.info("  %s is already in staging from an earlier run — importing it, not downloading it again",
                     path.name)
        else:
            # first, and the same with a queue or without: with the queue on,
            # max_per_run is how many new entries one scan may add, and its
            # messages say the same thing either way
            exhausted = self._budget_spent(cand.source)
            if exhausted:
                return Result(**base, status="budget", strategy=strategy,
                              detail=exhausted, release=stem)
            # The seam. With the queue on, the download is handed to it and
            # this Run moves on; the leftover reuse above stays here because it
            # downloads nothing. A queue that is attached but not admitting
            # (switched off and draining, or a read-only view: a one-shot's, or
            # the loop's while its pump couldn't be opened)
            # downloads inline as before, but around the queue's temp files.
            if self.queue is not None and self.queue.admitting(self.cfg):
                return self._enqueue(spec, title, ep, cand, strategy, stem, base)

            self.progress.start_download(title, spec.tvdb_id, f"S{ep.season:02d}E{ep.number:02d}",
                                         ep.title, stem)
            try:
                path = download(cand, self.cfg.staging_dir, stem, self.cfg,
                                progress_hook=self.progress.hook, **self._keep(),
                                **self._halving(cand, said))
            finally:
                # a raise here still has to clear "downloading", or the UI is stuck
                # showing this grab until the staleness window catches up
                self.progress.finish_download(ok=path is not None)
            if path is None:
                return self._ended(spec.tvdb_id, cand, Result(**base, status="failed", strategy=strategy,
                                                              detail="download failed", release=stem))
            self.ledger.record(path.name, source_key)
            self._spend(cand.source)

        # a grab is done when Sonarr has the file, not when the scan was sent —
        # see staging.py for the five days that difference once cost. The wait can
        # run to minutes; restating the stage on every poll keeps the web UI from
        # reading a long wait as nobody home.
        waiting = f"waiting for Sonarr to import S{ep.season:02d}E{ep.number:02d}"
        self.progress.stage(waiting)
        # import_file also asks the disk about the file, so only the requests it
        # puts to Sonarr are marked, not the call: see _AskedOfSonarr
        outcome = staging.import_file(_AskedOfSonarr(self.sonarr, self._asking_sonarr), path,
                                      self.cfg.sonarr_staging_dir,
                                      tick=lambda: self.progress.stage(waiting))
        # every outcome, not only "stuck": a "pending" here, a slow import still
        # going, overrules the sweep finding this name stuck earlier in the run,
        # and it's never announced itself. See notify.Notifier.saw.
        self.notifier.saw(path.name, outcome, found_by="import", series=title,
                          episode=f"S{ep.season:02d}E{ep.number:02d}", tvdb_id=spec.tvdb_id)
        if outcome.state == "stuck":
            return self._ended(spec.tvdb_id, cand, Result(
                **base, status="unimported", strategy=strategy,
                detail="; ".join([f"{path.name}: {outcome.detail}", *said]), release=stem))
        detail = f"{path.name} -> sonarr"
        if outcome.state == "pending":
            detail += f" (not confirmed yet: {outcome.detail}; the next staging sweep checks again)"
        elif outcome.detail != "imported":
            detail += f" ({outcome.detail})"
        return self._ended(spec.tvdb_id, cand, Result(
            **base, status="grabbed", strategy=strategy, detail="; ".join([detail, *said]), release=stem))

    def _ended(self, tvdb_id: int, cand: Candidate, result: Result) -> Result:
        """A download this Run made, as an event in the download history, and then
        the Result as it was. Only _fulfil's three ends after a download was tried
        come here: a failure before one (a probe, a parse) repeats every hour and is
        the status cache's to say, and so is a wait. A grab Sonarr hasn't confirmed
        yet is counted as imported, as its row is: the staging sweep hands it over.
        Never raises (history.note)."""
        history.note(history.path_for(self.cfg), tvdb_id=tvdb_id, series_title=result.series,
                     season=result.season, number=result.number, episode_title=result.episode_title,
                     outcome=history.outcome_of(result.status), source=cand.source, origin=self._origin,
                     detail=result.detail)
        return result

    def run_manual(self, grab: dict) -> dict:
        """grab_manual, with the saves run() does and the ones it doesn't.

        Three of run()'s five saves have nothing to do here. The probe and
        catalogue caches are untouched, because a manual grab lists nothing and
        probes nothing — the page already did. The status cache is untouched on
        purpose rather than by accident: an entry there says a source found
        something for a series, and nothing did. See manualgrab.

        The other two are not optional. The ledger is what stops the next run
        seeing this file in staging and either re-downloading over it or
        handing it to the wrong episode, and the progress strip has to come
        back to idle or every page in the app goes on claiming a download is
        running until the staleness window expires.

        A grab that raises still saves, still idles the strip, and still comes
        back as an outcome — an exception here is the one case where the page
        would otherwise show nothing at all and the reader would be left
        watching a queue that had already emptied.
        """
        # the strip is shared with the scheduled loop and reads "idle" until
        # something says otherwise. _fulfil never has to say it because run()
        # does it once per cycle; this path has no run() over it, so without
        # this the whole import wait — which can run to minutes — shows as
        # nobody home on every page in the app.
        self.progress.start_run(self.budget)
        self.progress.start_series(grab.get("series_title") or "a manual grab")
        try:
            return self.grab_manual(grab)
        except Exception as exc:
            # the traceback by hand, as manualgrab.answer_probe does: the address
            # is a paste, and the last line of a traceback is an exception text
            # that can repeat it. Both are withheld whole where they hold the
            # login a 10 episode is downloaded with (grab_manual), which goes
            # into the log and onto the grab page's Recently
            url = str(grab.get("url") or "")
            login = manual_login(self.cfg, url)
            log.error("manual grab of %s failed\n%s", mask_address(url, url),
                      ytdlopts.redact(masked_traceback(exc, url), login))
            return {"url": grab.get("url") or "", "series_title": grab.get("series_title") or "",
                    "season": grab.get("season"), "episode": grab.get("episode"),
                    "episode_title": grab.get("episode_title") or "", "key": _slot_of(grab),
                    "state": "failed", "detail": _grab_failed(exc, login)}
        finally:
            self._saving("the staging ledger", lambda: self.ledger.save(self.cfg.staging_dir))
            self._saving("the progress strip", self.progress.idle)
            if not self.dry_run:
                self.notifier.flush()

    def grab_manual(self, grab: dict) -> dict:
        """One pasted URL into one episode slot, and what became of it.

        Everything _fulfil does about *choosing* is gone, because the choosing
        already happened in front of a person who could see both the video and
        the episode. What is left is the half that gets a file into Sonarr
        correctly, and that half is kept whole — the release name, the parse
        check, the staging ledger, the import wait and the stuck-file
        notification are not about trusting a match, they are about Sonarr
        taking the file.

        Four of _fulfil's guards are deliberately not here:

          * the title/date confirm, because a match nobody made cannot be
            contradicted. The person is the match.
          * the duration floor, which exists to catch a source offering a clip
            where an episode should be. Somebody pasting a link has looked at
            it, and a floor derived from a listing this video is not in has
            nothing to say about it anyway.
          * max_per_run, in both directions: it is not checked and not spent.
            That budget is there to stop a run storming a provider, and one
            deliberate grab is not a storm — refusing it because a scheduled
            cycle had already been busy would be the wrong answer to the wrong
            question. With a download queue attached the grab is exempt from
            the queue's limit as well: it goes in past a full queue, and
            starts ahead of everything a scan or Run now put there. It is not
            exempt from the queue's manners, though. It waits out its
            provider's gap (the provider read off the address's host, since a
            grab has no source type), counts against that provider's
            max_concurrent, and is killed at the cap like any other download.
            Those protect somebody's servers and bound a download that
            stalls, and one deliberate grab can do either as well as a scan.
          * the probe, because the page already made it. Which client answered
            is carried in the grab (manualgrab.probe_clients), and rediscovering
            it here would mean asking again and possibly getting a different
            video than the one the page showed.

        The DRM check stays, and it is not optional. Nothing about a person
        choosing a video makes an encrypted stream downloadable, and this
        project does not go near one.
        """
        url = grab.get("url") or ""
        series = self.sonarr.series_by_tvdb(grab["tvdb_id"])
        base = {"url": url, "series_title": grab.get("series_title") or "",
                "season": grab.get("season"), "episode": grab.get("episode"),
                "episode_title": grab.get("episode_title") or "",
                # which episode slot, the way the tracked-series rows key one: a
                # grabbed outcome clears that episode's row (web._manual_overlay)
                "key": _slot_of(grab)}
        if series is None:
            return {**base, "state": "failed",
                    "detail": "Sonarr no longer has that series"}
        title = series.get("title") or base["series_title"]

        ep = next((e for e in self.sonarr.episodes(series["id"])
                   if e.season == grab["season"] and e.number == grab["episode"]), None)
        if ep is None:
            return {**base, "state": "failed", "series_title": title,
                    "detail": f"Sonarr has no S{grab['season']:02d}E{grab['episode']:02d} "
                              f"for {title}"}
        base["series_title"] = title
        base["episode_title"] = ep.title or base["episode_title"]

        cand = Candidate(
            source=grab.get("source") or "manual",
            id=grab.get("video_id") or url,
            url=url,
            title=grab.get("video_title"),
            duration=grab.get("duration"),
            height=grab.get("height"),
            vcodec=grab.get("vcodec"),
            acodec=grab.get("acodec"),
            has_drm=bool(grab.get("has_drm")),
            ytdl_opts=ytdlopts.resolve(grab.get("ytdl") or {}),
        )
        if self.queue is not None:
            # The queue needs a source and an id it can use as the two halves
            # of a temp file's name and as a key that stays the same, and the
            # two above can't promise either. A generic site's yt-dlp id that
            # isn't in HANDLE's alphabet reaches here as "", which falls back
            # to the whole URL; a source off the page's hidden field is
            # whatever was posted. So: the grab's own when it's a handle,
            # otherwise "manual" and a hash of the address. Set on the
            # candidate rather than only on the offer, so an inline download
            # while the queue drains uses the same names as the queue would.
            source, video_id = grab.get("source"), grab.get("video_id")
            cand.source = source if _handle(source) else "manual"
            cand.id = video_id if _handle(video_id) else downloads.url_id(url)
            # what the offer carries: the grab's block as config.yml stores
            # one, which resolve() above has already cleaned once and passed
            cand.ytdl_stored = ytdlopts.clean(grab.get("ytdl") or {})
        if cand.has_drm:
            return {**base, "state": "refused", "detail": "that video is DRM-protected"}

        # the same numbers _fulfil writes, and for the same reason: on a
        # scene-mapped series ours are not what Sonarr's parser expects to read
        rel_season, rel_number = ep.release_numbers
        stem = naming.release_name(title, rel_season, rel_number, ep.title,
                                   cand.height, cand.vcodec, cand.acodec, cand.source)
        if self.verify_parse:
            problem = self._parse_check(stem, ep)
            if problem:
                bare = naming.release_name(title, rel_season, rel_number, ep.title,
                                           cand.height, cand.vcodec, cand.acodec,
                                           cand.source, include_title=False)
                if bare != stem and self._parse_check(bare, ep) is None:
                    stem = bare
                else:
                    return {**base, "state": "refused", "release": stem,
                            "detail": f"Sonarr would misread that filename: {problem}"}

        if self.dry_run:
            return {**base, "state": "dry-run", "release": stem, "detail": str(cand)}

        source_key = f"{cand.source}:{cand.id}"
        path = staging.staged(self.cfg.staging_dir, stem)
        if path is not None and not self.ledger.came_from(path.name, source_key):
            path = None
        if path is None and self.queue is not None:
            # The seam, after the leftover reuse, which downloads nothing and
            # so stays inline. Admitting, the grab becomes a manual entry: it
            # may go past the queue's limit, it starts first, and the pump
            # records how it ends. Draining, an episode the queue still has an
            # entry for isn't downloaded a second time beside it.
            key = key_for(grab["tvdb_id"], ep.season, ep.number)
            if self.queue.admitting(self.cfg):
                return self._enqueue_grab(grab, base, ep, cand, stem, key)
            if self.queue.entry_for(key) is not None:
                return {**base, "state": "refused", "release": stem,
                        "detail": "that episode is in the download queue already; cancel it "
                                  "on this page first, or wait for it"}
            # Nor is a video the queue has for another episode. The inline
            # download would write the same temp file (.tvg-<source>-<id>) a
            # child is writing, or one a waiting entry resumes from, and
            # keep_stems only stops the cleanup deleting it, not a second
            # yt-dlp appending to it. A scan leaves these videos out in _plan;
            # a grab is one video named by hand, so it's refused instead.
            # Admitting has no such check because it doesn't need one: two
            # entries may share a temp stem, and the pump never starts the
            # second while the first runs.
            if temp_stem(cand.source, cand.id) in self.queue.temp_stems():
                return {**base, "state": "refused", "release": stem,
                        "detail": "that video is in the download queue for another episode; "
                                  "wait for it to finish, or cancel that one on this page first"}
        if path is None:
            # The 10 login, for an address that is exactly a 10 episode's while
            # config.yml's manual_grab.tenplay_login is on (sources.manual_login),
            # and nothing for anything else. Here, on the inline download alone:
            # an offer to the queue above carries the stored block and never
            # resolved options, and the queue's child decides the same thing
            # for itself when it downloads (fetchone._options).
            cand.ytdl_opts = ytdlopts.merge(cand.ytdl_opts, manual_login(self.cfg, url))
            label = f"S{ep.season:02d}E{ep.number:02d}"
            self.progress.start_download(title, grab["tvdb_id"], label, ep.title, stem)
            try:
                path = download(cand, self.cfg.staging_dir, stem, self.cfg,
                                progress_hook=self.progress.hook, **self._keep())
            finally:
                self.progress.finish_download(ok=path is not None)
            if path is None:
                return self._grab_ended(grab, cand, ep, {
                    **base, "state": "failed", "release": stem,
                    "detail": "download failed — the log says what yt-dlp refused"})
            self.ledger.record(path.name, source_key)

        waiting = f"waiting for Sonarr to import S{ep.season:02d}E{ep.number:02d}"
        self.progress.stage(waiting)
        outcome = staging.import_file(self.sonarr, path, self.cfg.sonarr_staging_dir,
                                      tick=lambda: self.progress.stage(waiting))
        self.notifier.saw(path.name, outcome, found_by="import", series=title,
                          episode=f"S{ep.season:02d}E{ep.number:02d}",
                          tvdb_id=grab["tvdb_id"])
        if outcome.state == "stuck":
            return self._grab_ended(grab, cand, ep, {**base, "state": "unimported", "release": stem,
                                                     "detail": f"{path.name}: {outcome.detail}"})
        detail = f"{path.name} -> sonarr"
        if outcome.state == "pending":
            detail += f" (not confirmed yet: {outcome.detail}; the next staging sweep checks again)"
        return self._grab_ended(grab, cand, ep, {**base, "state": "grabbed", "release": stem, "detail": detail})

    def _grab_ended(self, grab: dict, cand: Candidate, ep: Episode, said: dict) -> dict:
        """_ended for a manual grab downloaded inline, whose answer is a dict for the
        page rather than a Result. A grab the queue took ends in Pump._end instead."""
        history.note(history.path_for(self.cfg), tvdb_id=grab["tvdb_id"],
                     series_title=said.get("series_title") or "", season=ep.season, number=ep.number,
                     episode_title=said.get("episode_title") or ep.title or "",
                     outcome=history.outcome_of(said["state"]), source=cand.source, origin="manual",
                     detail=said.get("detail") or "")
        return said

    def _enqueue_grab(self, grab: dict, base: dict, ep: Episode, cand: Candidate,
                      stem: str, key: str) -> dict:
        """A manual grab handed to the download queue, as an outcome.

        No source type: a pasted address was never a configured source, and a
        type would give it that provider's login on the say-so of a form. The
        queue paces it by the address's own host instead. The 10 login a 10
        episode's address can have isn't on the offer either: the queue's
        child decides it from the address and config.yml when it downloads
        (fetchone._options). No budget either, as inline (see grab_manual's
        docstring).

        A grab for an episode already waiting in the queue replaces that entry:
        somebody pasting a link for a gap is choosing the video, and the later
        choice is the one they meant. One already downloading (or importing)
        is left alone and the grab is refused. Nothing on the page stops a
        download half way: Cancel only takes an entry that is still waiting
        (pump._asks_step), and the cap is what ends one that won't finish,
        which is why the refusal says when that is.
        """
        ident = f"S{ep.season:02d}E{ep.number:02d}"
        before = self.queue.entry_for(key)
        verdict = self.queue.offer(self.cfg, downloads.Offer(
            key=key, tvdb_id=grab["tvdb_id"], season=ep.season, episode=ep.number,
            series_title=base["series_title"], episode_title=ep.title or "", stem=stem,
            source=cand.source, source_type=None, video_id=cand.id, url=cand.url,
            ytdl=dict(cand.ytdl_stored), origin="manual",
        ))
        if verdict.kind == downloads.QUEUED:
            counts = f"({verdict.waiting} waiting, {verdict.downloading} downloading)"
            if before is not None and before.state == "waiting":
                detail = f"in the download queue in place of the match that was waiting {counts}"
            else:
                detail = f"in the download queue {counts}"
            return {**base, "state": "queued", "release": stem, "detail": detail}
        if verdict.kind == downloads.HELD:
            entry = verdict.entry
            if entry is not None and entry.state == "importing":
                detail = f"{ident} is downloaded already, and Sonarr is importing it"
            elif entry is not None and entry.state == "running":
                detail = (f"{ident} is already downloading (since {_ago(entry.started_at, downloads.utcnow())}); "
                          f"it's stopped at {self._cap()} if it doesn't finish")
            else:
                detail = f"{ident} is in the download queue already"
            return {**base, "state": "refused", "release": stem, "detail": detail}
        if verdict.kind == downloads.UNUSABLE:
            return {**base, "state": "failed", "release": stem,
                    "detail": "that address or file name isn't one the download queue will keep"}
        if verdict.kind == downloads.UNSAVED:
            return {**base, "state": "failed", "release": stem,
                    "detail": "couldn't save the download queue (/config full or read-only?)"}
        # full can't be answered to a manual offer, which may go past the
        # limit; anything else is a bug in the queue, and says so
        log.error("manual grab of %s: the download queue answered %r", ident, verdict.kind)
        return {**base, "state": "failed", "release": stem,
                "detail": f"the download queue gave an answer this doesn't know ({verdict.kind!r})"}

    def _parse_check(self, stem: str, ep: Episode) -> str | None:
        """Make Sonarr agree with us before we spend bandwidth on it.

        Compares against ep.season/ep.number — Sonarr's own numbering — even
        when the name was written with scene numbers, because /parse answers in
        TVDB terms either way. That's the whole point of the exercise: we write
        what the parser expects to read, and check that it lands where we meant.
        """
        try:
            parsed = self.sonarr.parse(stem)
        except Exception as exc:  # a parse check is a nicety, not a reason to abort
            log.debug("parse check unavailable: %s", exc)
            return None

        matched = parsed.get("episodes") or []
        if not matched:
            return "Sonarr parsed the name but matched no episode"
        for m in matched:
            if m.get("seasonNumber") == ep.season and m.get("episodeNumber") == ep.number:
                return None
        got = ", ".join(f"S{m['seasonNumber']:02d}E{m['episodeNumber']:02d}" for m in matched)
        # say when the name carried scene numbers, or the message reads as a
        # contradiction — "we wrote S04E06 and Sonarr says S03E45" is baffling
        # until you know S04E06 was the scene number for S03E45 on purpose
        if ep.release_numbers != (ep.season, ep.number):
            scene = "S%02dE%02d" % ep.release_numbers
            return f"Sonarr reads that name as {got} (written with scene numbering {scene})"
        return f"Sonarr reads that name as {got}"
