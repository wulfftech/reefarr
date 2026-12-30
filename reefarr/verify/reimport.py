"""Reimport: put files the verification found on the wrong episode onto the episode each one is.

The operator ticks the files of a season on the series' page that have a "looks like" row, each with
the episode it is to go to (the suggested one, or another from the season; a file on more than one
episode, a two-story file, has one target for each episode it is on), and presses Reimport
Selected. One press is one job, so a swap (A's file is B and B's file is A) is carried out as one:
both copies are held before either is imported. The steps follow the splitter's (split/flow.py), which first
ran this way through Sonarr on 2026-11-06:

  check     Sonarr still has each file under the id, path and size the check saw, on exactly the
            episodes the check saw it on, the episodes it goes to are in the series (one season,
            in order, not the file's own), the file is one this container can read, staging
            is there to write to, each target has the file it had when it was checked, or none if it
            had none, and a file the job replaces leaves no episode without one and goes to Sonarr's
            recycle bin
  hold      a copy of every file of the job in the job's own folder in staging, before anything is
            imported
  name      each copy named "<scene name, its episode tag replaced>" or "<series> - SxxEyy -
            <title>" for the episode it goes to (SxxEyy-Ezz for the consecutive episodes of a
            two-story file, SxxEyyEww where they are not consecutive); Sonarr's parse has to read
            exactly those episodes back
  preview   Sonarr's manual import preview of the job's folder; any rejection that is not Sonarr
            guarding the file that is there (EXPECTED) stops the job
  import    one ManualImport command, each copy onto exactly its episodes at its original's
            quality, languages and release group, importMode move. Sonarr renames it to its
            naming scheme and recycles the file each episode had
  confirm   each target episode now has a file of the copy's size, which is not the file it had
            (and one file, where a copy went onto several episodes)
  release   an original left on an episode that is not itself a target of the job is deleted
            through Sonarr (its recycle bin); that episode is then missing, and the fetch loop or
            Sonarr's own search fills it in as for any missing episode. Nothing is searched for here
  clean up  the job's folder in staging

The release comes after the confirm, and not before it: an original is deleted only once Sonarr
has been seen to hold its copy on the other episode.

The library is mounted read-only in this container. The only thing written is the copies under
staging; every change to the library is Sonarr's own import or delete.

A failure before the import changes nothing in Sonarr: the job is dropped, said in the log and on
the page, and its folder cleared. A failure at the import or after it stops the job where it
is: the copies stay, and the page and the log say which episode has which file now and where the
copies are. Nothing is undone by itself.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from ..split import flow
from ..split.daemon import library_file
from ..split.flow import Skip, Stop
from . import state

log = logging.getLogger(__name__)

IMPORT_TIMEOUT = 1800
POLL = 5
# what Sonarr's manual import preview says of a file for an episode that already has one, as far
# as it has been seen to: the upgrade rules refusing a file they judge no better. The ManualImport
# command does not apply them (it is how an operator imports a worse file on purpose), so these
# are expected and the job goes on. So is a target whose file is on more episodes than the copy: the
# check has made sure each of them gets a file from the job, or the file there is one the job moves,
# whose episodes are left missing as the release says. Any other reason stops the job before anything
# changed
EXPECTED = (flow.EXPECTED, *flow.UPGRADE)
_EXT = re.compile(r"\A\.[A-Za-z0-9]{1,8}\Z")
# a scene name's episode tag, alone or as a range: S01E03, S06E01E02, S09E23-E24, S03E03-04
_TAG = re.compile(r"(?i)S\d{1,2}E\d{1,3}(?:-?E\d{1,3}|-\d{1,3}(?!\d))*")
JOB = "job.json"
# files of a stopped job the page lists by name, and episodes it says the file of
REPORT_MOVES = 5


@dataclass
class Move:
    """One file of the job, with its `source_ids` and `target_ids` each in episode order. There are
    as many targets as sources, or two where the file is on one episode and holds two stories."""
    file_id: int
    source_ids: list
    sources: list
    target_ids: list
    targets: list
    season: int
    numbers: list
    titles: list
    target_had: dict
    original: dict
    path: str = ""
    size: int = 0
    copy: Path | None = None
    name: str = ""
    row: dict = field(default_factory=dict)

    @property
    def source(self) -> str:
        return "+".join(self.sources)

    @property
    def target(self) -> str:
        return "+".join(self.targets)


def folder_for(cfg, job: str) -> Path:
    """The job's own folder under staging: `.reimport/<job>`, a name made of digits and a dash."""
    return Path(cfg.staging_dir) / ".reimport" / job


