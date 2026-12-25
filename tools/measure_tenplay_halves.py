"""Measure, read-only, what `split_at_break: true` would do to one 10 show.

For each half-hour whose title names two stories (each candidate with a `half`,
as sources.tenplay lists them with the switch on): probe it as the fetch loop
does, read its ad breaks off its media playlist (sources.base.ad_breaks) and
ask halves.middle_break whether it would be cut, and where, or why not. With
--specials, the half-hours of one story too, which are never cut whatever their
breaks say: they show whether a break near the middle would have been mistaken
for a boundary. A feature that changes what a download holds goes to the
operator with counts first, and these are the counts. Nothing is downloaded,
cut or written.

Run on the Docker host, in the loop's own container, which has the 10 login and
yt-dlp's cached 10 tokens, so no new login is made:

    docker exec -i reefarr python - the-loud-house < tools/measure_tenplay_halves.py

and after the slug, any of: --limit N (the newest N half-hours only), --gap S
(seconds between probes, 3 by default: one account, and 10 is paced at one
download every 15 minutes), --specials.

What it prints: a line per half-hour (its id, its title, its length, where its
breaks are, and what the rule says), then the counts: cut, kept whole by
reason, the runtimes, how far the cut break was from the middle at most, and
how near any other break came. A probe that fails is counted and its reason
shown as a run's row would show it.

Measured the same way by hand on 2026-11-04, before this tool and the switch:
The Loud House, 60 half-hours, the 56 of two stories each with its break 0.1
to 3.2 s from the middle and every other break at least 241 s from it.
"""

from __future__ import annotations

import argparse
import collections
import os
import sys
import time

from reefarr import dnsfallback, sources
from reefarr.config import Config
from reefarr.halves import CLEAR, WINDOW, clock, middle_break
from reefarr.sources.base import ad_breaks, probe_or_reason, said_on_a_row
from reefarr.sources.tenplay import TenplaySource


def half_hours(slug: str, specials: bool) -> list[tuple[str, str, bool]]:
    """(address, the half-hour's title, whether it names two stories), newest
    first, each half-hour once."""
    listed = TenplaySource(slug, split_at_break=True).enumerate(10_000)
    seen: dict[str, list] = {}
    for cand in listed:
        seen.setdefault(cand.url, []).append(cand)
    out = []
    for url, cands in seen.items():
        two = any(c.half is not None for c in cands)
        if two or (specials and len(cands) == 1):
            out.append((url, " / ".join(c.title or "?" for c in cands), two))
    return out


def main(argv: list[str], out=sys.stdout, *, config: Config | None = None, probe=probe_or_reason,
         sleep=time.sleep) -> int:
    parser = argparse.ArgumentParser(prog="measure_tenplay_halves.py")
    parser.add_argument("slug")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--gap", type=float, default=3.0)
    parser.add_argument("--specials", action="store_true")
    args = parser.parse_args(argv)

    cfg = config or Config.load(os.environ.get("TVG_CONFIG", "/config/config.yml"))
    # as the loop does: where the ad host is blocked a probe needs it, and every one would fail
    dnsfallback.use(cfg.dns_fallback)
    opts = sources.resolve_opts("tenplay", None, cfg.credentials_file, cfg.provider("tenplay").ytdl)
    todo = half_hours(args.slug, args.specials)[: args.limit]
    if not todo:
        print(f"10 lists no half-hours of {args.slug!r} to measure", file=out)
        return 1

    kept: collections.Counter = collections.Counter()
    failed = cut = 0
    lengths: list[float] = []
    off_middle: list[float] = []
    others: list[float] = []
    for n, (url, title, two) in enumerate(todo):
        if n:
            sleep(args.gap)
        vid = url.rsplit("/", 1)[-1]
        info, reason = probe(url, opts)
        if info is None:
            failed += 1
            print(f"{vid}  {title[:60]}  probe failed: {said_on_a_row(reason, opts) or 'no reason given'}",
                  file=out)
            continue
        breaks = ad_breaks(info)
        verdict = middle_break(breaks)
        at = ", ".join(clock(b) for b in breaks.at) if breaks else "-"
        length = clock(breaks.length) if breaks else "-"
        said = verdict.why if two else f"one story, never cut ({verdict.why})"
        print(f"{vid}  {title[:60]}  {length}  breaks at {at}  {said}", file=out)
        if not two:
            continue
        if verdict.at is None:
            kept[verdict.why.split(" (")[0]] += 1
            continue
        cut += 1
        lengths.append(breaks.length)
        off_middle.append(abs(verdict.at - breaks.length / 2))
        others += [abs(b - breaks.length / 2) for b in breaks.at if b != verdict.at]

    two_story = sum(1 for _url, _title, two in todo if two)
    print(f"\n{args.slug}: {two_story} half-hours of two stories measured, {failed} probes failed", file=out)
    print(f"  cut: {cut} (the break within {WINDOW:.0%} of the middle, every other further than {CLEAR:.0%})",
          file=out)
    for why, count in kept.most_common():
        print(f"  kept whole: {count}, {why}", file=out)
    if lengths:
        print(f"  runtimes of the cut ones: {clock(min(lengths))} to {clock(max(lengths))}", file=out)
        print(f"  the cut break from the middle: {min(off_middle):.1f} to {max(off_middle):.1f} s", file=out)
    if others:
        print(f"  the nearest other break to the middle: {min(others):.0f} s", file=out)
    return 0


if __name__ == "__main__":
    # piped in as `python - [args]`, sys.argv[0] is "-"
    sys.exit(main(sys.argv[1:]))
