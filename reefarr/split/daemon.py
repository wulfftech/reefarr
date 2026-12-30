"""The reefarr-episodemgr container's splitter: find, measure, propose, and carry out what the page approves.

One `step` is one turn. config.yml is read again every turn, because the page and the Settings page
change it while this runs; one that won't load is said once and the last good one goes on, as the
fetch loop does. Switched off, a turn writes the heartbeat as "off", clears anything the page
asked (an approval pressed while it's off is not saved up for when it's switched on) and waits.

Switched on, a turn:
1. claims the page's asks;
2. asks Sonarr for every series' episodes and files, every FIND_EVERY or when the page (or
   verification, once a check has found such a file) asks a series to be proposed again, and keeps
   the files on more than one episode (find.py) and those on one that verification found to hold
   others (held.py);
3. works out every series' proposal from the measurements it has (rules.py), and acts on the
   asks: an approval is recorded only while the series' digest is the one the page showed;
4. carries out one file of an approved series, if there is one;
5. else measures one file that hasn't been (measure.py), so the asks are taken between files;
6. else makes the pictures for a few proposed files;
7. else writes "idle" and waits RELOAD seconds.

It never adds, edits or deletes a series. The only writes to Sonarr are the ManualImport commands
that carry out an approval.

A library path is used only when it is inside one of Sonarr's root folders as this container sees
them (the library is mounted read-only at the path Sonarr has it), has no ".." in it, and is a
regular file there.
"""

from __future__ import annotations

import datetime as dt
import logging
import os
import time
from dataclasses import asdict
from pathlib import Path

from ..config import Config, SplitRule
from ..sonarr import Sonarr
from . import find, held, measure, pictures, rules, smart, state

log = logging.getLogger(__name__)

RELOAD = 60
# how long .split.json may go unwritten before the page says the container isn't answering and
# Docker calls it unhealthy. A turn writes it at least once; one file's measurement or cut is the
# longest a turn takes, and the longest file in the library measures in well under this
QUIET = dt.timedelta(minutes=15)
FIND_EVERY = dt.timedelta(hours=6)
PICTURE_FILES_PER_TURN = 5
NOT_MEASURED = "not measured yet"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def quiet(data: dict, now: dt.datetime) -> bool:
    """Whether `.split.json`, as state.read gives it, has gone unwritten for longer than QUIET,
    or was never written."""
    updated = data.get("updated")
    if updated is None:
        return True
    return now - dt.datetime.fromisoformat(updated) > QUIET


def library_file(path, roots: list) -> str | None:
    """`path` as this container may open it, or None: absolute, with no ".." in it, inside one of
    Sonarr's root folders once links are followed, and a regular file."""
    if not isinstance(path, str) or not path or "\x00" in path or not os.path.isabs(path):
        return None
    if ".." in Path(path).parts:
        return None
    real = os.path.realpath(path)
    for root in roots:
        if not isinstance(root, str) or not root:
            continue
        top = os.path.realpath(root)
        try:
            inside = os.path.commonpath([real, top]) == top and real != top
        except ValueError:
            continue
        if inside and os.path.isfile(real):
            return real
    return None


def file_digest(proposal) -> str:
    """One file's own digest: what an approval of it is held to when it is carried out."""
    return rules.digest([proposal])


