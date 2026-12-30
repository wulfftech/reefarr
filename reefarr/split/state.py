"""The splitter's three state files: its own, its history, and the page's asks.

`.split.json` is written by the splitter's process alone and read by the Episode splitter page,
and by the process itself when it starts. It holds the heartbeat, what the process is doing, each
series' proposal and state, the file in flight and its steps, the files that stopped, and a short
log. `.split-history.json` holds every file the process has finished (split, put back or stopped),
newest first, and is written only when one finishes, so the heartbeat's rewrite every minute never
carries it. `.split-asks.json` is the page's inbox to the process: propose a series again, approve
a series' proposal by its digest or one file's by that file's own, withdraw an approval, put a
stopped file back, carry on after one.

All three are read the way every state file here is (docs/state-files.md): a value of the wrong
shape is no value, a row with something wrong in what makes it a row is left out and its
neighbours kept, and nothing raises or rewrites the file. The asks are written by an
unauthenticated page, so an ask that isn't what the page writes is not acted on: a series that
isn't an id, a digest that isn't 64 hex digits.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import threading
from pathlib import Path

from .. import statefile
from ..config import SPLIT_RULES

log = logging.getLogger(__name__)
# held over each read-change-write of the asks: two presses at once are two of the web UI's threads
_asks_lock = threading.RLock()

STATES = ("off", "idle", "measuring", "splitting")
SERIES_STATES = ("not measured", "measuring", "to approve", "approved", "splitting", "done",
                 "needs attention", "nothing to split")
STEPS = ("check", "hold", "cut", "name", "preview", "import", "confirm", "clean up")
STEP_STATES = ("done", "now", "to come")
CUT_KINDS = ("clean", "lead", "stretch", "smart")
FITS = ("fits", "short", "no length")
RESULTS = ("split", "put back", "stopped")
PICTURES = ("before", "after", "opens")
RESTARTED = "the container restarted part way through this file"
ASK_KINDS = ("propose", "approve", "approve_files", "withdraw", "put_back", "carry_on")

LOG_KEPT = 50
# how a line say_left_out wrote begins, before its reason
_LEFT_OUT = re.compile(r"\A\d+ files left out: | file \d+: ")
STOPPED_KEPT = 200
HISTORY_KEPT = 5000
# far past any real library: a series of 2000 multi-episode files, 2000 such series
FILES_KEPT = 2000
SERIES_KEPT = 2000
MAX_ASKS = 50
# one approval ask a file: a page's worth of ticks is a few dozen, and the route takes at most this
# many at a time, so a request never asks for more than the file keeps
MAX_FILE_ASKS = 500
ASK_CAPS = {"approve_files": MAX_FILE_ASKS}
# a key of "<series>:<file>:<digest>" and its stamp come to about 130 bytes, MAX_FILE_ASKS of them
MAX_ASKS_BYTES = 128 * 1024
_TIME_MAX = 10 ** 6
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")
# 5x18, 5x18-19, 1x26-2x01, or a held file's stories in the order they run: 1x36+1x35
_IDENT = re.compile(r"\A\d{1,4}x\d{2,4}(?:-(?:\d{1,4}x)?\d{2,4}|(?:\+\d{1,4}x\d{2,4}){1,30})?\Z")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).isoformat()


def history_path(split_file: str | Path) -> Path:
    split_file = Path(split_file)
    return split_file.with_name(split_file.stem + "-history" + split_file.suffix)


def asks_path(split_file: str | Path) -> Path:
    split_file = Path(split_file)
    return split_file.with_name(split_file.stem + "-asks" + split_file.suffix)


def pictures_dir(split_file: str | Path) -> Path:
    """`.split.d/`, where the process writes each cut's pictures."""
    split_file = Path(split_file)
    return split_file.with_name(split_file.stem + ".d")


def picture_name(file_id: int, k: int, which: str) -> str:
    """The only names the pictures have, built from two ints and a word from PICTURES."""
    return f"{int(file_id)}-{int(k)}-{which}.jpg"


# ── one field at a time ──────────────────────────────────────────────────────


def _id(value) -> int | None:
    return statefile.whole(value, 1, statefile.ID_MAX)


def _time(value) -> float | None:
    got = statefile.number(value, 0, _TIME_MAX)
    return None if got is None else float(got)


def _span(value) -> list | None:
    if not isinstance(value, list) or len(value) != 2:
        return None
    a, b = _time(value[0]), _time(value[1])
    return None if a is None or b is None or a > b else [a, b]


