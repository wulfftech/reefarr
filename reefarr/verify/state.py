"""Episode verification's state files: its own, its asks, its cache, and each series' results.

- `.verify.json` is written by the verify process alone and read by the Episode verification page.
  It holds the heartbeat, what the process is doing, the series Sonarr has (for the page's
  picker), the check in hand and the ones waiting, each checked series' counts, and a short log.
  The process rewrites it every turn, so it stays small: each series' results are a file of their
  own.
- `.verify.d/<series id>.json` is one series' results, season by season, written when a season's
  check finishes. Beside them, `.verify.d/p/` holds the pictures the page shows (names built
  from an episode id and one word of PICTURES), and `.verify.d/text/` each transcript.
- `.verify-asks.json` is the page's inbox to the process: check a series (or one season of
  it), stop a check, reimport files onto the episodes they are (reimport.py), remove a file's
  subtitles through Bazarr (subtitles.py).
- `.verify-cache.json` keeps what each file scored against its season's stills, by Sonarr file id
  and the file's size, so a second check of an unchanged file decodes nothing.
- `.verify.d/prints/<file id>-<size>.json` is one file's print, its keyframes as hashes, kept
  while `verify.same_video` is on so that comparing a season's files again decodes nothing
  (same.py).
- `.verify.d/cards/<file id>-<size>.json` is the text read off a file's frames while
  `verify.title_cards` is on (cards.py), by the second each frame is at, and the engine that read
  it, so a check of an unchanged file reads only the frames it has not.

All of them are read the way every state file here is (docs/state-files.md): a value of the wrong
shape is no value, a row with something wrong in what makes it a row is left out and its
neighbours kept, and nothing raises or rewrites the file. The asks are written by an
unauthenticated page, so an ask that isn't what the page writes is not acted on.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import re
import threading
from pathlib import Path

from .. import statefile
from . import same, stt
from . import verdict as v

log = logging.getLogger(__name__)
# held over each read-change-write of the asks: two presses at once are two of the web UI's threads
_asks_lock = threading.RLock()

STATES = ("off", "idle", "checking", "reimporting")
PHASES = ("starting", "stills", "keyframes", "cards", "subtitles", "speech", "verdict")
KINDS = ("still", "subtitles", "audio")
VERDICTS = (v.MATCHES, v.LOOKS_LIKE, v.CANT_TELL)
PICTURES = ("still", "frame", "xframe", "card")
ASK_KINDS = ("check", "stop", "reimport", "unsub", "dismiss")
# the ways a check looks at an episode, in the order Check Series lists them (config.METHOD_KEYS),
# and the letter each has in a check's ask
METHODS = ("still", "card", "subtitles", "audio", "same")
METHOD_LETTERS = {"still": "s", "card": "c", "subtitles": "t", "audio": "a", "same": "d"}
_LETTER_METHODS = {letter: m for m, letter in METHOD_LETTERS.items()}
# a reimport's steps, in order (reimport.py); the page says which one is running
REIMPORT_STEPS = ("check", "hold", "name", "preview", "import", "confirm", "release", "clean up")
REIMPORT_STATES = ("running", "stopped")

# the log's lines kept, newest first: the page draws them LOG_PAGE at a time (verifypage)
LOG_KEPT = 500
QUEUE_KEPT = 50
LIBRARY_KEPT = 5000
SERIES_KEPT = 5000
SEASONS_KEPT = 200
EPISODES_KEPT = 2000
CACHE_KEPT = 50_000
# the keyframe times a cache entry keeps per still to look around: a hand edit may not make it a list
# of thousands
REFINE_KEPT = 10
MAX_ASKS = 50
MAX_ASKS_BYTES = 64 * 1024
# one reimport ask is up to MAX_MOVES "<file id>:<episode id>[+<episode id>...]" moves, each file
# going onto as many episodes as it is on (at most MAX_TARGETS), so about 8 KB at the most; so few
# may wait that the asks file stays far inside MAX_ASKS_BYTES
MAX_MOVES = 100
MAX_TARGETS = 10
MAX_REIMPORT_ASKS = 5
# stopped reimports kept for the operator besides the last, newest first
STOPPED_KEPT = 50
REPORT_KEPT = 20
DESCRIPTION_CHARS = 2000
FOUND_KEPT = 40
# the other episodes an episode's file is the same video as, kept on its row
SAME_KEPT = 20
# a print of MAX_FRAMES keyframes is about 70 KB
PRINTS_BYTES = 256 * 1024
# a file's frames of text: a survey is a frame every two seconds, each with at most CARD_LINES
# short lines, so a two-hour file is 3,600 frames and about 4 MB. A file whose frames would not
# fit is not cached (a check reads it again), never cut short
CARDS_BYTES = 8 * 1024 * 1024
CARD_FRAMES = 12_000
CARD_LINES = 40
CARD_CHARS = 120
# a z can be anything a hand edit writes; a page draws one to a decimal place
_Z_MAX = 10 ** 6
_TIME_MAX = 10 ** 6
_HEX64 = re.compile(r"\A[0-9a-f]{64}\Z")
_IDENT = re.compile(r"\A\d{1,4}x\d{2,4}\Z")
# one episode, or the several a file is on, joined with a plus: "6x14+6x15"
_IDENTS = re.compile(rf"\A\d{{1,4}}x\d{{2,4}}(?:\+\d{{1,4}}x\d{{2,4}}){{0,{MAX_TARGETS - 1}}}\Z")
_SEASON_ASK = re.compile(r"\A(\d{1,10})(?::(\d{1,4}))?(?:/([a-z]{1,5}))?\Z")
_UNSUB_ASK = re.compile(r"\A(\d{1,10}):(\d{1,10})\Z")
# a stopped reimport, by its series and the second it started (reimport_job)
_DISMISS_ASK = re.compile(r"\A(\d{1,10}):(-?\d{1,12})\Z")
_MOVE = rf"\d{{1,10}}:\d{{1,10}}(?:\+\d{{1,10}}){{0,{MAX_TARGETS - 1}}}"
_REIMPORT_ASK = re.compile(rf"\A(\d{{1,10}}):({_MOVE}(?:,{_MOVE}){{0,{MAX_MOVES - 1}}})\Z")


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso(when: dt.datetime) -> str:
    return when.astimezone(dt.timezone.utc).isoformat()


def asks_path(verify_file: str | Path) -> Path:
    verify_file = Path(verify_file)
    return verify_file.with_name(verify_file.stem + "-asks" + verify_file.suffix)


def cache_path(verify_file: str | Path) -> Path:
    verify_file = Path(verify_file)
    return verify_file.with_name(verify_file.stem + "-cache" + verify_file.suffix)


def results_dir(verify_file: str | Path) -> Path:
    """`.verify.d/`, the folder beside `.verify.json` for each series' results and the rest."""
    verify_file = Path(verify_file)
    return verify_file.with_name(verify_file.stem + ".d")