class Daemon:
    def __init__(self, config_path, cfg: Config, *, clock=_now, sleep=time.sleep, sonarr_for=None,
                 run=None, flow=None):
        self.config_path = config_path
        self.cfg = cfg
        self.clock = clock
        self.sleep = sleep
        self.sonarr_for = sonarr_for or (lambda c: Sonarr(c.sonarr_url, c.sonarr_api_key))
        self.run = run or measure._run
        # carries out one approved file: flow(daemon, sonarr, series_id, file) -> bool. The
        # Sonarr flow (flow.py) in the container; None before it is wired in, or in a test
        self.flow = flow
        self.store = state.Store(cfg.split_file, clock=clock)
        # whether the file the last process left in flight, if it did, has been seen to
        self.picked_up = False
        self.cache_path = measure.cache_path(cfg.split_file)
        self.cache = measure.read_cache(self.cache_path)
        self.found: dict = {}
        self.found_at: dt.datetime | None = None
        # the series the last find has no answer about, as against ones Sonarr no longer lists or
        # has no such file in
        self.unanswered: set = set()
        self.roots: list = []
        self.refused: str | None = None
        self.proposals: dict = {}
        # (file id, its cuts) whose pictures were tried this process: a picture ffmpeg can't make
        # is tried again once the cuts move or the container restarts, not every turn
        self.pictures_tried: set = set()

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
                log.warning("the splitter's turn failed", exc_info=True)
                self.store.say(f"a turn failed ({type(exc).__name__}); trying again in a minute")
                self.sleep(RELOAD)

    def step(self) -> str:
        self._reload()
        if self.flow is not None and not self.picked_up:
            self.flow.pick_up(self)
            self.picked_up = True
        asks_file = state.asks_path(self.cfg.split_file)
        if not self.cfg.split.enabled:
            state.take_asks(asks_file)
            self.store.state("off")
            self.sleep(RELOAD)
            return "off"
        sonarr = self.sonarr_for(self.cfg)
        asks = state.take_asks(asks_file)
        now = self.clock()
        if asks["propose"] or self.found_at is None or now - self.found_at >= FIND_EVERY:
            self.find(sonarr)
            self.found_at = now
        self.propose_all()
        self.act(asks, sonarr)
        # once more, so a withdrawal or an approval is said in each series' state this turn
        self.propose_all()
        if self.split_next(sonarr):
            return "splitting"
        target = self.next_to_measure()
        if target is not None:
            self.measure_one(*target)
            self.propose_all()
            return "measuring"
        if self.pictures_next():
            return "pictures"
        self.store.state("idle")
        self.sleep(RELOAD)
        return "idle"

    # ── 2. find ─────────────────────────────────────────────────────────────

    def find(self, sonarr) -> None:
        """Every series' files on more than one episode, from Sonarr. A series Sonarr doesn't
        answer for is kept as it was found last time, or as `.split.json` has it when nothing has
        been found since the container started. A library with no series in it is no answer
        about any."""
        self.store.state("measuring", "asking Sonarr which files hold more than one episode")
        self.roots = [r.get("path") for r in sonarr.root_folders() or [] if isinstance(r, dict)]
        library = sonarr.all_series()
        if not isinstance(library, list) or not library:
            log.warning("Sonarr listed no series: keeping what was found before")
            self.unanswered = set(self.store.data["series"]) - set(self.found)
            return
        found, unanswered = {}, set()
        for s in library:
            sid = s.get("id") if isinstance(s, dict) else None
            if isinstance(sid, bool) or not isinstance(sid, int):
                continue
            try:
                episodes, files = sonarr.episode_rows(sid), sonarr.episode_files(sid)
            except Exception as exc:  # noqa: BLE001 - one series Sonarr won't answer for
                log.warning("Sonarr didn't answer for series %s: %s", sid, type(exc).__name__)
                if sid in self.found:
                    found[sid] = self.found[sid]
                else:
                    unanswered.add(sid)
                continue
            mapped = find.candidates(sid, episodes, files)
            got = mapped + held.candidates(sid, episodes, files, self._verified(sid),
                                           {c.file_id for c in mapped})
            if got:
                tvdb = s.get("tvdbId")
                found[sid] = {"title": str(s.get("title") or ""),
                              "tvdb": tvdb if isinstance(tvdb, int) and not isinstance(tvdb, bool) else None,
                              "candidates": got,
                              "refs": find.references(s.get("runtime"), files, got)}
        self.found, self.unanswered = found, unanswered

    def _verified(self, sid: int) -> dict:
        """What verification last found in the series: no seasons where it never checked it."""
        # verify/ imports this module for library_file, so it is imported here and not above
        from ..verify import state as verified
        return verified.read_results(verified.results_path(self.cfg.verify_file, sid))

    # ── 3. propose, and the page's asks ────────────────────────────────────

    def rule_for(self, info: dict) -> SplitRule:
        return self.cfg.split.series.get(info["tvdb"]) or SplitRule()

    def _measured(self, c) -> dict | None:
        entry = self.cache.get(c.file_id)
        return entry if entry is not None and entry["size"] == c.size else None

    def proposal_for(self, info: dict, c):
        """(fit, Proposal) for one candidate, as its series' rule has it now."""
        m = self._measured(c)
        length = c.length or (m.get("duration") if m and "error" not in m else None)
        n = len(c.episodes)
        fit = find.fit(length, n, info["refs"])
        if c.blocked:
            return fit, rules.Proposal(c.file_id, reason=c.blocked)
        if fit == "short":
            per = rules.clock(length / n)
            return fit, rules.Proposal(c.file_id, reason=f"too short for {n} episodes: {per} an episode")
        if c.size is None:
            # nothing to tell a changed file by, so nothing a measurement could be kept against
            return fit, rules.Proposal(c.file_id, reason="Sonarr gives no size for the file")
        if m is None:
            return fit, rules.Proposal(c.file_id, reason=NOT_MEASURED)
        p = rules.propose(c.file_id, m, n, self.rule_for(info), self.cfg.split.lead_seconds,
                          self.cfg.split.smart_cut)
        if c.linked is not None and p.proposed:
            if (why := held.misplaced(c, p.pieces)) is not None:
                return fit, rules.Proposal(c.file_id, reason=why)
        p.onto = [e.id for e in c.episodes]
        p.replaces = [[r["id"], r["file_id"]] for r in c.replaces]
        return fit, p

    def entry_for(self, sid: int, info: dict) -> dict:
        old = self.store.data["series"].get(sid) or {}
        old_files = {f["file_id"]: f for f in old.get("files", [])}
        rule = self.rule_for(info)
        files, proposals = [], {}
        for c in info["candidates"]:
            fit, p = self.proposal_for(info, c)
            proposals[c.file_id] = p
            cuts = [asdict(cut) for cut in p.cuts]
            before = {cut["k"]: cut for cut in old_files.get(c.file_id, {}).get("cuts", [])}
            for cut in cuts:
                kept = before.get(cut["k"])
                same = kept is not None and all(kept[key] == cut[key]
                                                for key in ("start", "end", "black", "kind"))
                cut["pictures"] = kept["pictures"] if same else []
            files.append({"file_id": c.file_id, "ident": c.ident, "fit": fit, "length": c.length,
                          "size": c.size, "proposed": p.proposed, "reason": p.reason,
                          "left_out": c.file_id in rule.leave_out, "done": False,
                          "digest": file_digest(p) if p.proposed else None,
                          "episodes": [{"id": e.id, "ident": e.ident, "title": e.title}
                                       for e in c.episodes],
                          "cuts": cuts, "pieces": p.pieces, "held": c.linked is not None,
                          "blocked": c.blocked is not None, "replaces": c.replaces})
        self.proposals[sid] = proposals
        offered = [p for fid, p in proposals.items() if p.proposed and fid not in rule.leave_out]
        digest = rules.digest(offered)
        approved_files = {fid: d for fid, d in old.get("approved_files", {}).items()
                          if fid in proposals and proposals[fid].proposed
                          and fid not in rule.leave_out and file_digest(proposals[fid]) == d}
        # a file split is taken out of the approval by the flow as it lands, so what is left to
        # drop here is a file whose cuts moved (a rule changed, or the file was measured again)
        # or one the operator has ignored since
        dropped = set(old.get("approved_files", {})) - set(approved_files)
        ignored = {fid for fid in dropped if fid in rule.leave_out}
        if dropped - ignored:
            self.store.say(f"{info['title']}: {len(dropped - ignored)} approved file"
                           f"{'s' if len(dropped - ignored) != 1 else ''} changed since the approval "
                           "and won't be split without a new one")
        if ignored:
            self.store.say(f"{info['title']}: {len(ignored)} approved file"
                           f"{'s' if len(ignored) != 1 else ''} ignored since the approval, so "
                           "not split")
        stopped = any(r["series_id"] == sid for r in self.store.data["stopped"])
        flight = self.store.data["flight"]
        fitting = [f for f in files if f["fit"] != "short"]
        unmeasured = [f for f in fitting if f["reason"] == NOT_MEASURED]
        if stopped:
            series_state = "needs attention"
        elif flight is not None and flight["series_id"] == sid:
            series_state = "splitting"
        elif approved_files:
            series_state = "approved"
        elif fitting and len(unmeasured) == len(fitting):
            series_state = "not measured"
        elif unmeasured:
            series_state = "measuring"
        elif offered:
            series_state = "to approve"
        else:
            series_state = "nothing to split"
        return {"title": info["title"], "tvdb": info["tvdb"], "rule": rule.rule,
                "state": series_state, "digest": digest if offered else None,
                "approved": old.get("approved") if approved_files else None,
                "approved_at": old.get("approved_at") if approved_files else None,
                "approved_files": approved_files, "files": files}

    def _cant_match(self) -> dict:
        """{what a smart cut can't match: {(series, file): (title, reason)}} of the files the
        entries leave out for it."""
        out: dict = {}
        for sid, entry in self.store.data["series"].items():
            for f in entry["files"]:
                reason = f.get("reason") or ""
                if not f.get("proposed") and smart.REFUSED in reason:
                    why = reason[reason.index(smart.REFUSED):]
                    out.setdefault(why, {})[sid, f["file_id"]] = (entry["title"], reason)
        return out

    def propose_all(self) -> None:
        before = self._cant_match()
        for sid, info in self.found.items():
            entry = self.entry_for(sid, info)
            if entry != self.store.data["series"].get(sid):
                self.store.series(sid, entry)
        # one line for each thing that can't be matched, however many files have it: the log is
        # short, and files are measured one at a time
        for why, files in self._cant_match().items():
            if not files.keys() - before.get(why, {}).keys():
                continue
            ((_, fid), (title, reason)), *more = files.items()
            self.store.say(f"{len(files)} files left out: {why}" if more
                           else f"{title} file {fid}: {reason}", replacing=why)
        for sid in set(self.store.data["series"]) - set(self.found) - self.unanswered:
            # no file of it is on more than one episode now: split, or fixed in Sonarr
            entry = self.store.data["series"][sid]
            if entry["state"] != "done" or entry["files"]:
                self.store.series(sid, {**entry, "state": "done", "files": [], "digest": None,
                                        "approved": None, "approved_at": None,
                                        "approved_files": {}})

    def act(self, asks: dict, sonarr) -> None:
        series = self.store.data["series"]
        for key in asks["approve"]:
            sid_text, _, digest = key.partition(":")
            sid = int(sid_text)
            entry = series.get(sid)
            if entry is None or entry["digest"] != digest or sid not in self.found:
                title = entry["title"] if entry else f"series {sid}"
                self.store.say(f"{title}: the approval was for a proposal that has changed since, "
                               "so nothing was approved")
                continue
            rule = self.rule_for(self.found[sid])
            approved = {fid: file_digest(p) for fid, p in self.proposals[sid].items()
                        if p.proposed and fid not in rule.leave_out}
            self.store.series(sid, {**entry, "approved": digest,
                                    "approved_at": state.iso(self.clock()),
                                    "approved_files": approved, "state": "approved"})
            self.store.say(f"{entry['title']}: approved, {len(approved)} file"
                           f"{'s' if len(approved) != 1 else ''} to split")
        self.approve_files(asks["approve_files"])
        for key in asks["withdraw"]:
            sid = int(key)
            entry = series.get(sid)
            if entry is not None and entry["approved_files"]:
                self.store.series(sid, {**entry, "approved": None, "approved_at": None,
                                        "approved_files": {}})
                self.store.say(f"{entry['title']}: approval withdrawn")
        for kind in ("put_back", "carry_on"):
            for key in asks[kind]:
                if self.flow is None:
                    self.store.say(f"file {key}: {kind.replace('_', ' ')} isn't in this build")
                else:
                    getattr(self.flow, kind)(self, sonarr, int(key))

    def approve_files(self, keys: list) -> None:
        """Each "<series>:<file>:<digest>" ask approves that one file, while it is still proposed,
        not left out, and its cuts are the ones whose digest the page held. What is already
        approved stays. The series' `approved_at` is stamped by the first file of a run of
        approvals, so the series go in the order their first file was ticked, and a later tick
        in a series already waiting does not send it to the back."""
        wanted: dict = {}
        for key in keys:
            sid_text, fid_text, digest = key.split(":")
            wanted.setdefault(int(sid_text), []).append((int(fid_text), digest))
        for sid, files in wanted.items():
            entry = self.store.data["series"].get(sid)
            if entry is None or sid not in self.found:
                self.store.say(f"series {sid}: the approval was for a series that is no longer "
                               "listed, so nothing was approved")
                continue
            rule = self.rule_for(self.found[sid])
            approved = dict(entry["approved_files"])
            added, stale = 0, 0
            for fid, digest in files:
                proposal = self.proposals.get(sid, {}).get(fid)
                if fid in approved:
                    continue
                if (proposal is None or not proposal.proposed or fid in rule.leave_out
                        or file_digest(proposal) != digest):
                    stale += 1
                    continue
                approved[fid] = digest
                added += 1
            if added:
                self.store.series(sid, {**entry, "approved_files": approved, "state": "approved",
                                        "approved": entry["approved"] or entry["digest"],
                                        "approved_at": entry["approved_at"] if entry["approved_files"]
                                        else state.iso(self.clock())})
                self.store.say(f"{entry['title']}: {added} file{'s' if added != 1 else ''} approved, "
                               f"{len(approved)} to split")
            if stale:
                self.store.say(f"{entry['title']}: {stale} file{'s' if stale != 1 else ''} changed "
                               "since the page showed them, so not approved")

    # ── 4. split ────────────────────────────────────────────────────────────

    def split_next(self, sonarr) -> bool:
        """One approved file carried out, if there is one and the flow is wired in. Series go in
        the order they were approved; a series with a stopped file waits for it, and one with no
        answer from Sonarr since the container started waits for one."""
        if self.flow is None:
            return False
        waiting = sorted(((entry["approved_at"] or "", sid) for sid, entry in
                          self.store.data["series"].items()
                          if entry["approved_files"] and entry["state"] != "needs attention"
                          and sid in self.found))
        for _, sid in waiting:
            entry = self.store.data["series"][sid]
            for f in entry["files"]:
                if f["file_id"] in entry["approved_files"]:
                    return self.flow.split(self, sonarr, sid, f)
        return False

    # ── 5. measure ──────────────────────────────────────────────────────────

    def next_to_measure(self):
        """(series id, candidate) for the next file to measure, or None. A file too short for what
        it's mapped to is never measured: it is a mapping problem, not a split. Files never
        measured go first; after them a file whose proposal waits on a new measurement
        (rules.Proposal.remeasure)."""
        now = self.clock()
        again = None
        for sid, info in self.found.items():
            for c in info["candidates"]:
                if c.length and find.fit(c.length, len(c.episodes), info["refs"]) == "short":
                    continue
                if c.size is None or c.blocked:
                    continue
                if measure.wanted(self.cache.get(c.file_id), c.size, now):
                    return sid, c
                proposal = self.proposals.get(sid, {}).get(c.file_id)
                if again is None and proposal is not None and proposal.remeasure:
                    again = sid, c
        return again

    def measure_one(self, sid: int, c) -> None:
        info = self.found[sid]
        todo = sum(1 for i in self.found.values() for x in i["candidates"]
                   if not x.blocked
                   and measure.wanted(self.cache.get(x.file_id), x.size, self.clock()))
        done = sum(len(i["candidates"]) for i in self.found.values()) - todo
        self.store.state("measuring", f"{info['title']} {c.ident}", done, done + todo)
        path = library_file(c.path, self.roots)
        now = self.clock()
        if path is None or c.size is None:
            entry = {"size": c.size or 1, "measured": state.iso(now),
                     "error": "not a file this container can read inside Sonarr's root folders"}
        else:
            entry = measure.measured(path, len(c.episodes), c.size, now, self.run)
        self.cache[c.file_id] = entry
        self.cache = {fid: e for fid, e in self.cache.items()
                      if any(fid == x.file_id for i in self.found.values() for x in i["candidates"])}
        measure.write_cache(self.cache_path, self.cache)

    # ── 6. pictures ─────────────────────────────────────────────────────────

    def pictures_next(self) -> bool:
        folder = state.pictures_dir(self.cfg.split_file)
        made = 0
        for sid, entry in list(self.store.data["series"].items()):
            if entry["state"] not in ("to approve", "approved") or sid not in self.found:
                continue
            paths = {c.file_id: c.path for c in self.found[sid]["candidates"]}
            changed = False
            for f in entry["files"]:
                if not f["proposed"] or all(cut["pictures"] for cut in f["cuts"]):
                    continue
                tried = (f["file_id"], tuple((c["k"], c["start"], c["end"]) for c in f["cuts"]))
                path = library_file(paths.get(f["file_id"]), self.roots)
                if path is None or tried in self.pictures_tried:
                    continue
                self.pictures_tried.add(tried)
                self.store.state("idle", f"making pictures for {entry['title']} {f['ident']}")
                pictures.clear(folder, f["file_id"])
                for cut in f["cuts"]:
                    cut["pictures"] = pictures.make(path, f["file_id"], cut, folder, self.run)
                changed = True
                made += 1
                if made >= PICTURE_FILES_PER_TURN:
                    break
            if changed:
                self.store.series(sid, entry)
            if made >= PICTURE_FILES_PER_TURN:
                break
        return made > 0
