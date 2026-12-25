"""What the Activity page draws: what Reefarr is doing now, and what each part of it has done,
newest first.

It keeps nothing of its own. Every part already writes down what it did, for its own page: the
download history (history.py), and the logs of the quality fallback, the episode splitter and
episode verification, a reimport's line among them. The shows added from Manage shows since its
last scan are in the stored scan, with the sources `manage.auto_source` wrote. This puts those
together by time, so how far back the page goes is how much each of them keeps: a fortnight of
downloads, 200 of the fallback's lines, and 50 each of the other two's.

Nothing here asks Sonarr anything, and every value has been through its own file's reader. The
stored scan's adds come as they were found (manage.adds), so their fields are read here.
"""

from __future__ import annotations

import datetime as dt

from .. import fallback, history, manage, statefile
from ..split import state as split_state
from ..verify import state as verify_state
from . import splitpage, verifypage

PAGE = 100
# (the word in ?show=, what the page calls it), in the filter's order
PARTS = (("downloads", "Downloads"), ("shows", "Manage Shows"), ("fallback", "Quality Fallback"),
         ("split", "Episode Splitter"), ("verify", "Episode Verification"))
NAMES = dict(PARTS)
# the page each part's rows link to, as an endpoint's name
ENDPOINTS = {"downloads": "index", "shows": "manage", "fallback": "fallback_page",
             "split": "split_page", "verify": "verify_page"}
# (word, class, mark) for what a download came to. Every mark is one the app already draws
OUTCOMES = {"imported": ("imported", "pill-grabbed", "check"),
            "unimported": ("not imported", "pill-failed", "x"),
            "failed": ("failed", "pill-failed", "x"),
            "killed": ("over the cap", "pill-failed", "x"),
            "refused": ("refused", "pill-failed", "x")}
BUSY = ("running", "measuring", "splitting", "checking", "reimporting")


def _when(stamp) -> dt.datetime | None:
    said = statefile.stamp(stamp, aware=True)
    return dt.datetime.fromisoformat(said) if said is not None else None


def _row(part: str, at, text: str, pill=None, detail: str = "") -> dict | None:
    when = _when(at)
    if when is None or not text:
        return None
    return {"when": when, "at": at, "part": part, "name": NAMES[part],
            "endpoint": ENDPOINTS[part], "text": text, "pill": pill, "detail": detail}


def _downloads(cfg) -> list:
    out = []
    for e in history.load(history.path_for(cfg))["events"]:
        code = f"S{e['season']:02d}E{e['number']:02d}"
        text = " ".join(t for t in (e["series_title"], code, e["episode_title"]) if t)
        landed = e["outcome"] == "imported"
        out.append(_row("downloads", e["at"], text, OUTCOMES[e["outcome"]],
                        e["source"] if landed else e["detail"]))
    return out


def _shows(cfg) -> list:
    report = manage.read_state(cfg.manage.state_file)
    out = []
    for entry in manage.adds(report):
        title = statefile.text(entry.get("title"), history.TITLE_CHARS)
        if title:
            out.append(_row("shows", entry.get("at"), f"{title}: added to Sonarr"))
    for entry in manage.sourced_log(report):
        title = entry.get("title")
        if title:
            out.append(_row("shows", entry.get("at"), f"{title}: source added",
                            detail=entry.get("detail") or ""))
    return out


def _lines(part: str, log: list) -> list:
    return [_row(part, line["at"], line["line"]) for line in log]


def _now(cfg, now: dt.datetime, fb: dict, split: dict, verify: dict) -> list:
    """The parts that are busy, with what each says it is doing. A container that has stopped
    writing its file is busy with nothing, whatever the file last said."""
    fb_state = ("quiet" if fallback.quiet(fb, now) else
                (fb["state"] or "idle") if cfg.fallback.enabled else "off")
    found = (("fallback", fb_state, fb["progress"]),
             ("split", splitpage.status(cfg, split, now), split["progress"]),
             ("verify", verifypage.status(cfg, verify, now), verify["progress"]))
    return [{"part": part, "name": NAMES[part], "endpoint": ENDPOINTS[part], "state": state,
             "progress": progress or ""}
            for part, state, progress in found if state in BUSY]


def page(cfg, now: dt.datetime, show=None, asked=None) -> dict:
    """`show` is one of PARTS' words and anything else is every part; `asked` is a page number,
    as splitpage._pages reads it."""
    show = show if show in NAMES else None
    fb = fallback.read(cfg.fallback_file)
    split = split_state.read(cfg.split_file)
    verify = verify_state.read(cfg.verify_file)
    rows = [r for r in (*_downloads(cfg), *_shows(cfg), *_lines("fallback", fb["log"]),
                        *_lines("split", split["log"]), *_lines("verify", verify["log"]))
            if r is not None and (show is None or r["part"] == show)]
    rows.sort(key=lambda r: r["when"], reverse=True)
    number, pages = splitpage._pages(len(rows), PAGE, asked)
    return {"now": _now(cfg, now, fb, split, verify), "show": show, "parts": PARTS,
            "rows": rows[(number - 1) * PAGE:number * PAGE], "page": number, "pages": pages}