def results_path(verify_file: str | Path, series_id: int) -> Path:
    return results_dir(verify_file) / f"{int(series_id)}.json"


def pictures_dir(verify_file: str | Path) -> Path:
    return results_dir(verify_file) / "p"


def picture_name(episode_id: int, which: str) -> str:
    """The only names the pictures have: an int and a word from PICTURES."""
    if which not in PICTURES:
        raise ValueError(which)
    return f"{int(episode_id)}-{which}.jpg"


def transcript_path(verify_file: str | Path, file_id: int, size: int) -> Path:
    return results_dir(verify_file) / "text" / f"{int(file_id)}-{int(size)}-{stt.HEARD}.txt"


def prints_path(verify_file: str | Path, file_id: int, size: int) -> Path:
    return results_dir(verify_file) / "prints" / f"{int(file_id)}-{int(size)}.json"


def cards_path(verify_file: str | Path, file_id: int, size: int) -> Path:
    return results_dir(verify_file) / "cards" / f"{int(file_id)}-{int(size)}.json"


def ident(season: int, episode: int) -> str:
    return f"{int(season)}x{int(episode):02d}"


# ── one field at a time ──────────────────────────────────────────────────────


def _id(value) -> int | None:
    return statefile.whole(value, 1, statefile.ID_MAX)


def _season(value) -> int | None:
    return statefile.whole(value, 0, 9999)


def _ident(value) -> str | None:
    return value if isinstance(value, str) and _IDENT.match(value) else None


def _idents(value) -> str | None:
    return value if isinstance(value, str) and _IDENTS.match(value) else None


def _one_of(value, allowed: tuple) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _text(value, limit: int = statefile.REASON_CHARS) -> str:
    return statefile.text(value, limit) or ""


def _z(value) -> float | None:
    got = statefile.number(value, -_Z_MAX, _Z_MAX)
    return None if got is None else float(got)


def _corr(value) -> float | None:
    got = statefile.number(value, -1, 1)
    return None if got is None else float(got)


def _rows(raw, read, limit: int) -> list:
    if not isinstance(raw, list):
        return []
    return [row for row in (read(item) for item in raw[:limit]) if row is not None]


