"""CLI. Three verbs: check it works, see what it'd do, do it."""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import logging
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit, urlunsplit

from . import cutoffcache, dnsfallback, downloads
from . import manage as manage_module
from . import manualgrab, runrequest
from .config import Config
from .discover import missing_series
from .notify import describe as describe_notify
from .pump import Pump
from .runner import Runner
from .schedule import Schedule
from .sonarr import Sonarr, has_ended

# what a streaming rip is allowed to be. everything from a potato to 4K, because
# you take what the broadcaster gives you — there is no better release coming.
STREAMING_RIP_QUALITIES = {
    "SDTV",
    "WEBRip-480p", "WEBDL-480p",
    "HDTV-720p", "WEBRip-720p", "WEBDL-720p",
    "HDTV-1080p", "WEBRip-1080p", "WEBDL-1080p",
    "WEBRip-2160p", "WEBDL-2160p",
}

# The order _report prints them in, and the only statuses it prints at all: one
# missing from here is left out of the report without a word, which is why
# test_queue_runner checks every status runner.py can emit is in it. queued,
# downloading and queue-full sit with budget, as waits rather than problems;
# killed with the problems, since a video that stalls twice needs somebody.
_STATUS_ORDER = ["grabbed", "dry-run", "queued", "downloading", "budget", "queue-full", "rejected",
                 "parse-mismatch", "unimported", "killed", "failed", "no-match"]

# past this many consecutive failures, waiting longer buys nothing — sonarr is
# either back by now or it isn't, so stop doubling and just keep checking
_MAX_BACKOFF_MULTIPLIER = 8

# how often the wait between cycles looks for a "run now" left by the web UI.
# it's one read of one small file, so the only cost that matters is how long
# somebody stands there after pressing the button.
_REQUEST_POLL_SECONDS = 5

log = logging.getLogger(__name__)


def _log_setup(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )


def _report(results) -> int:
    if not results:
        print("nothing missing. suspicious, but fine.")
        return 0

    by_status = {}
    for r in results:
        by_status.setdefault(r.status, []).append(r)

    for status in _STATUS_ORDER:
        rows = by_status.get(status)
        if not rows:
            continue
        print(f"\n{status} ({len(rows)})")
        for r in rows:
            extra = f"  [{r.strategy}]" if r.strategy else ""
            print(f"  {r.ident}  {r.episode_title}{extra}")
            if r.detail:
                print(f"      {r.detail}")

    # a failure is worth a non-zero exit so a scheduler can shout about it — that
    # only holds for a one-shot run, though. --interval never exits per-cycle, so
    # cmd_run logs this instead of leaning on a return value nothing reads. A file
    # Sonarr refused counts: it was downloaded and is going nowhere on its own.
    # So does killed, which only a Run with a download queue attached reports (the
    # pump's, or a View: a one-shot's, or the loop's while its pump couldn't be
    # opened): the only upload of that episode stalled twice,
    # and nothing fixes that alone. In interval mode it's the cycle's failure
    # warning, the same as failed.
    return 1 if by_status.get("failed") or by_status.get("unimported") or by_status.get("killed") else 0


def _sonarr_address(url: str) -> str:
    """sonarr.url as check prints it: with no login in it.

    A proxy with basic auth in front of Sonarr takes its user:password in
    sonarr.url, and check's output is what gets pasted into an issue. The
    address is worth seeing, to spot the wrong one; the login isn't, only
    that there is one. The host is after the last @, the way requests reads
    it. An @ that isn't before the host is a password with a / typed into it,
    or an address that can't be taken apart, and there's no telling where the
    login ends in either, so none of it is printed.
    """
    if "@" not in url:
        return url
    try:
        parts = urlsplit(url)
    except ValueError:  # "[" with no "]" after it
        parts = None
    if parts is None or "@" not in parts.netloc:
        return "sonarr.url, not shown (it has an @ that isn't a login's)"
    host = parts.netloc.rpartition("@")[2]
    return f"{urlunsplit(parts._replace(netloc=host))} (with a login)"


def cmd_check(cfg: Config, sonarr: Sonarr, _args) -> int:
    # Sonarr not answering is one of the things check exists to find, and it
    # used to raise here, before a word about staging or notify. It says so and
    # carries on through what it can check without Sonarr. How it failed and
    # what to check, the way the web pages say it, and never requests'
    # message, which quotes the URL it asked (manage._sonarr_failed)
    address = _sonarr_address(cfg.sonarr_url)
    try:
        profiles = sonarr.quality_profiles()
        print(f"sonarr    : {address} — ok, {len(profiles)} quality profile(s)")
    except Exception as exc:
        profiles = None
        print(f"sonarr    : {address} — {manage_module._sonarr_failed(exc)}")
    print(f"staging   : {cfg.staging_dir} (sonarr sees {cfg.sonarr_staging_dir})")
    if not cfg.staging_dir.exists():
        print("            ^ that path does not exist in this container")
    # whether it's on and whether the address is set — never the address, and
    # no test message: check reports, it doesn't act
    print(f"notify    : {describe_notify(cfg.notify)}")
    if profiles is None:
        print(f"series    : {len(cfg.series)} configured, not checked against Sonarr")
        return 1
    print(f"series    : {len(cfg.series)} configured")
    for n, spec in enumerate(cfg.series):
        # Sonarr answering /qualityprofile is no promise about /series or
        # /wanted: a proxy letting one path through, a locked database. Said
        # the way the line above says it, never as requests' message, and
        # once: the next series would only ask the same Sonarr again
        try:
            series = sonarr.series_by_tvdb(spec.tvdb_id)
            wanted = (None if series is None
                      else sonarr.wanted(series["id"], spec.seasons, spec.seasons_from,
                                     spec.ignore_air_date, has_ended(series)))
        except Exception as exc:
            left = len(cfg.series) - n - 1
            after = f", and the {left} after it" if left else ""
            print(f"  tvdb {spec.tvdb_id}{after}: not checked — "
                  f"{manage_module._sonarr_failed(exc)}")
            return 1
        if series is None:
            print(f"  tvdb {spec.tvdb_id}: NOT IN SONARR")
            continue
        kinds = ", ".join(s.type for s in spec.sources)
        print(f"  {series['title']}: {len(wanted)} missing, sources: {kinds}")
    return 0


def cmd_discover(cfg: Config, sonarr: Sonarr, _args) -> int:
    missing = missing_series(cfg, sonarr)
    if not missing:
        print("nothing missing. every monitored series already has a config.yml entry.")
        return 0
    print(f"{len(missing)} monitored series with no config.yml entry:")
    for s in missing:
        print(f"  {s['title']}  (tvdb {s['tvdbId']})")
    print("\nadd sources for these with `reefarr web`, or by hand in config.yml.")
    return 0


