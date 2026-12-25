"""Before and after for manage.read_seasons, against the live stored scan. Read-only.

Piped into the running container, with this checkout's reefarr/ copied to
/tmp/tvg-verify/reefarr first, so what is measured is the checkout and not
the build that happens to be running:

    docker exec -i reefarr env PYTHONPATH=/tmp/tvg-verify python - < tools/probe_cs_seasons.py
    docker exec -i reefarr env PYTHONPATH=/tmp/tvg-verify python - --limit 5 < tools/probe_cs_seasons.py
    docker exec -i reefarr env PYTHONPATH=/tmp/tvg-verify python - --offline < tools/probe_cs_seasons.py

PYTHONPATH on its own would not do that. `python -` puts the working directory
at the front of sys.path, ahead of PYTHONPATH, and the container's is /app,
where the image keeps its own reefarr; so the directory named is moved to
the front here, and the run stops if reefarr still comes from anywhere else.
With no PYTHONPATH (or TVG_CODE) at all it measures the image's own code, which
is only the checkout once the image is rebuilt from it.

What it reads: the stored report (TVG_MANAGE_STATE, else /config/.manage.json),
and, unless --offline, config.yml through the app's own Config.load (TVG_CONFIG,
else /config/config.yml) for Sonarr's address, the API key the container's
environment already holds, and which series fetch from CuriosityStream. Not the
credentials file, not any other cache.

Offline, it says which CuriosityStream titles name a season in the one form
matcher.season_qualifier reads, which trailing brackets it leaves alone (so the
strictness can be argued about with the data in front of you), and how many of
the read ones the stored scan resolves with reading off, which is how every
build before read_seasons existed saw them. That is the "before".

Then, by default, the "after": one TVDB lookup through Sonarr per read title,
one at a time (about 3.3s apiece), through the checkout's own resolve_one with
reading on, whatever config.yml says. Each newly resolved title is printed with
the TVDB series, its season and whether Sonarr has it, beside TVDB's season
list, because a collection's "Season 2" being TVDB's season 3 is a risk nothing
in the lookup can see and a person reading that list can; each one still
unresolved, with why. Besides the lookups, one GET /series for what Sonarr has.

What it will never do is write anything, down to a .pyc. It calls resolve_one
and never resolve (which flushes the cache to disk), never scan, write_state,
auto_source, add_to_sonarr or anything that wires a source; and resolve_one is
handed a Sonarr that can only look things up, so nothing reached from there can
add a series even by mistake. It prints no config, no API key and no Sonarr URL,
including the one a failed request's message carries, which is why a failure is
printed as a category or a class name and never as its message.
"""

# No `from __future__ import annotations` here, unlike the rest of the project,
# and it matters: this has to be the first thing that runs. A module imported
# for the first time in the container would otherwise leave a .pyc behind, and
# /tmp/tvg-verify, imported from for the first time by definition, would get a
# __pycache__ in every directory. The annotations below are fine at runtime on
# the image's Python anyway.
import sys

if __name__ == "__main__":
    sys.dont_write_bytecode = True

import argparse  # noqa: E402
import os  # noqa: E402
import re  # noqa: E402
import time  # noqa: E402
import traceback  # noqa: E402
from collections import Counter  # noqa: E402


def code_dir() -> str:
    """The directory whose reefarr is to be measured: TVG_CODE, else
    PYTHONPATH's first entry, else "" for whatever imports."""
    return os.environ.get("TVG_CODE") or next(
        (p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p), "")


if __name__ == "__main__" and code_dir():
    # ahead of the working directory, which is /app in the container — see
    # the module docstring for why PYTHONPATH alone would measure the image
    sys.path.insert(0, os.path.abspath(code_dir()))

try:
    import reefarr  # noqa: E402
    from reefarr import catalogues, configwriter, manage  # noqa: E402
    from reefarr.matcher import normalise, strip_qualifier  # noqa: E402
except ImportError as exc:
    if __name__ != "__main__":
        raise
    sys.exit(f"could not import reefarr ({exc}), so nothing was read")

PLATFORM = "curiositystream"

# Lookups failing this many times running means Sonarr has stopped answering,
# and each further one is another 30-second timeout spent learning nothing.
MAX_FAILURES_IN_A_ROW = 3