def _line(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    at = statefile.stamp(raw.get("at"), aware=True)
    line = statefile.text(raw.get("line"), statefile.REASON_CHARS)
    return None if at is None or not line else {"at": at, "line": line}


def _asked(raw) -> dict | None:
    """A check asked for or in hand: a series and, for one season of it, the season."""
    if not isinstance(raw, dict):
        return None
    got = {"series_id": _id(raw.get("series_id")),
           "asked": statefile.stamp(raw.get("asked"), aware=True)}
    if None in got.values():
        return None
    season = raw.get("season")
    got["season"] = _season(season)
    if season is not None and got["season"] is None:
        return None
    got["title"] = _text(raw.get("title"), 200)
    # the ways asked for; None for an ask made before a check named them, which takes Settings'
    got["methods"] = methods_of(raw.get("methods"))
    return got


def methods_of(raw) -> list | None:
    """A list of METHODS, each once, in METHODS' order, or None where `raw` is not one."""
    if not isinstance(raw, list) or not raw or len(raw) > len(METHODS):
        return None
    if any(m not in METHODS for m in raw) or len(set(raw)) != len(raw):
        return None
    return [m for m in METHODS if m in raw]


def _check(raw) -> dict | None:
    got = _asked(raw)
    if got is None:
        return None
    got.update(phase=_one_of(raw.get("phase"), PHASES) or "starting",
               started=statefile.stamp(raw.get("started"), aware=True),
               at_season=_season(raw.get("at_season")),
               done=statefile.whole(raw.get("done"), 0, 10 ** 6) or 0,
               of=statefile.whole(raw.get("of"), 0, 10 ** 6) or 0)
    return got


def _library(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    sid = _id(raw.get("id"))
    if sid is None:
        return None
    seasons = raw.get("seasons")
    # its TVDB id, for the page's links to Plex; None in a listing written before it was kept
    files = raw.get("files")
    # {season: its files}, for Check Series' estimate; {} in a listing written before it was kept
    counted = {}
    if isinstance(files, dict):
        for key, n in list(files.items())[:SEASONS_KEPT]:
            if (key == "0" or statefile.id_key(key)) and int(key) <= 9999:
                got = statefile.whole(n, 0, 10 ** 5)
                if got is not None:
                    counted[int(key)] = got
    return {"id": sid, "title": _text(raw.get("title"), 200), "tvdb": _id(raw.get("tvdb")),
            "seasons": sorted({s for s in seasons[:SEASONS_KEPT] if _season(s) is not None})
            if isinstance(seasons, list) else [], "files": counted}


def _counts(raw) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {k: statefile.whole(raw.get(k), 0, 10 ** 6) or 0 for k in v.OVERALL}


def _summary(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    checked = statefile.stamp(raw.get("checked"), aware=True)
    if checked is None:
        return None
    seasons = raw.get("seasons")
    return {"title": _text(raw.get("title"), 200), "checked": checked,
            "seasons": sorted({s for s in seasons[:SEASONS_KEPT] if _season(s) is not None})
            if isinstance(seasons, list) else [],
            "counts": _counts(raw.get("counts")),
            "by_subtitles": statefile.whole(raw.get("by_subtitles"), 0, 10 ** 6) or 0,
            "same_video": statefile.whole(raw.get("same_video"), 0, 10 ** 6) or 0,
            # its files on more episodes than they have the length of
            "overlinked": statefile.whole(raw.get("overlinked"), 0, 10 ** 6) or 0,
            # every way its seasons were checked; None for a summary written before they were kept
            "methods": methods_of(raw.get("methods"))}


def _summaries(raw) -> dict:
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, value in list(raw.items())[:SERIES_KEPT]:
        if statefile.id_key(key) and (got := _summary(value)) is not None:
            out[int(key)] = got
    return out


def _move(raw) -> dict | None:
    """One file of a reimport job: the file, the episode (or "6x14+6x15", the episodes) it is on
    and the ones it goes to."""
    if not isinstance(raw, dict):
        return None
    got = {"file_id": _id(raw.get("file_id")), "from": _idents(raw.get("from")),
           "to": _idents(raw.get("to"))}
    return None if None in got.values() else got


def _reimport(raw) -> dict | None:
    """The reimport in hand, or the last one that stopped: what the page says while it runs, and
    after it stops, where each episode's file and the staged copies are."""
    if not isinstance(raw, dict):
        return None
    got = {"series_id": _id(raw.get("series_id")), "state": _one_of(raw.get("state"), REIMPORT_STATES),
           "started": statefile.stamp(raw.get("started"), aware=True)}
    if None in got.values():
        return None
    report = raw.get("report")
    got.update(title=_text(raw.get("title"), 200),
               step=_one_of(raw.get("step"), REIMPORT_STEPS),
               said=_text(raw.get("said")),
               moves=_rows(raw.get("moves"), _move, MAX_MOVES),
               report=[t for t in (_text(r, 300) for r in (report[:REPORT_KEPT]
                                                            if isinstance(report, list) else []))
                       if t])
    return got


def reimport_job(block: dict) -> str:
    """What the page calls a stopped reimport when it is dismissed: "<series id>:<the second it
    started>", which also name the job's folder in staging."""
    return f"{block['series_id']}:{int(dt.datetime.fromisoformat(block['started']).timestamp())}"


def _stopped(raw) -> dict | None:
    got = _reimport(raw)
    return got if got is not None and got["state"] == "stopped" else None


def read(path: str | Path) -> dict:
    """`.verify.json` as last written, a field at a time. Never raises, never rewrites it."""
    raw = statefile.load(path)
    raw = raw if isinstance(raw, dict) else {}
    return {"updated": statefile.stamp(raw.get("updated"), aware=True),
            "state": _one_of(raw.get("state"), STATES),
            "progress": _text(raw.get("progress")),
            "stt": _text(raw.get("stt")),
            "library": _rows(raw.get("library"), _library, LIBRARY_KEPT),
            "library_at": statefile.stamp(raw.get("library_at"), aware=True),
            "check": _check(raw.get("check")),
            "queue": _rows(raw.get("queue"), _asked, QUEUE_KEPT),
            "series": _summaries(raw.get("series")),
            "reimport": _reimport(raw.get("reimport")),
            # the reimports that stopped before that one, until each is dismissed
            "stopped": _rows(raw.get("stopped"), _stopped, STOPPED_KEPT),
            # whether the process can remove subtitles through Bazarr: the page offers it only then
            "bazarr": raw.get("bazarr") is True,
            "rates": _rates(raw.get("rates")),
            "log": _rows(raw.get("log"), _line, LOG_KEPT)}


def _rates(raw) -> dict:
    """{method: [seconds, files]}: the time each way of checking took over the files it looked at,
    for Check Series' estimate. Only METHODS and "base" (what every check does), each two numbers
    that are not negative."""
    out = {}
    if isinstance(raw, dict):
        for key in (*METHODS, "base"):
            pair = raw.get(key)
            if isinstance(pair, list) and len(pair) == 2:
                secs, files = (_count(x) for x in pair)
                if secs is not None and files:
                    out[key] = [secs, files]
    return out


def _count(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if 0 <= value < 10 ** 9 else None


class Store:
    """The process's side of `.verify.json`: what it says, written as it happens."""

    def __init__(self, path: str | Path, clock=_now):
        self.path = Path(path)
        self.clock = clock
        self.data = read(path)
        if self.data["check"] is not None:
            # the process went part way through a check (a restart, a deploy): it starts again
            # at the head of the queue, where the cache makes what was done quick to redo
            check = self.data["check"]
            self.data["queue"] = [{k: check[k] for k in ("series_id", "season", "asked", "title",
                                                         "methods")}
                                  ] + [q for q in self.data["queue"]
                                       if (q["series_id"], q["season"])
                                       != (check["series_id"], check["season"])]
            self.data["check"] = None
        held = self.data["reimport"]
        if held is not None and held["state"] == "running":
            # the process went part way through a reimport: Sonarr may have taken some of it, and
            # the staged copies are still there. Nothing is carried on or undone by itself
            held.update(state="stopped", said="the container restarted part way; check the "
                                              "episodes in Sonarr, and the copies in staging")
        self.data["state"] = None

    def save(self) -> None:
        self.data["updated"] = iso(self.clock())
        body = {**self.data, "series": {str(k): e for k, e in self.data["series"].items()}}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            statefile.replace(self.path, json.dumps(body, ensure_ascii=False).encode("utf-8"))
        except OSError as exc:
            log.warning("could not write %s: %s", self.path.name, exc)

    def say(self, line: str) -> None:
        log.info("%s", line)
        self.data["log"] = ([{"at": iso(self.clock()), "line": line[:statefile.REASON_CHARS]}]
                            + self.data["log"])[:LOG_KEPT]
        self.save()

    def state(self, state: str, progress: str = "") -> None:
        self.data.update(state=state, progress=progress[:statefile.REASON_CHARS])
        self.save()

    def reimport_began(self, **fields) -> None:
        """A new reimport block. One that stopped is kept beside it: an episode may be without its
        file, and its report is where the page says so."""
        held = self.data["reimport"]
        if held is not None and held["state"] == "stopped":
            self.data["stopped"] = [held, *self.data["stopped"]][:STOPPED_KEPT]
        self.data["reimport"] = None
        self.reimport(**fields)

    def dismiss(self, job: str) -> None:
        """Forget one stopped reimport, by reimport_job's name for it. Its copies stay."""
        held = self.data["reimport"]
        if held is not None and held["state"] == "stopped" and reimport_job(held) == job:
            self.data["reimport"] = None
        self.data["stopped"] = [r for r in self.data["stopped"] if reimport_job(r) != job]

    def reimport(self, **fields) -> None:
        """Set fields of the reimport block (it is made by the first call, with everything
        _reimport needs), and write it."""
        self.data["reimport"] = {**(self.data["reimport"] or {}), **fields}
        self.save()

    def reimport_ended(self) -> None:
        self.data["reimport"] = None
        self.save()


# ── one series' results ──────────────────────────────────────────────────────


def _kind(raw) -> dict | None:
    """One kind of evidence's verdict for an episode, as the page draws it."""
    if not isinstance(raw, dict):
        return None
    verdict = _one_of(raw.get("verdict"), VERDICTS)
    if verdict is None:
        return None
    other = _ident(raw.get("other"))
    if verdict == v.LOOKS_LIKE and other is None:
        return None
    return {"verdict": verdict, "other": other if verdict == v.LOOKS_LIKE else None,
            "own": _z(raw.get("own")), "best": _z(raw.get("best")),
            # the still's raw correlations: the file against its own still, against the best
            # rival's, and that rival's still against its own file. None where a result was
            # written before they were kept, or where there is no such file
            "own_raw": _corr(raw.get("own_raw")), "best_raw": _corr(raw.get("best_raw")),
            "home_raw": _corr(raw.get("home_raw")),
            # a rival turned down because its still scores as well on its own file
            "shared": raw.get("shared") is True,
            "sure": raw.get("sure") is True,
            # the best other episode it was weighed against, whatever the verdict; None where a
            # result was written before it was kept, or there was none
            "rival": _ident(raw.get("rival"))}


def _card(raw) -> dict | None:
    """An episode's title-card verdict: the verdict kinds' fields, the text read and where."""
    got = _kind(raw)
    if got is None:
        return None
    text = _text(raw.get("text"), CARD_CHARS)
    at = statefile.number(raw.get("at"), 0, _TIME_MAX)
    return {**got, "text": text, "at": None if at is None else float(at)}


def _span(raw) -> list | None:
    """[first, last] seconds in a file, or None."""
    if not isinstance(raw, list) or len(raw) != 2:
        return None
    got = [statefile.number(t, 0, _TIME_MAX) for t in raw]
    return None if None in got or got[0] > got[1] else [float(t) for t in got]


def _same(raw) -> dict | None:
    """One other episode an episode's file is the same video as: its ident and id, the share of
    pictures that matched in order, and where in this file they ran."""
    if not isinstance(raw, dict):
        return None
    got = {"other": _ident(raw.get("other")), "other_id": _id(raw.get("other_id")),
           "share": statefile.number(raw.get("share"), 0, 1)}
    if None in got.values():
        return None
    got["share"] = float(got["share"])
    got["at"] = _span(raw.get("at"))
    return got


def _roster(raw) -> dict | None:
    """One episode of a season, with a file or without: what the page offers a file to go to."""
    if not isinstance(raw, dict):
        return None
    got = {"episode_id": _id(raw.get("episode_id")), "ident": _ident(raw.get("ident"))}
    if None in got.values():
        return None
    return {**got, "title": _text(raw.get("title"), 200), "runtime": _runtime(raw.get("runtime"))}


def _held(raw) -> dict | None:
    """A story a file holds besides its episode, and where its still was found in the file."""
    got = _roster(raw)
    return None if got is None else {**got, "found_at": _found_at(raw)}


def _stories(raw) -> list:
    """The two stories a file was found to hold, in the order they run (verify/stories.py), or []."""
    got = _rows(raw, _held, 2)
    return got if len({s["episode_id"] for s in got}) == 2 else []


def _found_at(raw: dict) -> float | None:
    at = statefile.number(raw.get("found_at"), 0, _TIME_MAX)
    return None if at is None else float(at)


def _runtime(value) -> int | None:
    """TVDB's run time for an episode, in minutes, or None."""
    return statefile.whole(value, 1, 10 ** 4)


def _seconds(value) -> float | None:
    got = statefile.number(value, 0, _TIME_MAX)
    return None if not got else float(got)


def _overlinked(raw) -> dict | None:
    """How many episodes Sonarr has a file `on`, and how many it `fits` by its length, where that is
    fewer (daemon._overlinked), or None."""
    if not isinstance(raw, dict):
        return None
    on, fits = (statefile.whole(raw.get(k), 1, 10 ** 4) for k in ("on", "fits"))
    return None if on is None or fits is None or fits >= on else {"on": on, "fits": fits}


def _subtitle_file(raw) -> dict | None:
    """The subtitle file a check read beside a video (dialogue.file_mark), whole or None: a
    removal is held to all of it."""
    if not isinstance(raw, dict):
        return None
    name = raw.get("name")
    got = {"name": name if isinstance(name, str) and 0 < len(name) <= 300 else None,
           "size": statefile.whole(raw.get("size"), 0, 2 ** 62),
           "mtime": statefile.whole(raw.get("mtime"), 0, 2 ** 63)}
    return None if None in got.values() else got


def _episode(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"episode_id": _id(raw.get("episode_id")), "ident": _ident(raw.get("ident")),
           "verdict": _one_of(raw.get("verdict"), v.OVERALL)}
    # a row an earlier version marked as reimported is about a file that is no longer there
    if None in got.values() or raw.get("reimported"):
        return None
    other = _ident(raw.get("other"))
    if got["verdict"] in (v.LOOKS_LIKE, v.SUBTITLES_ARE) and other is None:
        return None
    basis = raw.get("basis")
    pictures = raw.get("pictures")
    found = raw.get("found")
    other_id = _id(raw.get("other_id"))
    got.update(
        title=_text(raw.get("title"), 200), file_id=_id(raw.get("file_id")),
        file=_text(raw.get("file"), 300),
        other=other if got["verdict"] in (v.LOOKS_LIKE, v.SUBTITLES_ARE) else None,
        other_id=other_id if got["verdict"] in (v.LOOKS_LIKE, v.SUBTITLES_ARE) else None,
        other_title=_text(raw.get("other_title"), 200),
        basis=[b for b in ("still", "audio", "card", "subtitles")
               if isinstance(basis, list) and b in basis],
        still=_kind(raw.get("still")), subtitles=_kind(raw.get("subtitles")),
        audio=_kind(raw.get("audio")), card=_card(raw.get("card")),
        card_said=_text(raw.get("card_said")), audio_said=_text(raw.get("audio_said")),
        frames_said=_text(raw.get("frames_said")),
        size=statefile.whole(raw.get("size"), 1, 2 ** 62),
        # None once it has been removed, and where the season was checked before it was kept
        subtitle_file=_subtitle_file(raw.get("subtitle_file")),
        # the file's length (Sonarr's mediaInfo) and TVDB's run time for the episode
        seconds=_seconds(raw.get("seconds")), runtime=_runtime(raw.get("runtime")),
        overlinked=_overlinked(raw.get("overlinked")),
        description=_text(raw.get("description"), DESCRIPTION_CHARS),
        found=[w for w in found[:FOUND_KEPT] if isinstance(w, str) and w.isprintable()
               and 0 < len(w) <= 40] if isinstance(found, list) else [],
        pictures=[p for p in PICTURES if isinstance(pictures, list) and p in pictures],
        found_at=_found_at(raw),
        holds=_rows(raw.get("holds"), _held, SAME_KEPT),
        stories=_stories(raw.get("stories")),
        same_video=_rows(raw.get("same_video"), _same, SAME_KEPT))
    return got


def _season_result(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    checked = statefile.stamp(raw.get("checked"), aware=True)
    if checked is None:
        return None
    stt = _one_of(raw.get("stt"), ("used", "off", "failed")) or "off"
    same_video = raw.get("same_video") is True
    cards = _one_of(raw.get("cards"), ("read", "none", "off")) or "off"
    return {"checked": checked, "stt": stt, "same_video": same_video, "cards": cards,
            # the ways it was checked; a season checked before they were kept had stills and
            # subtitle files, and the rest as its switches say
            "methods": methods_of(raw.get("methods")) or methods_of(
                ["still", "subtitles"] + ["card"] * (cards != "off") + ["audio"] * (stt == "used")
                + ["same"] * same_video),
            "roster": _rows(raw.get("roster"), _roster, EPISODES_KEPT),
            "episodes": _rows(raw.get("episodes"), _episode, EPISODES_KEPT)}


def read_results(path: str | Path) -> dict:
    """One series' results file: {title, seasons: {season: {checked, stt, episodes}}}."""
    raw = statefile.load(path)
    raw = raw if isinstance(raw, dict) else {}
    seasons = {}
    part = raw.get("seasons")
    if isinstance(part, dict):
        for key, value in list(part.items())[:SEASONS_KEPT]:
            if (key == "0" or statefile.id_key(key)) and int(key) <= 9999 \
                    and (got := _season_result(value)) is not None:
                seasons[int(key)] = got
    return {"title": _text(raw.get("title"), 200), "seasons": seasons}


def write_results(path: str | Path, results: dict) -> None:
    body = {"title": results["title"],
            "seasons": {str(k): s for k, s in sorted(results["seasons"].items())}}
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(body, ensure_ascii=False).encode("utf-8"))
    except OSError as exc:
        log.warning("could not write %s: %s", Path(path).name, exc)


# ── the cache ────────────────────────────────────────────────────────────────


def stills_key(urls: dict) -> str:
    """What a season's stills were, as one digest: {episode id: address}. A file's scores are
    kept only while the stills they were scored against are the same."""
    text = json.dumps(sorted((int(k), str(u)) for k, u in urls.items()))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _cached(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    got = {"size": statefile.whole(raw.get("size"), 1),
           "stills": raw.get("stills") if isinstance(raw.get("stills"), str)
           and _HEX64.match(raw["stills"]) else None}
    scores = raw.get("scores")
    if None in got.values() or not isinstance(scores, dict):
        return None
    kept = {}
    for key, value in list(scores.items())[:EPISODES_KEPT]:
        if not statefile.id_key(key) or not isinstance(value, list) or len(value) != 2:
            return None
        corr = statefile.number(value[0], -1, 1)
        at = value[1]
        at = None if at is None else statefile.number(at, 0, _TIME_MAX)
        if corr is None or (value[1] is not None and at is None):
            return None
        kept[int(key)] = [float(corr), None if at is None else float(at)]
    got["scores"] = kept
    got.update(_refinement(raw))
    return got


def _refinement(raw: dict) -> dict:
    """The second look at an entry: {near: {episode id: [times]}, refine: version, refined:
    {episode id: [correlation, seconds]}}, whichever of them is whole. The keyframe scores are
    worth a whole decode and the second look is not, so a part with anything wrong in it is
    left out alone (and costs one more look), never the entry."""
    out = {}
    near = raw.get("near")
    if isinstance(near, dict):
        kept = {}
        for key, times in list(near.items())[:EPISODES_KEPT]:
            if (statefile.id_key(key) and isinstance(times, list) and len(times) <= REFINE_KEPT
                    and all(statefile.number(t, 0, _TIME_MAX) is not None for t in times)):
                kept[int(key)] = [float(t) for t in times]
        out["near"] = kept
    # the second look (refine, refined), the whole look (sweep, swept) and the zoomed look (zoom,
    # zoomed) are kept alike
    for mark, part in (("refine", "refined"), ("sweep", "swept"), ("zoom", "zoomed")):
        version, looked = statefile.whole(raw.get(mark), 0), raw.get(part)
        if version is not None and isinstance(looked, dict):
            kept = {}
            for key, value in list(looked.items())[:EPISODES_KEPT]:
                if (statefile.id_key(key) and isinstance(value, list) and len(value) == 2
                        and statefile.number(value[0], -1, 1) is not None
                        and statefile.number(value[1], 0, _TIME_MAX) is not None):
                    kept[int(key)] = [float(value[0]), float(value[1])]
            out[mark], out[part] = version, kept
    return out


def read_cache(path: str | Path) -> dict:
    """{file id: {size, stills, scores, and when held near, refine, refined, sweep, swept, zoom, zoomed}}. An entry with
    anything wrong in its scores is left out: it is a cache, so a bad entry costs one more decode
    and nothing else."""
    raw = statefile.load(path)
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, value in list(raw.items())[:CACHE_KEPT]:
        if statefile.id_key(key) and (got := _cached(value)) is not None:
            out[int(key)] = got
    return out


def write_cache(path: str | Path, entries: dict) -> None:
    body = {str(k): {**e, **{part: {str(ep): v for ep, v in e[part].items()}
                              for part in ("scores", "near", "refined", "swept", "zoomed") if part in e}}
            for k, e in list(entries.items())[-CACHE_KEPT:]}
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(body).encode("utf-8"))
    except OSError as exc:
        log.warning("could not write %s: %s", Path(path).name, exc)


TRANSCRIPT_BYTES = 2 * 1024 * 1024


def read_transcript(path: Path) -> str | None:
    try:
        data = statefile.read_regular(path, TRANSCRIPT_BYTES)
    except OSError:
        return None
    if len(data) > TRANSCRIPT_BYTES:
        return None
    return data.decode("utf-8", "replace")


def write_transcript(path: Path, text: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, text.encode("utf-8"))
    except OSError as exc:
        log.warning("could not keep a transcript: %s", exc)


def _frame_of_text(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    at = statefile.number(raw.get("t"), 0, _TIME_MAX)
    lines = raw.get("lines")
    if at is None or not isinstance(lines, list):
        return None
    kept = []
    for line in lines[:CARD_LINES]:
        if not isinstance(line, list) or len(line) != 4 or not isinstance(line[0], str):
            continue
        conf = statefile.number(line[1], 0, 100)
        x, y = (statefile.number(n, 0, 100_000) for n in line[2:])
        if conf is None or x is None or y is None or not line[0].strip():
            continue
        kept.append([line[0][:CARD_CHARS], float(conf), int(x), int(y)])
    return {"t": float(at), "lines": kept}


def read_cards(path: Path, engine: str) -> list | None:
    """The frames read for one file, [{t, lines: [[text, confidence, x, y]]}], or None: missing,
    too big, not JSON, or read by another engine. A frame with something wrong in it is left
    out; it is a cache, so what is missing costs one more read."""
    try:
        data = statefile.read_regular(path, CARDS_BYTES)
    except OSError:
        return None
    if len(data) > CARDS_BYTES:
        return None
    try:
        raw = statefile.parse(data.decode("utf-8"))
    except Exception:  # noqa: BLE001 - not UTF-8 or not JSON is no frames
        return None
    if not isinstance(raw, dict) or raw.get("engine") != engine             or not isinstance(raw.get("frames"), list):
        return None
    return [f for f in (_frame_of_text(x) for x in raw["frames"][:CARD_FRAMES]) if f is not None]


def write_cards(path: Path, engine: str, frames: list) -> None:
    """Keeps the frames read for one file, but not one whose read `failed`: it is read again."""
    frames = [f for f in frames if not f.get("failed")]
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        body = {"engine": engine, "frames": sorted(frames, key=lambda f: f["t"])}
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        if len(frames) > CARD_FRAMES or len(data) > CARDS_BYTES:
            log.warning("the text read off a file is too big to keep (%d frames)", len(frames))
            return
        statefile.replace(path, data)
    except OSError as exc:
        log.warning("could not keep the text read off a file: %s", exc)


def read_prints(path: Path) -> dict | None:
    """One file's print (same.prints), or None: missing, too big, not JSON, or anything in it
    that isn't what write_prints writes. It is a cache, so None costs one more decode."""
    try:
        data = statefile.read_regular(path, PRINTS_BYTES)
    except OSError:
        return None
    if len(data) > PRINTS_BYTES:
        return None
    try:
        raw = statefile.parse(data.decode("utf-8"))
    except Exception:  # noqa: BLE001 - not UTF-8 or not JSON is no print
        return None
    return same.from_json(raw)


def write_prints(path: Path, printed: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(same.to_json(printed)).encode("utf-8"))
    except OSError as exc:
        log.warning("could not keep a print: %s", exc)


# ── the page's asks ──────────────────────────────────────────────────────────


def parse_reimport(key) -> tuple[int, list] | None:
    """(series id, [(file id, [episode ids])]) from "<series>:<file>:<episode>[+<episode>...],
    <file>:<episode>...", or None. A file goes onto one episode, or onto several in
    episode order. At most MAX_MOVES files, each id the way a state file spells one, no
    file twice and no episode twice, whether in one file or between two (two files onto one
    episode is no job)."""
    m = _REIMPORT_ASK.match(key) if isinstance(key, str) else None
    if m is None or not statefile.id_key(m.group(1)):
        return None
    pairs, seen = [], set()
    for part in m.group(2).split(","):
        f, _, rest = part.partition(":")
        targets = rest.split("+")
        if not (statefile.id_key(f) and all(statefile.id_key(e) for e in targets)):
            return None
        pairs.append((int(f), [int(e) for e in targets]))
        seen.update(int(e) for e in targets)
    if len({f for f, _ in pairs}) != len(pairs) or len(seen) != sum(len(t) for _, t in pairs):
        return None
    return int(m.group(1)), pairs


def reimport_key(series_id: int, pairs: list) -> str:
    """The ask for pairs of (file id, episode id) or (file id, [episode ids])."""
    def targets(e):
        return "+".join(str(int(t)) for t in ([e] if isinstance(e, int) else e))
    return f"{int(series_id)}:" + ",".join(f"{int(f)}:{targets(e)}" for f, e in pairs)


def parse_unsub(key) -> tuple[int, int] | None:
    """(series id, file id) from "<series id>:<file id>", or None."""
    m = _UNSUB_ASK.match(key) if isinstance(key, str) else None
    if m is None or not (statefile.id_key(m.group(1)) and statefile.id_key(m.group(2))):
        return None
    return int(m.group(1)), int(m.group(2))


def ask_ok(kind: str, key) -> bool:
    """Whether `key` is the shape an ask of `kind` takes: "<series id>" or "<series id>:<season>"
    for check, "<series id>" for stop, parse_reimport's for reimport, parse_unsub's for unsub,
    reimport_job's for dismiss.
    Public, so the page refuses exactly what ask() would."""
    if not isinstance(key, str) or kind not in ASK_KINDS:
        return False
    if kind == "reimport":
        return parse_reimport(key) is not None
    if kind == "unsub":
        return parse_unsub(key) is not None
    if kind == "dismiss":
        return _DISMISS_ASK.match(key) is not None
    m = _SEASON_ASK.match(key)
    if m is None or not statefile.id_key(m.group(1)):
        return False
    if kind == "stop":
        return m.group(2) is None and m.group(3) is None
    if m.group(3) is not None and _methods_in(m.group(3)) is None:
        return False
    return m.group(2) is None or str(int(m.group(2))) == m.group(2)


def _methods_in(letters: str) -> list | None:
    return methods_of([_LETTER_METHODS.get(c) for c in letters])


def check_key(series_id: int, season: int | None, methods: list | None) -> str:
    """A check's ask: "<series id>[:<season>][/<letters>]", the letters the ways asked for."""
    key = str(series_id) if season is None else f"{series_id}:{season}"
    return key + ("/" + "".join(METHOD_LETTERS[m] for m in methods) if methods else "")


def parse_check(key: str) -> tuple[int, int | None, list | None]:
    """(series id, season or None, the ways asked for or None for Settings' defaults)."""
    m = _SEASON_ASK.match(key)
    return (int(m.group(1)), int(m.group(2)) if m.group(2) else None,
            _methods_in(m.group(3)) if m.group(3) else None)


def _limit(kind: str) -> int:
    return MAX_REIMPORT_ASKS if kind == "reimport" else MAX_ASKS


def _load_asks(path: str | Path) -> dict:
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
            blank[kind] = {k: stamp for k, val in list(part.items())[:_limit(kind)]
                           if ask_ok(kind, k) and (stamp := statefile.stamp(val, aware=True))}
    return blank


def _store_asks(path: str | Path, data: dict) -> bool:
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(data).encode("utf-8"))
    except OSError as exc:
        log.warning("could not write the verify asks: %s", exc)
        return False
    return True


class Full(Exception):
    """As many asks of the kind are waiting as may: none of these was added, none let go."""


def ask_many(path: str | Path, kind: str, keys, now: dt.datetime | None = None) -> bool:
    """The page's half, for several keys of one kind in one write. Every key is checked before
    anything is read or written, so one refused leaves the file as it was. Whether it was written,
    for the page to say so. Raises Full where they don't all fit beside those waiting."""
    keys = list(dict.fromkeys(keys)) if all(isinstance(k, str) for k in keys) else []
    if not keys or not all(ask_ok(kind, key) for key in keys):
        return False
    with _asks_lock:
        data = _load_asks(path)
        part = data[kind]
        stamp = iso(now or _now())
        for key in keys:
            part.pop(key, None)
            part[key] = stamp
        if len(part) > _limit(kind):
            raise Full(kind)
        return _store_asks(path, data)


def ask(path: str | Path, kind: str, key: str, now: dt.datetime | None = None) -> bool:
    """ask_many for one key."""
    return ask_many(path, kind, [key], now)


def take_asks(path: str | Path) -> dict:
    """The process's half: claim every ask and clear exactly those, re-reading first so an ask
    the page wrote in between survives. {kind: [(key, stamp)]} in the order they were made."""
    with _asks_lock:
        claimed = _load_asks(path)
        if not any(claimed.values()):
            return {kind: [] for kind in ASK_KINDS}
        fresh = _load_asks(path)
        remaining = {kind: {k: val for k, val in fresh[kind].items() if k not in claimed[kind]}
                     for kind in ASK_KINDS}
        if not _store_asks(path, remaining):
            return {kind: [] for kind in ASK_KINDS}
    return {kind: list(claimed[kind].items()) for kind in ASK_KINDS}


def pending_asks(path: str | Path) -> dict:
    """The page's read: what's waiting, claiming nothing."""
    return {kind: list(part) for kind, part in _load_asks(path).items()}