def sonarr_folder_for(cfg, job: str) -> str:
    return f"{cfg.sonarr_staging_dir}/.reimport/{job}"


def episode_tag(season: int, numbers: list) -> str:
    """S06E11 for one episode, S06E11-E12 for consecutive ones (Sonarr reads a range), S06E11E13
    where they are not."""
    first = f"S{season:02d}E{numbers[0]:02d}"
    if len(numbers) == 1:
        return first
    if numbers == list(range(numbers[0], numbers[0] + len(numbers))):
        return f"{first}-E{numbers[-1]:02d}"
    return first + "".join(f"E{n:02d}" for n in numbers[1:])


def copy_name(scene: str | None, series_title: str, season: int, numbers, titles) -> str:
    """The name a copy is handed to Sonarr under, without its extension: the original's scene
    name with its episode tag made the targets', so its custom formats score what the original's
    did, or "<series> - SxxEyy - <title>" when there is no tag to replace. `numbers` and `titles`
    are one episode's, or a list of the several a two-story file goes onto."""
    numbers = [numbers] if isinstance(numbers, int) else list(numbers)
    titles = [titles] if isinstance(titles, str) else list(titles)
    tag = episode_tag(season, numbers)
    if scene and _TAG.search(scene):
        return flow._UNSAFE.sub("", _TAG.sub(tag, scene, count=1)).strip() or tag
    return flow._UNSAFE.sub("", f"{series_title} - {tag} - {' + '.join(titles)}").strip(" .-") or tag


def _int(value) -> int | None:
    return value if type(value) is int and value >= 0 else None


def _episode_order(e: dict) -> tuple:
    """A results row's place in its season, from its ident ("6x14")."""
    season, _, number = e["ident"].partition("x")
    return int(season), int(number)


