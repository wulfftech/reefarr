"""Measure, read-only, what three matching changes would change. Any change to how many videos match goes to the operator with
counts from real listings first, and these are the counts. They decided
the first two: one was dropped, the other built as refuse_date_ties, off by default. The third was
built off, and these say what it would do elsewhere.
This still counts what each would do, against whatever the listings hold when it is run.

1. A sibling veto for the fuzzy pass, not built. matcher.fuzzy_match keeps the best title
   over fuzzy_threshold, and "Part 1" against "Part 2" scores 0.83: with Part 1's own video
   missing, the fuzzy pass can give episode "Part 1" the video named "Part 2". The veto would
   refuse a fuzzy claim whose title is a sibling of the episode's: the same words with a
   different number in them ("Part 1" / "Part 2", "Chapter 1 The Siege" / "Chapter 2 The
   Siege"), or with a number more ("Rescue" / "Rescue 2"). See sibling(). On a
   real library it would have refused nothing.
2. A coin toss in the date pass, built as config.yml's refuse_date_ties. matcher.date_match
   takes the first candidate dated the episode's day, where two or more can be: two uploads
   on one day, or one show's two episodes. With the switch on it takes none, unless they
   look like one video listed twice (matcher.one_video_twice). See date_ties(); a tie counted
   here as "different videos" is one the switch refuses.
3. The veto on a printed number for an episode with a placeholder title, built as a series'
   placeholder_numbering_veto, off. It refuses such a claim where any video numbered for the
   season is named for another episode than its number. The narrower question, whether the
   claimant's own title is another episode's, is counted beside it. See placeholder_claims(). On a
   source with year_seasons or match_by_day it goes by Sonarr's numbers where a cycle restated them,
   which it does only for a series with something missing.

Run on the Docker host, in a throwaway container from the image the loop runs, with config/ mounted
READ-ONLY, on the arr network so Sonarr answers, and the API key from the stack's .env, which
docker reads and nothing here prints:

    IMG=$(docker inspect --format '{{.Config.Image}}' reefarr)
    docker run --rm -i --network arr_default --entrypoint python \\
        --env-file /path/to/reefarr/.env -e PYTHONDONTWRITEBYTECODE=1 \\
        -v /path/to/reefarr/config:/config:ro "$IMG" - < tools/measure_matching.py

and after the script name, any of: --series TVDB_ID (only that series, repeatable),
--cached-only (list nothing: only the listings the catalogue cache holds for each source,
whatever their age), --no-reach (only this cycle's claims).

What it does, for each series in config.yml that Sonarr has and monitors:

  This cycle. The fetch loop's own planning (Runner._plan) on what Sonarr says is missing,
  with each claim the fuzzy and date passes make recorded as it is made: which the veto would
  refuse, and which date claims were one of a tie. Exactly what a cycle would match, but for
  three things: no video is probed (a date is what the listing or the probe cache says, so
  YouTube videos never probed have none), the download queue is not asked what it holds, and
  premieres matched by a fuzzy title (guesses that hold nothing) are counted with the rest.
  The real passes make every decision; nothing here re-implements them.

  The reach. Every episode Sonarr has, files and all, against the same listings, a source at
  a time as _plan goes: each one whose fuzzy pick is a sibling where no exact title got there
  first, and each one whose day has two or more videos in the first source that has any. How
  far either rule reaches beyond what happens to be missing today, which is the number that
  says whether it would get in the way. Every pass but these two is left out of the reach,
  so it counts more than a cycle would ever meet: an upper bound. And each episode with a
  placeholder title that a number claims, in the first source where one does, with what the
  veto would say of it.

What it prints: counts, and for each hit the series, the episode, both titles (Sonarr's and
the platform's, cut to 60 characters) and the score or the tie. Never an address, the API key
or a login. A paid source is built as the loop builds it, with its login from the credentials
file, because whether a login is set changes the probe cache's key: that happens inside the
container, by the app's own code, and nothing here prints it.

What it never does is write. config/ is read-only in the container, so a write would fail
rather than land; it calls Runner._plan and never Runner.run, so nothing is saved, offered to
the download queue, downloaded or probed; the progress strip is replaced with one that writes
nothing; and every request to Sonarr is a GET (all_series, wanted, episodes).
"""

