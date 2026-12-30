"""Carrying out one approved file through Sonarr, and putting one back.

The steps, as the trial on Hey Arnold! 5x18-19 ran them (2026-11-06, docs/splitting.md):

  check     Sonarr still has the file under the id, path and size it was measured at, on the
            same episodes, and it is still a file this container can read
  hold      a copy of the original in staging (with hold_original on): Sonarr recycles the
            original as soon as the first piece imports, so this is the way back that doesn't
            depend on the recycle bin's seven days
  cut       every piece by stream copy, each checked (cut.py)
  name      each piece named from the original's scene name with its episode range replaced by
            the one episode (so its custom formats score what the original's did), or
            "<series> - S01E01 - <title>"; Sonarr's parse has to give the piece's series and
            episode back
  preview   Sonarr's manual import preview of the pieces folder. Every piece gets one rejection
            that is expected ("Episode file on disk contains more episodes than this file
            contains": Sonarr guarding a two-episode file against a one-episode one, which is
            what a split is), and the ManualImport command doesn't apply it. Any other stops
  import    one ManualImport command for every piece, each for exactly its own episode, at the
            original's quality, languages and release group, importMode move
  confirm   every episode on a file of its own, and that file within LENGTH_WITHIN of its piece
  clean up  the file's folder in staging, held copy and all

A file verification found to hold more than Sonarr has it on (held.py) goes the same way, with three
differences. The check also wants every file a piece would replace to be on this file's episodes
alone, and Sonarr's recycle bin to be on, since only the original is held. The preview also lets
Sonarr's upgrade rules by (UPGRADE), as a reimport does. And once it is split, verification is asked
to check its season again, because its results are of files that are gone.

A failure before the import changes nothing in Sonarr: the file is left out of the approval, said
in the history as stopped and why, and the series carries on. The one that isn't the file's is
Sonarr not answering at the check: the turn fails, and the file is tried again. A failure at the
import or after it can leave an episode with no file, so the file stops there: the series waits,
and the page offers Put it back (import the held copy for all of the file's episodes again; Sonarr
then recycles whatever pieces did import) and Carry on (once every episode has a file again). Both
wait until Sonarr has no manual import queued or running: the held copy can be all there is until
the file's own has ended.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
import shutil
import time
from pathlib import Path

from .. import statefile
from . import cut as cutting
from . import pictures, state
from .daemon import file_digest, library_file

log = logging.getLogger(__name__)

# a piece's length, as Sonarr reads it once imported, against what was cut
LENGTH_WITHIN = 2.0
IMPORT_TIMEOUT = 1800
POLL = 5
# what Sonarr calls a command that has ended, whichever way
ENDED = ("completed", "failed", "aborted", "cancelled", "orphaned")
EXPECTED = "Episode file on disk contains more episodes than this file contains"
# what the preview says of a file for an episode that already has one it judges no worse. The
# ManualImport command doesn't apply these either. All of Sonarr's UpgradeSpecification: a lower
# quality, a lower revision of the same one (the file there is a proper), lower custom formats
UPGRADE = ("Not an upgrade for existing episode file",
           "Not a quality revision upgrade for existing episode file",
           "Not a Custom Format upgrade for existing episode file")
# beside the held copy: the original's quality, languages and release group, for putting it back
ORIGINAL = "original.json"
# the subtitle files beside a video: named for it, with a language or nothing before the extension
SUBTITLES = (".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt", ".sup", ".smi")
# a scene name's episode range: S06E01E02, S09E23-E24, S03E03-04 (12 Loud House files). A bare
# "-NN" counts only when no digit follows, so "-1080p" is never taken for an episode
EPRANGE = re.compile(r"(?i)S(\d{1,2})E\d{1,3}(?:-?E\d{1,3}|-\d{1,3}(?!\d))+")
# the same, or a single episode's: a held file is named for the one episode it is on, or for both
EPTAG = re.compile(r"(?i)S\d{1,2}E\d{1,3}(?:-?E\d{1,3}|-\d{1,3}(?!\d))*")
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class Skip(Exception):
    """A failure before the import: nothing in Sonarr changed."""

    def __init__(self, step: str, why: str):
        super().__init__(why)
        self.step, self.why = step, why


class Stop(Exception):
    """A failure at the import or after: an episode may be without a file."""

    def __init__(self, step: str, why: str):
        super().__init__(why)
        self.step, self.why = step, why


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def folder_for(cfg, file_id: int) -> Path:
    """The file's own folder under staging: `.split/<file id>`, a name made of an int."""
    return Path(cfg.staging_dir) / ".split" / str(int(file_id))