class Reimport:
    """Wired into the Daemon: `run` is one job, one turn."""

    def __init__(self, daemon):
        self.d = daemon
        self.imported = False
        # {episode id: its file id, 0 for none}, as Sonarr had it at the check
        self.on: dict = {}

    # ── one job ─────────────────────────────────────────────────────────────

    def run(self, sonarr, series_id: int, pairs: list) -> None:
        d = self.d
        store = d.store
        results = state.read_results(state.results_path(d.cfg.verify_file, series_id))
        title = results["title"] or f"series {series_id}"
        job = f"{series_id}-{int(d.clock().timestamp())}"
        folder = folder_for(d.cfg, job)
        self.imported = False
        moves: list[Move] = []
        store.state("reimporting", f"{title}: checking {len(pairs)} file{'s' if len(pairs) != 1 else ''}")
        store.reimport_began(series_id=series_id, title=title, state="running", step="check", said="",
                             started=state.iso(d.clock()), moves=[], report=[])
        try:
            moves = self._check(sonarr, series_id, pairs, results)
            store.reimport(moves=[{"file_id": m.file_id, "from": m.source, "to": m.target}
                                  for m in moves])
            self._hold(folder, job, moves)
            self._name(sonarr, series_id, title, moves)
            self._preview(sonarr, job, moves)
            self._import(sonarr, series_id, job, moves)
            self._confirm(sonarr, series_id, moves)
            self._mark(series_id, moves)
            self._release(sonarr, series_id, moves)
        except Skip as exc:
            self._skipped(title, folder, exc)
            return
        except Stop as exc:
            self._stopped(sonarr, series_id, title, folder, moves, exc)
            return
        except Exception as exc:  # noqa: BLE001 - Sonarr or the disk failing mid-job
            log.warning("a reimport failed", exc_info=True)
            step = (store.data["reimport"] or {}).get("step") or "check"
            why = f"{type(exc).__name__}"
            if self.imported:
                self._stopped(sonarr, series_id, title, folder, moves, Stop(step, why))
            else:
                self._skipped(title, folder, Skip(step, why))
            return
        self._step("clean up", "staging cleared")
        shutil.rmtree(folder, ignore_errors=True)
        store.reimport_ended()
        store.say(f"{title}: reimported " + ", ".join(f"{m.source} as {m.target}" for m in moves))

    def _step(self, step: str, said: str = "") -> None:
        self.d.store.reimport(step=step, said=said)
        self.d.store.state("reimporting", f"{(self.d.store.data['reimport'] or {}).get('title', '')}: "
                                          f"{step}" + (f", {said}" if said else ""))

    # ── 1. check ────────────────────────────────────────────────────────────

    def _check(self, sonarr, series_id, pairs, results) -> list[Move]:
        d = self.d
        self._step("check", "asking Sonarr")
        # every row of each file the check judged, in episode order; a file is on offer when any
        # of its rows looks like another episode
        listed = {}
        for season in results["seasons"].values():
            for e in season["episodes"]:
                if e["file_id"] is not None:
                    listed.setdefault(e["file_id"], []).append(e)
        for fid in listed:
            listed[fid].sort(key=_episode_order)
        # {episode id: its file} as the check saw it, which is what the operator chose from
        had = {e["episode_id"]: fid for fid, seen in listed.items() for e in seen}
        rows = {r.get("id"): r for r in sonarr.episode_rows(series_id) or [] if isinstance(r, dict)}
        roots = [r.get("path") for r in sonarr.root_folders() or [] if isinstance(r, dict)]
        self.on = {eid: _int(r.get("episodeFileId")) or 0 for eid, r in rows.items()}
        by_file: dict = {}
        for r in rows.values():
            fid = _int(r.get("episodeFileId"))
            if fid:
                by_file.setdefault(fid, []).append(r.get("id"))
        moves = []
        taken = set()
        for fid, eids in pairs:
            seen = listed.get(fid) or []
            if not any(e["verdict"] == "looks like" for e in seen):
                raise Skip("check", f"file {fid} is not on a row that looks like another episode "
                                    "in the results any more")
            row = seen[0]
            names = "+".join(e["ident"] for e in seen)
            if (len(eids) not in (len(seen), len(row["stories"]) or len(seen))
                    or len(set(eids)) != len(eids) or taken & set(eids)):
                raise Skip("check", f"{names}'s file is not given an episode of its own to go to for each story")
            taken.update(eids)
            f = sonarr.episode_file(fid)
            if not isinstance(f, dict) or f.get("id") != fid:
                raise Skip("check", f"Sonarr no longer has {row['ident']}'s file")
            path, size = f.get("path"), f.get("size")
            name = str(path or "").replace("\\", "/").rsplit("/", 1)[-1][:300]
            if name != row["file"] or (row["size"] is not None and size != row["size"]):
                raise Skip("check", f"Sonarr's file for {row['ident']} has changed since it was checked")
            if sorted(by_file.get(fid, [])) != sorted(e["episode_id"] for e in seen):
                raise Skip("check", f"Sonarr has {names}'s file on other episodes than when it was checked")
            targets = []
            for eid in eids:
                target = rows.get(eid)
                if target is None:
                    raise Skip("check", f"episode {eid} is not in this series")
                season, number = _int(target.get("seasonNumber")), _int(target.get("episodeNumber"))
                if season is None or number is None or season > 9999 or number > 9999:
                    raise Skip("check", f"Sonarr gives episode {eid} no season and number")
                if (_int(target.get("episodeFileId")) or 0) != had.get(eid, 0):
                    raise Skip("check", f"{state.ident(season, number)} has another file than when it "
                                        "was checked")
                targets.append((season, number, target))
            if set(eids) == {e["episode_id"] for e in seen}:
                raise Skip("check", f"{names}'s file is on those episodes already")
            if len({s for s, _, _ in targets}) > 1:
                raise Skip("check", f"{names}'s file would go onto episodes of more than one season")
            if [n for _, n, _ in targets] != sorted(n for _, n, _ in targets):
                raise Skip("check", f"{names}'s file would be named for its episodes out of order")
            local = library_file(path, roots)
            if local is None:
                raise Skip("check", "not a file this container can read inside Sonarr's root folders")
            if not isinstance(size, int) or Path(local).stat().st_size != size:
                raise Skip("check", "the file on disk isn't the size Sonarr says")
            if not _EXT.match(Path(local).suffix):
                raise Skip("check", "its name has no extension Sonarr could take")
            moves.append(Move(
                file_id=fid, source_ids=[e["episode_id"] for e in seen],
                sources=[e["ident"] for e in seen], target_ids=list(eids),
                targets=[state.ident(s, n) for s, n, _ in targets], season=targets[0][0],
                numbers=[n for _, n, _ in targets],
                titles=[str(t.get("title") or "")[:200] for _, _, t in targets],
                target_had={eid: _int(t.get("episodeFileId")) or 0
                            for eid, (_, _, t) in zip(eids, targets)},
                original=f, path=local, size=size, row=row))
        self._check_replaced(sonarr, moves, rows, by_file)
        staging = Path(d.cfg.staging_dir)
        if not staging.is_dir() or not os.access(staging, os.W_OK):
            raise Skip("check", "staging isn't there to write to")
        self._step("check", "the same files as checked")
        return moves

    def _check_replaced(self, sonarr, moves, rows: dict, by_file: dict) -> None:
        """Skip unless each file the import would replace is on episodes the job gives a file to,
        and goes to a recycle bin. Sonarr recycles the file a target has whole, so any other
        episode on it would be left with none. A file the job moves is not one of these: its copy
        is held, and goes to its own targets."""
        moved = {m.file_id for m in moves}
        given = {eid for m in moves for eid in m.target_ids}
        replaced = {fid for m in moves for fid in m.target_had.values() if fid and fid not in moved}
        for m in moves:
            for target, eid in zip(m.targets, m.target_ids):
                fid = m.target_had[eid]
                left = [rows[e] for e in by_file.get(fid, []) if e not in given] if fid in replaced else []
                if left:
                    names = ", ".join(state.ident(s, n) for s, n in sorted(
                        (_int(r.get("seasonNumber")) or 0, _int(r.get("episodeNumber")) or 0)
                        for r in left))
                    raise Skip("check", f"{target}'s file is also on {names}, which would have no file")
        if replaced and not flow.recycle_bin(sonarr, self.d.clock())[0]:
            raise Skip("check", "Sonarr has no recycle bin, so the files replaced would be gone")

    # ── 2. hold ─────────────────────────────────────────────────────────────

    def _hold(self, folder: Path, job: str, moves: list[Move]) -> None:
        total = sum(m.size for m in moves)
        try:
            free = shutil.disk_usage(self.d.cfg.staging_dir).free
        except OSError:
            free = None
        if free is not None and free < total:
            raise Skip("hold", "staging has less room than the copies need")
        try:
            folder.mkdir(parents=True, exist_ok=False)
        except OSError as exc:
            raise Skip("hold", f"staging can't be written to ({type(exc).__name__})") from None
        for i, m in enumerate(moves, 1):
            self._step("hold", f"copying {i} of {len(moves)} to staging")
            m.copy = folder / f"{m.file_id}{Path(m.path).suffix}"
            try:
                shutil.copyfile(m.path, m.copy)
                if m.copy.stat().st_size != m.size:
                    raise Skip("hold", f"the copy of {m.source}'s file isn't the original's size")
            except OSError as exc:
                raise Skip("hold", f"{m.source}'s file couldn't be copied ({type(exc).__name__})") from None
        try:
            (folder / JOB).write_text(json.dumps({"job": job, "moves": [
                {"file_id": m.file_id, "from": m.source, "to": m.target, "size": m.size}
                for m in moves]}), encoding="utf-8")
        except OSError:
            pass  # a note for the operator; the job doesn't need it
        self._step("hold", f"{len(moves)} cop{'ies' if len(moves) != 1 else 'y'} in staging")

    # ── 3. name ─────────────────────────────────────────────────────────────

    def _name(self, sonarr, series_id, title, moves) -> None:
        self._step("name")
        for m in moves:
            scene = m.original.get("sceneName") if isinstance(m.original.get("sceneName"), str) else None
            name = copy_name(scene, title, m.season, m.numbers, m.titles) + m.copy.suffix
            target = m.copy.with_name(name)
            if target.exists():
                raise Skip("name", f"two files would be named {name}")
            m.copy.rename(target)
            m.copy, m.name = target, name
            parsed = sonarr.parse(name) or {}
            got_series = (parsed.get("series") or {}).get("id")
            got_eps = [x.get("id") for x in parsed.get("episodes") or [] if isinstance(x, dict)]
            if got_series != series_id or sorted(got_eps) != sorted(m.target_ids):
                raise Skip("name", f"Sonarr doesn't read {name} as {m.target}")
        self._step("name", "; ".join(m.name for m in moves))

    # ── 4. preview ──────────────────────────────────────────────────────────

    def _preview(self, sonarr, job, moves) -> None:
        self._step("preview")
        items = sonarr._get("manualimport", folder=sonarr_folder_for(self.d.cfg, job),
                            filterExistingFiles="false") or []
        seen = {}
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                seen[item["path"].rsplit("/", 1)[-1]] = item
        for m in moves:
            item = seen.get(m.name)
            if item is None:
                raise Skip("preview", f"Sonarr doesn't see {m.name} in staging")
            other = [r.get("reason") for r in item.get("rejections") or []
                     if isinstance(r, dict) and not str(r.get("reason") or "").startswith(EXPECTED)]
            if other:
                raise Skip("preview", f"Sonarr turns {m.target} down: {other[0]}")
            eps = [x.get("id") for x in item.get("episodes") or [] if isinstance(x, dict)]
            if eps and sorted(eps) != sorted(m.target_ids):
                raise Skip("preview", f"Sonarr reads {m.name} as another episode than {m.target}")
        self._step("preview", "Sonarr would take every copy")

    # ── 5. import ───────────────────────────────────────────────────────────

    def _still(self, sonarr, series_id, moves) -> None:
        """Skip unless every file the job moves or replaces is on the episodes it was on at the
        check, and each target has the file it had: the copies can take many minutes, and what
        Sonarr took meanwhile would be replaced unseen."""
        now = {r.get("id"): _int(r.get("episodeFileId")) or 0
               for r in sonarr.episode_rows(series_id) or [] if isinstance(r, dict)}
        files = {m.file_id for m in moves} | {f for m in moves for f in m.target_had.values() if f}
        targets = {eid for m in moves for eid in m.target_ids}

        def ours(on: dict) -> dict:
            return {eid: fid for eid, fid in on.items() if fid in files or eid in targets}
        if ours(now) != ours(self.on):
            raise Skip("import", "Sonarr's files have changed since the check")

    def _import(self, sonarr, series_id, job, moves) -> None:
        self._step("import", "asking Sonarr to import the copies")
        folder = sonarr_folder_for(self.d.cfg, job)
        files = [{"path": f"{folder}/{m.name}", "folderName": "", "seriesId": series_id,
                  "episodeIds": list(m.target_ids), "quality": m.original.get("quality"),
                  "languages": m.original.get("languages") or [],
                  "releaseGroup": m.original.get("releaseGroup") or "",
                  "indexerFlags": m.original.get("indexerFlags") or 0,
                  "releaseType": "multiEpisode" if len(m.target_ids) > 1 else "singleEpisode",
                  "downloadId": ""} for m in moves]
        self._still(sonarr, series_id, moves)
        # from here Sonarr may change the library, whatever happens to this call
        self.imported = True
        command = sonarr._post("command", {"name": "ManualImport", "files": files,
                                           "importMode": "move"})
        if (command or {}).get("id") is None:
            raise Stop("import", "Sonarr didn't take the import command")
        done = self._ended(sonarr, command["id"])
        if not done:
            raise Stop("import", "Sonarr's import was still going after half an hour")
        status = str(done.get("status") or "").lower()
        if status != "completed" or str(done.get("result") or "").lower() != "successful":
            raise Stop("import", f"Sonarr's import {status or 'ended'}: "
                                 f"{str(done.get('message') or '')[:120]}")
        self._step("import", str(done.get("message") or "imported")[:120])

    def _ended(self, sonarr, command_id) -> dict | None:
        """The import command once it has ended, or None where it hasn't after IMPORT_TIMEOUT. A look
        at it that got no answer says nothing of the import, which goes on: it is looked at again."""
        since, waited = self.d.clock(), 0
        while True:
            # by the clock too: a look with no answer takes as long as the call takes to give up
            left = IMPORT_TIMEOUT - max(waited, (self.d.clock() - since).total_seconds())
            if left <= 0:
                return None
            try:
                return sonarr.wait_for_command(command_id, timeout=left, poll=POLL, sleep=self.d.sleep)
            except Exception as exc:  # noqa: BLE001 - Sonarr busy, restarting or behind a proxy
                log.info("a look at Sonarr's import got no answer (%s)", type(exc).__name__)
            self.d.sleep(POLL)
            waited += POLL

    # ── 6. confirm ──────────────────────────────────────────────────────────

    def _confirm(self, sonarr, series_id, moves) -> None:
        self._step("confirm")
        rows = {r.get("id"): r for r in sonarr.episode_rows(series_id) or [] if isinstance(r, dict)}
        bad = []
        for m in moves:
            now = {tid: _int((rows.get(tid) or {}).get("episodeFileId")) for tid in m.target_ids}
            gone = [t for t, tid in zip(m.targets, m.target_ids)
                    if not now[tid] or now[tid] == m.target_had[tid]]
            if gone:
                bad.append(f"{'+'.join(gone)} has not taken {m.source}'s file")
                continue
            if len(set(now.values())) > 1:
                bad.append(f"{m.target} are not on one file, as {m.source}'s is")
                continue
            got = sonarr.episode_file(next(iter(now.values()))) or {}
            if got.get("size") != m.size:
                bad.append(f"{m.target} has a file that isn't the size of {m.source}'s")
        if bad:
            raise Stop("confirm", "; ".join(bad))
        self._step("confirm", "every episode has its file")

    def _mark(self, series_id, moves) -> None:
        """Takes the row of every episode whose file the job changed out of the results, and queues
        a check of the seasons they were in: they have other files now, which are judged as any
        file is. A file that was replaced was on no other episode (_check_replaced)."""
        d = self.d
        path = state.results_path(d.cfg.verify_file, series_id)
        results = state.read_results(path)
        touched = {e for m in moves for e in (*m.source_ids, *m.target_ids)}
        seasons = {m.season for m in moves}
        for number, season in results["seasons"].items():
            kept = [e for e in season["episodes"] if e["episode_id"] not in touched]
            if len(kept) != len(season["episodes"]):
                seasons.add(number)
                season["episodes"] = kept
        state.write_results(path, results)
        summary = d.store.data["series"].get(series_id)
        if summary is not None:
            d._summarise(series_id, results, summary["checked"])
        queue = d.store.data["queue"]
        for number in sorted(seasons):
            if len(queue) < state.QUEUE_KEPT and not any(
                    q["series_id"] == series_id and q["season"] in (None, number) for q in queue):
                queue.append({"series_id": series_id, "season": number,
                              "asked": state.iso(d.clock()), "title": results["title"]})
        d.store.save()

    # ── 7. release ──────────────────────────────────────────────────────────

    def _release(self, sonarr, series_id, moves) -> None:
        self._step("release")
        targets = {tid for m in moves for tid in m.target_ids}
        rows = {r.get("id"): r for r in sonarr.episode_rows(series_id) or [] if isinstance(r, dict)}
        freed = []
        for m in moves:
            # the original, once, if it is still on an episode that is not a target of the job
            left = [(sid, ident) for sid, ident in zip(m.source_ids, m.sources) if sid not in targets
                    and _int((rows.get(sid) or {}).get("episodeFileId")) == m.file_id]
            if left:
                sonarr.delete_episode_file(m.file_id)
                freed.append("+".join(ident for _, ident in left))
        self._step("release", ("deleted the original of " + ", ".join(freed)) if freed
                   else "no original left to delete")

    # ── how a job ends ──────────────────────────────────────────────────────

    def _skipped(self, title: str, folder: Path, exc: Skip) -> None:
        shutil.rmtree(folder, ignore_errors=True)
        store = self.d.store
        store.reimport_ended()
        store.say(f"{title}: reimport left as it was, at the {exc.step}: {exc.why}; "
                  "nothing in Sonarr changed")

    def _stopped(self, sonarr, series_id, title, folder, moves, exc) -> None:
        """Stopped at the import or after: which episode has which file now, and where the
        copies are, for the operator to put right in Sonarr. Nothing is undone."""
        store = self.d.store
        report = []
        try:
            rows = {r.get("id"): r for r in sonarr.episode_rows(series_id) or [] if isinstance(r, dict)}
        except Exception:  # noqa: BLE001 - only said on the page
            rows = None
        for m in moves[:REPORT_MOVES]:
            for ident, eid in [*zip(m.sources, m.source_ids), *zip(m.targets, m.target_ids)]:
                if rows is None:
                    continue
                fid = _int((rows.get(eid) or {}).get("episodeFileId"))
                note = f"{ident} has file {fid}" if fid else f"{ident} has no file"
                if note not in report:
                    report.append(note)
        if rows is None:
            report.append("Sonarr could not be asked which episode has which file")
        if len(moves) > REPORT_MOVES:
            report.append(f"and {len(moves) - REPORT_MOVES} more files in the job")
        report.append(f"the copies are in {folder}")
        report.extend(f"{m.copy.name if m.copy else m.file_id} is {m.source}'s file, meant for {m.target}"
                      for m in moves[:REPORT_MOVES])
        store.reimport(state="stopped", step=exc.step, said=exc.why, report=report[:state.REPORT_KEPT])
        store.state("idle")
        store.say(f"{title}: reimport stopped at the {exc.step}: {exc.why}; the copies are in "
                  f"staging at {folder}")