from __future__ import annotations

import argparse
import contextlib
import functools
import os
import re
import sys
from dataclasses import dataclass, field

from reefarr import matcher, naming
from reefarr.cataloguecache import CatalogueCache, catalogue_key, listing_digest
from reefarr.config import Config
from reefarr.probecache import cache_key
from reefarr.runner import Runner
from reefarr.sonarr import Sonarr, has_ended
from reefarr.sources import build

# ── the two rules being measured ─────────────────────────────────────────────

_WORDS = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
    "fifteen sixteen seventeen eighteen nineteen twenty".split())}
_WORDS.update({w: n for n, w in enumerate(
    "zeroth first second third fourth fifth sixth seventh eighth ninth tenth".split()) if n})
_ROMAN = {r: n for n, r in enumerate(
    "_ i ii iii iv v vi vii viii ix x xi xii xiii xiv xv xvi xvii xviii xix xx".split()) if n}
# words that stand in front of a number as its label, and say nothing on their own
_LABELS = frozenset({"part", "pt", "chapter", "chap", "episode", "ep", "no", "number", "vol",
                     "volume", "book"})
_DIGITS = re.compile(r"[0-9]{1,6}")


def number(token: str) -> int | None:
    """The number a token of a normalised title is, as digits, a word to twenty, or a roman
    numeral to twenty; None where it isn't one. "one" and "1" are the same number."""
    if _DIGITS.fullmatch(token):
        return int(token)
    return _WORDS.get(token, _ROMAN.get(token))


def sibling(ep_title: str | None, cand_title: str | None) -> str | None:
    """How the video's title is a sibling of the episode's, or None where it isn't one.

    "number": the same words, and a number among them is a different number ("Part 1" /
    "Part 2", "Chapter 1 The Siege" / "Chapter 2 The Siege"). "Part One" / "Part 1" is the same
    number, so no sibling. "added": one is the other with a number more, alone or with its
    label ("Rescue" / "Rescue 2", "Rescue" / "Rescue Part 2"). Compared as the fuzzy pass
    compares them: comparable() first, then normalise()."""
    if not ep_title or not cand_title:
        return None
    mine, theirs = matcher.comparable(ep_title, cand_title)
    a, b = matcher.normalise(mine).split(), matcher.normalise(theirs).split()
    if not a or not b or a == b:
        return None
    if len(a) == len(b):
        differ = [(x, y) for x, y in zip(a, b) if x != y]
        if all(number(x) is not None and number(y) is not None for x, y in differ) and any(
                number(x) != number(y) for x, y in differ):
            return "number"
        return None
    longer, shorter = (a, b) if len(a) > len(b) else (b, a)
    extra = len(longer) - len(shorter)
    for start in range(len(shorter) + 1):
        run = longer[start:start + extra]
        if (longer[:start] + longer[start + extra:] == shorter
                and all(number(t) is not None or t in _LABELS for t in run)
                and any(number(t) is not None for t in run)):
            return "added"
    return None


def vetoed_by(ep_title, cand_title) -> str | None:
    """Which veto would refuse this fuzzy pick: the sibling veto (not built: "number" or
    "added"), or fuzzy_words_veto ("words", see matcher.words_differ), or None."""
    return sibling(ep_title, cand_title) or ("words" if matcher.words_differ(ep_title, cand_title) else None)


def date_ties(ep, candidates) -> list:
    """Every candidate date_match could have taken for `ep` on its exact air date: the
    pass's own `usable` filter, then the day. One is no tie; two or more are a coin toss, and
    date_match takes the first. Mirrors matcher.date_match, which test_tool_measure_matching
    holds it to."""
    if ep.air_date is None:
        return []
    return [c for c in candidates
            if not matcher._titles_contradict(ep, c) and not matcher._numbered_otherwise(ep, c)
            and not (c.numbering is not None and c.date_authoritative)
            and c.air_date == ep.air_date]


