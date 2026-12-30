"""The reefarr-episodemgr container's verification: check what the Episode verification page asks, a file a turn.

One `step` is one turn. config.yml is read again every turn, as the splitter's container does.
Switched off, a turn writes the heartbeat as "off", clears anything the page asked and drops the
check in hand. Switched on, a turn:

1. claims the page's asks: a series (or one season of it) to check, or a check to stop;
2. every LIBRARY_EVERY, asks Sonarr for its series and their seasons, for the page's picker;
3. does one piece of the check in hand, or starts the next one asked for; else waits.

A check goes season by season, because each still and each description is judged against how it
scores on the season's other files. A season's pieces, each a turn or less:

    stills     every episode's TVDB still fetched and read, and the page's copy of it made
    keyframes  one file's keyframes against the stills (a file the cache has is free), and with
               the duplicate video check asked for, hashed into its print (a file whose print is kept is free);
               a second look around the best keyframes, a whole look at a file whose own
               still neither finds (stills.sweep), and a zoomed look around the whole look's best
               moments (stills.zoom), each kept in the cache
    cards      with title cards asked for: a few files read right through for the places their
               title cards are, then each other file read at those places only (cards.py)
    subtitles  every file's subtitle file, read and scored against the descriptions
    speech     one file's audio transcribed, for each episode whose still isn't sure
    verdict    the verdicts, the pictures of the best frames, the season's files compared with
               each other when the duplicate video check is asked for, and the season's
               results written

A check is asked for with the ways it looks at the episodes (state.METHODS), which Check Series
picks from those Settings offers (offered, usable); one asked for with none, such as the check of
a season again after its subtitles were removed, takes Settings' defaults. A way not asked for is
a phase that does nothing: no stills fetched, no subtitle file read, no file listened to.

A whole series is its seasons from 1 on; season 0, the specials, only when asked for by itself.
A restart part way through starts the check again, and the cache and the transcripts make what
was done quick to redo.

A check never changes the library or Sonarr: it reads Sonarr's episodes and files, and reads the
files through the library's read-only mount. A library path is used only as the splitter uses one
(split.daemon.library_file). The one thing here that changes the library is a reimport the
operator asks for (reimport.py), and then only through Sonarr: the container writes nothing but
copies under staging. A job runs at the start of a turn, before the next piece of a check, one a
turn, and never for the series a check is in hand for.
"""

from __future__ import annotations

import datetime as dt
import logging
import statistics
import tempfile
import threading
import time
from pathlib import Path

from .. import bazarr as bazarr_mod
from ..config import Config
from ..sonarr import Sonarr
from ..split import find
from ..split import state as split_state
from ..split.daemon import library_file
from . import cards, dialogue, ocr, reimport, same, state, stills, stories, stt, subtitles, vision
from . import verdict as v

log = logging.getLogger(__name__)

RELOAD = 60
# how long .verify.json may go unwritten before the page says the container isn't answering and
# Docker calls it unhealthy. A turn can take longer: what counts is the longest one program or
# call in it may run, 30 minutes, since the file is written before each (Daemon._beating)
QUIET = dt.timedelta(minutes=45)
# and how often a turn of many short ones writes it
BEAT = dt.timedelta(minutes=1)
LIBRARY_EVERY = dt.timedelta(hours=6)
# a list Sonarr didn't give is asked for again this much later, and the last one is kept meanwhile
LIBRARY_RETRY = dt.timedelta(minutes=10)
# speech-to-text that fails this many times running in a season isn't asked again that season:
# the service is down, and every file waiting on a timeout would be hours
STT_FAILURES = 2
# turns in a row a vision model may give no answer at all, before a season goes on without its cards:
# each waits a minute and a half between its tries, so an hour at the least. A full queue is an
# answer, and is waited for however long it takes
SILENT_TURNS = 40
# reimport jobs waiting, kept in memory: a job lost to a restart is asked for again by the page
JOBS_KEPT = 5
# subtitle removals waiting, kept in memory the same way
UNSUBS_KEPT = 50
# the files a way of checking's time is kept over (Daemon._rate)
RATE_FILES = 2000


def offered(cfg) -> dict:
    """{method: mode} for the ways Check Series offers: those Settings has not turned off, and
    listening only with a speech-to-text service to listen with."""
    return {m: mode for m, mode in cfg.verify.methods.items()
            if mode != "off" and (m != "audio" or cfg.verify.stt_url)}


def usable(cfg, asked) -> list:
    """The ways a check looks: those asked for that Settings offers now, or where none were named,
    Settings' defaults. In state.METHODS' order."""
    can = offered(cfg)
    wanted = asked if asked is not None else [m for m, mode in can.items() if mode == "default"]
    return [m for m in state.METHODS if m in wanted and m in can]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def quiet(data: dict, now: dt.datetime) -> bool:
    updated = data.get("updated")
    if updated is None:
        return True
    return now - dt.datetime.fromisoformat(updated) > QUIET