def cmd_web(args) -> int:
    # deliberately handed no Config, and main() loads none for it: the web UI
    # rereads config.yml on every request (it's the thing writing to it), so
    # it needs the path, not a snapshot taken once at process start. One it
    # can't use is a page saying why (web._read_config), which needs it running
    from .web import create_app

    app = create_app(args.config)
    print(f"reefarr web on http://{args.host}:{args.port} — bind this to the LAN/arr network only, there's no auth")
    # debug=False on purpose: werkzeug's debugger is a remote-code-execution
    # hole if anything can reach it, and "no auth, LAN-only" is not the same
    # promise as "nothing else is ever on this network"
    app.run(host=args.host, port=args.port, debug=False)
    return 0


def cmd_fallback(cfg: Config, sonarr: Sonarr, args) -> int:
    # The quality fallback (fallback.py), which the reefarr-fallback container runs for
    # good. Imported here, as cmd_web imports the web: the fetch loop has no use for it.
    #
    # --once runs one pass now, whatever config.yml's fallback.enabled says: typing it is the
    # asking. It writes the same .fallback.json as the container, and the container keeps its
    # own copy of that file in memory, so a one-shot beside a running container is shown until
    # the container next writes; Run now on the page is the way to do this with it running.
    from . import fallback

    dry_run = bool(args.dry_run or cfg.dry_run)
    if args.once:
        fallback.run(cfg, sonarr, fallback.Store(cfg.fallback_file), "by hand", dry_run=dry_run)
        return 0
    fallback.Daemon(args.config, cfg, dry_run=dry_run).forever()
    return 0


def cmd_split(cfg: Config, sonarr: Sonarr, args) -> int:
    # The episode splitter (split/), which the reefarr-episodemgr container runs for good. Imported
    # here, as cmd_web imports the web: the fetch loop has no use for it. It does nothing but
    # write its heartbeat until config.yml's split.enabled is true, and changes nothing in the
    # library until a series is approved on the Episode splitter page.
    from .split import daemon, flow

    daemon.Daemon(args.config, cfg, flow=flow.Flow()).forever()
    return 0


def cmd_verify(cfg: Config, sonarr: Sonarr, args) -> int:
    # Episode verification (verify/), which the reefarr-episodemgr container runs for good. Imported
    # here, as cmd_split imports the splitter. It does nothing but write its heartbeat until
    # config.yml's verify.enabled is true, and then only what the Episode verification page
    # asks. A check never changes the library or Sonarr; a reimport the operator asks for does,
    # through Sonarr.
    from .verify import daemon

    daemon.Daemon(args.config, cfg).forever()
    return 0


def cmd_episodemgr(cfg: Config, sonarr: Sonarr, args) -> int:
    # The reefarr-episodemgr container: the splitter and verification, each in a process of its
    # own under a supervisor (episodemgr.py). `split` and `verify` still run one alone by hand.
    from . import episodemgr

    return episodemgr.run(args.config)


def cmd_fetch_one(args) -> int:
    # One queued download, in a process of its own: the download queue's pump
    # starts this, and nobody else has a reason to. Handed no Config, and
    # main() loads none for it, like cmd_web but for a different reason: the
    # exit code is the child's contract with the pump, and a config.yml the
    # loop's Config.load refused here would be a traceback and exit 1, which
    # the pump reads as a download that failed. fetchone.main loads it itself
    # and makes that exit 22, "never started". Imported here, as cmd_web
    # imports the web: the loop's own process has no use for it.
    from . import fetchone

    # the payload is bytes, so the binary stream under stdin. None when there
    # is no stdin at all, which fetchone reads as an empty payload
    return fetchone.main(args.config, getattr(sys.stdin, "buffer", None))


def cmd_probe_one(args) -> int:
    # One look-up for the grab page, in a process of its own: the web UI starts
    # this (manualgrab.probe_within) so that a host that never stops talking can
    # be killed at the budget, which a thread cannot be. Nobody else has a
    # reason to. Handed no Config and main() loads none, like fetch-one: a page
    # for pasting an address has no business failing because config.yml
    # doesn't load, and nothing here reads it. Imported here, as cmd_web
    # imports the web.
    from . import manualgrab

    return manualgrab.probe_child_main()


def cmd_check_one(args) -> int:
    # One source checked for the series form, in a process of its own: the web
    # UI starts this (validate.check_within) for the reason it starts
    # probe-one, so a host that never stops talking can be killed when the
    # save's time is up. Nobody else has a reason to. Handed no Config and main()
    # loads none, like probe-one: what the check needs from config.yml comes in
    # its request, read by the web process that sent it, and the login is read
    # here from the file the request names.
    from . import validate

    return validate.check_child_main()


def _written_season(row: dict) -> str:
    """The `season:` acting on this row would write, as " season N", or "".

    Asked of manage.source_entry, which every writer goes through, rather
    than read off the row: that is what decides whether a season reaches
    config.yml at all (only for a source that takes one), and the season is the
    part of a written entry most worth checking before it is written. The page
    shows it beside every button that writes one; this is the same fact here.
    """
    season = (manage_module.source_entry(row) or {}).get("season")
    return f" season {season}" if season else ""


def _scan_label(row: dict) -> str:
    """One catalogue row, said in a way that makes the next step obvious."""
    name = row.get("real_title") or row.get("title") or row.get("key")
    if row.get("tvdb_id"):
        year = f" {row['year']}" if row.get("year") else ""
        return (f"{name} -> tvdb {row['tvdb_id']} ({row.get('tvdb_title')}{year})"
                f"{_written_season(row)}")
    if row.get("why"):
        return f"{name} — {row['why']}"
    return f"{name} — not looked up yet"


# What each figure in the scan's tally that isn't an Add says, in the singular
# and the plural. The line is headed "not in Sonarr", which is true of the name
# the platform lists and not of the series, so these say what the lookup turned
# up rather than contradicting the head, and in the right number. A figure of
# none says nothing. The first can only be more than that with
# manage.read_seasons on, and the second needs the library the scan asked
# Sonarr for (manage.tally).
_NOT_AN_ADD = (
    ("season_of_a_sonarr_series", "turns out to be a season of a series Sonarr has",
     "turn out to be seasons of series Sonarr has"),
    ("in_sonarr", "turns out to be a series Sonarr already has",
     "turn out to be series Sonarr already has"),
    ("another_collection", "is another collection of a show offered once",
     "are other collections of shows offered once"),
)


def _not_an_add(kinds: dict) -> str:
    """The end of the breakdown line: what else is on it that is not an Add.

    ", 2 turn out to be series Sonarr already has" for each figure that isn't
    none, and "" where none is anything, so a scan of a library that has none of
    them adds nothing to the line.
    """
    return "".join(f", {n} {one if n == 1 else many}"
                   for key, one, many in _NOT_AN_ADD if (n := kinds.get(key)))