# whether a tie looks like one video listed twice: the date pass's own reading, which its
# refuse_date_ties leaves alone
one_video_twice = matcher.one_video_twice


# ── watching the real passes ─────────────────────────────────────────────────


@dataclass
class Claims:
    """What the fuzzy and date passes claimed, as they claimed it."""
    fuzzy: list = field(default_factory=list)   # (episode, candidate, strategy, sibling kind)
    dated: list = field(default_factory=list)   # (episode, candidate, the tie)


@contextlib.contextmanager
def watching(claims: Claims):
    """matcher.fuzzy_match and matcher.date_match, recording each claim into `claims` and
    returning exactly what the real ones return, for as long as the block runs. The runner
    calls them through the module, so it calls these."""
    real_fuzzy, real_date = matcher.fuzzy_match, matcher.date_match

    def fuzzy(ep, candidates, threshold, words_veto=False):
        hit = real_fuzzy(ep, candidates, threshold, words_veto)
        if hit is not None:
            claims.fuzzy.append((ep, hit[0], hit[1], vetoed_by(ep.title, hit[0].title)))
        return hit

    def dated(ep, candidates, *args, **kwargs):
        hit = real_date(ep, candidates, *args, **kwargs)
        if hit is not None and hit[1] == "air-date":
            claims.dated.append((ep, hit[0], date_ties(ep, candidates)))
        return hit

    matcher.fuzzy_match, matcher.date_match = fuzzy, dated
    try:
        yield claims
    finally:
        matcher.fuzzy_match, matcher.date_match = real_fuzzy, real_date


class _Silent:
    """The progress strip, writing nothing: the real one is the fetch loop's."""

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


# ── listing, as the loop lists ───────────────────────────────────────────────


def listing(runner: Runner, spec, n: int, cached_only: bool):
    """(the catalogue slot, the listing, the known-dead ids) of source `n` of `spec`, as
    Runner._plan would get it: the catalogue cache's when it holds one for these settings and
    it is in its TTL, and the source listed otherwise. With `cached_only`, the cache's at any
    age, and nothing listed. Through CatalogueCache.lookup itself, since measure() replaces
    the instance's for _plan. Each candidate gets its source's yt-dlp options, which the
    probe cache's key is made with; a probe failure is known-dead, as _plan leaves it out of
    every pass. The source is built as the loop builds it, with a paid source's login from
    the credentials file (whether one is set changes the probe cache's key): inside the
    container, and never printed."""
    cfg = runner.cfg
    source_spec = spec.sources[n]
    ytdl_defaults = cfg.provider(source_spec.type).ytdl
    source = build(source_spec.type, source_spec.options, cfg.credentials_file, ytdl_defaults)
    limit = int(source_spec.options.get("catalogue_limit", cfg.catalogue_limit))
    ttl = float(source_spec.options.get("catalogue_ttl_hours", cfg.catalogue_ttl_hours))
    slot = catalogue_key(spec.tvdb_id, source_spec.label,
                         1 + sum(s.label == source_spec.label for s in spec.sources[:n]))
    digest = listing_digest(source_spec.type, source_spec.options, limit, ytdl_defaults)
    cands = CatalogueCache.lookup(runner.catalogue, slot, 10 ** 9 if cached_only else ttl, digest)
    if cands is None and not cached_only:
        cands = source.enumerate(limit)
    cands = list(cands or [])
    dead = set()
    for cand in cands:
        cand.ytdl_opts = source.ytdl_opts
        entry = runner.cache.lookup(cache_key(cand.source, cand.id, cand.ytdl_opts),
                                    cfg.probe_retry_days)
        if entry is not None and entry.get("failed"):
            dead.add(cand.id)
    return slot, cands, dead