def held_copy(folder: Path) -> Path | None:
    """The held copy of the original in a file's folder, or None."""
    hold = folder / "hold"
    if not hold.is_dir():
        return None
    return next((p for p in sorted(hold.glob("original.*"))
                 if p.name != ORIGINAL and p.suffix.lower() not in SUBTITLES), None)


def hold_subtitles(path: str, hold: Path) -> None:
    """The subtitle files beside the original, copied beside its held copy as `original.en.srt` and
    the like, so that a put back has them: one that isn't in the video may be nowhere else once the
    original is replaced. Only the end of each name is Sonarr's, and it begins with a dot and is one name in a
    folder's listing, so it names nothing outside the hold."""
    video = Path(path)
    for p in sorted(video.parent.iterdir()):
        if (p.name.startswith(video.stem + ".") and p.suffix.lower() in SUBTITLES
                and p.is_file() and not p.is_symlink()):
            shutil.copy2(p, hold / f"original{p.name[len(video.stem):]}")


def held_subtitles(folder: Path) -> list:
    hold = folder / "hold"
    return sorted(p for p in hold.iterdir() if p.suffix.lower() in SUBTITLES) if hold.is_dir() else []


def sonarr_folder_for(cfg, file_id: int) -> str:
    return f"{cfg.sonarr_staging_dir}/.split/{int(file_id)}"


def piece_name(scene: str | None, series_title: str, season: int, number: int, title: str,
               pattern=EPRANGE) -> str:
    """The name a piece is handed to Sonarr under, without its extension."""
    tag = f"S{season:02d}E{number:02d}"
    if scene and pattern.search(scene):
        return _UNSAFE.sub("", pattern.sub(tag, scene, count=1)).strip() or tag
    return _UNSAFE.sub("", f"{series_title} - {tag} - {title}").strip(" .-") or tag


def _quality(raw) -> dict | None:
    """Sonarr's quality object, rebuilt from its own fields and nothing else: what putting the
    original back hands Sonarr, so a hand edit can't hand it anything else."""
    if not isinstance(raw, dict) or not isinstance(raw.get("quality"), dict):
        return None
    q, r = raw["quality"], raw.get("revision") if isinstance(raw.get("revision"), dict) else {}
    qid = statefile.whole(q.get("id"), 0, 10_000)
    name = statefile.text(q.get("name"), 100)
    if qid is None or not name:
        return None
    return {"quality": {"id": qid, "name": name,
                        "source": statefile.text(q.get("source"), 100) or "unknown",
                        "resolution": statefile.whole(q.get("resolution"), 0, 100_000) or 0},
            "revision": {"version": statefile.whole(r.get("version"), 0, 1000) or 1,
                         "real": statefile.whole(r.get("real"), 0, 1000) or 0,
                         "isRepack": r.get("isRepack") is True}}


def write_original(path: Path, original: dict) -> None:
    """Beside the held copy: the original's quality, languages and release group, which Sonarr
    no longer has once it has recycled the original, and putting it back needs."""
    path.write_text(json.dumps({"quality": original.get("quality"),
                                "languages": original.get("languages"),
                                "releaseGroup": original.get("releaseGroup")}), encoding="utf-8")


def read_original(path: Path) -> dict | None:
    """The original's record as put back sends it, or None without a quality to send. Read like
    any state file: the process wrote it, but it sits in staging, where a hand can reach it."""
    kept = statefile.load(path)
    if not isinstance(kept, dict):
        return None
    quality = _quality(kept.get("quality"))
    if quality is None:
        return None
    languages = kept.get("languages")
    group = kept.get("releaseGroup")
    return {"quality": quality,
            "languages": [{"id": i, "name": n} for x in (languages if isinstance(languages, list) else [])[:20]
                          if isinstance(x, dict) and (i := statefile.whole(x.get("id"), 0, 10_000)) is not None
                          and (n := statefile.text(x.get("name"), 100))],
            "releaseGroup": statefile.text(group, 100) or ""}