# A trailing "(Season N)" in any spelling, to count what the strict form misses.
_ANY_SEASON = re.compile(r"\(\s*season\s*\d+\s*\)\s*$", re.I)
_TRAILING_BRACKETS = re.compile(r"\(([^()]*)\)\s*$")

# Title forms that mention a season and are *not* read, in the order they are
# tried. The point is to find the ones season_qualifier was strict about, so
# the last two are deliberately loose: anything saying "season", or "series"
# with a number, anywhere in the title, is listed for a human to look at.
_NOT_READ = [
    ("(Season 0)", re.compile(r"\(\s*season\s*0+\s*\)\s*$", re.I)),
    ("(Season N), spaced or sized otherwise", re.compile(r"\(\s*season\s*\d+\s*\)\s*$", re.I)),
    ("(Season N) with more after it", re.compile(r"\(\s*season\s*\d+\s*\)", re.I)),
    ("(Seasons a-b)", re.compile(r"\(\s*seasons?\s*\d+\s*[-–]\s*\d+\s*\)", re.I)),
    ("(Series N)", re.compile(r"\(\s*series\s*\d+\s*\)", re.I)),
    ("Season N, no brackets", re.compile(r"\bseason\s*\d+", re.I)),
    ("Series N, no brackets", re.compile(r"\bseries\s*\d+", re.I)),
    ("\"season\" anywhere else", re.compile(r"season", re.I)),
]

# how many bracket forms to list before summing up the rest
_FORMS_SHOWN = 15


def package_dir() -> str:
    return os.path.dirname(os.path.abspath(reefarr.__file__))


def from_code_dir() -> bool:
    """Did reefarr come from the directory asked for, if one was?"""
    wanted = code_dir()
    if not wanted:
        return True
    same = [os.path.normcase(os.path.realpath(p))
            for p in (os.path.dirname(package_dir()), wanted)]
    return same[0] == same[1]


def reads(title: str | None) -> bool:
    """Does the code being measured read a season off this CuriosityStream title?

    Asked through manage.lookup_title rather than season_qualifier directly, so
    it is the scan's own gate, platform check and all.
    """
    return manage.lookup_title(PLATFORM, title, True)[1] is not None


def title_form(title: str | None) -> tuple[str, bool] | None:
    """(form, read) for a title that mentions a season at all, else None."""
    if reads(title):
        return "(Season N)", True
    for form, pattern in _NOT_READ:
        if pattern.search(title or ""):
            return form, False
    return None


def bracket_form(title: str | None) -> str | None:
    """The shape of a trailing bracket the code being measured doesn't read as a season.

    Numbers become N, so "(Part 1)" and "(Part 2)" count as one form, and a
    year becomes YYYY. None for no trailing bracket, or a season that is read.
    """
    found = _TRAILING_BRACKETS.search(title or "")
    if found is None or reads(title):
        return None
    inner = found.group(1).strip()
    if re.fullmatch(r"(?:19|20)\d{2}", inner):
        return "(YYYY)"
    shape = "(" + re.sub(r"\d+", "N", inner) + ")"
    # every trailing "(Season N)" that isn't read, whatever made it so, reads
    # as the one that is unless it says it isn't
    return f"{shape}, not the form read" if shape.casefold() == "(season n)" else shape


def why_category(why: str | None) -> str:
    """What kind of answer a `why` is — printed in its place.

    Never the message itself: a failed lookup's is Sonarr's status and a
    sentence of what to check (manage._sonarr_failed), which is no use in a
    table, and the categories are what the before/after is counted in anyway.
    """
    why = why or ""
    if why.startswith("TVDB lookup failed"):
        return "lookup failed"
    if why.startswith("could not reach the platform"):
        return "no platform detail"
    if why.startswith("the title says season"):
        return "season absent"
    if "share that title" in why:
        return "tie"
    if why.startswith("no TVDB entry is called exactly"):
        return "no exact title"
    if why.startswith("nothing in TVDB"):
        return "nothing"
    if why.startswith("that TVDB match has no tvdbId"):
        return "no tvdbId"
    if why == manage.READING_OFF:
        return "read while on, now off"
    return "other" if why else "not looked up"


class LookupOnly:
    """The one Sonarr call resolve_one makes, and a note of what it answered.

    Handed to resolve_one in place of the client, so there is no add_series
    within reach of anything it calls, and so TVDB's season lists can be
    printed from the answer that was already given rather than by asking twice.
    """

    def __init__(self, sonarr):
        self._sonarr = sonarr
        self.answered: list = []

    def lookup(self, term):
        self.answered = []
        self.answered = self._sonarr.lookup(term) or []
        return self.answered


