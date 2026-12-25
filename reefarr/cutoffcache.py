"""How many episodes of each series are below their quality cutoff, cached.

One number per series, and the Cutoff Unmet column on Manage shows is the only
thing that reads it. It lives in a file because of what it costs to ask:
Sonarr has no per-series endpoint for this, only the library-wide
`wanted/cutoff` list, and on a library of a few hundred series that one query took **29 of
the 31 seconds** a /manage page load used to take. Measured, not guessed — it
was the whole of the page's slowness, for one column on eighteen rows.

So the fetch loop asks, once a cycle, after its real work is done, and writes
the answer here. The web container only ever reads it. That is the same split
as statuscache.py: the loop is the thing allowed to be slow, and a page load
is not.

Stale by up to a cycle, and the page says how old it is rather than pretending
otherwise — "42m ago" beside a column of counts is the honest version, and the
number it qualifies moves on the scale of a night's downloads, not minutes.
Nothing here expires: a cache from last week is still the best answer anyone
has, and a reader who can see its age can decide what to make of it. An absent
one is a column of em dashes, which is what this page already draws for a
count nobody could ask for.

Same atomic write as every other cache here — tmp file beside it, then
os.replace — so a loop that dies mid-write leaves the last good answer.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path

from . import statefile

log = logging.getLogger(__name__)

# episodes of one series below their quality cutoff: no series has a million, and
# the page draws the count in a table cell and sorts on it
COUNT_MAX = 10 ** 6


def read(path: str | Path) -> dict:
    """{"at": iso, "counts": {series_id: n}} as far as it can be read, or {}.

    Never raises. A cache that is missing, truncated, hand-edited into
    something else or written by a future version reads as no cache at all,
    because the column it feeds is optional and a page that 500s over it would
    be worse than one that doesn't draw it. Counts are read back as ints keyed
    by int: JSON has no integer keys, and the caller looks them up by Sonarr's
    numeric series id.

    A count is a whole number from 0 to COUNT_MAX, and a series id is one of
    the ids Sonarr has. The rest is one missing count and not a missing cache:
    the column's own rule for a series the cache does not mention, which draws
    as the zero that an id nobody counted means. Infinity is the one that
    matters, since int() of it is an OverflowError and the page reads this
    with nothing around it.
    """
    raw = statefile.load(path)
    if not isinstance(raw, dict):
        return {}
    counts = raw.get("counts")
    clean: dict[int, int] = {}
    if isinstance(counts, dict):
        for sid, count in counts.items():
            n = statefile.whole(count, 0, COUNT_MAX)
            if n is not None and statefile.id_key(sid):
                clean[int(sid)] = n
    return {"at": statefile.stamp(raw.get("at")), "counts": clean}


def write(path: str | Path, counts: dict) -> bool:
    path = Path(path)
    try:
        payload = {"at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                   "counts": {str(sid): int(count) for sid, count in counts.items()}}
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(payload).encode("utf-8"))
        return True
    except Exception as exc:  # noqa: BLE001 — see below
        # Everything, not only OSError. This is called from the fetch loop's
        # cycle, outside the block that catches a failed run, so anything raised
        # here stops a daemon that was working — and it is a column on one page.
        # The shapes that could: a read-only /config, and a count Sonarr sent as
        # something int() won't take.
        log.warning("cutoff counts: could not write the cache: %s", exc)
        return False


def refresh(path: str | Path, sonarr) -> bool:
    """Ask Sonarr and store the answer. True if the cache was written.

    Called from the fetch loop's cycle and nowhere else. Swallows everything:
    this is a column on one page, and a Sonarr that didn't answer must not cost
    the cycle that just finished downloading — the last good cache stays, and
    the page goes on saying how old it is.
    """
    try:
        counts = sonarr.cutoff_unmet_counts()
    except Exception as exc:
        log.warning("cutoff counts: Sonarr didn't answer (%s) — keeping the last ones", exc)
        return False
    if not write(path, counts):
        return False
    log.info("cutoff counts: %d series below their quality cutoff", len(counts))
    return True