def _ident(value) -> str | None:
    """5x18 or 5x18-19 or 1x26-2x01: the page prints it, so nothing but that shape."""
    return value if isinstance(value, str) and _IDENT.match(value) else None


def _one_of(value, allowed: tuple) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _text(value, limit: int = statefile.REASON_CHARS) -> str:
    return statefile.text(value, limit) or ""


def _rows(raw, read, limit: int) -> list:
    if not isinstance(raw, list):
        return []
    return [row for row in (read(item) for item in raw[:limit]) if row is not None]


def _cut(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"k": statefile.whole(raw.get("k"), 1, 10_000), "end": _time(raw.get("end")),
           "start": _time(raw.get("start")), "kind": _one_of(raw.get("kind"), CUT_KINDS),
           "opens": _time(raw.get("opens")), "off": _time(raw.get("off"))}
    if None in got.values():
        return None
    for key in ("black", "stretch"):
        got[key] = _span(raw.get(key))
    pictures = raw.get("pictures")
    got["pictures"] = [p for p in PICTURES if isinstance(pictures, list) and p in pictures]
    return got


def _episode(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"id": _id(raw.get("id")), "ident": _ident(raw.get("ident"))}
    if None in got.values():
        return None
    got["title"] = _text(raw.get("title"), 200)
    return got


def _replaced(raw) -> dict | None:
    """A file a held file's piece would take the place of."""
    if not isinstance(raw, dict):
        return None
    got = {"id": _id(raw.get("id")), "ident": _ident(raw.get("ident")),
           "file_id": _id(raw.get("file_id"))}
    return None if None in got.values() else {**got, "file": _text(raw.get("file"), 300)}


def _file(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"file_id": _id(raw.get("file_id")), "ident": _ident(raw.get("ident")),
           "fit": _one_of(raw.get("fit"), FITS)}
    episodes = _rows(raw.get("episodes"), _episode, 100)
    if None in got.values() or len(episodes) < 2:
        return None
    reason = statefile.text(raw.get("reason"), statefile.REASON_CHARS)
    cuts = _rows(raw.get("cuts"), _cut, 100)
    pieces = _rows(raw.get("pieces"), _span, 101)
    proposed = raw.get("proposed") is True and reason is None
    if proposed and (len(cuts) != len(episodes) - 1 or len(pieces) != len(episodes)):
        # a proposal whose cuts don't add up to its episodes is no proposal
        proposed, reason = False, "the stored proposal is incomplete"
    digest = raw.get("digest")
    got.update(episodes=episodes, length=_time(raw.get("length")),
               size=statefile.whole(raw.get("size"), 1), proposed=proposed,
               # this file's own digest, what an approval of it is held to: only a proposed file has one
               digest=digest if proposed and isinstance(digest, str) and _HEX64.match(digest) else None,
               reason=None if proposed else (reason or ""),
               left_out=raw.get("left_out") is True, done=raw.get("done") is True,
               # verification's finding, not Sonarr's mapping (held.py), and what it would replace
               held=raw.get("held") is True, blocked=raw.get("blocked") is True,
               replaces=_rows(raw.get("replaces"), _replaced, 100),
               cuts=cuts if proposed else [], pieces=pieces if proposed else [])
    return got