def cs_rows(report: dict) -> list[dict]:
    """Every CuriosityStream row in the stored report, once each.

    Through manage.rows_in, like the pages: this reads a file somebody may well
    have hand-edited on the way to deciding about read_seasons, and a string
    left in a group, or a group that isn't a list, used to stop the run on an
    AttributeError — which reads as a broken tool, not an edited file. A row
    with no usable `key` never gets this far: rows_in refuses it, for every
    reader, because the key is what names a collection and a row without one is
    no row. The `platform` test below is only which platform this is.
    """
    out: dict = {}
    for group in ("arrivals", "candidates", "absent"):
        for row in manage.rows_in(report, group):
            if row.get("platform") == PLATFORM:
                out.setdefault(row["key"], row)
    return list(out.values())


def _tally(counts: Counter) -> str:
    return ", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "none"


def _seasons(record: dict) -> str:
    numbers = sorted(s.get("seasonNumber") for s in record.get("seasons") or []
                     if isinstance(s.get("seasonNumber"), int))
    return ",".join(str(n) for n in numbers) or "none"


def _record(record: dict) -> str:
    return (f"tvdb {record.get('tvdbId')}  {record.get('title')!r}  "
            f"{record.get('year') or '?'}  {record.get('network') or 'no network'}  "
            f"TVDB seasons: {_seasons(record)}")


def _records(answered: list, base: str | None) -> list[dict]:
    """The lookup's records called exactly `base`, as find_in_tvdb compares them."""
    wanted = normalise(strip_qualifier(base))
    return [r for r in answered if normalise(strip_qualifier(r.get("title") or "")) == wanted]


def header(report: dict, rows: list[dict], state_path: str) -> None:
    # `counts` is one line of context, off the same hand-edited file the rows
    # come from (see cs_rows); read raw it would take the whole report down here,
    # before a row was printed. Through manage.counts_in, like the page: left
    # as something else, it is not a count.
    counted = manage.counts_in(report).get(PLATFORM)
    print(f"stored scan: {report.get('last_scan') or 'none'} ({state_path}, opened read-only)")
    print(f"CuriosityStream rows in the stored report: {len(rows)}")
    print("  (only the rows a scan keeps: absent from Sonarr, or a candidate for a source.")
    print("  One for a series config.yml already fetches from CuriosityStream is dropped, so")
    print(f"  this is not the catalogue's total"
          f"{f', which the last scan counted as {counted}' if counted else ''}.)")
    loose = sum(1 for row in rows if _ANY_SEASON.search(row.get("title") or ""))
    read = sum(1 for row in rows if reads(row.get("title")))
    print(f'\ntrailing "(Season N)" in any spelling: {loose}; read by this build: {read}')


def left_out(rows: list[dict]) -> None:
    """What isn't read as a season: every other trailing bracket, and every
    other mention of a season, which are looked up exactly as before."""
    forms: dict = {}
    for row in rows:
        form = bracket_form(row.get("title"))
        if form is not None:
            # by exact shape: "(AU)" is dropped for the lookup and "(Au)" isn't
            forms.setdefault(form, []).append(row)
    print("\ntrailing brackets not read as a season (looked up as before):")
    if not forms:
        print("  none")
    else:
        print(f"  {'form':36} {'titles':>6}  {'dropped for the lookup':22}  e.g.")
        ranked = sorted(forms.items(), key=lambda fm: (-len(fm[1]), fm[0].casefold()))
        for form, members in ranked[:_FORMS_SHOWN]:
            # strip_qualifier already takes "(2025)" and "(AU)" off before a
            # lookup: those were never in the way. The rest are asked for whole.
            title = members[0].get("title") or ""
            dropped = "yes" if strip_qualifier(title) != title.strip() else "no"
            examples = ", ".join(repr(m.get("title")) for m in members[:2])
            print(f"  {form:36} {len(members):>6}  {dropped:22}  {examples}")
        rest = ranked[_FORMS_SHOWN:]
        if rest:
            print(f"  ...and {len(rest)} more form(s) across "
                  f"{sum(len(m) for _, m in rest)} title(s)")

    unread = [(found[0], row) for row in rows
              if (found := title_form(row.get("title"))) is not None and not found[1]]
    if unread:
        print("\ntitles that mention a season and aren't read, verbatim:")
        for form, row in sorted(unread, key=lambda fr: (fr[0], fr[1].get("title") or "")):
            print(f"  {row['key']:>8}  {row.get('title')!r}  [{form}]")


