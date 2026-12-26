"""What the Episode splitter page and a series' page draw, from config.yml and the splitter's files.

Nothing here asks Sonarr anything or reads a library file, so both pages draw with Sonarr down and
the splitter's container stopped. Whether the splitter is on is config.yml's to say; what it is
doing within that is its file's; and the file's age decides whether anybody is there to do it,
by the rule Docker's health check uses (split/daemon.py's QUIET).

Every value a page gets has been through split/state.py's readers, and the one path this builds,
a picture's, is made from two ints and a word from state.PICTURES, and only for a picture
`.split.json` lists for that file and that join.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from ..config import SplitRule
from ..split import daemon, rules, state

# the Series table's order: what needs someone first
SERIES_ORDER = ("needs attention", "to approve", "splitting", "approved", "measuring",
                "not measured", "done", "nothing to split")
# (word, class, mark) for each state's pill. Every one reuses a mark the app already draws
PILLS = {
    "needs attention": ("needs attention", "pill-failed", "x"),
    "to approve": ("to approve", "", "help"),
    "splitting": ("splitting", "pill-new", "play"),
    "approved": ("approved", "", "clock"),
    "measuring": ("measuring", "pill-new", "play"),
    "not measured": ("not measured", "", "minus"),
    "done": ("done", "pill-grabbed", "check"),
    "nothing to split": ("nothing to split", "", "minus"),
}
RESULT_PILLS = {"split": ("split", "pill-grabbed", "check"), "put back": ("put back", "", "arrow"),
                "stopped": ("stopped", "pill-failed", "x")}
STEP_MARKS = {"done": "check", "now": "play", "to come": "clock"}
HISTORY_PAGE = 50
PROPOSAL_PAGE = 25
STOPPED_BANNERS = 3


def status(cfg, data: dict, now: dt.datetime) -> str:
    if data["updated"] is None:
        return "never"
    if daemon.quiet(data, now):
        return "quiet"
    if not cfg.split.enabled:
        return "off"
    return data["state"] or "idle"


def _pages(count: int, size: int, asked) -> tuple[int, int]:
    """(page, pages): a page past the end is the last one, as Manage shows' pagination does."""
    pages = max(1, -(-count // size))
    try:
        page = int(asked)
    except (TypeError, ValueError):
        page = 1
    return min(max(page, 1), pages), pages


def _time(seconds: float | None) -> str:
    return "—" if seconds is None else rules.clock(seconds)


def _cut_row(cut: dict) -> dict:
    said = {"clean": "clean", "lead": f"opens with {cut['opens']:.1f} s of the episode before",
            "stretch": f"opens with {cut['opens']:.1f} s of the gap",
            "smart": f"first {cut['opens']:.1f} s re-encoded to a keyframe"}[cut["kind"]]
    return {**cut, "at": _time(cut["start"]), "said": said,
            "black_said": (f"{_time(cut['black'][0])}, {cut['black'][1] - cut['black'][0]:.2f} s"
                           if cut["black"] else "no black")}


def _risk(f: dict) -> tuple:
    """Proposed files, the ones that want a look first: any piece opening with a lead or a
    stretch, or re-encoded, then the furthest from where the rule aimed, then the clean ones."""
    kinds = {c["kind"] for c in f["cuts"]}
    return (0 if kinds & {"lead", "stretch", "smart"} else 1,
            -max((c["off"] for c in f["cuts"]), default=0),
            f["ident"])


def _counts(entry: dict) -> dict:
    files = entry["files"]
    proposed = [f for f in files if f["proposed"]]
    offered = [f for f in proposed if not f["left_out"]]
    return {"files": len(files), "proposed": len(proposed),
            "left_out": sum(1 for f in proposed if f["left_out"]),
            "not_proposed": sum(1 for f in files if not f["proposed"] and f["fit"] != "short"),
            "mapping": sum(1 for f in files if f["fit"] == "short"),
            "offered": len(offered),
            "episodes": sum(len(f["episodes"]) for f in offered),
            "approved": len(entry["approved_files"])}


SHOWS = ("waiting", "all")


def waiting(entry: dict) -> bool:
    """Whether a series wants somebody: a proposed file that is not approved, left out or done,
    or one that stopped part way. Once every file is approved the splitter has it, and Now and
    the history say how it goes."""
    return (entry["state"] == "needs attention"
            or any(f["proposed"] and not f["left_out"] and not f["done"]
                   and f["file_id"] not in entry["approved_files"] for f in entry["files"]))


def page(cfg, now: dt.datetime, history_page=1, show=None) -> dict:
    data = state.read(cfg.split_file)
    history = state.read_history(state.history_path(cfg.split_file))
    said = status(cfg, data, now)
    titles = {sid: e["title"] for sid, e in data["series"].items()}
    split_ids = {h["file_id"] for h in history if h["result"] == "split"}
    series = []
    for sid, entry in data["series"].items():
        counts = _counts(entry)
        split = sum(1 for h in history if h["result"] == "split" and h["series_id"] == sid)
        series.append({"id": sid, "title": entry["title"], "tvdb": entry["tvdb"],
                       "rule": entry["rule"], "state": entry["state"], "pill": PILLS[entry["state"]],
                       "split": split, "of": split + counts["offered"],
                       "waiting": waiting(entry), **counts})
    show = show if show in SHOWS else "waiting"
    series.sort(key=lambda s: (SERIES_ORDER.index(s["state"]), s["title"].lower()))
    mapping = [{"series_id": sid, "series": e["title"], **f}
               for sid, e in data["series"].items() for f in e["files"] if f["fit"] == "short"]
    files_now = sum(s["files"] for s in series)
    p, pages = _pages(len(history), HISTORY_PAGE, history_page)
    flight = data["flight"]
    return {
        "status": said,
        "spec": cfg.split,
        "lead": cfg.split.lead_seconds,
        "progress": data["progress"],
        "measured": data["measured"], "to_measure": data["to_measure"],
        "updated": data["updated"],
        "library": {"files": files_now + len(split_ids), "series": len(series),
                    "split": len(split_ids), "mapping": len(mapping),
                    "to_go": sum(s["offered"] for s in series)},
        "flight": None if flight is None else {
            **flight, "series": titles.get(flight["series_id"], ""),
            "steps": [{**s, "mark": STEP_MARKS[s["state"]]} for s in flight["steps"]]},
        "next": [s for s in series if s["approved"] and (flight is None or s["id"] != flight["series_id"])],
        "stopped": [{**r, "series": titles.get(r["series_id"], "")} for r in data["stopped"]],
        "banners": STOPPED_BANNERS,
        "series": [s for s in series if s["waiting"]] if show == "waiting" else series,
        "show": show, "series_count": len(series),
        "mapping": mapping,
        "history": [{**h, "pill": RESULT_PILLS[h["result"]]}
                    for h in history[(p - 1) * HISTORY_PAGE:p * HISTORY_PAGE]],
        "history_page": p, "history_pages": pages, "history_count": len(history),
        "log": data["log"],
    }


def rule_of(cfg, tvdb) -> SplitRule:
    return cfg.split.series.get(tvdb) or SplitRule()


def series_page(cfg, series_id: int, now: dt.datetime, files_page=1) -> dict | None:
    data = state.read(cfg.split_file)
    entry = data["series"].get(series_id)
    if entry is None:
        return None
    history = [h for h in state.read_history(state.history_path(cfg.split_file))
               if h["series_id"] == series_id]
    # a file left out is in the Ignored list and not in the Proposal, so it is ticked in one
    # place only
    proposed = sorted((f for f in entry["files"] if f["proposed"] and not f["left_out"]), key=_risk)
    ignored = sorted((f for f in entry["files"] if f["left_out"] and f["fit"] != "short"),
                     key=lambda f: f["ident"])
    p, pages = _pages(len(proposed), PROPOSAL_PAGE, files_page)
    rule = rule_of(cfg, entry["tvdb"])
    flying = data["flight"]["file_id"] if data["flight"] and data["flight"]["series_id"] == series_id else None
    return {
        "id": series_id,
        "status": status(cfg, data, now),
        "entry": entry,
        "pill": PILLS[entry["state"]],
        "counts": _counts(entry),
        "rule": rule,
        "rules": ("middle", "two_cuts", "fixed"),
        "stretches": ("first", "second", "dropped"),
        "proposed": [{**f, "cut_rows": [_cut_row(c) for c in f["cuts"]],
                      "lengths": [_time(b - a) for a, b in f["pieces"]],
                      "length_said": _time(f["length"]),
                      "spans": [f"{_time(a)} to {_time(b)}" for a, b in f["pieces"]],
                      "approved": f["file_id"] in entry["approved_files"],
                      "splitting": f["file_id"] == flying}
                     for f in proposed[(p - 1) * PROPOSAL_PAGE:p * PROPOSAL_PAGE]],
        "files_page": p, "files_pages": pages, "proposed_count": len(proposed),
        "ignored": ignored,
        "not_proposed": [f for f in entry["files"]
                         if not f["proposed"] and not f["left_out"] and f["fit"] != "short"],
        "mapping": [f for f in entry["files"] if f["fit"] == "short"],
        "stopped": [r for r in data["stopped"] if r["series_id"] == series_id],
        "flight": data["flight"] if data["flight"] and data["flight"]["series_id"] == series_id else None,
        "history": [{**h, "pill": RESULT_PILLS[h["result"]]} for h in history[:HISTORY_PAGE]],
        "updated": data["updated"],
    }


def picture(cfg, file_id: int, k: int, which: str) -> Path | None:
    """The picture's path, or None unless `.split.json` lists it: that file, that join, that word."""
    if which not in state.PICTURES:
        return None
    data = state.read(cfg.split_file)
    for entry in data["series"].values():
        for f in entry["files"]:
            if f["file_id"] != file_id:
                continue
            for cut in f["cuts"]:
                if cut["k"] == k and which in cut["pictures"]:
                    path = state.pictures_dir(cfg.split_file) / state.picture_name(file_id, k, which)
                    return path if path.is_file() else None
    return None


def stopped_file(cfg, file_id: int) -> dict | None:
    return next((r for r in state.read(cfg.split_file)["stopped"] if r["file_id"] == file_id), None)


def as_values(rule: SplitRule) -> dict:
    """A SplitRule as the values a form saves."""
    return {"rule": rule.rule, "at": rule.at, "gap_min": rule.gap_min, "gap_max": rule.gap_max,
            "min_black": rule.min_black, "needs_silence": rule.needs_silence,
            "stretch": rule.stretch, "leave_out": list(rule.leave_out)}


def rule_values(values: dict) -> dict:
    """Only what differs from a series with no entry: a key that says what its absence says is
    a line in config.yml somebody has to read past. A rule left at middle with nothing left out
    is no entry at all, and update_split_series removes it."""
    default = as_values(SplitRule())
    return {k: v for k, v in values.items() if v is not None and v != default.get(k)}
