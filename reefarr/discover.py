"""The gap between what Sonarr is tracking and what config.yml knows how to fetch.

Sonarr doesn't care where an episode comes from — it just wants the file. But
nothing in this project grabs anything for a series until a human writes a
`sources:` entry for it in config.yml, on purpose (see README's "Things it
will not do" — guessing the right channel is how you import the wrong show).

missing_series() is the read-only half of that: it never touches config.yml,
it just tells you which monitored series have no entry yet, so a human (or
the web UI in reefarr/web/) can go add one.
"""

from __future__ import annotations

from .config import Config
from .sonarr import Sonarr


def missing_series(cfg: Config, sonarr: Sonarr) -> list[dict]:
    """Monitored Sonarr series with no config.yml `series:` entry.

    Title-sorted (case-insensitively) list of dicts: tvdbId, title, monitored.
    Unmonitored series are excluded — Sonarr isn't looking for them either, so
    there's nothing here for Reefarr to close a gap on.
    """
    configured = {spec.tvdb_id for spec in cfg.series}
    missing = [
        {"tvdbId": s["tvdbId"], "title": s["title"], "monitored": True}
        for s in sonarr.all_series()
        if s.get("monitored") and s.get("tvdbId") not in configured
    ]
    missing.sort(key=lambda s: s["title"].casefold())
    return missing