def dated_from_the_probe_cache(runner: Runner, candidates) -> None:
    """Each candidate's date and length as the probe cache has them, for the reach. After
    _plan and not before: _plan hydrates in its date pass, and a candidate dated earlier
    would be seen differently by the passes before it."""
    for cand in candidates:
        if cand.resolved or cand.air_date is not None:
            continue
        entry = runner.cache.lookup(cache_key(cand.source, cand.id, cand.ytdl_opts),
                                    runner.cfg.probe_retry_days)
        if entry is not None and not entry.get("failed"):
            runner.cache.hydrate(cand, entry)


# ── the reach ────────────────────────────────────────────────────────────────


def reach(episodes, listings: list[list], threshold: float):
    """(fuzzy hits, date ties) over every episode, a source at a time in the series' order,
    as Runner._plan goes: a source's passes all run before the next source is asked, so two
    sources' copies of one video never compete, and the first source that answers ends it.

    Fuzzy: in the first source whose listing has the episode's exact title (it matches there,
    and the fuzzy pass never runs) or a fuzzy pick, that pick when it is a sibling, as
    (episode, candidate, kind). Date: in the first source with any video on the episode's air
    date, two or more of them, as (episode, the tie)."""
    fuzzy_hits, ties = [], []
    for ep in episodes:
        if ep.title and not naming.is_placeholder_title(ep.title):
            mine = matcher.normalise(ep.title)
            for cands in listings:
                if any(c.title and matcher.normalise(c.title) == mine for c in cands):
                    break
                hit = matcher.fuzzy_match(ep, cands, threshold)
                if hit is not None:
                    kind = vetoed_by(ep.title, hit[0].title)
                    if kind:
                        fuzzy_hits.append((ep, hit[0], kind))
                    break
        for cands in listings:
            tie = date_ties(ep, [c for c in cands if c.air_date is not None])
            if tie:
                if len(tie) > 1:
                    ties.append((ep, tie))
                break
    return fuzzy_hits, ties


def placeholder_claims(episodes, listings: list[list], title: str, threshold: float) -> list:
    """(episode, candidate, whether placeholder_numbering_veto refuses it, whether the claimant's own
    title is another episode's) for each episode with a placeholder title that a number claims with
    the veto off, in the first source where one does."""
    out = []
    for ep in episodes:
        if ep.title and not naming.is_placeholder_title(ep.title):
            continue
        for cands in listings:
            def ask(veto):
                return matcher.numbering_match(ep, cands, title, listing=cands, episodes=episodes,
                                               fuzzy_threshold=threshold, placeholder_veto=veto)
            hit = ask(False)
            if hit is None:
                continue
            own = matcher._title_names(ep, hit[0], title, episodes, threshold, on_placeholder=True)
            out.append((ep, hit[0], ask(True) is None, own.other is not None))
            break
    return out


# ── what is printed ──────────────────────────────────────────────────────────

_SAID = 60
_SHOWN = 20  # lines of hits per series, per kind, before "and N more"


def said(title) -> str:
    """A title on one line, cut to _SAID characters, in quotes; or a dash for none."""
    if not isinstance(title, str) or not title.strip():
        return "-"
    text = " ".join(title.split())
    return '"' + (text if len(text) <= _SAID else text[:_SAID - 1] + "…") + '"'


def code(ep) -> str:
    return f"S{ep.season:02d}E{ep.number:02d}"


def _lines(rows, render) -> list[str]:
    out = [render(row) for row in rows[:_SHOWN]]
    if len(rows) > _SHOWN:
        out.append(f"      ...and {len(rows) - _SHOWN} more")
    return out


@dataclass
class Totals:
    series: int = 0
    skipped: int = 0
    failed: int = 0
    fuzzy: int = 0
    vetoed: dict = field(default_factory=lambda: {"number": 0, "added": 0, "words": 0})
    dated: int = 0
    ties: int = 0
    ties_twice: int = 0
    reach_fuzzy: dict = field(default_factory=lambda: {"number": 0, "added": 0, "words": 0})
    reach_ties: int = 0
    reach_ties_twice: int = 0
    reach_episodes: int = 0
    placeholders: int = 0
    placeholders_vetoed: int = 0
    placeholders_own: int = 0