def before_state(entry: dict | None) -> tuple[str, int | None]:
    """(state, tvdb_id) of one cached answer as reading off shows it.

    `entry` comes from manage._cached, so anything a scan couldn't read is None
    here already, and one that isn't a mapping never reaches _answer."""
    if entry is None:
        return "not looked up", None
    # reading off, which is what every build before read_seasons did: the
    # fields a read answer keeps beside it say it wasn't believed (manage._kept)
    answer = manage._answer(entry, False)
    if answer.get("tvdb_id"):
        return "resolved", answer["tvdb_id"]
    return why_category(answer.get("why")), None


def before(report: dict, read: list[dict]) -> dict:
    """The offline half. Returns {key: (state, tvdb_id)} for the read titles."""
    # Through manage.cache_in and manage._cached, the way a scan reads the cache
    # (manage._carried), and for the same reason cs_rows goes through rows_in:
    # this is one read of one hand-edited file, and `resolved` left as a list,
    # or an answer replaced by a note, used to stop the run after the header
    # had already printed. An answer nothing can read is one a scan would ask
    # again, which is what "not looked up" says below.
    resolved = manage.cache_in(report)
    states = {}
    reopen = already_read = 0
    for row in read:
        entry = manage._cached(resolved, f"{PLATFORM}:{row['key']}")
        states[row["key"]] = before_state(entry)
        if entry is not None:
            already_read += "season_read" in entry
            reopen += manage._unread_season(row, entry, True)
    counts = Counter(state for state, _ in states.values())
    hits = counts.pop("resolved", 0)

    print("\nbefore: the stored scan, with manage.read_seasons off (the old behaviour)")
    print(f"  resolved: {hits} of {len(read)}")
    print(f"  not resolved: {_tally(counts)}")
    if already_read:
        print(f"  {already_read} cached answer(s) were read off the title already, by a build "
              f"with reading on; counted above as reading off shows them")
    print(f"  a scan with read_seasons on would reopen {reopen} cached answer(s); "
          f"{counts.get('not looked up', 0)} more are not cached at all")
    for row in sorted(read, key=lambda r: r.get("title") or ""):
        state, tvdb_id = states[row["key"]]
        if state == "resolved":
            print(f"  {row['key']:>8}  {row.get('title')!r}: resolved whole, tvdb {tvdb_id}")
    return states


def landing(row: dict, out: dict, library: dict, tracked: dict, slugs, titles) -> tuple[str, str]:
    """(where, detail): where a resolved row would turn up on /manage, in the
    terms the page uses, and anything worth adding about why."""
    tvdb_id, season = out["tvdb_id"], out.get("season")
    show = catalogues.Show(PLATFORM, row["key"], row.get("title"), row.get("url"),
                           title_exact=True, kind="series", key_is_slug=False)
    series = library.get(tvdb_id)
    # The name match a scan would write down beside the row, and which of the
    # two it is decides whether it can refuse an Add. The whole title makes
    # the row a candidate, which is never on the Add list whatever its lookup
    # says. The name without its season leaves the row absent, like any row
    # with no name match at all (manage._named_without_season): where its lookup
    # lands on a series Sonarr lacks, the page lists it under "Add from
    # Sources", and the name match only ever refuses a source.
    candidate = manage.in_sonarr(show, slugs, titles)
    if series is None and candidate is None:
        return "Add from sources (Sonarr doesn't have it)", ""
    named = candidate or manage._named_without_season(show, titles, True)
    if named is not None and named.get("tvdbId") != tvdb_id:
        return ("refused: the name match disagrees",
                f"the name is Sonarr's tvdb {named.get('tvdbId')}, the lookup says {tvdb_id}")
    # past here Sonarr has the series: a candidate that agreed is named after
    # one of its own
    have = tracked.get(tvdb_id)
    if have is not None and PLATFORM in have:
        return "not offered: already fetched from CuriosityStream", "deferred"
    if have is None and not series.get("monitored", True):
        return "not offered: unmonitored and untracked", ""
    if have is not None and len(have) >= configwriter.MAX_SOURCES:
        return ("not offered: already at the sources the series form edits",
                f"{len(have)} sources")
    if season and not manage._has_season(series, int(season)):
        return "not offered: Sonarr's series lacks the season", f"season {season}"
    if have is not None:
        return "Add a second source", f"after {' and '.join(sorted(set(have)))}"
    return "Track shows from Sonarr", ""