def _quality_name(f: dict) -> str:
    return str(((f.get("quality") or {}).get("quality") or {}).get("name") or "")


def _status(exc) -> int | None:
    """The HTTP status of a call Sonarr answered with an error, None for any other failure."""
    return getattr(getattr(exc, "response", None), "status_code", None)


def _no_answer(exc) -> bool:
    """Whether a call to Sonarr failed with no answer at all: refused, dropped or timed out. Every
    failure requests raises has a `response`, None where there was none; a disk's has no such
    thing."""
    return hasattr(exc, "response") and _status(exc) is None


def _sonarr_away(exc) -> bool:
    """Whether the failure is Sonarr's as a whole and not about one file: no answer, a key it
    refuses, too many calls, or a proxy with no Sonarr behind it."""
    return _no_answer(exc) or _status(exc) in (401, 403, 429, 502, 503, 504)


def _failed(exc) -> str:
    """What went wrong, for the page: the kind of failure and Sonarr's status, never the message,
    which can quote Sonarr's address."""
    status = _status(exc)
    return f"failed with {type(exc).__name__}" + (f" ({status})" if status is not None else "")


def _still_importing(sonarr) -> str | None:
    """Why a held copy can't be touched yet, or None once Sonarr has no manual import queued or
    running. Every one it has is asked about and not the stopped file's own by its id: a post that got
    no answer, or a restart before one, leaves an import nobody has the id of. An answer that
    can't be read is not a no."""
    try:
        found = sonarr.commands()
    except Exception as exc:  # noqa: BLE001 - said, and pressed again once Sonarr answers
        return f"asking Sonarr for its commands {_failed(exc)}"
    if not isinstance(found, list) or not all(isinstance(c, dict) for c in found):
        return "Sonarr's list of commands can't be read"
    if any(str(c.get("name") or "").lower() == "manualimport"
           and str(c.get("status") or "").lower() not in ENDED for c in found):
        return "Sonarr is still importing"
    return None


def _seconds(run_time) -> float | None:
    from .find import run_time as parse
    return parse(run_time)


def recycle_bin(sonarr, now: dt.datetime) -> tuple:
    """(Sonarr's recycle bin folder, when what goes in it now is emptied), each None where Sonarr
    has none or doesn't say."""
    try:
        mm = sonarr._get("config/mediamanagement") or {}
    except Exception:  # noqa: BLE001 - not known is as good as none
        return None, None
    days = mm.get("recycleBinCleanupDays")
    empties = (state.iso(now + dt.timedelta(days=days))
               if isinstance(days, int) and not isinstance(days, bool) and days > 0 else None)
    return (mm.get("recycleBin") if isinstance(mm.get("recycleBin"), str) else None), empties