def measure(runner: Runner, sonarr, spec, series: dict, args, totals: Totals, out) -> None:
    """One series: this cycle's claims through Runner._plan, then the reach."""
    title = series["title"]
    episodes = functools.cache(lambda: sonarr.episodes(series["id"]))
    listed: dict[str, list] = {}
    dead: set[str] = set()
    for n in range(len(spec.sources)):
        slot, cands, gone = listing(runner, spec, n, args.cached_only)
        listed[slot] = cands
        dead |= gone
    # _plan asks the catalogue for each source's listing; it is handed the one just made,
    # so nothing is listed twice and the reach is over what the claims were made from
    runner.catalogue.lookup = lambda slot, ttl, digest: listed.get(slot)

    wanted = sonarr.wanted(series["id"], spec.seasons, spec.seasons_from, spec.ignore_air_date,
                           has_ended(series))
    claims = Claims()
    if wanted:
        with watching(claims):
            runner._plan(spec, wanted, title, episodes)
    vetoed = [row for row in claims.fuzzy if row[3]]
    ties = [row for row in claims.dated if len(row[2]) > 1]
    print(f"{title} (tvdb {spec.tvdb_id}): {len(wanted)} missing, "
          f"{sum(len(c) for c in listed.values())} listed", file=out)
    print(f"  this cycle: {len(claims.fuzzy)} fuzzy claim(s), the veto refusing {len(vetoed)}; "
          f"{len(claims.dated)} date claim(s), {len(ties)} of them a tie", file=out)
    for line in _lines(vetoed, lambda r: f"    {code(r[0])} {said(r[0].title)} <- {said(r[1].title)} "
                                         f"({r[2]}, {r[3]})"):
        print(line, file=out)
    for line in _lines(ties, lambda r: f"    {code(r[0])} {said(r[0].title)} {r[0].air_date}: "
                                       f"took {said(r[1].title)} of {len(r[2])}, "
                                       f"{'one video twice' if one_video_twice(r[2]) else 'different videos'}"):
        print(line, file=out)
    totals.series += 1
    totals.fuzzy += len(claims.fuzzy)
    for row in vetoed:
        totals.vetoed[row[3]] += 1
    totals.dated += len(claims.dated)
    totals.ties += len(ties)
    totals.ties_twice += sum(1 for row in ties if one_video_twice(row[2]))

    if args.no_reach:
        return
    # each source's listing, in the series' order, less what a probe found dead
    alive = [[c for c in cands if c.id not in dead] for cands in listed.values()]
    dated_from_the_probe_cache(runner, [c for cands in alive for c in cands])
    every = episodes()
    fuzzy_hits, reach_ties = reach(every, alive, runner.cfg.fuzzy_threshold)
    print(f"  reach, over all {len(every)} episodes: {len(fuzzy_hits)} with a sibling for a fuzzy "
          f"pick, {len(reach_ties)} with a tie on their air date", file=out)
    for line in _lines(fuzzy_hits, lambda r: f"    {code(r[0])}{' (has a file)' if r[0].has_file else ''} "
                                             f"{said(r[0].title)} <- {said(r[1].title)} ({r[2]})"):
        print(line, file=out)
    for line in _lines(reach_ties, lambda r: f"    {code(r[0])}{' (has a file)' if r[0].has_file else ''} "
                                             f"{r[0].air_date}: {len(r[1])} videos, "
                                             f"{'one video twice' if one_video_twice(r[1]) else 'different videos'}"):
        print(line, file=out)
    claimed = placeholder_claims(every, alive, title, runner.cfg.fuzzy_threshold)
    refused = [row for row in claimed if row[2] or row[3]]
    print(f"  placeholder titles, over all episodes: {len(claimed)} claimed by a number, the veto "
          f"refusing {sum(r[2] for r in claimed)}, the claimant's own title "
          f"{sum(r[3] for r in claimed)}", file=out)
    for line in _lines(refused, lambda r: f"    {code(r[0])}{' (has a file)' if r[0].has_file else ''} "
                                          f"{said(r[0].title)} <- {said(r[1].title)} "
                                          f"({'both' if r[2] and r[3] else 'the veto' if r[2] else 'its own title'})"):
        print(line, file=out)
    totals.placeholders += len(claimed)
    totals.placeholders_vetoed += sum(r[2] for r in claimed)
    totals.placeholders_own += sum(r[3] for r in claimed)
    totals.reach_episodes += len(every)
    for row in fuzzy_hits:
        totals.reach_fuzzy[row[2]] += 1
    totals.reach_ties += len(reach_ties)
    totals.reach_ties_twice += sum(1 for row in reach_ties if one_video_twice(row[1]))