def cmd_scan(cfg: Config, sonarr: Sonarr, args) -> int:
    """What the platforms carry that Sonarr has never heard of."""
    # a scan with no Sonarr to compare against hands back the stored report
    # untouched, which prints as a perfectly ordinary scan of a library that
    # was never asked. The timestamp is the only thing that moves, so that is
    # what gets checked.
    before = manage_module.read_state(cfg.manage.state_file).get("last_scan")

    # -1 means no ceiling: ask about every show in this scan, however long it
    # takes. The default budget exists so a weekly scan doesn't make ~2500
    # requests in one burst, which is the wrong trade when somebody has just
    # typed the command and is waiting for the answer.
    report = manage_module.scan(cfg, sonarr, platforms=args.platforms or None,
                                resolve_budget=-1 if args.resolve_all else None,
                                resolve_seconds=-1 if args.resolve_all else None)
    if not report.get("last_scan"):
        print("nothing was scanned — see the warnings above")
        return 1
    if report.get("last_scan") == before:
        print("nothing was scanned — see the warning above. What is below would be")
        print(f"last scan's report ({before}), so it isn't being shown.")
        return 1

    for platform, count in (report.get("counts") or {}).items():
        print(f"{platform}: {count} show(s) in the catalogue")
    print(f"sonarr: {report.get('sonarr_series', 0)} series, "
          f"{report.get('configured', 0)} with a config.yml entry")

    kinds = report.get("counts_by_kind") or {}
    if kinds:
        # "addable" is /manage's "Add from sources" count as of this scan, and
        # what is on the list and isn't an Add is said after it (_not_an_add)
        print(f"of the {len(report.get('absent') or [])} not in Sonarr: "
              f"{kinds.get('addable', 0)} addable, "
              f"{kinds.get('films', 0)} films (Sonarr holds television), "
              f"{kinds.get('needs_a_human', 0)} need a human{_not_an_add(kinds)}")
        if kinds.get("not_looked_up"):
            # the ceilings, or a lookup the platform or Sonarr didn't answer:
            # neither is an answer, and the next scan asks again (manage.resolve)
            print(f"  {kinds['not_looked_up']} not looked up yet — this scan's budget ran out, "
                  f"or a lookup went unanswered; run again, or --resolve-all to do the lot now")

    arrivals = report.get("arrivals") or []
    absent = report.get("absent") or []
    if report.get("first_seen"):
        print(f"\nfirst scan of {', '.join(report['first_seen'])} — nothing on "
              f"{'it' if len(report['first_seen']) == 1 else 'them'} counts as newly "
              f"arrived, since a whole catalogue is not one week's news.")

    if report.get("first_ever"):
        print(f"\nfirst scan — {len(absent)} show(s) are not in Sonarr. Nothing counts as")
        print("newly arrived yet; the next scan reports what turns up between now and then.")
    elif arrivals:
        print(f"\nnew since the last scan and not in Sonarr ({len(arrivals)}):")
        for row in arrivals:
            print(f"  {_scan_label(row)}  —  {row['url']}")
    else:
        print("\nnothing new since the last scan.")

    try:
        library = {s.get("tvdbId"): s for s in sonarr.all_series() if s.get("tvdbId")}
    except Exception as exc:
        # how it failed and what to check, never requests' message, which
        # quotes the URL it asked (manage._sonarr_failed)
        print("\ncouldn't ask Sonarr what it has, so this scan can't say where to fetch")
        print(f"any of it from. {manage_module._sonarr_failed(exc)}")
        library = {}
    sourceable = manage_module.sourceable(report, library, manage_module.tracked_sources(cfg))
    if sourceable:
        print(f"\nin Sonarr already, and fetchable from a source nothing uses "
              f"for it ({len(sourceable)}):")
        for row in sourceable:
            name = row.get("for_title") or row.get("tvdb_title") or row.get("title")
            where = (f"a second source after {' and '.join(row['have'])}"
                     if row["tracked"] else "nothing fetches it at all yet")
            print(f"  {name}{_written_season(row)} — on {row['platform']}: {where}"
                  f"  —  {row['url']}")

    if args.all and absent:
        print(f"\neverything not in Sonarr ({len(absent)}):")
        for row in absent:
            print(f"  {row['platform']:16} {_scan_label(row)}")
    elif absent and not args.all:
        print(f"\n({len(absent)} not in Sonarr in total — pass --all to list them)")

    sourced = manage_module.auto_source(cfg, sonarr, report, config_path=args.config)
    for outcome in sourced:
        mark = "sourced" if outcome.get("ok") else "skipped"
        print(f"  {mark}: {outcome.get('title') or outcome.get('key')} — {outcome.get('detail')}")
    if not cfg.manage.auto_source and sourceable:
        print("\nauto_source is off (manage.auto_source in config.yml), so nothing was")
        print("written. Nothing is ever added to Sonarr automatically.")
    return 0


def cmd_profile(cfg: Config, sonarr: Sonarr, args) -> int:
    name = args.name
    for existing in sonarr.quality_profiles():
        if existing["name"].lower() == name.lower():
            print(f"'{name}' already exists (id {existing['id']}) — nothing to do")
            return 0

    schema = sonarr.quality_profile_schema()
    cutoff = None
    for item in schema["items"]:
        if item.get("quality"):
            item["allowed"] = item["quality"]["name"] in STREAMING_RIP_QUALITIES
            ident = item["quality"]["id"]
        else:
            for nested in item.get("items") or []:
                nested["allowed"] = nested["quality"]["name"] in STREAMING_RIP_QUALITIES
            item["allowed"] = any(n["allowed"] for n in item.get("items") or [])
            ident = item.get("id")
        # schema is ordered worst to best, so the first allowed rung is the floor.
        # cutoff at the floor + upgradeAllowed off means Sonarr never goes looking
        # for a better copy that does not exist.
        if item["allowed"] and cutoff is None:
            cutoff = ident

    payload = {
        "name": name,
        "upgradeAllowed": False,
        "cutoff": cutoff,
        "items": schema["items"],
        "minFormatScore": 0,
        "cutoffFormatScore": 0,
        "minUpgradeFormatScore": 1,
        "formatItems": schema.get("formatItems", []),
    }
    created = sonarr.create_quality_profile(payload)
    print(f"created '{created['name']}' (id {created['id']}), upgrades off, cutoff at the floor")
    print("now set your streaming-only series to it in Sonarr.")
    return 0