def _series(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    state = _one_of(raw.get("state"), SERIES_STATES)
    if state is None:
        return None
    digest = raw.get("digest")
    approved = raw.get("approved")
    # what an approval covers, file by file: each file's own digest when it was approved. The
    # series' digest changes as soon as its first file is split (that file leaves it), so the
    # approval is carried out file by file, each only while its cuts are what was approved
    files = raw.get("approved_files")
    approved_files = {int(k): v for k, v in list(files.items())[:FILES_KEPT]
                      if statefile.id_key(k) and isinstance(v, str) and _HEX64.match(v)
                      } if isinstance(files, dict) else {}
    return {"title": _text(raw.get("title"), 200), "tvdb": _id(raw.get("tvdb")),
            "rule": _one_of(raw.get("rule"), SPLIT_RULES) or "middle", "state": state,
            "digest": digest if isinstance(digest, str) and _HEX64.match(digest) else None,
            "approved": approved if isinstance(approved, str) and _HEX64.match(approved) else None,
            "approved_at": statefile.stamp(raw.get("approved_at"), aware=True),
            "approved_files": approved_files,
            "files": _rows(raw.get("files"), _file, FILES_KEPT)}


def _step(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"name": _one_of(raw.get("name"), STEPS), "state": _one_of(raw.get("state"), STEP_STATES)}
    if None in got.values():
        return None
    got["detail"] = _text(raw.get("detail"))
    return got


def _flight(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"series_id": _id(raw.get("series_id")), "file_id": _id(raw.get("file_id")),
           "ident": _ident(raw.get("ident")),
           "started": statefile.stamp(raw.get("started"), aware=True)}
    if None in got.values():
        return None
    got["steps"] = _rows(raw.get("steps"), _step, len(STEPS))
    # what a stopped row needs to put the file back, should the process go while it is in flight
    got["episode_ids"] = _episode_ids(raw.get("episode_ids"))
    return got


def _episode_ids(raw) -> list:
    """Every episode the original was on (one, for a held file): what putting it back imports it
    for. A list with anything wrong in it is no list, and put back refuses for want of one."""
    return (raw if isinstance(raw, list) and 1 <= len(raw) <= 100
            and all(_id(i) is not None for i in raw) else [])


def step_at(flight: dict) -> str:
    """The step a file in flight is at: the one going, else the last one done."""
    at = [s["name"] for s in flight["steps"] if s["state"] != "to come"]
    return at[-1] if at else "check"


def import_sent(flight: dict) -> bool:
    """Whether the file in flight may have had its import sent. The import step is written to the
    file before the call is made (flow._import), so only a file that says it hasn't begun, as well
    as the two steps after it, is one Sonarr was never asked to change."""
    said = {s["name"]: s["state"] for s in flight["steps"]}
    return any(said.get(step) != "to come" for step in ("import", "confirm", "clean up"))


def _stopped(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"series_id": _id(raw.get("series_id")), "file_id": _id(raw.get("file_id")),
           "ident": _ident(raw.get("ident")), "at": statefile.stamp(raw.get("at"), aware=True)}
    if None in got.values():
        return None
    without = raw.get("without")
    got.update(step=_one_of(raw.get("step"), STEPS) or "check", why=_text(raw.get("why")),
               without=[w for w in without[:100] if _ident(w)] if isinstance(without, list) else [],
               episode_ids=_episode_ids(raw.get("episode_ids")),
               held=statefile.text(raw.get("held"), 500),
               recycled=statefile.text(raw.get("recycled"), 500),
               empties=statefile.stamp(raw.get("empties"), aware=True),
               put_back=raw.get("put_back") is True)
    return got


def _line(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    at = statefile.stamp(raw.get("at"), aware=True)
    line = statefile.text(raw.get("line"), statefile.REASON_CHARS)
    return None if at is None or not line else {"at": at, "line": line}


def _series_map(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, value in list(raw.items())[:SERIES_KEPT]:
        if statefile.id_key(key) and (series := _series(value)) is not None:
            out[int(key)] = series
    return out


def read(path: str | Path) -> dict:
    """`.split.json` as last written, a field at a time. Never raises, never rewrites the file.
    Every stamp must say its zone, because the page subtracts each from an aware now."""
    raw = statefile.load(path)
    raw = raw if isinstance(raw, dict) else {}
    return {"updated": statefile.stamp(raw.get("updated"), aware=True),
            "state": _one_of(raw.get("state"), STATES),
            "progress": _text(raw.get("progress")),
            "measured": statefile.whole(raw.get("measured")),
            "to_measure": statefile.whole(raw.get("to_measure")),
            "series": _series_map(raw.get("series")),
            "flight": _flight(raw.get("flight")),
            "stopped": _rows(raw.get("stopped"), _stopped, STOPPED_KEPT),
            "log": _rows(raw.get("log"), _line, LOG_KEPT)}


class Store:
    """The process's side of `.split.json`: what it says, written as it happens."""

    def __init__(self, path: str | Path, clock=_now):
        self.path = Path(path)
        self.clock = clock
        self.data = read(path)
        # a file in flight when the process went (a restart, a deploy) whose import was never
        # sent: nothing in Sonarr changed, and the flow ends it as any failure before the import
        # (flow.pick_up) at the first turn
        self.cut_short: dict | None = None
        if self.data["flight"] is not None:
            flight = self.data["flight"]
            if import_sent(flight):
                # that file is where it stopped, said, so the page doesn't go on showing a step
                # nothing is doing
                self.stop(flight["series_id"], flight["file_id"], flight["ident"], step_at(flight),
                          RESTARTED, [], None, None, None, save=False,
                          episode_ids=flight["episode_ids"])
            else:
                self.cut_short = flight
            self.data["flight"] = None
        self.data["state"] = None

    def save(self) -> bool:
        """Whether it was written."""
        self.data["updated"] = iso(self.clock())
        body = self.body()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            statefile.replace(self.path, json.dumps(body, ensure_ascii=False).encode("utf-8"))
        except OSError as exc:
            log.warning("could not write %s: %s", self.path.name, exc)
            return False
        return True

    def say(self, line: str) -> None:
        """A line of the log."""
        log.info("%s", line)
        self.data["log"] = ([{"at": iso(self.clock()), "line": line[:statefile.REASON_CHARS]}]
                            + self.data["log"])[:LOG_KEPT]
        self.save()

    def say_left_out(self, files: int, title: str, file_id: int, reason: str, why: str) -> None:
        """The one line for `files` files left out for `why`, in place of the one there was: the
        first of them by its `title`, `file_id` and whole `reason` where it is the only one. A
        line about what became of a file, which can end with the same words, stays."""
        self.data["log"] = [e for e in self.data["log"]
                            if not (str(e.get("line", "")).endswith(why)
                                    and _LEFT_OUT.search(str(e["line"])))]
        self.say(f"{files} files left out: {why}" if files > 1 else f"{title} file {file_id}: {reason}")

    def state(self, state: str, progress: str = "", measured: int | None = None,
              to_measure: int | None = None) -> None:
        self.data.update(state=state, progress=progress[:statefile.REASON_CHARS],
                         measured=measured, to_measure=to_measure)
        self.save()

    def series(self, series_id: int, entry: dict) -> None:
        self.data["series"][series_id] = entry
        self.save()

    def body(self) -> dict:
        """What save() writes: JSON's keys are text, so each series' and approved file's id is
        written as str() spells it, which is what the reader takes."""
        series = {str(sid): {**entry, "approved_files": {str(k): v for k, v in
                                                         entry.get("approved_files", {}).items()}}
                  for sid, entry in self.data["series"].items()}
        return {**self.data, "series": series}

    def flight(self, series_id: int, file_id: int, ident: str, episode_ids=()) -> None:
        self.data["flight"] = {"series_id": series_id, "file_id": file_id, "ident": ident,
                               "started": iso(self.clock()), "episode_ids": list(episode_ids),
                               "steps": [{"name": s, "state": "to come", "detail": ""}
                                         for s in STEPS]}
        self.save()

    def step(self, name: str, state: str, detail: str = "") -> bool:
        """Whether the step is on disk, which a restart goes by."""
        flight = self.data["flight"]
        if flight is None:
            return False
        for s in flight["steps"]:
            if s["name"] == name:
                s.update(state=state, detail=detail[:statefile.REASON_CHARS])
        return self.save()

    def landed(self) -> None:
        self.data["flight"] = None
        self.save()

    def stop(self, series_id, file_id, ident, step, why, without, held, recycled, empties,
             save: bool = True, episode_ids=()) -> None:
        row = {"series_id": series_id, "file_id": file_id, "ident": ident, "at": iso(self.clock()),
               "step": step, "why": why[:statefile.REASON_CHARS], "without": list(without),
               "held": held, "recycled": recycled, "empties": empties, "put_back": False,
               "episode_ids": list(episode_ids)}
        rows = [r for r in self.data["stopped"] if r["file_id"] != file_id]
        self.data["stopped"] = ([row] + rows)[:STOPPED_KEPT]
        if save:
            self.save()

    def unstop(self, file_id: int) -> None:
        self.data["stopped"] = [r for r in self.data["stopped"] if r["file_id"] != file_id]
        self.save()


# ── the history ──────────────────────────────────────────────────────────────


def _piece(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"ident": _ident(raw.get("ident")), "length": _time(raw.get("length"))}
    if None in got.values():
        return None
    got["score"] = statefile.whole(raw.get("score"), -10 ** 6, 10 ** 6)
    return got


def _finished(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"at": statefile.stamp(raw.get("at"), aware=True), "series_id": _id(raw.get("series_id")),
           "file_id": _id(raw.get("file_id")), "ident": _ident(raw.get("ident")),
           "result": _one_of(raw.get("result"), RESULTS)}
    if None in got.values():
        return None
    got.update(series=_text(raw.get("series"), 200), pieces=_rows(raw.get("pieces"), _piece, 100),
               score=statefile.whole(raw.get("score"), -10 ** 6, 10 ** 6),
               took=_time(raw.get("took")), why=_text(raw.get("why")))
    return got


def read_history(path: str | Path) -> list:
    """`.split-history.json`: every file the process has finished, newest first."""
    raw = statefile.load(path)
    return _rows(raw.get("files") if isinstance(raw, dict) else None, _finished, HISTORY_KEPT)


def record(path: str | Path, entry: dict) -> None:
    """One finished file, added to the front of the history. The process is its only writer and
    writes it once per file, so the read before the write can't lose another's."""
    rows = [entry] + read_history(path)
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps({"files": rows[:HISTORY_KEPT]},
                                           ensure_ascii=False).encode("utf-8"))
    except OSError as exc:
        log.warning("could not write %s: %s", Path(path).name, exc)


# ── the page's asks ──────────────────────────────────────────────────────────


def ask_ok(kind: str, key) -> bool:
    """Whether `key` is the shape an ask of `kind` takes: a series id for propose and withdraw,
    a file id for put_back and carry_on, "<series id>:<64 hex digest>" for approve and
    "<series id>:<file id>:<64 hex digest>" for approve_files. Public, so the page refuses exactly
    what ask() would."""
    if not isinstance(key, str) or kind not in ASK_KINDS:
        return False
    if kind == "approve_files":
        series, _, rest = key.partition(":")
        file_id, _, digest = rest.partition(":")
        return statefile.id_key(series) and statefile.id_key(file_id) and bool(_HEX64.match(digest))
    if kind == "approve":
        series, _, digest = key.partition(":")
        return statefile.id_key(series) and bool(_HEX64.match(digest))
    return statefile.id_key(key)


def _load_asks(path: str | Path) -> dict:
    """Each kind's asks, filtered to keys of its own shape, with when each was made. A file past
    MAX_ASKS_BYTES is no asks at all, whole: an unauthenticated page writes it, and the process
    reads it every few seconds, so it is never read past that."""
    blank = {kind: {} for kind in ASK_KINDS}
    try:
        data = statefile.read_regular(path, MAX_ASKS_BYTES)
        if len(data) > MAX_ASKS_BYTES:
            return blank
        raw = statefile.parse(data.decode("utf-8"), exact=True)
    except Exception:
        return blank
    if not isinstance(raw, dict):
        return blank
    for kind in ASK_KINDS:
        part = raw.get(kind)
        if isinstance(part, dict):
            blank[kind] = {k: stamp for k, v in list(part.items())[:ASK_CAPS.get(kind, MAX_ASKS)]
                           if ask_ok(kind, k) and (stamp := statefile.stamp(v, aware=True))}
    return blank


def _store_asks(path: str | Path, data: dict) -> bool:
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(data).encode("utf-8"))
    except OSError as exc:
        log.warning("could not write the splitter's asks: %s", exc)
        return False
    return True


def ask_many(path: str | Path, kind: str, keys, now: dt.datetime | None = None) -> bool:
    """The page's half, for several keys of one kind in one write. Every key is checked before
    anything is read or written, so one refused leaves the file as it was. Whether it was
    written, for the page to say so."""
    keys = list(keys)
    if not keys or not all(ask_ok(kind, key) for key in keys):
        return False
    keys = list(dict.fromkeys(keys))
    with _asks_lock:
        data = _load_asks(path)
        part = data[kind]
        stamp = iso(now or _now())
        for key in keys:
            part.pop(key, None)
            part[key] = stamp
        while len(part) > ASK_CAPS.get(kind, MAX_ASKS):
            del part[next(iter(part))]
        return _store_asks(path, data)


def ask(path: str | Path, kind: str, key: str, now: dt.datetime | None = None) -> bool:
    """The page's half. The key is checked before anything is read or written, so a refused one
    leaves the file as it was. Whether it was written, for the page to say so."""
    return ask_many(path, kind, [key], now)


def take_asks(path: str | Path) -> dict:
    """The process's half: claim every ask and clear exactly those, re-reading first so an ask
    the page wrote in between survives. Nothing is claimed that couldn't be cleared."""
    with _asks_lock:
        claimed = _load_asks(path)
        if not any(claimed.values()):
            return {kind: [] for kind in ASK_KINDS}
        fresh = _load_asks(path)
        remaining = {kind: {k: v for k, v in fresh[kind].items() if k not in claimed[kind]}
                     for kind in ASK_KINDS}
        if not _store_asks(path, remaining):
            return {kind: [] for kind in ASK_KINDS}
    return {kind: list(claimed[kind]) for kind in ASK_KINDS}


def pending_asks(path: str | Path) -> dict:
    """The page's read: what's waiting, claiming nothing."""
    return {kind: list(part) for kind, part in _load_asks(path).items()}