def after(cfg, sonarr, read: list[dict], states: dict, limit: int | None) -> dict | None:
    """One TVDB lookup per read title, through resolve_one, one at a time.

    Returns {"looked_up", "newly"} for the summary, or None if Sonarr didn't
    give up its series list and nothing was looked up.
    """
    try:
        library = {s.get("tvdbId"): s for s in sonarr.all_series() if s.get("tvdbId")}
    except Exception as exc:
        # the message would carry the URL; the class name says enough
        print(f"\nSonarr didn't answer the series list ({type(exc).__name__}), so no lookups "
              f"were made")
        return None
    slugs, titles = manage._sonarr_index(list(library.values()))
    tracked = manage.tracked_sources(cfg)
    proxy = LookupOnly(sonarr)

    todo = sorted(read, key=lambda r: r.get("title") or "")
    if limit is not None:
        todo = todo[:limit]
    print(f"\nafter: {len(todo)} lookup(s) through resolve_one with read_seasons on "
          f"(config.yml has it {'on' if cfg.manage.read_seasons else 'off'}), one at a time")

    results = []
    failing = 0
    started = time.monotonic()
    for done, row in enumerate(todo, 1):
        # a row that never reaches a lookup must not show the last one's answer
        proxy.answered = []
        out = manage.resolve_one(proxy, row, read_seasons=True)
        if out.get("tvdb_id"):
            outcome = "resolved"
        else:
            outcome = why_category(out.get("why"))
        results.append((row, out, outcome, list(proxy.answered)))
        failing = failing + 1 if outcome == "lookup failed" else 0
        if done % 10 == 0 and done < len(todo):
            # to stderr: progress for whoever is watching, not part of the report
            print(f"  ...{done} of {len(todo)} looked up ({time.monotonic() - started:.0f}s)",
                  file=sys.stderr, flush=True)
        if failing >= MAX_FAILURES_IN_A_ROW and done < len(todo):
            print(f"  stopped: {failing} lookups failed running, so Sonarr isn't answering; "
                  f"{len(todo) - done} not looked up")
            break
    elapsed = time.monotonic() - started

    # A title that resolved whole before is never reopened by a scan (a hit is
    # settled, see manage._unread_season), so what reading would make of it is
    # shown beside the answer it keeps rather than counted as a change.
    newly, whole, still = [], [], []
    for result in results:
        row, _, outcome, _ = result
        if states.get(row["key"], ("not looked up", None))[0] == "resolved":
            whole.append(result)
        else:
            (newly if outcome == "resolved" else still).append(result)
    outcomes = Counter(outcome for _, _, outcome, _ in newly + still if outcome != "resolved")
    print(f"  newly resolved: {len(newly)} of {len(newly) + len(still)} that weren't before, "
          f"in {elapsed:.0f}s")
    print(f"  not resolved: {_tally(outcomes)}")

    places: Counter = Counter()
    hits = []
    if newly:
        print(f"\nnewly resolved ({len(newly)}):")
    for row, out, _, answered in newly:
        where, detail = landing(row, out, library, tracked, slugs, titles)
        places[where] += 1
        hits.append({"platform": PLATFORM, "key": row["key"], "tvdb_id": out["tvdb_id"],
                     "season": out.get("season")})
        print(f"  {row['key']:>8}  {row.get('title')!r} -> {out.get('tvdb_title')!r}, "
              f"tvdb {out['tvdb_id']}, season {out.get('season')}, "
              f"Sonarr has it: {'yes' if out['tvdb_id'] in library else 'no'}")
        for record in answered:
            if record.get("tvdbId") == out["tvdb_id"]:
                print(f"            {_record(record)}")
        print(f"            lands: {where}{f' ({detail})' if detail else ''}")

    if still:
        print(f"\nstill not resolved ({len(still)}):")
    for row, out, outcome, answered in still:
        print(f"  {row['key']:>8}  {row.get('title')!r} -> looked up "
              f"{out.get('looked_up')!r}: {outcome}")
        if outcome in ("season absent", "tie"):
            for record in _records(answered, out.get("looked_up")):
                print(f"            {_record(record)}")
        elif outcome == "no exact title":
            closest = ", ".join(repr(r.get("title")) for r in answered[:3])
            print(f"            closest: {closest}")

    if whole:
        print(f"\nresolved whole before ({len(whole)}), and a scan keeps that answer, "
              f"with no season:")
    for row, out, outcome, _ in whole:
        now = (f"tvdb {out['tvdb_id']} season {out.get('season')}" if outcome == "resolved"
               else outcome)
        print(f"  {row['key']:>8}  {row.get('title')!r}: tvdb {states[row['key']][1]}; "
              f"read, it would be {now}")

    if hits:
        print(f"\nlanding: {_tally(places)}")
        print(f"one offer per series collapses {len(manage.outranked(hits))} of {len(hits)} "
              f"newly resolved collection(s)")
    return {"looked_up": len(results), "newly": len(newly)}