def _refresh_ytdlp() -> bool:
    """Pull a newer yt-dlp. Returns True if the version actually moved.

    A broken extractor is the single most likely reason this stops working, and a
    stale yt-dlp stays broken forever. The image is built locally so watchtower
    can't refresh it for us — so the loop refreshes itself.
    """
    import yt_dlp.version

    before = yt_dlp.version.__version__
    try:
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-q", "--no-cache-dir", "-U", "yt-dlp"],
            check=True,
            capture_output=True,
            timeout=300,
        )
    except Exception as exc:
        logging.warning("could not refresh yt-dlp: %s", exc)
        return False

    after = importlib.metadata.version("yt-dlp")
    if after == before:
        logging.info("yt-dlp %s is current", before)
        return False
    logging.info("yt-dlp %s -> %s", before, after)
    return True


def _update_available() -> bool:
    """Whether pip would install a newer yt-dlp, asked without installing it.

    Only asked while the download queue has children running (see cmd_run's
    refresh). _refresh_ytdlp replaces yt-dlp's files on disk, and a running
    yt-dlp imports parts of itself lazily, so it mustn't run under one: the
    queue has to drain first, and a drain holds every new start for up to
    half an hour. That's worth paying on a day a new yt-dlp is out, not every
    day just to learn nothing moved. So pip is asked first, with --dry-run,
    which resolves and reports and leaves site-packages alone.

    --report - puts that resolution on stdout as JSON (pip 22.2 and later;
    the image's python ships a newer one), and --quiet keeps everything else
    off stdout. Anything that goes wrong is "no update", with a warning: the
    real install would most likely fail the same way, and tomorrow's check
    asks again, which is what a refresh that fails does today. The timeout is
    the loop's own: nothing ticks the queue while this waits.
    """
    try:
        done = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--dry-run", "--quiet", "--no-cache-dir",
             "--report", "-", "-U", "yt-dlp"],
            check=True,
            capture_output=True,
            timeout=120,
        )
        report = json.loads(done.stdout)
        # the names as their metadata spells them, which can be yt_dlp or
        # YT-DLP as well as yt-dlp: compared the way pip compares them (PEP 503)
        names = {re.sub(r"[-_.]+", "-", str(item["metadata"]["name"])).lower()
                 for item in report.get("install") or []}
    except Exception as exc:
        logging.warning("could not ask pip whether yt-dlp has an update: %s", exc)
        return False
    return "yt-dlp" in names


def _queue_kwargs(queue, origin: str | None = None) -> dict:
    """What a Runner is told about the download queue: nothing at all without
    one. Runner's queue= and origin= default to "no queue" anyway, but not
    passing them is the promise that with the queue off every Runner is built
    exactly as it was before the queue existed, and the stand-ins test_cli
    puts in Runner's place, which take only the old four arguments, hold the
    loop to it."""
    if queue is None:
        return {}
    return {"queue": queue} if origin is None else {"queue": queue, "origin": origin}


def _tick(pump, cfg: Config) -> None:
    """One round of the download queue, when there is one (see pump.py).

    Only ever called where no Runner exists: before a cycle's Runner is built,
    after it has finished, after the catalogue scan, after the cutoff refresh,
    and on each of _wait's polls, never from inside a Runner's run. A Runner
    loads the staging ledger, the status cache and the rest once and saves
    them whole at the end, and a tick that reaps a child writes the ledger,
    .notified.json and .manual.json. Kept apart in time, each of those files
    has one writer at any moment and none needs a merge on save. That is why
    a Run of several minutes delays a start or a cap kill by that long, and
    why the child carries its own backstop against a loop wedged for longer.

    tick() catches every step's exception itself. This is the belt to that:
    a queue that fails in some way nobody foresaw costs its own round, never
    the loop.
    """
    if pump is None:
        return
    try:
        pump.tick(cfg)
    except Exception:
        logging.exception("the download queue's tick failed — the fetch loop carries on")


def _read_only_queue(cfg: Config):
    """The queue's file as a read-only View (see downloads.View), for a
    Runner that downloads inline beside a queue it can't run: a one-shot
    `reefarr run`, and the loop when a pump it wanted couldn't be opened.
    Either way the Runner leaves alone what the queue holds, matches none of
    the queue's videos, and keeps its cleanup off the queue's temp files,
    which is what stops an inline download deleting the .part a waiting
    entry will resume from. None when there's no file, and then the Runner
    is built exactly as it was before the queue existed."""
    return downloads.View.load_if_present(getattr(cfg, "downloads_file", None),
                                          downloads.utcnow())


def _open_pump(cfg: Config, args):
    """The download queue's pump, read from its file and reconciled, or None
    if even that failed. A loop that dies over its queue would be worse than
    one without it, so a failure costs the cycle its queue and no more: the
    cycle downloads inline, around the file read-only (see _read_only_queue),
    and the next cycle tries again, for as long as the pump is still owed
    (see _pump_for)."""
    try:
        return Pump.open(cfg, config_path=args.config, verbose=getattr(args, "verbose", False),
                         dry_run_arg=args.dry_run)
    except Exception:
        logging.exception("the download queue couldn't be opened — this cycle downloads "
                          "the old way")
        return None


def _pump_for(pump, cfg: Config, args, *, check_file: bool = False):
    """The pump the next cycle runs with: built, kept or dropped. Returned
    with whether it's owed, which is wanted and not there: Pump.open failed
    (see _open_pump).

    Built when config.yml turns the queue on. With check_file it's also built
    when the queue is off but the file still holds entries (a switch flipped
    off, then a restart), because those are downloads somebody is waiting on:
    reconcile resumes them, and the pump runs them out in drain mode. The
    loop checks the file at startup, and after that only while a pump is
    owed. Once running, only a pump writes the file, and this drops one only
    once it's empty, so asking every cycle would be a read an hour for a
    queue nobody uses. But a startup open that failed has left the file's
    entries with no pump at all, and with the queue off nothing else would
    ever try again: they'd wait for a restart nobody knows is needed.

    Dropped once the queue is off and the pump has nothing left, waiting or
    running. From then on the loop is exactly what it was before the queue
    existed. Off with entries left, it's kept: it admits nothing new (the Run
    and manual grabs go inline, around the queue's files), and it goes on
    starting, pacing, capping and reaping what it holds. Stopping those
    would throw away work nobody asked to lose, and never starting them
    would strand them.

    Only at a cycle's start, so ticking the Settings box takes effect at the
    next cycle, which is what the page says. Unticking doesn't wait for this:
    Pump.admitting reads the switch off each Runner's own cfg, and every Run,
    Run now and grab re-reads config.yml first, so the next of them already
    goes the old way while the pump drains.
    """
    if pump is None:
        wanted = downloads.enabled(cfg) or (
            check_file and downloads.has_active(getattr(cfg, "downloads_file", None)))
        if not wanted:
            return None, False
        pump = _open_pump(cfg, args)
        return pump, pump is None
    if not downloads.enabled(cfg) and pump.empty():
        pump.close()
        logging.info("the download queue is off and empty — downloads go the old way from here")
        return None, False
    return pump, False