def _int(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _seconds(media) -> float | None:
    """A file's length from Sonarr's mediaInfo.runTime ("22:30", "00:22:30.67"), or None."""
    text = media.get("runTime") if isinstance(media, dict) else None
    if not isinstance(text, str) or not 0 < len(text) <= 32:
        return None
    total = 0.0
    try:
        for part in text.split(":"):
            total = total * 60 + float(part)
    except ValueError:
        return None
    return total if 0 < total < 10 ** 6 else None


# what a file may run past TVDB's run time with nothing more in it: credits, a recap, a channel's
# cut or TVDB's own rounding put a file a minute or two either side
LENGTH_SLACK = 120


# a file on two episodes is judged as two stories when it is at least this much of their run times:
# a shorter one is one story linked twice
TWO_LEAST = 0.75


def extra_stories(seconds: float | None, runtimes: list) -> int:
    """How many stories a file runs past its episodes: its length less their run times (TVDB's,
    in minutes) and LENGTH_SLACK, in their usual run time, rounded, 0 while any of them has none.
    The Loud House's S01E36E35 is 22.5 minutes linked to 1x36 alone, of 10: one story past it."""
    if not seconds or not runtimes or any(not r or r <= 0 for r in runtimes):
        return 0
    story = sorted(runtimes)[len(runtimes) // 2] * 60
    return max(0, int((seconds - sum(runtimes) * 60 - LENGTH_SLACK) / story + 0.4))


def _overlinked(sid: int, episodes, files) -> dict:
    """{file id: {on: how many episodes Sonarr has it on, fits: how many it has the length of}} for the
    series' files on too many: the splitter's too-short rule (split/find.py), over the whole series
    whatever season is checked, with the middle of its episodes' run times as TVDB's for the series."""
    found = find.candidates(sid, episodes, files)
    minutes = {_int(r.get("id")): m for r in episodes or [] if isinstance(r, dict)
               and (m := _int(r.get("runtime"))) is not None and 0 < m < 10 ** 4}
    own = {c.file_id: 60 * statistics.mean(theirs) for c in found
           if (theirs := [minutes[e.id] for e in c.episodes if e.id in minutes])}
    got = find.overlinked(statistics.median(minutes.values()) if minutes else None, files, found, own)
    return {c.file_id: {"on": len(c.episodes), "fits": got[c.file_id]} for c in found if c.file_id in got}


def _screenshot(row: dict) -> str | None:
    for image in row.get("images") or []:
        if isinstance(image, dict) and image.get("coverType") == "screenshot":
            url = image.get("remoteUrl") or image.get("url")
            if isinstance(url, str) and url:
                return url
    return None


class Season:
    """One season's check in hand."""

    def __init__(self, number: int, episodes: dict, files: dict):
        self.number = number
        # {episode id: {ident, title, overview, still, file_id}}
        self.episodes = episodes
        # {file id: {path, size, seconds, episodes: [ids]}}
        self.files = files
        # {file id: {on, fits}} for the files on more episodes than they have the length of (_overlinked)
        self.overlinked: dict = {}
        self.phase = "stills"
        self.views: dict = {}
        self.urls: dict = {}
        self.stills_raw: dict = {}
        self.times: dict = {}
        self.decode_said: dict = {}
        self.keyframes_todo = sorted(files)
        # {file id: its print} for the files hashed or kept, with verify.same_video on
        self.prints: dict = {}
        self.subtitles_raw: dict = {}
        # {file id: which subtitle file was read} (dialogue.file_mark)
        self.subtitle_files: dict = {}
        self.texts: dict = {}
        self.audio_raw: dict = {}
        self.audio_said: dict = {}
        # title cards (cards.py): the engine, each title that can speak, the files that may have
        # a card, the frames read of each ({file id: [{t, lines}]}), where the cards are, and
        # which stage the season is at: "survey", then "slots"
        self.card_engine: str | None = None
        # read by a vision model (vision.py): the opening read, and a title read twice
        self.card_vision = False
        # the models that read them, as Settings had them when the season's cards started
        self.card_models = None
        self.card_forms: dict = {}
        self.card_files: list = []
        self.card_frames: dict = {}
        self.card_lengths: dict = {}
        self.card_slots: list | None = None
        self.card_stage = "survey"
        self.card_survey: list = []
        self.card_done: list = []
        self.card_todo: list = []
        self.card_said: dict = {}
        self.speech_todo: list | None = None
        # {phase: seconds spent on it}, for what each way of checking costs a file (Daemon._rate),
        # and when the piece in hand began
        self.spent: dict = {}
        self.began = 0.0
        self.stt_failures = 0
        self.stt_used = False
        self.descriptions = dialogue.Descriptions(
            {eid: (e["title"], e["overview"]) for eid, e in episodes.items()})
        # {file id: the episodes that lead a part of its audio} (verdict.py's note)
        self.leads: dict = {}
        # {file id: each half's scores} for the files of two stories (stories.py), and the files
        # whose transcript is wanted for that alone
        self.halves: dict = {}
        self.halves_only: set = set()

    def extra(self, fid: int) -> int:
        """How many stories a file runs past its episodes (extra_stories)."""
        f = self.files[fid]
        return extra_stories(f.get("seconds"), [self.episodes[e].get("runtime") for e in f["episodes"]])

    def hear(self, fid: int, text: str) -> None:
        """A file's transcript, scored whole and in as many parts as it would have stories."""
        own = self.files[fid]["episodes"]
        self.audio_raw[fid] = self.descriptions.scores(text)
        self.leads[fid] = self.descriptions.leads(text, own, len(own) + self.extra(fid))
        self.hear_halves(fid, text)

    def two_stories(self, fid: int) -> bool:
        """Whether a file is long enough for two stories and no more: on one episode and a story
        past it, or on two and not far short of both."""
        f = self.files[fid]
        if len(f["episodes"]) == 1:
            return self.extra(fid) == 1
        runtimes = [self.episodes[e].get("runtime") for e in f["episodes"]]
        return (len(runtimes) == 2 and None not in runtimes and self.extra(fid) == 0
                and (f.get("seconds") or 0) >= sum(runtimes) * 60 * TWO_LEAST)

    def hear_halves(self, fid: int, text: str) -> None:
        if self.two_stories(fid):
            self.halves[fid] = [self.descriptions.scores(h) for h in stories.halves(text)]

    def where(self) -> dict:
        """How far into each file each episode's evidence is, for verdict.judge_season: a still's
        moment, and the half of a file of two stories whose dialogue is more like it."""
        stills_at = {fid: {e: at / f["seconds"] for e, at in (self.times.get(fid) or {}).items()
                           if at is not None}
                     for fid, f in self.files.items() if f.get("seconds")}
        audio_at = {fid: {e: 0.25 if one >= two.get(e, 0.0) else 0.75 for e, one in first.items()}
                    for fid, (first, two) in self.halves.items()}
        return {"still": stills_at, "audio": audio_at}

    def pairs(self) -> dict:
        """{file id: stories.pair's answer} for the files of two stories that have one."""
        numbers = {eid: e["number"] for eid, e in self.episodes.items()}
        centre = v.dialogue_centres(self.files, self.subtitles_raw, self.audio_raw)
        out = {}
        for fid, f in self.files.items():
            if not self.two_stories(fid):
                continue
            z = [v.zs(h, centre) for h in self.halves[fid]] if centre and fid in self.halves else None
            raw, times = self.stills_raw.get(fid) or {}, self.times.get(fid) or {}
            others = [row for other, row in self.stills_raw.items() if other != fid]
            got = stories.pair(numbers, f.get("seconds"), z,
                               {e: (c, times.get(e)) for e, c in raw.items()
                                if e in f["episodes"] or not stories.shown(e, others)})
            if got is not None:
                out[fid] = got
        return out


class Daemon:
    def __init__(self, config_path, cfg: Config, *, clock=_now, sleep=time.sleep, sonarr_for=None,
                 run=stills._run, stt_run=stt._run, fetch=None, post=stt._post,
                 ocr_run=ocr._run, vision_for=None, vision_post=vision._post, bazarr_for=None):
        self.config_path = config_path
        self.cfg = cfg
        self.clock = clock
        self.sleep = sleep
        self.sonarr_for = sonarr_for or (lambda c: Sonarr(c.sonarr_url, c.sonarr_api_key))
        self.run = run
        self.stt_run = stt_run
        self.fetch = fetch
        self.post = post
        self.ocr_run = ocr_run
        # Settings' models, read when a season's cards start: a model saved there is used
        # from the next season. A test sets `vision` instead
        self.vision_for = vision_for or (
            lambda: vision.settings(vision.path_for(self.cfg.credentials_file)))
        self._vision = None
        # kept from one season to the next, so a server that is gone costs the next only one turn
        self._silent = 0
        self.vision_post = vision_post
        self.store = state.Store(cfg.verify_file, clock=clock)
        self.cache = state.read_cache(state.cache_path(cfg.verify_file))
        self.refused: str | None = None
        self.library_at: dt.datetime | None = None
        self.roots: list = []
        self.seasons: list = []
        self.season: Season | None = None
        self.results: dict | None = None
        self.jobs: list = []
        self.reimporter = reimport.Reimport(self)
        # read each turn, so an address or key saved in Settings is used from the next one
        self.bazarr_for = bazarr_for or (
            lambda: bazarr_mod.configured(bazarr_mod.path_for(self.cfg.credentials_file)))
        self.unsubs: list = []
        self._beat_lock = threading.Lock()
        self._beat_at: dt.datetime | None = None
        self._backfill()

    def _backfill(self) -> None:
        """A series checked before its summary named the ways it was checked gets them from its
        results, once, for the page's Checked table."""
        changed = False
        for sid, entry in self.store.data["series"].items():
            if entry.get("methods") is not None:
                continue
            results = state.read_results(state.results_path(self.cfg.verify_file, sid))
            used = {m for season in results["seasons"].values() for m in season["methods"] or ()}
            if used:
                entry["methods"] = state.methods_of(sorted(used))
                changed = True
        if changed:
            self.store.save()

    @property
    def vision(self):
        return self._vision if self._vision is not None else self.vision_for()

    @vision.setter
    def vision(self, conf) -> None:
        self._vision = conf

    def _on(self, method: str) -> bool:
        """Whether the check in hand looks at its episodes this way."""
        return method in ((self.store.data["check"] or {}).get("methods") or ())

    def _stt(self) -> str | None:
        """The speech-to-text service, where the check in hand listens to its files."""
        return self.cfg.verify.stt_url if self._on("audio") else None

    def _beating(self, call):
        """`call` (a program run, or a model asked), with the heartbeat written before it where the
        last was BEAT ago: a file's looks are several decodes, each held to its own time."""
        def beat(*args, **kw):
            # a vision model's frames are asked for from several threads
            with self._beat_lock:
                now = self.clock()
                if self._beat_at is None or not dt.timedelta(0) <= now - self._beat_at < BEAT:
                    self._beat_at = now
                    self.store.save()
            return call(*args, **kw)
        return beat

    def _transcript(self, s: "Season", fid: int) -> str | None:
        """A file's kept transcript, where the check in hand listens to its files, or None."""
        size = s.files[fid]["size"]
        if not size or not self._on("audio"):
            return None
        return state.read_transcript(state.transcript_path(self.cfg.verify_file, fid, size)) or None

    # ── the turn ────────────────────────────────────────────────────────────

    def _reload(self) -> None:
        try:
            self.cfg = Config.load(self.config_path)
            self.refused = None
        except (SystemExit, Exception) as exc:  # noqa: B014 - SystemExit isn't an Exception
            if str(exc) != self.refused:
                self.refused = str(exc)
                log.error("config.yml could not be re-read (%s): carrying on with the last good one",
                          exc)

    def forever(self) -> None:
        while True:
            try:
                self.step()
            except Exception as exc:  # noqa: BLE001 - one bad turn must not end the container
                log.warning("verification's turn failed", exc_info=True)
                self.store.say(f"a turn failed ({type(exc).__name__}); the check is dropped, "
                               "and the next one starts in a minute")
                self._drop()
                self.sleep(RELOAD)

    def step(self) -> str:
        self._reload()
        asks = state.take_asks(state.asks_path(self.cfg.verify_file))
        if not self.cfg.verify.enabled:
            if self.store.data["check"] is not None or self.store.data["queue"]:
                self._drop()
                self.store.data["queue"] = []
            self.jobs, self.unsubs = [], []
            self.store.state("off")
            self.sleep(RELOAD)
            return "off"
        sonarr = self.sonarr_for(self.cfg)
        now = self.clock()
        if self.library_at is None or now - self.library_at >= LIBRARY_EVERY:
            try:
                self.library(sonarr)
                self.library_at = now
            except Exception as exc:  # noqa: BLE001 - Sonarr down is not a reason to drop a check
                log.warning("Sonarr didn't list its series (%s)", type(exc).__name__)
                self.library_at = now - LIBRARY_EVERY + LIBRARY_RETRY
        self.store.data["bazarr"] = self.bazarr_for() is not None
        self.take(asks)
        if (unsub := self._next_unsub()) is not None:
            self.unsub(sonarr, *unsub)
            return "removing subtitles"
        job = self._next_job()
        if job is not None:
            self.reimporter.run(sonarr, *job)
            return "reimporting"
        if self.store.data["check"] is None and self.store.data["queue"]:
            self.start(sonarr)
            return "checking"
        if self.season is not None:
            self.piece()
            return "checking"
        self.store.state("idle")
        self.sleep(RELOAD)
        return "idle"

    # ── 1. the asks ─────────────────────────────────────────────────────────

    def take(self, asks: dict) -> None:
        titles = {s["id"]: s["title"] for s in self.store.data["library"]}
        for key, _ in asks["stop"]:
            sid = int(key)
            check = self.store.data["check"]
            if check is not None and check["series_id"] == sid:
                self.store.say(f"{check['title'] or f'series {sid}'}: check stopped")
                self._drop()
            self.store.data["queue"] = [q for q in self.store.data["queue"] if q["series_id"] != sid]
        for key, stamp in asks["check"]:
            sid, season, methods = state.parse_check(key)
            wanted = (sid, season)
            check = self.store.data["check"]
            if check is not None and (check["series_id"], check["season"]) == wanted:
                continue
            if any((q["series_id"], q["season"]) == wanted for q in self.store.data["queue"]):
                continue
            if len(self.store.data["queue"]) >= state.QUEUE_KEPT:
                self.store.say("the queue is full; a check wasn't added")
                continue
            self.store.data["queue"].append({"series_id": sid, "season": season, "asked": stamp,
                                             "title": titles.get(sid, ""), "methods": methods})
        for key, _ in asks["dismiss"]:
            self.store.dismiss(key)
        for key, _ in asks["reimport"]:
            if len(self.jobs) >= JOBS_KEPT:
                self.store.say("too many reimports are waiting; one wasn't added")
            elif (job := state.parse_reimport(key)) is not None:
                self.jobs.append(job)
        for key, _ in asks["unsub"]:
            got = state.parse_unsub(key)
            if got is None or got in self.unsubs:
                continue
            if len(self.unsubs) >= UNSUBS_KEPT:
                self.store.say("too many subtitle removals are waiting; one wasn't added")
            else:
                self.unsubs.append(got)
        self.store.save()

    def _next_unsub(self):
        """The first waiting removal that is not for the series a check is in hand for: that
        check would read the subtitle file as it was."""
        check = self.store.data["check"]
        for i, got in enumerate(self.unsubs):
            if check is None or check["series_id"] != got[0]:
                return self.unsubs.pop(i)
        return None

    def unsub(self, sonarr, series_id: int, file_id: int) -> None:
        """Remove one file's subtitles through Bazarr, then check its season again."""
        title = next((s["title"] for s in self.store.data["library"] if s["id"] == series_id),
                     "") or f"series {series_id}"
        try:
            said, season = subtitles.remove(self.cfg, sonarr, self.bazarr_for(), series_id, file_id)
        except subtitles.Refused as exc:
            self.store.say(f"{title}: subtitles not removed: {exc}")
            return
        self.store.say(f"{title}: {said}")
        wanted = (series_id, season)
        if not any((q["series_id"], q["season"]) == wanted for q in self.store.data["queue"]) \
                and len(self.store.data["queue"]) < state.QUEUE_KEPT:
            self.store.data["queue"].append({"series_id": series_id, "season": season,
                                             "asked": state.iso(self.clock()), "title": title,
                                             "methods": None})
            self.store.save()

    def _next_job(self):
        """The first waiting reimport that is not for the series a check is in hand for: that
        check has Sonarr's files as they were, and a reimport would change them under it."""
        check = self.store.data["check"]
        for i, job in enumerate(self.jobs):
            if check is None or check["series_id"] != job[0]:
                return self.jobs.pop(i)
        return None

    def _drop(self) -> None:
        self.store.data["check"] = None
        self.seasons, self.season, self.results = [], None, None
        self.store.save()

    # ── 2. the library, for the picker ──────────────────────────────────────

    def library(self, sonarr) -> None:
        rows = []
        for s in sonarr.all_series() or []:
            sid = _int(s.get("id")) if isinstance(s, dict) else None
            if sid is None:
                continue
            seasons, files = [], {}
            for season in s.get("seasons") or []:
                if not isinstance(season, dict):
                    continue
                number = _int(season.get("seasonNumber"))
                stats = season.get("statistics") if isinstance(season.get("statistics"), dict) else {}
                count = _int(stats.get("episodeFileCount")) or 0
                if number is not None and count > 0:
                    seasons.append(number)
                    files[str(number)] = count
            rows.append({"id": sid, "title": str(s.get("title") or "")[:200],
                         "tvdb": _int(s.get("tvdbId")), "seasons": sorted(seasons), "files": files})
        rows.sort(key=lambda r: r["title"].lower())
        self.store.data["library"] = rows[:state.LIBRARY_KEPT]
        self.store.data["library_at"] = state.iso(self.clock())
        self.store.save()

    # ── 3. a check ──────────────────────────────────────────────────────────

    def start(self, sonarr) -> None:
        asked = self.store.data["queue"].pop(0)
        sid = asked["series_id"]
        title = asked["title"] or f"series {sid}"
        methods = usable(self.cfg, asked.get("methods"))
        if not methods:
            self.store.say(f"{title}: no way of checking it is on in Settings; not checked")
            self.store.save()
            return
        self.store.data["check"] = {**asked, "title": title, "methods": methods, "phase": "starting",
                                    "started": state.iso(self.clock()), "at_season": None,
                                    "done": 0, "of": 0}
        self.store.state("checking", f"{title}: asking Sonarr for its episodes")
        try:
            self.roots = [r.get("path") for r in sonarr.root_folders() or [] if isinstance(r, dict)]
            episodes = sonarr.episode_rows(sid, images=True)
            files = sonarr.episode_files(sid)
        except Exception as exc:  # noqa: BLE001 - a series Sonarr won't answer for
            self.store.say(f"{title}: Sonarr didn't answer ({type(exc).__name__}); not checked")
            self._drop()
            return
        self.seasons = self._seasons(episodes, files, asked["season"])
        over = _overlinked(sid, episodes, files)
        for season in self.seasons:
            season.overlinked = {fid: over[fid] for fid in season.files if fid in over}
        if not self.seasons:
            which = f"season {asked['season']}" if asked["season"] is not None else "it"
            self.store.say(f"{title}: no files in {which} to check")
            self._drop()
            return
        self.results = state.read_results(state.results_path(self.cfg.verify_file, sid))
        self.results["title"] = title
        self.season = self.seasons.pop(0)
        self._said()

    def _seasons(self, episodes, files, only) -> list:
        sizes = {}
        for f in files or []:
            fid = _int(f.get("id")) if isinstance(f, dict) else None
            if fid is not None:
                sizes[fid] = {"path": f.get("path"), "size": _int(f.get("size")),
                              "seconds": _seconds(f.get("mediaInfo"))}
        by_season: dict = {}
        for row in episodes or []:
            if not isinstance(row, dict):
                continue
            eid, season, number = (_int(row.get(k)) for k in ("id", "seasonNumber", "episodeNumber"))
            if None in (eid, season, number) or season > 9999 or number > 9999:
                continue
            if only is None and season == 0 or only is not None and season != only:
                continue
            fid = _int(row.get("episodeFileId")) or None
            by_season.setdefault(season, {})[eid] = {
                "ident": state.ident(season, number), "number": number,
                "title": str(row.get("title") or "")[:200],
                "overview": str(row.get("overview") or "")[:state.DESCRIPTION_CHARS],
                "still": _screenshot(row), "file_id": fid if fid in sizes else None,
                "runtime": _int(row.get("runtime"))}
        out = []
        for season, eps in sorted(by_season.items()):
            files_in = {}
            for eid, e in sorted(eps.items(), key=lambda kv: kv[1]["number"]):
                fid = e["file_id"]
                if fid is not None:
                    files_in.setdefault(fid, {**sizes[fid], "episodes": []})["episodes"].append(eid)
            if files_in:
                out.append(Season(season, eps, files_in))
        return out

    def _said(self) -> None:
        s, check = self.season, self.store.data["check"]
        todo = {"stills": (0, 1), "keyframes": (len(s.files) - len(s.keyframes_todo), len(s.files)),
                "cards": (len(s.card_done), len(s.card_done) + len(s.card_survey) + len(s.card_todo)),
                "subtitles": (0, 1), "verdict": (0, 1),
                "speech": (heard := len({*s.audio_raw, *s.halves, *s.audio_said}),
                           heard + len(s.speech_todo or []))}
        done, of = todo[s.phase]
        check.update(phase=s.phase, at_season=s.number, done=done, of=of)
        words = {"stills": "fetching TVDB's stills", "keyframes": "keyframes against the stills",
                 "cards": "reading title cards",
                 "subtitles": "reading the subtitle files", "speech": "speech-to-text",
                 "verdict": "the verdicts and their pictures"}[s.phase]
        count = f" {min(done + 1, of)} of {of}" if s.phase in ("keyframes", "cards", "speech") and of else ""
        self.store.state("checking", f"{check['title']}: season {s.number}, {words}{count}")

    def piece(self) -> None:
        s = self.season
        phase = s.phase
        s.began = began = time.monotonic()
        getattr(self, f"_{phase}")(s)
        s.spent[phase] = s.spent.get(phase, 0.0) + time.monotonic() - began
        if self.season is s:
            self._said()

    # ── a season's pieces ───────────────────────────────────────────────────

    def _stills(self, s: Season) -> None:
        if not self._on("still"):
            # no stills: the files are decoded only for their prints, if those are asked for
            if not self._on("same"):
                s.keyframes_todo = []
            s.phase = "keyframes"
            return
        folder = state.pictures_dir(self.cfg.verify_file)
        for eid, e in s.episodes.items():
            if not e["still"]:
                continue
            try:
                data = stills.fetch(e["still"], self.fetch)
                s.views[eid] = stills.still(data, self.run)
            except stills.StillsError:
                continue
            s.urls[eid] = e["still"]
            stills.picture(data, folder / state.picture_name(eid, "still"), None, self.run)
            # a still a few seconds at most, but a season of them is a long turn: the heartbeat
            # goes on being written through it
            self.store.save()
        s.phase = "keyframes"

    def _keyframes(self, s: Season) -> None:
        """One file decoded a turn: for its scores against the stills unless the cache has them,
        with verify.same_video on for its print unless one is kept, and for a second look
        (stills.refine) at the cells that decide a verdict unless the cache holds that. A file
        that needs none of them costs nothing, and the next one is looked at in the same turn."""
        key = state.stills_key(s.urls)
        while s.keyframes_todo:
            fid = s.keyframes_todo.pop(0)
            f = s.files[fid]
            cached = self.cache.get(fid)
            scored = bool(cached and cached["size"] == f["size"] and cached["stills"] == key)
            if scored:
                self._scored(s, fid, cached["scores"], self._looks(cached))
            printed = self._printed(s, fid)
            owed = self._owed(s, fid, cached) if scored else []
            unswept = self._unswept(s, fid, cached) if scored else []
            unzoomed = self._unzoomed(s, fid, cached) if scored else []
            if scored and printed and not owed and not unswept and not unzoomed:
                continue
            path = library_file(f["path"], self.roots)
            if path is None or f["size"] is None:
                s.decode_said[fid] = "not a file this container can read inside Sonarr's root folders"
                return
            if not s.views and printed:
                return
            if scored and printed:
                # only the second look is owed: the keyframes' scores are right and kept, so the
                # file is opened for its windows and not decoded through
                try:
                    shape = stills.probe(path, self._beating(self.run))["shape"]
                except stills.StillsError:
                    return
                if owed:
                    self._refine(s, fid, path, shape, owed)
                self._sweep(s, fid, path, shape)
                self._zoom(s, fid, path, shape)
                return
            try:
                shape, frames = stills.decoded(path, self._beating(self.run))
            except stills.StillsError as exc:
                s.decode_said[fid] = str(exc)
                return
            if s.views and not scored:
                scores, near = stills.score_top(
                    [(at, stills.views(px, shape)) for at, px in frames], s.views)
                self.cache[fid] = {"size": f["size"], "stills": key, "scores": scores, "near": near}
                state.write_cache(state.cache_path(self.cfg.verify_file), self.cache)
                self._scored(s, fid, scores)
                owed = self._owed(s, fid, self.cache[fid])
            if owed:
                self._refine(s, fid, path, shape, owed)
            if fid in self.cache and self.cache[fid].get("stills") == key:
                self._sweep(s, fid, path, shape)
                self._zoom(s, fid, path, shape)
            if not printed:
                s.prints[fid] = same.prints(shape, frames)
                state.write_prints(state.prints_path(self.cfg.verify_file, fid, f["size"]),
                                   s.prints[fid])
            return
        self._near(s)
        s.phase = "cards" if self._on("card") else "subtitles"

    def _near(self, s: Season) -> None:
        """Counts the whole looks under stills.SWEEP_ACCEPT that stand far above the still's score
        on every other file (stills.near). Only once every file has its scores, and all of them
        against the scores as they were, so the order of the files changes nothing."""
        found = []
        for fid, f in s.files.items():
            row, swept = s.stills_raw.get(fid) or {}, self._swept(self.cache.get(fid) or {})
            for eid in f["episodes"]:
                if eid not in row or eid not in swept or swept[eid][0] <= row[eid]:
                    continue
                others = [r[eid] for other, r in s.stills_raw.items() if other != fid and eid in r]
                if stills.near(swept[eid][0], others):
                    found.append((fid, eid, swept[eid]))
        for fid, eid, (c, t) in found:
            s.stills_raw[fid][eid], s.times[fid][eid] = c, t

    def _printed(self, s: Season, fid: int) -> bool:
        """Whether a file's print is all it needs: true with verify.same_video off, and with it
        on when its print is kept (by file id and size, as a transcript is), which is then read."""
        if not self._on("same"):
            return True
        size = s.files[fid]["size"]
        if size:
            kept = state.read_prints(state.prints_path(self.cfg.verify_file, fid, size))
            if kept is not None:
                s.prints[fid] = kept
                return True
        return False

    @staticmethod
    def _scored(s: Season, fid: int, scores: dict, refined: dict | None = None) -> None:
        """A file's cells: its keyframe scores, each replaced by its second look (and the time by
        that picture's) only where the second look is higher."""
        s.stills_raw[fid] = {eid: c for eid, (c, _) in scores.items() if eid in s.views}
        s.times[fid] = {eid: t for eid, (_, t) in scores.items() if eid in s.views}
        for eid, (c, t) in (refined or {}).items():
            if eid in s.stills_raw[fid] and c > s.stills_raw[fid][eid]:
                s.stills_raw[fid][eid], s.times[fid][eid] = c, t

    @staticmethod
    def _held(entry: dict) -> dict:
        """The second looks a cache entry holds, unless a version that looked differently made them."""
        return entry.get("refined", {}) if entry.get("refine") == stills.REFINE_VERSION else {}

    @staticmethod
    def _swept(entry: dict) -> dict:
        """The whole looks a cache entry holds, unless a version that looked differently made them."""
        return entry.get("swept", {}) if entry.get("sweep") == stills.SWEEP_VERSION else {}

    @staticmethod
    def _zoomed(entry: dict) -> dict:
        """The zoomed looks a cache entry holds, unless a version that looked differently made them."""
        return entry.get("zoomed", {}) if entry.get("zoom") == stills.ZOOM_VERSION else {}

    @staticmethod
    def _looks(entry: dict) -> dict:
        """The second, whole and zoomed looks of a cache entry together, the highest where more
        than one looked at a still. A whole look's score counts here at stills.SWEEP_ACCEPT or more
        (a lower one may yet, _near) and a zoomed one at stills.ZOOM_ACCEPT (the module's note in
        stills.py)."""
        out = dict(Daemon._held(entry))
        swept = {e: w for e, w in Daemon._swept(entry).items() if w[0] >= stills.SWEEP_ACCEPT}
        zoomed = {e: z for e, z in Daemon._zoomed(entry).items() if z[0] >= stills.ZOOM_ACCEPT}
        for looked in (swept, zoomed):
            for eid, (c, t) in looked.items():
                if eid not in out or c > out[eid][0]:
                    out[eid] = [c, t]
        return out

    @staticmethod
    def _unswept(s: Season, fid: int, entry: dict | None) -> list:
        """The file's own stills that neither its keyframes nor a second look found (under
        stills.SWEEP_BELOW) and that have no whole look yet: what stills.sweep looks for."""
        if entry is None:
            return []
        looks, swept = Daemon._looks(entry), Daemon._swept(entry)
        out = []
        for eid in s.files[fid]["episodes"]:
            if eid not in s.views or eid in swept or eid not in entry["scores"]:
                continue
            best = max(entry["scores"][eid][0], (looks.get(eid) or [-1.0])[0])
            if best < stills.SWEEP_BELOW:
                out.append(eid)
        return out

    @staticmethod
    def _unzoomed(s: Season, fid: int, entry: dict | None) -> list:
        """The file's own stills that every look so far left under stills.SWEEP_BELOW, that have a
        whole look to zoom in around, and no zoomed look yet: what stills.zoom looks for."""
        if entry is None:
            return []
        looks, swept, zoomed = Daemon._looks(entry), Daemon._swept(entry), Daemon._zoomed(entry)
        out = []
        for eid in s.files[fid]["episodes"]:
            if eid not in s.views or eid not in swept or eid in zoomed or eid not in entry["scores"]:
                continue
            best = max(entry["scores"][eid][0], (looks.get(eid) or [-1.0])[0])
            if best < stills.SWEEP_BELOW:
                out.append(eid)
        return out

    def _zoom(self, s: Season, fid: int, path: str, shape: str) -> None:
        """The zoomed look (stills.zoom) at the file's own stills that are owed one, around the
        whole look's best moment and the best two keyframes, kept in the cache whatever it finds.
        A window that can't be decoded keeps the scores it has, and the look is owed next check."""
        entry = self.cache.get(fid)
        owed = self._unzoomed(s, fid, entry)
        if not owed:
            return
        around = {}
        for eid in owed:
            times = [self._swept(entry)[eid][1]] + list((entry.get("near") or {}).get(eid, []))[:2]
            around[eid] = list(dict.fromkeys(times))
        try:
            got = stills.zoom(path, shape, {e: s.views[e] for e in owed}, around,
                              self._beating(self.run))
        except stills.StillsError as exc:
            log.warning("verify: no zoomed look at file %s: %s", fid, exc)
            return
        # a still the file's shape has no view of is looked at, and found nothing
        got = {e: got.get(e, [-1.0, 0.0]) for e in owed}
        entry["zoom"], entry["zoomed"] = stills.ZOOM_VERSION, {**self._zoomed(entry), **got}
        state.write_cache(state.cache_path(self.cfg.verify_file), self.cache)
        self._scored(s, fid, entry["scores"], self._looks(entry))

    def _sweep(self, s: Season, fid: int, path: str, shape: str) -> None:
        """The whole look (stills.sweep) at the file's own stills that are owed one, kept in the
        cache whatever it finds, so it is not owed again. A file that can't be decoded keeps the
        scores it has, and the look is owed next check."""
        entry = self.cache.get(fid)
        owed = self._unswept(s, fid, entry)
        if not owed:
            return
        try:
            got = stills.sweep(path, shape, {e: s.views[e] for e in owed}, self._beating(self.run))
        except stills.StillsError as exc:
            log.warning("verify: no whole look at file %s: %s", fid, exc)
            return
        entry["sweep"], entry["swept"] = stills.SWEEP_VERSION, {**self._swept(entry), **got}
        state.write_cache(state.cache_path(self.cfg.verify_file), self.cache)
        self._scored(s, fid, entry["scores"], self._looks(entry))

    @staticmethod
    def _owed(s: Season, fid: int, entry: dict | None) -> list:
        """The cells of one file that decide verdicts and have no second look yet: every still of
        an episode the file is on, and any other that scored stills.REFINE_FROM or more on its
        keyframes (so not what a second look has since raised)."""
        if entry is None:
            return []
        held, mine = Daemon._held(entry), set(s.files[fid]["episodes"])
        return [eid for eid, (c, _) in entry["scores"].items()
                if eid in s.views and eid not in held and (eid in mine or c >= stills.REFINE_FROM)]

    def _refine(self, s: Season, fid: int, path: str, shape: str, owed: list) -> None:
        """The second look at `owed` cells of one file, in one pass over the file: the windows
        around every owed still's best keyframes, merged where they overlap, each decoded once
        (stills.refine), at most stills.REFINE_WINDOWS of them, the file's own stills first and
        then the rivals by keyframe score. A cell left out of the look (nothing to look around, or
        past the cap) is kept as the keyframes scored it. A window that can't be decoded ends the
        look: nothing is kept, it is owed again next check, and the keyframe scores stand."""
        entry = self.cache[fid]
        done = dict(self._held(entry))
        scores, mine = entry["scores"], set(s.files[fid]["episodes"])
        around = {}
        for eid in sorted(owed, key=lambda e: (e not in mine, -scores[e][0])):
            at = scores[eid][1]
            times = entry.get("near", {}).get(eid) or ([] if at is None else [at])
            # no time to look around, and a still past the cap: the score stands, and the look
            # is not owed again (a time of 0.0 never replaces a score)
            done[eid] = [scores[eid][0], 0.0]
            if times:
                around[eid] = times
        kept = stills.choose(list(around), around, stills.REFINE_WINDOWS)
        try:
            done.update(stills.refine(path, shape, {e: s.views[e] for e in kept},
                                      {e: around[e] for e in kept}, self._beating(self.run)))
        except stills.StillsError as exc:
            log.warning("verify: no second look at file %s: %s", fid, exc)
            self._scored(s, fid, scores, self._looks(entry))
            return
        if done != self._held(entry):
            entry["refine"], entry["refined"] = stills.REFINE_VERSION, done
            state.write_cache(state.cache_path(self.cfg.verify_file), self.cache)
        self._scored(s, fid, entry["scores"], self._looks(entry))

    def _cards(self, s: Season) -> None:
        """One piece of reading a season's title cards a turn: the setup, then each file of the
        survey (read right through), then the places the cards are learned, then each other file
        at those places. Anything that goes wrong is said and the season goes on without cards:
        no card is no evidence, never a mismatch."""
        if s.card_engine is None:
            s.card_models = self.vision
            if s.card_models:
                s.card_engine, s.card_vision = vision.engine(s.card_models), True
            else:
                try:
                    s.card_engine = ocr.engine(self.ocr_run)
                except ocr.OcrError as exc:
                    self._no_cards(s, str(exc))
                    return
            s.card_forms = cards.title_forms({eid: e["title"] for eid, e in s.episodes.items()})
            s.card_files = [fid for fid, f in sorted(s.files.items())
                            if len(f["episodes"]) <= cards.MAX_STORIES
                            and any(eid in s.card_forms for eid in f["episodes"])]
            for fid in s.card_files:
                size = s.files[fid]["size"]
                kept = (state.read_cards(state.cards_path(self.cfg.verify_file, fid, size),
                                         s.card_engine) if size else None)
                s.card_frames[fid] = kept or []
            n = len(s.card_files)
            picks = {round(i * (n - 1) / max(min(cards.SURVEY_FILES, n) - 1, 1))
                     for i in range(min(cards.SURVEY_FILES, n))}
            s.card_survey = [s.card_files[i] for i in sorted(picks)]
            if not s.card_files:
                self._no_cards(s, "no episode here has a title that can be read off a card")
            return
        if s.card_stage == "survey":
            if s.card_survey:
                fid = s.card_survey.pop(0)
                if self._card_read(s, fid, survey=True):
                    s.card_survey.insert(0, fid)
                else:
                    s.card_done.append(fid)
                return
            surveyed = {fid: (s.card_lengths[fid], self._card_seen(s, s.card_frames[fid]))
                        for fid in s.card_done if fid in s.card_lengths}
            s.card_slots = cards.slots(surveyed, s.card_forms,
                                       {fid: s.files[fid]["episodes"] for fid in surveyed})
            # a vision model reads every file's opening, so a season with no slot still has one
            if not s.card_slots and not s.card_vision:
                self._no_cards(s, "no title cards found" if len(surveyed) >= cards.SLOT_SUPPORT
                               else "too few files to find where the cards are")
                return
            s.card_stage = "slots"
            s.card_todo = [fid for fid in s.card_files if fid not in s.card_done]
            return
        if s.card_todo:
            fid = s.card_todo.pop(0)
            if self._card_read(s, fid, survey=False):
                s.card_todo.insert(0, fid)
            else:
                s.card_done.append(fid)
            return
        s.phase = "subtitles"

    def _no_cards(self, s: Season, why: str) -> None:
        s.card_slots = None
        s.card_todo, s.card_survey = [], []
        self.store.say(f"season {s.number}: no title cards ({why})")
        s.phase = "subtitles"

    def _card_read(self, s: Season, fid: int, survey: bool) -> bool:
        """A piece of one file's frames read (at most cards.CHUNK_FRAMES, so a turn stays well
        inside QUIET): the survey's every two seconds right through, else the slots', leaving out
        the seconds already read. What was read is kept by file id and size after each piece, so
        a file stopped half way, or failing part way, is not read again from its start. Whether
        there is more of the file to read."""
        f = s.files[fid]
        path = library_file(f["path"], self.roots)
        if path is None:
            s.card_said[fid] = "not a file this container can read inside Sonarr's root folders"
            return False
        if not f["size"]:
            s.card_said[fid] = "Sonarr did not give the file's size"
            return False
        try:
            length = s.card_lengths.get(fid) or ocr.duration(path, self._beating(self.run))
            s.card_lengths[fid] = length
            times = self._card_times(s, fid, length, survey)
            if not times:
                return False
            piece = times[:cards.CHUNK_FRAMES]
            self.store.save()
            if s.card_vision:
                try:
                    s.card_frames[fid] += vision.frames(
                        path, piece, vision.spaced(s.card_models, self.cfg.verify.openrouter_gap),
                        self._beating(self.run), self._beating(self.vision_post), self.sleep)
                except vision.VisionBusy as exc:
                    # every model busy: what was read is kept, and the same file is read again
                    # next turn, nothing said (a busy gate is not a failed file)
                    s.card_frames[fid] += exc.done
                    self._card_keep(s, fid)
                    self._silent = self._silent + 1 if exc.silent else 0
                    if self._silent < SILENT_TURNS:
                        return True
                    self._no_cards(s, "the vision model isn't answering")
                    return False
                except vision.VisionError as exc:
                    # what the model did read is kept: the rest is read on a later check
                    s.card_frames[fid] += exc.done
                    self._card_keep(s, fid)
                    s.card_said[fid] = str(exc)
                    self._silent = 0
                    return False
                self._silent = 0
            else:
                step = cards.SURVEY_EVERY if survey else cards.SLOT_EVERY
                s.card_frames[fid] += ocr.frames(path, piece, step, self._beating(self.run),
                                                    self._beating(self.ocr_run))
            self._card_keep(s, fid)
            return bool(self._card_times(s, fid, length, survey))
        except ocr.OcrError as exc:
            s.card_said[fid] = str(exc)
            return False

    def _card_times(self, s: Season, fid: int, length: float, survey: bool) -> list:
        """The seconds of one file still to read: the survey's every two right through, else the
        slots' (and a vision model's opening), and for a vision model the seconds either side of
        any of those that read something, at most cards.SECOND_READS of them a file. A second
        read is never a reason for another."""
        frames = s.card_frames[fid]
        have = {fr["t"] for fr in frames}
        opening = cards.OPENING if s.card_vision else 0.0
        first = set(cards.survey_times(length) if survey
                    else cards.wanted(s.card_slots or [], length, set(), opening))
        wanted = first - have
        if s.card_vision:
            beside = cards.neighbours([fr for fr in frames if fr["t"] in first], length, have | wanted)
            spent = len(have - first - set(cards.survey_times(length)))
            wanted |= set(beside[:max(cards.SECOND_READS - spent, 0)])
        return sorted(wanted)

    def _card_keep(self, s: Season, fid: int) -> None:
        f = s.files[fid]
        state.write_cards(state.cards_path(self.cfg.verify_file, fid, f["size"]),
                          s.card_engine, s.card_frames[fid])

    @staticmethod
    def _card_seen(s: Season, frames: list) -> list:
        """The frames as they count: a vision model's lines only where a second read agrees."""
        return cards.agreed(frames) if s.card_vision else frames

    def _cards_raw(self, s: Season) -> dict:
        """{file id: {episode id: [similarity, seconds, text]}} for each file with frames inside
        a slot, once the text most of the season shows is taken out (cards.common)."""
        if not s.card_slots and not s.card_vision:
            return {}
        opening = cards.OPENING if s.card_vision else 0.0
        inside = {}
        for fid in s.card_files:
            path = library_file(s.files[fid]["path"], self.roots)
            try:
                length = s.card_lengths.get(fid) or (ocr.duration(path, self.run) if path else 0)
            except ocr.OcrError:
                continue
            kept = cards.in_slots(self._card_seen(s, s.card_frames.get(fid) or []),
                                  s.card_slots or [], length, opening)
            if kept:
                inside[fid] = kept
        drop = cards.common(inside)
        return {fid: cards.reads(cards.without(frames, drop), s.card_forms)
                for fid, frames in inside.items()}

    def _subtitles(self, s: Season) -> None:
        for fid, f in s.files.items() if self._on("subtitles") else ():
            path = library_file(f["path"], self.roots)
            beside = dialogue.subtitles_beside(path) if path else None
            # before it is read, so one replaced meanwhile is not taken for the one read
            mark = dialogue.file_mark(beside) if beside else None
            text = dialogue.read_subtitles(beside) if beside else None
            if text:
                s.texts[fid] = text
                s.subtitle_files[fid] = mark
                s.subtitles_raw[fid] = s.descriptions.scores(text)
        s.phase = "speech"
        first = v.judge_season(self._claims(s), s.stills_raw, s.subtitles_raw, {})
        wanted = sorted({r["file"] for r in first.values() if r["speech"]})
        s.speech_todo = []
        for fid in wanted:
            cached = self._transcript(s, fid)
            if cached is not None:
                s.hear(fid, cached)
                s.texts.setdefault(fid, cached)
                s.stt_used = True
            elif self._stt():
                s.speech_todo.append(fid)
        have = len(set(s.subtitles_raw) | set(s.audio_raw) | set(s.speech_todo))
        if self._stt() and (wanted or s.subtitles_raw):
            # each description is judged against how it scores on the season's other files, so
            # dialogue that is wanted, or subtitle files there are, need a baseline of files
            # (verdict.BASELINE): files whose stills are sure are transcribed too, until it has
            # one. A season whose stills are all sure and has no subtitle files needs none
            for fid in sorted(s.files):
                if v.enough(have, len(s.files)):
                    break
                if fid in s.subtitles_raw or fid in s.audio_raw or fid in s.speech_todo:
                    continue
                cached = self._transcript(s, fid)
                if cached is not None:
                    s.hear(fid, cached)
                    s.texts.setdefault(fid, cached)
                    s.stt_used = True
                else:
                    s.speech_todo.append(fid)
                have += 1
            # a file a story past its one episode is listened to whatever its still says, for what
            # its halves are (stories.py). Its dialogue as a whole is not evidence against a still
            # that is sure: it is two episodes'
            for fid in sorted(s.files):
                if s.extra(fid) != 1 or fid in s.halves or fid in s.speech_todo \
                        or not s.two_stories(fid):
                    continue
                cached = self._transcript(s, fid)
                if cached is not None:
                    s.hear_halves(fid, cached)
                else:
                    s.halves_only.add(fid)
                    s.speech_todo.append(fid)
        if not s.speech_todo:
            s.phase = "verdict"

    @staticmethod
    def _claims(s: Season) -> dict:
        return {fid: f["episodes"] for fid, f in s.files.items()}

    def _speech(self, s: Season) -> None:
        if not s.speech_todo:
            s.phase = "verdict"
            return
        fid = s.speech_todo.pop(0)
        f = s.files[fid]
        url = self._stt()
        path = library_file(f["path"], self.roots)
        if not url or s.stt_failures >= STT_FAILURES:
            s.audio_said[fid] = "speech-to-text wasn't asked: it failed for the files before this"
        elif path is None or not f["size"]:
            s.audio_said[fid] = "not a file this container can read inside Sonarr's root folders"
        else:
            try:
                with tempfile.TemporaryDirectory(prefix="reefarr-verify-") as tmp:
                    audio = Path(tmp) / f"{fid}.ogg"
                    stream, english = stt.track(path, self._beating(self.run))
                    stt.cut(path, audio, self.stt_run, stream)
                    self.store.save()
                    got = stt.transcribe(url, audio, self.post, stt.LANGUAGE if english else None)
            except stt.SttError as exc:
                s.audio_said[fid] = str(exc)
                s.stt_failures += 1
                if s.stt_failures == STT_FAILURES:
                    self.store.say(f"speech-to-text failed twice running ({exc}); the rest of "
                                   f"season {s.number} goes without it")
            else:
                s.stt_failures = 0
                s.stt_used = True
                foreign = not english and got["language"] not in (None, stt.LANGUAGE)
                if got["text"] and not foreign:
                    state.write_transcript(
                        state.transcript_path(self.cfg.verify_file, fid, f["size"]), got["text"])
                if foreign:
                    # nor is this one kept, so the next check listens again
                    s.audio_said[fid] = "speech-to-text heard another language in it"
                elif not got["text"]:
                    s.audio_said[fid] = "speech-to-text heard nothing in it"
                elif fid in s.halves_only:
                    s.hear_halves(fid, got["text"])
                else:
                    s.hear(fid, got["text"])
                    s.texts[fid] = got["text"]
        if not s.speech_todo:
            s.phase = "verdict"

    @staticmethod
    def _found_at(s: Season, fid: int, eid: int) -> float | None:
        """Where in a file an episode's still is, in seconds, when the file plainly holds it (a
        correlation of verdict.OWN_RAW or more); None otherwise."""
        at = s.times.get(fid, {}).get(eid)
        sure = (s.stills_raw.get(fid) or {}).get(eid, -1.0) >= v.OWN_RAW
        return round(at, 3) if sure and at is not None else None

    def _verdict(self, s: Season) -> None:
        extra = {fid: s.extra(fid) for fid in s.files}
        judged = v.judge_season(self._claims(s), s.stills_raw, s.subtitles_raw, s.audio_raw,
                                self._cards_raw(s) or None, extra, s.leads, s.where())
        stories.settle(judged, self._claims(s), s.pairs(),
                       {eid: e["number"] for eid, e in s.episodes.items()})
        folder = state.pictures_dir(self.cfg.verify_file)
        idents = {eid: e["ident"] for eid, e in s.episodes.items()}
        twins = self._twins(s, idents) if self._on("same") else {}
        rows = []
        for eid, r in sorted(judged.items(), key=lambda kv: s.episodes[kv[0]]["number"]):
            e, fid = s.episodes[eid], r["file"]
            overall = r["overall"]
            other = overall["other"]
            path = library_file(s.files[fid]["path"], self.roots)
            pictures = []
            if eid in s.urls and (folder / state.picture_name(eid, "still")).is_file():
                pictures.append("still")
                at = s.times.get(fid, {}).get(eid)
                if path and at is not None and stills.picture(
                        path, folder / state.picture_name(eid, "frame"), at, self.run):
                    pictures.append("frame")
            # the file's frame beside the still of the episode it looks like, or else of the first
            # story it holds besides its own
            beside = (other if other is not None and overall["verdict"] == v.LOOKS_LIKE
                      else r["holds"][0] if r["holds"] else None)
            if beside is not None:
                at = s.times.get(fid, {}).get(beside)
                if path and at is not None and stills.picture(
                        path, folder / state.picture_name(eid, "xframe"), at, self.run):
                    pictures.append("xframe")
            card = r.get("card")
            if card and card["at"] is not None and path and stills.picture(
                    path, folder / state.picture_name(eid, "card"), card["at"], self.run):
                pictures.append("card")
            text = s.texts.get(fid, "")
            self.store.save()
            rows.append({
                "episode_id": eid, "ident": e["ident"], "title": e["title"], "file_id": fid,
                "file": str((s.files.get(fid) or {}).get("path") or "").replace("\\", "/").rsplit("/", 1)[-1],
                "verdict": overall["verdict"], "basis": overall["basis"],
                "other": idents.get(other), "other_id": other,
                "other_title": s.episodes[other]["title"] if other in s.episodes else "",
                "still": self._kind(r["still"], idents) if eid in s.views else None,
                "subtitles": self._kind(r["subtitles"], idents),
                "audio": self._kind(r["audio"], idents),
                "card": self._kind(r["card"], idents),
                "card_said": s.card_said.get(fid) or "",
                "audio_said": s.audio_said.get(fid) or "",
                "frames_said": s.decode_said.get(fid) or "",
                "size": s.files[fid]["size"],
                "subtitle_file": s.subtitle_files.get(fid),
                "seconds": s.files[fid].get("seconds"), "runtime": e.get("runtime"),
                "overlinked": s.overlinked.get(fid),
                "description": e["overview"],
                "found": s.descriptions.found(text, eid)[:state.FOUND_KEPT] if text else [],
                "pictures": pictures,
                "found_at": self._found_at(s, fid, eid),
                "holds": [{"episode_id": h, "ident": idents[h], "title": s.episodes[h]["title"],
                           "found_at": self._found_at(s, fid, h)}
                          for h in r["holds"] if h in idents][:state.SAME_KEPT],
                "stories": [{"episode_id": h, "ident": idents[h], "title": s.episodes[h]["title"],
                             "runtime": s.episodes[h].get("runtime"),
                             "found_at": self._found_at(s, fid, h)} for h in r.get("stories", [])],
                "same_video": twins.get(fid, [])[:state.SAME_KEPT]})
        # The page shows only what was found; why a file gave nothing is said here
        for what, said in (("keyframes", s.decode_said), ("audio", s.audio_said),
                           ("title card", s.card_said)):
            for fid, why in sorted(said.items()):
                log.info("verify: season %s, file %s: %s not read: %s", s.number, fid, what, why)
        wanted_speech = any(r["speech"] for r in judged.values())
        stt_said = ("used" if s.stt_used else
                    "failed" if wanted_speech and s.audio_said and self._stt() else "off")
        self._rate(s)
        self.results["seasons"][s.number] = {"checked": state.iso(self.clock()), "stt": stt_said,
                                             "same_video": self._on("same"),
                                             "cards": ("read" if s.card_slots or s.card_vision else
                                                       "none" if self._on("card") else "off"),
                                             "methods": list(self.store.data["check"]["methods"]),
                                             "roster": [{"episode_id": eid, "ident": e["ident"],
                                                         "title": e["title"],
                                                         "runtime": e.get("runtime")}
                                                        for eid, e in sorted(
                                                            s.episodes.items(),
                                                            key=lambda kv: kv[1]["number"])],
                                             "episodes": rows}
        sid = self.store.data["check"]["series_id"]
        state.write_results(state.results_path(self.cfg.verify_file, sid), self.results)
        self._summarise(sid)
        if self.seasons:
            self.season = self.seasons.pop(0)
            return
        check = self.store.data["check"]
        summary = self.store.data["series"][sid]
        counts = summary["counts"]
        twice = (f", {summary['same_video']} same video as another"
                 if summary["same_video"] else "")
        # the page's words for the verdicts, so the log and the page name a state the same way
        self.store.say(f"{check['title']}: checked; {counts[v.MATCHES]} matches, "
                       f"{counts[v.LOOKS_LIKE]} misfiled, {counts[v.SUBTITLES_ARE]} sub mismatch, "
                       f"{counts[v.CANT_TELL]} unable to determine{twice}")
        if self.cfg.split.enabled and any(e["holds"] for season in self.results["seasons"].values()
                                          for e in season["episodes"]):
            # the splitter takes the files that hold another story up when it next reads Sonarr
            split_state.ask(split_state.asks_path(self.cfg.split_file), "propose", str(sid))
        self.season, self.results = None, None
        self.store.data["check"] = None
        self.store.save()

    @staticmethod
    def _twins(s: Season, idents: dict) -> dict:
        """{file id: [{other, other_id, share, at}]}: for each file that is the same video as
        another file of the season, every episode of that other file, with the share of pictures
        that matched in order and where in this file they ran."""
        out: dict = {}
        for pair in same.compare(s.prints):
            for mine, theirs, at in ((pair["a"], pair["b"], pair["a_at"]),
                                     (pair["b"], pair["a"], pair["b_at"])):
                span = list(at) if None not in at else None
                out.setdefault(mine, []).extend(
                    {"other": idents[e], "other_id": e, "share": pair["share"], "at": span}
                    for e in s.files[theirs]["episodes"])
        return out

    @staticmethod
    def _kind(judged: dict | None, idents: dict) -> dict | None:
        if judged is None:
            return None
        return {**judged, "other": idents.get(judged["other"]),
                "rival": idents.get(judged.get("rival"))}

    def _rate(self, s: Season) -> None:
        """What the season's pieces took, added to each way of checking's time over its files
        (state._rates), for Check Series' estimate. The keyframes are the stills' when stills were
        looked at, and the prints' alone when they were not. A total past RATE_FILES is halved,
        so the estimate follows what checks take now."""
        spent, files = s.spent, len(s.files)
        if not files:
            return
        # called from the verdict, whose own time so far counts too
        parts = {"still": spent.get("stills", 0.0) + spent.get("keyframes", 0.0),
                 "card": spent.get("cards", 0.0), "subtitles": spent.get("subtitles", 0.0),
                 "audio": spent.get("speech", 0.0),
                 "base": spent.get("verdict", 0.0) + time.monotonic() - s.began}
        if not self._on("still"):
            parts["same"] = parts.pop("still")
        rates = self.store.data.setdefault("rates", {})
        for method, secs in parts.items():
            if method != "base" and not self._on(method):
                continue
            total = rates.get(method) or [0.0, 0]
            total = [total[0] + secs, total[1] + files]
            if total[1] > RATE_FILES:
                total = [total[0] / 2, total[1] / 2]
            rates[method] = total

    def _summarise(self, sid: int, results: dict | None = None, checked: str | None = None) -> None:
        """A series' counts for the page, from the check's results or from those given."""
        results = self.results if results is None else results
        counts = {k: 0 for k in v.OVERALL}
        by_subtitles = twice = 0
        over = {row.get("file_id") for season in results["seasons"].values()
                for row in season["episodes"] if row.get("overlinked")}
        used = {m for season in results["seasons"].values() for m in season.get("methods") or ()}
        for season in results["seasons"].values():
            for row in season["episodes"]:
                counts[row["verdict"]] += 1
                by_subtitles += row["verdict"] == v.MATCHES and row["basis"] == ["subtitles"]
                twice += bool(row.get("same_video"))
        self.store.data["series"][sid] = {
            "title": results["title"], "checked": checked or state.iso(self.clock()),
            "seasons": sorted(results["seasons"]), "counts": counts,
            "by_subtitles": by_subtitles, "same_video": twice, "overlinked": len(over),
            "methods": state.methods_of(sorted(used))}
        self.store.save()