class Flow:
    """Wired into the Daemon (daemon.Daemon(flow=Flow())). Each method is one turn's work."""

    def __init__(self, clock=_now, sleep=time.sleep):
        self.clock = clock
        self.sleep = sleep
        # whether the file in hand has had its import sent to Sonarr. From then on the original can
        # go at any moment and the held copy may be the only one, so nothing that goes wrong is a
        # Skip, whose end is clearing staging
        self.sent = False

    # ── one approved file ───────────────────────────────────────────────────

    def split(self, daemon, sonarr, series_id: int, f: dict) -> bool:
        store, cfg = daemon.store, daemon.cfg
        entry = store.data["series"][series_id]
        info = daemon.found.get(series_id)
        candidate = next((c for c in (info or {}).get("candidates", []) if c.file_id == f["file_id"]),
                         None)
        proposal = daemon.proposals.get(series_id, {}).get(f["file_id"])
        began = self.clock()
        store.flight(series_id, f["file_id"], f["ident"],
                     candidate.mapped if candidate is not None else ())
        store.state("splitting", f"{entry['title']} {f['ident']}")
        folder = folder_for(cfg, f["file_id"])
        self.sent = False
        try:
            if candidate is None or proposal is None or not proposal.proposed:
                raise Skip("check", "it isn't on more than one episode in Sonarr any more")
            if file_digest(proposal) != entry["approved_files"].get(f["file_id"]):
                raise Skip("check", "its cuts moved since it was approved")
            original, path, had = self._check(daemon, sonarr, series_id, candidate)
            held = self._hold(cfg, store, path, folder, original)
            pieces = self._cut(daemon, store, path, proposal, folder)
            names = self._name(store, sonarr, series_id, entry["title"], candidate, original, pieces)
            self._preview(store, sonarr, cfg, candidate, names)
            self._import(store, sonarr, cfg, series_id, candidate, original, names)
            got = self._confirm(store, sonarr, series_id, candidate, pieces, had)
        except Skip as exc:
            self._skipped(daemon, series_id, f, exc, began, folder)
            return True
        except Stop as exc:
            self._stopped(daemon, sonarr, series_id, f, candidate, exc, folder)
            return True
        except cutting.CutError as exc:
            self._skipped(daemon, series_id, f, Skip("cut", str(exc)), began, folder)
            return True
        except Exception as exc:  # noqa: BLE001 - Sonarr or the disk failing part way
            step = state.step_at(store.data["flight"])
            if step == "check" and _sonarr_away(exc):
                # nothing is made yet and every other file would fail the same way, so the turn
                # fails and is tried again in a minute: ending each file here instead would go
                # through every approval there is while Sonarr restarts
                store.landed()
                raise
            log.warning("a split failed at the %s", step, exc_info=True)
            if self.sent:
                self._stopped(daemon, sonarr, series_id, f, candidate, Stop(step, _failed(exc)), folder)
            else:
                self._skipped(daemon, series_id, f, Skip(step, _failed(exc)), began, folder)
            return True
        self._clean_up(store, folder)
        self._done(daemon, series_id, f, original, got, began, held)
        if candidate.linked is not None:
            self._look_again(daemon, series_id, candidate)
        return True

    def _check(self, daemon, sonarr, series_id, candidate):
        store = daemon.store
        store.step("check", "now")
        try:
            original = sonarr.episode_file(candidate.file_id)
        except Exception as exc:  # noqa: BLE001 - only a 404 is an answer about the file
            if _status(exc) != 404:
                raise
            original = None
        if not isinstance(original, dict) or original.get("id") != candidate.file_id:
            raise Skip("check", "Sonarr no longer has the file")
        if original.get("path") != candidate.path or original.get("size") != candidate.size:
            raise Skip("check", "Sonarr's file has changed since it was measured")
        on = {e.get("id"): e.get("episodeFileId") for e in sonarr.episode_rows(series_id) or []
              if isinstance(e, dict)}
        if sorted(e for e, fid in on.items() if fid == candidate.file_id) != sorted(candidate.mapped):
            raise Skip("check", "Sonarr has the file on other episodes now")
        if candidate.linked is not None:
            self._check_replaced(sonarr, candidate, on)
        path = library_file(candidate.path, daemon.roots)
        if path is None:
            raise Skip("check", "not a file this container can read inside Sonarr's root folders")
        if Path(path).stat().st_size != candidate.size:
            raise Skip("check", "the file on disk isn't the size Sonarr says")
        store.step("check", "done", "the same file as measured")
        return original, path, {e.id: on.get(e.id) for e in candidate.episodes}

    def _check_replaced(self, sonarr, candidate, on: dict) -> None:
        """Skip unless every file a piece would replace is on this file's episodes alone, is the
        one the page named, and goes to a recycle bin."""
        ids = {e.id for e in candidate.episodes}
        named = {r["id"]: r["file_id"] for r in candidate.replaces}
        for e in candidate.episodes:
            fid = on.get(e.id)
            if e.id not in on:
                raise Skip("check", f"{e.ident} is not in Sonarr any more")
            if e.id == candidate.linked:
                continue
            if (fid or None) != named.get(e.id):
                raise Skip("check", f"{e.ident} has another file than when this was proposed")
            if fid and any(other == fid and eid not in ids for eid, other in on.items()):
                raise Skip("check", f"{e.ident}'s file is on other episodes too")
        if named and not recycle_bin(sonarr, self.clock())[0]:
            raise Skip("check", "Sonarr has no recycle bin, so the files replaced would be gone")

    def _hold(self, cfg, store, path, folder, original):
        if not cfg.split.hold_original:
            store.step("hold", "done", "not held: hold_original is off")
            return None
        store.step("hold", "now", "copying the original to staging")
        try:
            held = cutting.hold(path, folder / "hold")
            # what putting it back imports it as: Sonarr no longer has the original's record by
            # then, so its quality, languages and release group are kept beside the copy
            write_original(folder / "hold" / ORIGINAL, original)
            hold_subtitles(path, folder / "hold")
        except cutting.CutError as exc:
            raise Skip("hold", str(exc)) from None
        except OSError as exc:
            raise Skip("hold", f"the original's record or subtitles couldn't be kept ({type(exc).__name__})") from None
        store.step("hold", "done", f"held in staging as {held.name}")
        return held

    def _cut(self, daemon, store, path, proposal, folder):
        store.step("cut", "now")
        measurement = daemon.cache.get(proposal.file_id)
        if measurement is None or "error" in measurement:
            raise Skip("cut", "its measurement is gone")
        pieces = cutting.cut(path, proposal, measurement, folder / "pieces", daemon.run)
        store.step("cut", "done", ", ".join(f"{p.length // 60:.0f}:{p.length % 60:02.0f}"
                                            for p in pieces))
        return pieces

    def _name(self, store, sonarr, series_id, title, candidate, original, pieces):
        store.step("name", "now")
        scene = original.get("sceneName") if isinstance(original.get("sceneName"), str) else None
        names = []
        for piece, e in zip(pieces, candidate.episodes):
            name = piece_name(scene, title, e.season, e.number, e.title,
                              EPRANGE if candidate.linked is None else EPTAG) + piece.path.suffix
            target = piece.path.with_name(name)
            piece.path.rename(target)
            piece.path = target
            parsed = sonarr.parse(name) or {}
            got_series = (parsed.get("series") or {}).get("id")
            got_eps = [x.get("id") for x in parsed.get("episodes") or [] if isinstance(x, dict)]
            if got_series != series_id or got_eps != [e.id]:
                raise Skip("name", f"Sonarr doesn't read {name} as {e.ident}")
            names.append((piece, e))
        store.step("name", "done", "; ".join(p.path.name for p, _ in names))
        return names

    def _preview(self, store, sonarr, cfg, candidate, names):
        store.step("preview", "now")
        folder = f"{sonarr_folder_for(cfg, candidate.file_id)}/pieces"
        fine = (EXPECTED,) if candidate.linked is None else (EXPECTED, *UPGRADE)
        items = sonarr._get("manualimport", folder=folder, filterExistingFiles="false") or []
        seen = {}
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and isinstance(item.get("path"), str):
                seen[item["path"].rsplit("/", 1)[-1]] = item
        for piece, e in names:
            item = seen.get(piece.path.name)
            if item is None:
                raise Skip("preview", f"Sonarr doesn't see {piece.path.name} in staging")
            other = [r.get("reason") for r in item.get("rejections") or []
                     if isinstance(r, dict) and not str(r.get("reason") or "").startswith(fine)]
            if other:
                raise Skip("preview", f"Sonarr turns {e.ident} down: {other[0]}")
        store.step("preview", "done", "Sonarr would take every piece")

    def _import(self, store, sonarr, cfg, series_id, candidate, original, names):
        if not store.step("import", "now", "asking Sonarr to import the pieces"):
            # a restart takes a file whose import isn't on disk for one Sonarr was never asked to
            # change, and clears its staging
            raise Skip("import", "the splitter's state file couldn't be written")
        folder = f"{sonarr_folder_for(cfg, candidate.file_id)}/pieces"
        files = [{"path": f"{folder}/{piece.path.name}", "folderName": "", "seriesId": series_id,
                  "episodeIds": [e.id], "quality": original.get("quality"),
                  "languages": original.get("languages") or [],
                  "releaseGroup": original.get("releaseGroup") or "",
                  "indexerFlags": original.get("indexerFlags") or 0,
                  "releaseType": "singleEpisode", "downloadId": ""} for piece, e in names]
        # before the call and not after it: one that fails can still have reached Sonarr
        self.sent = True
        command = sonarr._post("command", {"name": "ManualImport", "files": files,
                                           "importMode": "move"})
        command_id = (command or {}).get("id")
        if command_id is None:
            raise Stop("import", "Sonarr didn't take the import command")
        waited, since = 0, self.clock()
        while True:
            try:
                done = sonarr.command(command_id) or {}
            except Exception as exc:  # noqa: BLE001 - only no answer is waited out
                if not _no_answer(exc):
                    raise
                # the import goes on whether or not this look at it was answered
                done = {}
            status = str(done.get("status") or "").lower()
            if status in ENDED:
                break
            # by the clock too: a look with no answer takes as long as the call takes to give up
            if max(waited, (self.clock() - since).total_seconds()) >= IMPORT_TIMEOUT:
                raise Stop("import", "Sonarr's import was still going after half an hour")
            store.step("import", "now", f"Sonarr's command running, {waited} s")
            self.sleep(POLL)
            waited += POLL
        if status != "completed" or str(done.get("result") or "").lower() != "successful":
            raise Stop("import", f"Sonarr's import {status or 'ended'}: "
                                 f"{str(done.get('message') or '')[:120]}")
        store.step("import", "done", str(done.get("message") or "imported")[:120])

    def _confirm(self, store, sonarr, series_id, candidate, pieces, had):
        store.step("confirm", "now")
        rows = {e.get("id"): e for e in sonarr.episode_rows(series_id) or [] if isinstance(e, dict)}
        without, off, got = [], [], []
        for piece, e in zip(pieces, candidate.episodes):
            fid = (rows.get(e.id) or {}).get("episodeFileId")
            if not isinstance(fid, int) or isinstance(fid, bool) or fid < 1 or fid == had[e.id]:
                without.append(e.ident)
                continue
            new = sonarr.episode_file(fid) or {}
            length = _seconds((new.get("mediaInfo") or {}).get("runTime"))
            if length is not None and abs(length - piece.length) > LENGTH_WITHIN:
                off.append(e.ident)
            score = new.get("customFormatScore")
            got.append({"ident": e.ident, "length": length if length is not None else piece.length,
                        "score": score if isinstance(score, int) and not isinstance(score, bool) else None})
        if without:
            # a held file's other episodes can have kept the file they had
            new = "new " if candidate.linked is not None else ""
            raise Stop("confirm", f"{', '.join(without)} {'has' if len(without) == 1 else 'have'} "
                                  f"no {new}file after the import")
        if off:
            # what landed isn't what was cut, and the clean up would delete the original held
            raise Stop("confirm", f"Sonarr reads {', '.join(off)} at another length than was cut")
        store.step("confirm", "done", "every episode on a file of its own")
        return got

    def _clean_up(self, store, folder):
        store.step("clean up", "now")
        shutil.rmtree(folder, ignore_errors=True)
        store.step("clean up", "done", "staging cleared")

    def _look_again(self, daemon, series_id, candidate):
        """Ask verification for the season's check again, and look through Sonarr again next turn:
        the files this one replaced may have been candidates themselves."""
        from ..verify import state as verified
        daemon.found_at = None
        if daemon.cfg.verify.enabled:
            for season in sorted({e.season for e in candidate.episodes}):
                verified.ask(verified.asks_path(daemon.cfg.verify_file), "check", f"{series_id}:{season}")

    # ── how a file ends ─────────────────────────────────────────────────────

    def pick_up(self, daemon) -> None:
        """The file the last process left in flight (state.Store). One whose import was never sent
        ends as the failure before the import it is: staging cleared, the file out of the
        approval, the history told. One stopped has its held copy looked for, for the page."""
        store = daemon.store
        for row in store.data["stopped"]:
            if row["held"] is None and row["why"] == state.RESTARTED:
                held = held_copy(folder_for(daemon.cfg, row["file_id"]))
                row["held"] = str(held) if held is not None else None
        flight, store.cut_short = store.cut_short, None
        if flight is None:
            return
        folder = folder_for(daemon.cfg, flight["file_id"])
        if flight["series_id"] not in store.data["series"]:
            shutil.rmtree(folder, ignore_errors=True)
            store.landed()
            return
        self._skipped(daemon, flight["series_id"], flight, Skip(state.step_at(flight), state.RESTARTED),
                      dt.datetime.fromisoformat(flight["started"]), folder)

    def _forget(self, daemon, series_id, file_id):
        entry = daemon.store.data["series"][series_id]
        approved = {k: v for k, v in entry["approved_files"].items() if k != file_id}
        daemon.store.series(series_id, {**entry, "approved_files": approved,
                                        "approved": entry["approved"] if approved else None})

    def _done(self, daemon, series_id, f, original, got, began, held):
        entry = daemon.store.data["series"][series_id]
        score = original.get("customFormatScore")
        state.record(state.history_path(daemon.cfg.split_file), {
            "at": state.iso(self.clock()), "series_id": series_id, "series": entry["title"],
            "file_id": f["file_id"], "ident": f["ident"], "result": "split",
            "pieces": [{k: p[k] for k in ("ident", "length", "score")} for p in got],
            "score": score if isinstance(score, int) and not isinstance(score, bool) else None,
            "took": round((self.clock() - began).total_seconds(), 1),
            "why": ""})
        pictures.clear(state.pictures_dir(daemon.cfg.split_file), f["file_id"])
        self._forget(daemon, series_id, f["file_id"])
        daemon.store.landed()
        daemon.store.say(f"{entry['title']} {f['ident']}: split into "
                         f"{', '.join(p['ident'] for p in got)}")

    def _skipped(self, daemon, series_id, f, exc, began, folder):
        shutil.rmtree(folder, ignore_errors=True)
        entry = daemon.store.data["series"][series_id]
        state.record(state.history_path(daemon.cfg.split_file), {
            "at": state.iso(self.clock()), "series_id": series_id, "series": entry["title"],
            "file_id": f["file_id"], "ident": f["ident"], "result": "stopped", "pieces": [],
            "score": None, "took": round((self.clock() - began).total_seconds(), 1),
            "why": f"at the {exc.step}: {exc.why}; nothing in Sonarr changed"})
        self._forget(daemon, series_id, f["file_id"])
        daemon.store.landed()
        daemon.store.say(f"{entry['title']} {f['ident']}: left as it was, at the {exc.step}: {exc.why}")

    def _stopped(self, daemon, sonarr, series_id, f, candidate, exc, folder):
        store = daemon.store
        try:
            rows = {e.get("id"): e for e in (sonarr.episode_rows(series_id) or [])
                    if isinstance(e, dict)}
            without = [e.ident for e in candidate.episodes
                       if statefile.whole((rows.get(e.id) or {}).get("episodeFileId"), 1) is None]
        except Exception:  # noqa: BLE001 - which have no file is only said on the page; the row
            without = []   # has to be written whether or not Sonarr answers
        held = held_copy(folder)
        recycled = recycle_bin(sonarr, self.clock())
        store.stop(series_id, f["file_id"], f["ident"], exc.step, exc.why, without,
                   str(held) if held is not None else None, recycled[0], recycled[1],
                   episode_ids=candidate.mapped)
        store.landed()
        store.say(f"{store.data['series'][series_id]['title']} {f['ident']}: stopped at the "
                  f"{exc.step}: {exc.why}")

    # ── the page's two answers to a stopped file ────────────────────────────

    def put_back(self, daemon, sonarr, file_id: int) -> None:
        """Import the held copy for every episode the original was on. Sonarr then maps the whole
        file to them again and recycles whatever pieces did import: the rollback, through Sonarr
        like everything else."""
        store, cfg = daemon.store, daemon.cfg
        row = next((r for r in store.data["stopped"] if r["file_id"] == file_id), None)
        if row is None:
            return
        folder = folder_for(cfg, file_id)
        held = held_copy(folder)
        kept = read_original(folder / "hold" / ORIGINAL)
        if held is None or kept is None or not row["episode_ids"]:
            store.say(f"{row['ident']}: can't be put back: there's no held copy of it in staging")
            return
        if (why := _still_importing(sonarr)) is not None:
            # pieces that land after the original is back would replace it, its held copy gone
            store.say(f"{row['ident']}: can't be put back yet: {why}")
            return
        entry = store.data["series"].get(row["series_id"]) or {}
        title = entry.get("title") or ""
        size = held.stat().st_size
        before = self._files_on(sonarr, row)
        files = [{"path": f"{sonarr_folder_for(cfg, file_id)}/hold/{held.name}", "folderName": "",
                  "seriesId": row["series_id"], "episodeIds": list(row["episode_ids"]),
                  **kept, "indexerFlags": 0, "downloadId": "",
                  "releaseType": "multiEpisode" if len(row["episode_ids"]) > 1 else "singleEpisode"}]
        command = sonarr._post("command", {"name": "ManualImport", "files": files,
                                           "importMode": "move"})
        done = sonarr.wait_for_command((command or {}).get("id"), timeout=IMPORT_TIMEOUT, poll=POLL)
        # a command can complete without importing anything, which only `result` says
        ok = (bool(done) and str(done.get("status") or "").lower() == "completed"
              and str(done.get("result") or "").lower() == "successful")
        if not ok or not self._is_back(sonarr, row, before, size):
            store.say(f"{row['ident']}: putting it back didn't take; the held copy is "
                      + ("still in staging" if held.exists() else "no longer in staging"))
            return
        state.record(state.history_path(cfg.split_file), {
            "at": state.iso(self.clock()), "series_id": row["series_id"], "series": title,
            "file_id": file_id, "ident": row["ident"], "result": "put back", "pieces": [],
            "score": None, "took": None, "why": "the original is back on its episodes"})
        if held_subtitles(folder):
            # Sonarr took the video and not these, which may be the only ones left
            shutil.rmtree(folder / "pieces", ignore_errors=True)
            store.say(f"{row['ident']}: Sonarr didn't take its subtitles back; they are in staging "
                      f"at {folder / 'hold'}")
        else:
            shutil.rmtree(folder, ignore_errors=True)
        store.unstop(file_id)
        if row["series_id"] in store.data["series"]:
            # out of the approval: the same turn would otherwise split it again on the approval it
            # was just put back from
            self._forget(daemon, row["series_id"], file_id)
        store.say(f"{title} {row['ident']}: put back on its episodes")

    def _files_on(self, sonarr, row) -> dict:
        """The file Sonarr has each of the stopped file's episodes on now, None for no file: it
        sends 0 for that, which is an int too."""
        rows = {e.get("id"): e.get("episodeFileId")
                for e in sonarr.episode_rows(row["series_id"]) or [] if isinstance(e, dict)}
        return {i: statefile.whole(rows.get(i), 1) for i in row["episode_ids"]}

    def _is_back(self, sonarr, row, before: dict, size: int) -> bool:
        """Whether Sonarr has every episode on one file it didn't have them on before, of the held
        copy's size. The held copy is deleted on this answer and nothing less."""
        now = set(self._files_on(sonarr, row).values())
        if len(now) != 1 or None in now or now & set(before.values()):
            return False
        return (sonarr.episode_file(now.pop()) or {}).get("size") == size

    def carry_on(self, daemon, sonarr, file_id: int) -> None:
        """Let the series go on, once Sonarr has no import of it to finish and every episode of the
        stopped file has a file again. In that order: during an import they can all still have the
        original, which the import is about to replace."""
        store = daemon.store
        row = next((r for r in store.data["stopped"] if r["file_id"] == file_id), None)
        if row is None:
            return
        if (why := _still_importing(sonarr)) is not None:
            store.say(f"{row['ident']}: can't carry on yet: {why}")
            return
        rows = {e.get("id"): e for e in sonarr.episode_rows(row["series_id"]) or []
                if isinstance(e, dict)}
        missing = [i for i in row["episode_ids"]
                   if not isinstance((rows.get(i) or {}).get("episodeFileId"), int)
                   or rows[i]["episodeFileId"] < 1]
        if missing or not row["episode_ids"]:
            store.say(f"{row['ident']}: can't carry on yet: an episode of it still has no file")
            return
        shutil.rmtree(folder_for(daemon.cfg, file_id), ignore_errors=True)
        store.unstop(file_id)
        if row["series_id"] in store.data["series"]:
            # the file is not split again on the old approval: a new one says so
            self._forget(daemon, row["series_id"], file_id)
        store.say(f"{row['ident']}: carrying on")