def summary(totals: Totals, args, out) -> None:
    print("\n== totals", file=out)
    print(f"series measured: {totals.series}; not in Sonarr or unmonitored: {totals.skipped}; "
          f"couldn't be measured: {totals.failed}", file=out)
    print(f"finding 1, this cycle: {totals.fuzzy} fuzzy claim(s); the veto would refuse "
          f"{sum(totals.vetoed.values())} ({totals.vetoed['number']} a different number, "
          f"{totals.vetoed['added']} a number more); fuzzy_words_veto would refuse "
          f"{totals.vetoed['words']}", file=out)
    print(f"finding 11c, this cycle: {totals.dated} exact-date claim(s); {totals.ties} of them a "
          f"tie ({totals.ties_twice} one video twice, {totals.ties - totals.ties_twice} different "
          f"videos)", file=out)
    if not args.no_reach:
        print(f"finding 1, reach over {totals.reach_episodes} episodes: "
              f"{sum(totals.reach_fuzzy.values())} whose fuzzy pick is a sibling "
              f"({totals.reach_fuzzy['number']} a different number, {totals.reach_fuzzy['added']} "
              f"a number more); whose fuzzy pick fuzzy_words_veto would refuse: "
              f"{totals.reach_fuzzy['words']}", file=out)
        print(f"finding 11c, reach: {totals.reach_ties} episode(s) with a tie on their air date "
              f"({totals.reach_ties_twice} one video twice, "
              f"{totals.reach_ties - totals.reach_ties_twice} different videos)", file=out)
        print(f"finding 3, reach: {totals.placeholders} episode(s) with a placeholder title claimed "
              f"by a number; placeholder_numbering_veto would refuse {totals.placeholders_vetoed}, the "
              f"claimant's own title {totals.placeholders_own}", file=out)


def main(argv: list[str], out=sys.stdout, *, config: Config | None = None,
         sonarr=None) -> int:
    parser = argparse.ArgumentParser(prog="measure_matching.py")
    parser.add_argument("--series", type=int, action="append", default=[])
    parser.add_argument("--cached-only", action="store_true")
    parser.add_argument("--no-reach", action="store_true")
    args = parser.parse_args(argv)

    cfg = config or Config.load(os.environ.get("TVG_CONFIG", "/config/config.yml"))
    # nothing probed: a probe is a request to the platform and an entry in a cache this
    # never saves. A date is what the listing or the probe cache already says
    cfg.max_probes_per_run = 0
    sonarr = sonarr or Sonarr(cfg.sonarr_url, cfg.sonarr_api_key)
    runner = Runner(cfg, sonarr, dry_run=True)
    runner.progress = _Silent()

    library = {s.get("tvdbId"): s for s in sonarr.all_series()}
    totals = Totals()
    print("== per series", file=out)
    for spec in cfg.series:
        if args.series and spec.tvdb_id not in args.series:
            continue
        series = library.get(spec.tvdb_id)
        if series is None or not series.get("monitored", True):
            totals.skipped += 1
            continue
        try:
            measure(runner, sonarr, spec, series, args, totals, out)
        except Exception as exc:  # noqa: BLE001 - one series is not the measurement
            totals.failed += 1
            print(f"{series.get('title')} (tvdb {spec.tvdb_id}): couldn't be measured "
                  f"({type(exc).__name__})", file=out)
    summary(totals, args, out)
    return 0


if __name__ == "__main__":
    # piped in as `python - [args]`, sys.argv[0] is "-"
    sys.exit(main(sys.argv[1:]))