def _claim(cfg: Config) -> list[int]:
    """Tvdb ids the web UI has asked to be run, claimed and cleared."""
    return [req["tvdb_id"] for req in runrequest.take(cfg.request_file)]


def _reload(args, cfg: Config, sonarr: Sonarr) -> tuple[Config, Sonarr]:
    """Re-read config.yml, because the other container is editing it.

    The whole point of the web UI is that it writes this file while the loop is
    running. A config read once at process start means a series added through
    that UI is invisible until somebody restarts the container — which is
    exactly what happened: two series were added, "Run now" was pressed on both,
    and the loop answered "run requested for tvdb 415611, which is not in
    config.yml" because its snapshot predated them by six minutes.

    A broken config is survived rather than fatal. On first load a SystemExit is
    right — nothing is running yet and a typo should stop the process before it
    does anything. Fifteen cycles in, the same typo killing a daemon that was
    working perfectly is not an improvement, so keep the last good config, say
    so loudly, and try again next cycle.
    """
    try:
        fresh = Config.load(args.config)
    except (SystemExit, Exception) as exc:  # noqa: B014 — SystemExit isn't an Exception
        # a vanished file, unparseable yaml and a value Config.load rejects are
        # all the same situation from here: this cycle runs on what worked last,
        # with the Sonarr client it was already using
        log.error("config.yml could not be re-read (%s) — carrying on with the last good one", exc)
        return cfg, sonarr
    dnsfallback.use(fresh.dns_fallback)
    if args.limit is not None:
        fresh.max_per_run = args.limit
    # the loop's, for the life of the process, so it goes on to each config
    # this makes (see cmd_run). One that never had it, a one-shot run's, stays
    # without: this doesn't hand out a memory, only carries the one there is
    unsaved = getattr(cfg, "notify_unsaved", None)
    if unsaved is not None:
        fresh.notify_unsaved = unsaved
    return fresh, Sonarr(fresh.sonarr_url, fresh.sonarr_api_key)


def _config_stamp(path) -> tuple[int, int] | None:
    """config.yml's modification time and size, to tell whether it's been
    edited since it was read; None if it can't be looked at."""
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return None
    return st.st_mtime_ns, st.st_size


def _wait(cfg: Config, sonarr: Sonarr, args, schedule: Schedule, seconds: float,
          pump=None, view=None, loaded=None) -> None:
    """Sleep until the next cycle is due, running anything the web UI asked for
    on the way (see runrequest.py), and the download queue if there is one.

    A requested run does not move the scheduled one: the deadline is fixed
    before the wait starts and a manual run just eats into it. Somebody pressing
    a button shouldn't quietly reschedule the daemon — and if the button gets
    pressed enough to swallow the whole wait, the next cycle starts immediately,
    which is what was being asked for anyway.

    With a download queue, every poll starts with a tick of its pump (see
    _tick): the wait is most of the loop's life, so this is where downloads
    are started, paced, capped and reaped, within five seconds. The tick comes
    before the Run now and the grabs, never inside them, because each of
    those builds a Runner, and a pump never works while a Runner exists.

    Each tick gets config.yml as it is now, re-read whenever it has changed
    since it was last read (`loaded` is its stamp from the top of the cycle).
    The pump takes its cap, its pace and its limits from the cfg it's handed,
    and the Settings page promises they apply at its next look. Ticked with
    the cycle's snapshot, a cap raised from 24h to 48h during the wait still
    killed a download at 24h, since the child's own backstop, which does
    re-read the file, only fires fifteen minutes past the cap. Only on a
    change, so a config.yml broken by a hand edit is said once, not every
    five seconds.

    And the one exception to the fixed deadline: a pump draining for a yt-dlp
    update (see cmd_run's refresh) ends the wait at the first poll that finds
    its drain done, which is when its last child has finished or the drain's
    half hour is up. The cycle after it runs the update, and starts early. Waiting out the hour instead would
    hold every new download for that hour, for an update that's ready now.
    `pump` is passed only when there is one, so with the queue off this is
    called exactly as it was before the queue existed.

    `view` is the queue's file read-only, passed instead when a pump was
    wanted and couldn't be opened (see _open_pump). Nothing ticks it; it's
    only what the Run now's and the grabs' Runners download around, so they
    keep off the queue's episodes and its temp files, as the cycle's Runner
    did. It was read at the top of the cycle, and nothing writes the file
    while no pump exists, so it's as current as a fresh read would be, bar
    a dead record expiring up to a wait late.

    The other exception: a run of every series, the strip's Run now
    (runrequest.request_every). That is the next cycle, started now, so the
    wait ends at the first poll that claims it, and the cycle after that one
    is an interval later, as if the clock had started it. A run of one series
    eats into the wait; a run of all of them is the thing the wait was
    waiting for. Only once it is cleared (runrequest.take_every says why), so
    an ask that /config can't let go of doesn't end every wait at its first
    poll. Before the series' own requests in the same poll: the cycle claims
    those between its series (Runner.run's pending), so none is lost.
    """
    queue = pump if pump is not None else view
    deadline = time.monotonic() + seconds
    seen = loaded if loaded is not None else _config_stamp(args.config)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return

        if pump is not None:
            stamp = _config_stamp(args.config)
            if stamp != seen:
                seen = stamp
                cfg, sonarr = _reload(args, cfg, sonarr)
        _tick(pump, cfg)
        if pump is not None and pump.draining and pump.drain_done():
            return

        if runrequest.take_every(cfg.request_file):
            logging.info("a run of every series was asked for from the web UI — starting the "
                         "next cycle now")
            return

        # claimed before the sleep rather than after, so a request left during
        # the cycle that just ended runs now instead of one poll from now
        for req in runrequest.take(cfg.request_file):
            logging.info("run requested from the web UI: %s", req["title"])
            # re-read per request, not per cycle: "add a series, then press Run
            # now" is the normal way this gets used, and those two things happen
            # a minute apart inside one wait
            cfg, sonarr = _reload(args, cfg, sonarr)
            schedule.starting(scope=req["title"])
            try:
                # run-now, so what it offers the queue starts ahead of a
                # scan's, and an episode a scan already queued moves up
                runner = Runner(cfg, sonarr, dry_run=args.dry_run,
                                verify_parse=not args.no_parse_check,
                                **_queue_kwargs(queue, "run-now"))
                episodes = req.get("episodes")
                _report(runner.run(only_tvdb=req["tvdb_id"],
                                   **({"only_episodes": episodes} if episodes else {})))
            except Exception:
                # one series falling over is no reason to stop waiting for the
                # next cycle, or to lose the requests queued up behind it
                logging.exception("requested run of %s failed", req["title"])
            schedule.sleeping(max(deadline - time.monotonic(), 0))

        # ...and the same for a pasted URL somebody pointed at an episode. Same
        # poll, same reload-per-item, and the same refusal to move the
        # scheduled cycle: see manualgrab.py for why this is a note in a file
        # rather than the web container doing it.
        #
        # Claimed here rather than between series inside a cycle, which is
        # where run requests also get a second chance. A cycle is the busy part
        # and this is the idle part, so the wait is where a grab is picked up
        # within seconds; asked for during a long cycle it waits for the end of
        # it, which is the same deal "Run now" gets and has never been worth
        # more machinery.
        #
        # With the download queue on, picking a grab up is checking it and
        # offering it: it goes in at the front of the queue, and the download
        # is a child the pump starts at a later tick, so neither a grab nor a
        # Run now holds this wait for the length of a download any more.
        for grab in manualgrab.take(cfg.manual_file):
            label = (f"{grab.get('series_title')} "
                     f"S{grab.get('season', 0):02d}E{grab.get('episode', 0):02d}")
            logging.info("manual grab requested from the web UI: %s", label)
            cfg, sonarr = _reload(args, cfg, sonarr)
            schedule.starting(scope=label)
            # no origin: grab_manual offers a grab as manual whatever the
            # Runner was built as
            runner = Runner(cfg, sonarr, dry_run=args.dry_run,
                            verify_parse=not args.no_parse_check, **_queue_kwargs(queue))
            # run_manual never raises — a grab that blew up is an outcome the
            # page has to be able to show, not a reason to stop waiting for the
            # next cycle or to lose whatever else was queued behind it
            outcome = runner.run_manual(grab)
            logging.info("  %s: %s", outcome.get("state"), outcome.get("detail"))
            # One record per grab, its final outcome. A grab the queue took
            # has none yet: the pump records how it ended, when it ends (a
            # grabbed, a failed, a killed), and a "queued" line here as well
            # would be two lines for one grab, the first saying it's waiting
            # long after it isn't. Only with a pump, because only a pump can
            # take a grab; anything else that said "queued" would never be
            # recorded by anybody.
            if pump is None or outcome.get("state") != "queued":
                manualgrab.record(cfg.manual_file, outcome)
            schedule.sleeping(max(deadline - time.monotonic(), 0))

        time.sleep(min(_REQUEST_POLL_SECONDS, max(deadline - time.monotonic(), 0)))