def main(argv=None, sonarr=None, cfg=None) -> int:
    """`sonarr` and `cfg` are for the tests; in the container they are built here."""
    ap = argparse.ArgumentParser(prog="probe_cs_seasons", description=__doc__.split("\n")[0])
    ap.add_argument("--offline", action="store_true",
                    default=os.environ.get("TVG_PROBE_OFFLINE", "").strip().lower()
                    in ("1", "true", "yes", "on"),
                    help="read the stored report only: no config, no Sonarr, no lookups "
                         "(or TVG_PROBE_OFFLINE=1)")
    ap.add_argument("--limit", type=int, default=os.environ.get("TVG_PROBE_LIMIT"),
                    help="look up at most this many (or TVG_PROBE_LIMIT)")
    ap.add_argument("--state", default=os.environ.get("TVG_MANAGE_STATE", "/config/.manage.json"),
                    help="the stored scan report (or TVG_MANAGE_STATE)")
    ap.add_argument("--config", default=os.environ.get("TVG_CONFIG", "/config/config.yml"),
                    help="config.yml (or TVG_CONFIG)")
    args = ap.parse_args(argv)

    print(f"reefarr from: {package_dir()}")
    report = manage.read_state(args.state)
    if not report:
        print(f"no stored scan at {args.state}")
        return 1
    rows = cs_rows(report)
    read = [row for row in rows if reads(row.get("title"))]
    header(report, rows, args.state)
    left_out(rows)
    states = before(report, read)
    hits = sum(1 for state, _ in states.values() if state == "resolved")

    counts = None
    if not args.offline:
        if sonarr is None or cfg is None:
            from reefarr.config import Config
            from reefarr.sonarr import Sonarr
            try:
                cfg = Config.load(args.config)
            except (Exception, SystemExit) as exc:
                print(f"could not load the config ({type(exc).__name__}), so no lookups were made")
                return 1
            sonarr = Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
        counts = after(cfg, sonarr, read, states, args.limit)

    print(f"\nbefore: {hits} of {len(read)} read title(s) resolved in the stored scan")
    if counts is not None:
        # what was resolved before stays resolved: a hit is never reopened
        looked = ("" if counts["looked_up"] == len(read)
                  else f" (only {counts['looked_up']} of {len(read)} looked up)")
        print(f"after:  {hits + counts['newly']} of {len(read)} resolved, "
              f"{counts['newly']} of them newly{looked}")
    print("nothing was written, and nothing was added to Sonarr")
    return 0


if __name__ == "__main__":
    if not from_code_dir() or not hasattr(manage, "lookup_title"):
        sys.exit(f"reefarr came from {package_dir()}, which isn't the "
                 f"{code_dir() or 'read_seasons'} build asked for; copy this checkout's "
                 f"reefarr/ there first. Nothing was read.")
    try:
        sys.exit(main())
    except Exception as exc:
        # not the traceback: it prints the message, and a failed request's
        # carries Sonarr's URL. Where it stopped is enough to go and look.
        where = next(reversed(traceback.extract_tb(exc.__traceback__)), None)
        at = f" at {os.path.basename(where.filename)}:{where.lineno}" if where else ""
        sys.exit(f"stopped on {type(exc).__name__}{at}. Nothing was written.")