def cmd_run(cfg: Config, sonarr: Sonarr, args) -> int:
    if args.limit is not None:
        cfg.max_per_run = args.limit

    schedule = Schedule(cfg.schedule_file, interval=args.interval)

    if not args.interval:
        # one-shot: nothing here is protecting a long-lived process, so a raise
        # should reach main() and exit non-zero same as it always has. it still
        # records that it ran — sleeping() with no argument deliberately leaves
        # any next_run alone, because a run typed by hand knows nothing about
        # the daemon's clock and shouldn't erase it.
        schedule.starting()
        try:
            # Beside a daemon with a download queue, the queue's file is read,
            # never written: this run downloads inline, since its exit code is
            # how its own downloads went, but it leaves alone what the queue
            # holds (reported as queued or downloading), matches none of the
            # queue's videos, and keeps its cleanup off the queue's temp
            # files. The daemon's pump is the file's one writer. No file, no
            # View, and the Runner is built exactly as it always was.
            runner = Runner(cfg, sonarr, dry_run=args.dry_run, verify_parse=not args.no_parse_check,
                            **_queue_kwargs(_read_only_queue(cfg)))
            return _report(runner.run(only_tvdb=args.tvdb))
        finally:
            schedule.sleeping()

    # seed from the clock, not zero — time.monotonic() is uptime on Linux, so a zero
    # baseline makes the "has it been 24h?" check true on the first loop of any host
    # that's been up more than a day
    last_refresh = time.monotonic()
    consecutive_failures = 0
    # when this process last started a catalogue scan, for a state file the
    # attempt can't be written to — see manage.due
    scan_attempted = None
    # the same idea for the stuck-file webhook: each stuck message this process
    # has sent that .notified.json couldn't be saved with (/config full, or its
    # mount read-only), so an unwritable store costs one repeat a restart and
    # not one a cycle. See notify.Notified. It rides on the config rather than
    # being a local like the one above, because everything that needs it is
    # built afresh every cycle (a Runner, its Notifier, the config they read)
    # and the config is the one thing each of them is handed: the cycle's
    # Runner, the two _wait builds, and the download queue's own Notifier.
    # _reload carries it from each config to the next. Set before the pump is
    # opened, which is given this config and can send while it reconciles
    cfg.notify_unsaved = {}
    # the download queue's pump, while there is one (see _pump_for, pump.py),
    # and whether one is owed: wanted, and not opened
    pump, owed = None, False
    # Every way out of this loop that runs Python on the way stops the queue's
    # children first: the refresh's return 0, an exception nothing caught,
    # ctrl-c on a dev box. They're stopped as interrupted, so each goes back
    # to waiting with its .part and its cap clock kept, and the next process
    # resumes it (one that finished in those last seconds is judged as a reap
    # would judge it, and recorded as finished). Without this they'd outlive the loop as orphans, until their
    # own watchdog noticed. Death by a signal runs no finally at all, and
    # needs none: there's deliberately no SIGTERM handler here, since docker
    # stop's TERM ends the process at once, tini goes with it, and the kernel
    # ends everything else in the container, children included. Reconcile,
    # at the next start, is the recovery for that and for SIGKILL, an OOM and
    # a power cut alike. With nothing running this stops nothing.
    try:
        pump, owed = _pump_for(None, cfg, args, check_file=True)
        while True:
            # every cycle, because the web UI writes config.yml while this runs —
            # see _reload. Stamped first, so an edit landing during the read is
            # read again by the wait rather than missed by it (see _wait)
            loaded = _config_stamp(args.config)
            cfg, sonarr = _reload(args, cfg, sonarr)

            # A drain for a yt-dlp update is done (the refresh block below
            # started it, and the wait ends early to get here): stop
            # what's still running, as interrupted, so they resume after the
            # restart, then update and exit as the refresh always has. pip
            # only runs once nothing is live. If yt-dlp didn't move after all
            # (pip failed, or the update was pulled), the queue carries on
            # where it was. Before _pump_for, which would drop a pump the
            # drain has just emptied with the queue switched off, and the
            # update along with it until tomorrow's check.
            if pump is not None and pump.draining and pump.drain_done():
                pump.stop_all("drain")
                if not pump.live() and _refresh_ytdlp():
                    logging.info("exiting so the container restarts on the new yt-dlp")
                    return 0
                pump.end_drain()

            # the file is checked again only while a pump is owed: see _pump_for
            pump, owed = _pump_for(pump, cfg, args, check_file=owed)
            # Owed, the file still holds downloads nobody is running, and this
            # cycle downloads inline beside them. Read-only, it keeps this
            # cycle's Runners off their episodes and their .part files, where
            # no queue at all would let the Runners match those episodes again
            # and let a download's temp cleanup delete what they resume from.
            view = _read_only_queue(cfg) if owed else None
            schedule.starting()
            # A cycle starting is a run of every series, whatever started it, so
            # it answers one asked for before now. Claimed here as well as in the
            # wait: an ask that came in the wait's last seconds, after its final
            # poll, would otherwise start a second cycle straight after this one.
            # One asked for once this has started stays, and the wait after this
            # cycle starts the next at its first poll: the page refuses that ask
            # while it can see a cycle going (web.run_every), so only an ask that
            # raced the schedule's write gets that far.
            runrequest.take_every(cfg.request_file)
            _tick(pump, cfg)
            try:
                runner = Runner(cfg, sonarr, dry_run=args.dry_run, verify_parse=not args.no_parse_check,
                                **_queue_kwargs(pump if pump is not None else view))
                # a request arriving mid-cycle jumps the queue rather than waiting
                # for the whole sweep to finish behind it. `pending` only claims
                # requests: the pump never ticks from inside a Runner (see _tick)
                rc = _report(runner.run(only_tvdb=args.tvdb, pending=lambda: _claim(cfg)))
                if rc:
                    logging.warning("this cycle reported failure(s) above — interval mode keeps going regardless")
                consecutive_failures = 0
            except Exception:
                # bare `except Exception`, not a bare `except:` — KeyboardInterrupt and
                # SystemExit are BaseException, not Exception, so ctrl-c and a deliberate
                # exit still pass straight through instead of being treated as a retry
                consecutive_failures += 1
                logging.exception(
                    "run failed (%d in a row) — sonarr or a source is probably unwell, backing off",
                    consecutive_failures,
                )
            # and between each slow step after it, so a download that finished
            # during the Run is reaped, and its place used, before the scan
            # and the cutoff refresh add minutes more
            _tick(pump, cfg)

            # the weekly catalogue scan rides the same loop. Its own clock lives in
            # its state file rather than in a monotonic counter here, so a container
            # that restarts twice a day doesn't rescan twice a day. A scan that
            # falls over, or can't be saved, is written down as tried before it
            # starts, so it goes again in a day rather than every cycle.
            if cfg.manage.enabled:
                try:
                    state = manage_module.read_state(cfg.manage.state_file)
                    if manage_module.due(state, cfg.manage.interval_days, attempted=scan_attempted):
                        scan_attempted = manage_module.attempting(cfg.manage.state_file, state)
                        report = manage_module.scan(cfg, sonarr)
                        manage_module.auto_source(cfg, sonarr, report, config_path=args.config)
                except Exception:
                    logging.exception("the catalogue scan failed — the fetch loop carries on")
            _tick(pump, cfg)

            # The Cutoff Unmet column on Manage shows. Sonarr answers this one
            # library-wide query in about half a minute, which is why it is asked
            # here rather than by the page that shows it: a web request must not
            # wait on it, and this loop is already the thing allowed to be slow.
            # Last, after the Run and the scan, so it delays no real work.
            # See cutoffcache.py.
            #
            # Only where there is a stored scan, because that is the only thing that
            # puts a row in the section the column belongs to: with no scan stored,
            # /manage draws its empty state and no Cutoff cell exists to fill. On a
            # box with scanning off and no stored scan — which a new install now
            # reaches with one click on the Settings page — this was half a minute
            # of Sonarr an hour, for ever, for a column nobody could see. The state
            # file is read either way by the block above when scanning is on, and it
            # is one file read against a thirty-second query.
            if manage_module.read_state(cfg.manage.state_file).get("last_scan"):
                cutoffcache.refresh(cfg.cutoff_cache, sonarr)
            _tick(pump, cfg)

            if args.refresh_ytdlp and time.monotonic() - last_refresh > 86400:
                last_refresh = time.monotonic()
                if pump is None or not pump.live():
                    if _refresh_ytdlp():
                        # the old module is already imported, so the only honest way to pick
                        # up the new one is a fresh process. docker's restart policy does it.
                        logging.info("exiting so the container restarts on the new yt-dlp")
                        return 0
                elif _update_available():
                    # Downloads are running, and pip mustn't replace yt-dlp
                    # under them. So nothing new starts until they finish, for
                    # at most REFRESH_DRAIN_SECONDS; the wait returns at its
                    # first poll after they have, and the top of the next cycle
                    # stops any that haven't and runs the update. Only on a day there is one:
                    # asking pip first means a slow download isn't interrupted
                    # daily to learn nothing moved. The deadline is on the
                    # pump's own monotonic clock, since drain_done() compares
                    # it with that one and not with this module's `time`.
                    logging.info("a newer yt-dlp is out — starting no new downloads until the "
                                 "%d running finish, or for %d minutes at most", pump.live(),
                                 pump.REFRESH_DRAIN_SECONDS // 60)
                    pump.begin_drain(pump._mono() + pump.REFRESH_DRAIN_SECONDS)

            # a Sonarr restart or a network blip shouldn't turn an hourly poll into a
            # tight retry loop, but a service that's down for a week doesn't need a
            # doubling wait either — cap the growth, don't let it run away
            sleep_for = args.interval * min(2 ** consecutive_failures, _MAX_BACKOFF_MULTIPLIER)
            schedule.sleeping(sleep_for)
            logging.info("sleeping %ss", sleep_for)
            # the pump only when there is one, or the view in its place: with
            # the queue off, the wait is called exactly as it was before the
            # queue existed
            if pump is not None:
                queue_kw = {"pump": pump, "loaded": loaded}
            else:
                queue_kw = {"view": view} if view is not None else {}
            _wait(cfg, sonarr, args, schedule, sleep_for, **queue_kw)
    finally:
        if pump is not None:
            pump.stop_all("exit")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="reefarr", description="Feed Sonarr the episodes nobody uploads.")
    ap.add_argument("-c", "--config", default=os.environ.get("TVG_CONFIG", "/config/config.yml"))
    ap.add_argument("-v", "--verbose", action="store_true")
    # metavar, so the usage line reads `command ...` rather than listing the
    # choices: the alias registered below is in that list everywhere argparse
    # prints it, and being unlisted is the whole point of it. The commands are
    # still listed under the header, each with its own help line — and the
    # usage line, which had started wrapping, fits again.
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="command")

    p_check = sub.add_parser("check", help="prove the config and Sonarr agree with each other")
    p_check.set_defaults(func=cmd_check)

    p_discover = sub.add_parser("discover", help="list Sonarr series with no config.yml entry")
    p_discover.set_defaults(func=cmd_discover)

    p_web = sub.add_parser("web", help="run the discover/add-series web UI")
    p_web.add_argument("--host", default="0.0.0.0")
    p_web.add_argument("--port", type=int, default=8600)
    p_web.set_defaults(func=cmd_web)

    p_scan = sub.add_parser(
        "scan", help="walk the platform catalogues: what they carry that Sonarr has never heard of")
    p_scan.add_argument("--platform", dest="platforms", action="append",
                        help="scan just this one (repeatable); default is manage.platforms")
    p_scan.add_argument("--all", action="store_true",
                        help="list everything not in Sonarr, not just what's new")
    p_scan.add_argument("--resolve-all", action="store_true",
                        help="look up every show now, ignoring both per-scan ceilings. "
                             "iview's first sweep is ~55 minutes (TVDB lookups average "
                             "3.3s); cached permanently afterwards")
    p_scan.set_defaults(func=cmd_scan)
    # `recon` was this command's name and is still accepted, unlisted: a habit
    # and any script on the box go on working. Registered into the subparser
    # map rather than through aliases=, which renders as "scan (recon)" in
    # --help, and rather than a second add_parser, which would be a second
    # parser object carrying the same three flags for somebody to let drift.
    # `choices` *is* _SubParsersAction's own name -> parser dict, so this is
    # one parser under two names, and the second name is in no help text.
    #
    # It does leak in one place: an invalid subcommand says "choose from
    # 'check', 'scan', 'recon'". That is an error message rather than --help,
    # and the alternative is reading argv before parse_args, which is worse.
    sub.choices["recon"] = p_scan

    p_profile = sub.add_parser("profile", help="create the Streaming Rip quality profile in Sonarr")
    p_profile.add_argument("--name", default="Streaming Rip")
    p_profile.set_defaults(func=cmd_profile)

    p_run = sub.add_parser("run", help="find and grab")
    # default=None, not False — Runner treats None as "fall back to config's dry_run"
    # and a store_true flag defaults to False, which would always win that check and
    # make config.yml's dry_run: true impossible to rely on
    p_run.add_argument("--dry-run", action="store_true", default=None,
                       help="say what it'd grab, grab nothing (config's dry_run applies if omitted)")
    p_run.add_argument("--tvdb", type=int, help="just this one series")
    p_run.add_argument("--interval", type=int, help="loop forever, sleeping this many seconds")
    p_run.add_argument("--limit", type=int, help="override max_per_run for this run")
    p_run.add_argument("--no-refresh-ytdlp", dest="refresh_ytdlp", action="store_false",
                       help="don't self-update yt-dlp daily in --interval mode")
    p_run.add_argument("--no-parse-check", action="store_true", help="skip asking Sonarr to vet the filename")
    p_run.set_defaults(func=cmd_run)

    p_fallback = sub.add_parser(
        "fallback", help="the quality fallback: an x264 once an episode has waited long enough "
                         "for an x265 (the reefarr-fallback container)")
    p_fallback.add_argument("--once", action="store_true", help="one pass now, then stop")
    p_fallback.add_argument("--dry-run", action="store_true",
                            help="say what it'd grab, grab nothing (config's dry_run applies too)")
    p_fallback.set_defaults(func=cmd_fallback)

    p_split = sub.add_parser(
        "split", help="the episode splitter: library files on more than one episode, cut into one "
                      "per episode once their series is approved (the reefarr-episodemgr container)")
    p_split.set_defaults(func=cmd_split)

    p_verify = sub.add_parser(
        "verify", help="episode verification: a series' files checked against TVDB's stills and "
                       "descriptions when the page asks (the reefarr-episodemgr container)")
    p_verify.set_defaults(func=cmd_verify)

    p_episodemgr = sub.add_parser(
        "episodemgr", help="the splitter and verification together, each in a process of its own "
                           "(the reefarr-episodemgr container's command)")
    p_episodemgr.set_defaults(func=cmd_episodemgr)

    # The download queue's child (fetchone.py). No help=, and that is what
    # keeps it out of --help: argparse lists a subcommand under the header
    # only when it was given help, and the usage line shows `command` rather
    # than the choices (see the metavar above). It's a process the pump
    # starts with a payload on stdin, not a command anybody types. Like
    # `recon`, it still appears in the "invalid choice" error's list.
    p_fetch_one = sub.add_parser("fetch-one")
    p_fetch_one.set_defaults(func=cmd_fetch_one)

    # The grab page's look-up child (manualgrab.probe_child_main): no help=, for
    # the same reason as fetch-one above. The web UI starts it with a request on
    # stdin and reads one line of JSON back.
    p_probe_one = sub.add_parser("probe-one")
    p_probe_one.set_defaults(func=cmd_probe_one)

    # The series form's source check child (validate.check_child_main), the
    # same way: no help=, a request on stdin and one line of JSON back.
    p_check_one = sub.add_parser("check-one")
    p_check_one.set_defaults(func=cmd_check_one)

    args = ap.parse_args(argv)
    _log_setup(args.verbose)

    # before anything: the list config.yml's dns_fallback: gave the process that
    # started this one, which is where a child takes it from: the check and
    # look-up children read no config.yml, and the download child takes this
    # list from here and not from its own read of it (dnsfallback.py)
    dnsfallback.install_from_env()
    if args.func is cmd_web:
        # not loaded for the web UI (see cmd_web). Loaded here, a config.yml
        # that's missing, half edited or refused stopped the process before it
        # served a page: the container restarted forever, and the page saying
        # what to fix never showed after a reboot or an up -d --build. Every
        # other command still stops on it, which is right for them
        return cmd_web(args)
    if args.func is cmd_fetch_one:
        # not loaded for the child either (see cmd_fetch_one): a config.yml
        # it can't load has to come back as exit 22, not as this Config.load's
        # SystemExit
        return cmd_fetch_one(args)
    if args.func is cmd_probe_one:
        # no config for this one either (see cmd_probe_one)
        return cmd_probe_one(args)
    if args.func is cmd_check_one:
        # nor this one (see cmd_check_one)
        return cmd_check_one(args)
    cfg = Config.load(args.config)
    dnsfallback.use(cfg.dns_fallback)
    sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
    return args.func(cfg, sonarr, args)


if __name__ == "__main__":
    sys.exit(main())
