"""The staging directory as Sonarr's in-tray, and checking the post was collected.

A grab isn't finished when the file lands in staging. It's finished when Sonarr
has imported it and the file has left. Once, a 685MB Tom Scott episode
sat in /media/downloads/reefarr for five days: Sonarr parsed the name fine, the
DownloadedEpisodesScan simply never took, and sending the identical scan again
imported it at once. Nothing noticed, because the scan was fire-and-forget and
the grab was recorded as a success the moment it was sent.

So an import is confirmed by the only evidence that can't lie — the file is gone
(importMode is Move, see Sonarr.scan) — and a file still sitting there after
Sonarr says it's finished gets one more scan. What's left after that is a
problem a person should look at, not a success.

Nothing here deletes anything. This directory is Sonarr's import path, and a
file Sonarr won't take is evidence, not junk.

That is a promise about finished files, and it holds outside this module too.
The deleting that does happen in staging is of temp files, names starting
.tvg- that downloader.py made and _finished() below never counts: download()
clears its own kind older than six hours, and the download queue's pump
deletes a killed entry's own temp files, by exact name, so that its one retry
starts from nothing rather than resuming the download that stalled
(pump._delete_debris). download() replacing a file it downloads over, under
the same release name, is the one other way a finished file goes, and that
was always so (see Ledger).
"""

from __future__ import annotations

import json
import logging
import os
import re
import stat
import time
from dataclasses import dataclass
from pathlib import Path

from . import statefile
from .addresses import network_failure, without_secrets

log = logging.getLogger(__name__)

# long enough for a multi-GB file to be copied across to the NAS. Sonarr runs
# disk-heavy commands one at a time, so a scan can also sit queued behind one of
# its own torrent imports first; giving up early would read that as stuck.
IMPORT_TIMEOUT_SECONDS = 600

# how many scans a file gets before it counts as stuck. Two, because the one
# case seen in the wild was fixed by exactly one more.
IMPORT_ATTEMPTS = 2

# the sweep leaves anything younger than this alone: a margin rather than a
# lock, against a rename that has only just happened. With the download queue
# on, its children rename into staging whenever they finish and then wait for
# Sonarr themselves, and a margin can't cover those — a file can be any age by
# the time it's renamed in. So the Run passes the queue's owned stems as
# leftovers' and sweep's `skip`, and those are kept out by name. A queue that's
# switched off but still draining goes on renaming in here, so it's passed its
# stems the same way. Only with no queue at all (switched off and emptied, or no
# queue file beside a one-shot run) does nothing else download here, and with
# this process single-threaded the margin is then the whole rule, as it always
# was.
SWEEP_MIN_AGE_SECONDS = 300

# What a ledger entry is: a file name, which no filesystem here lets be longer
# than 255, and the "source:id" of the video it came from. The longest of those
# the loop writes is a manual grab's with the download queue off, whose id is the
# pasted address when yt-dlp's own is not one it can use (Runner.grab_manual): a
# source's name (at most 128, the alphabet and length manualgrab.HANDLE holds one
# to), a colon, and an address of at most 2,048 (manualgrab's _GRAB_URL_MAX). A
# bound under that drops the entry the next time the file is read, and the
# leftover in staging is no longer known for the video it came from.
NAME_CHARS = 255
SOURCE_KEY_CHARS = 128 + 1 + 2048

_MEDIA_SUFFIXES = {".mkv", ".mp4", ".webm", ".m4v", ".mov", ".avi", ".ts"}

# naming.release_name()'s tail: "... [quality][audio][video]-source". Only
# files this project wrote are ever swept — the directory is ours today, but
# handing a stranger's file to Sonarr would be worse than leaving it alone.
_OURS = re.compile(r"\[[^\]]+\]\[[^\]]+\]\[[^\]]+\]-[A-Za-z0-9_.-]+$")


@dataclass
class Import:
    state: str   # imported | stuck | pending
    detail: str


def _finished(path: Path) -> bool:
    """A completed download of ours, as opposed to a temp file or a stranger's.

    A regular file and never a link to one: downloader.py only ever leaves regular
    files here, and a link under one of our names would have Sonarr scan and move
    whatever it points at."""
    if (path.name.startswith(".")          # .tvg-* temps are downloader.py's
            or path.suffix.lower() not in _MEDIA_SUFFIXES
            or not _OURS.search(path.stem)):
        return False
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False  # gone since the listing: someone imported it


def staged(staging_dir: Path, stem: str) -> Path | None:
    """The finished file for this exact release name, if one is already there.

    Only ever there because an earlier run downloaded it and Sonarr didn't take
    it. A matching name is NOT proof it's the same video — see Ledger.
    """
    if not staging_dir.is_dir():
        return None
    # a listing and an exact compare rather than a glob: release names are full of
    # [brackets], which glob reads as character sets
    for path in staging_dir.iterdir():
        if path.stem == stem and _finished(path):
            return path
    return None


def leftovers(staging_dir: Path, min_age: float = SWEEP_MIN_AGE_SECONDS,
              now: float | None = None, skip=frozenset()) -> list[Path]:
    """Finished files of ours that are old enough to have been imported by now.

    `skip` is release stems (a file's name less its extension) that somebody
    else is still handling and the sweep must not scan as well: two scans of
    one file would each report it, and each would fire its own notification.
    Matched exactly against path.stem — a release name is the whole identity
    here, and no two episodes share one. Empty by default, which is every
    finished file as before.
    """
    if not staging_dir.is_dir():
        return []
    cutoff = (time.time() if now is None else now) - min_age
    out = []
    for path in sorted(staging_dir.iterdir()):
        if path.stem in skip:
            continue
        try:
            if _finished(path) and path.stat().st_mtime < cutoff:
                out.append(path)
        except OSError:
            continue  # gone between the listing and the stat: someone imported it
    return out


def ledger_path(cfg) -> Path:
    """Where the staging Ledger lives, for a given config.

    Beside the status cache on purpose: no config knob of its own, and a test
    that points status_cache at a temp dir keeps this there too. A function
    rather than an expression at the Runner, the one place that opened it,
    because the download queue's pump records its downloads in the same
    ledger and has to reach the same file — two copies of the derivation would
    drift, and a ledger written to the wrong name reads as empty, which costs
    a re-download of whatever it should have vouched for.
    """
    return Path(cfg.status_cache).with_name(".staging-ledger.json")


class Ledger:
    """Which video each file in staging came from, as "source:id".

    A release name is series + SxxExx + title + quality tags + source, and says
    nothing about *which* video. Two uploads from one channel at the same
    resolution and codecs share a name — so an earlier, wrong match can be
    sitting in staging under exactly the name the right match would get. A
    leftover is only reused for the candidate that produced it; anything else
    downloads as usual, and download() replaces the file.

    Lives beside the status cache with the same write-beside-then-replace, and
    forgets files that have left staging each time it's saved.

    Two writers, never at once. A Runner loads it when it's built and saves it
    whole at the end of run() or run_manual(). The download queue's pump,
    when it reaps a child whose file is still in staging, builds a Ledger of
    its own, records that one file and saves it on the spot
    (pump._record_ledger). The pump only ever runs between Runners (pump.py,
    "Where it runs"), and every Runner loads this file fresh, so each save is
    made from the other's last one and there's nothing to merge. Saving whole
    from a stale load is exactly what that ordering is there to prevent.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        # OSError and ValueError, and RecursionError for "[[[[..." — which is
        # neither, and this is Runner.__init__, so it stopped every cycle until
        # somebody deleted the file. Every way of not being able to read it reads
        # as empty, and empty is the safe reading: the ledger only ever says "yes,
        # this staged file is that video", so one that says nothing makes the
        # Runner download over a same-named leftover instead of importing it on
        # the strength of its name. That costs a download and some of the run's
        # budget. It never deletes a file and never imports a stranger. The next
        # save() replaces the file.
        #
        # An entry is read one at a time and kept only if it is a file name and a
        # "source:id", both text: what is here is what save() writes back, and a
        # value that is not text would be saved for ever, and a name that is not
        # a file name is one nothing in staging can match.
        raw = statefile.load(self.path)
        self._data: dict[str, str] = {
            name: key for name, key in (raw.items() if isinstance(raw, dict) else ())
            if isinstance(name, str) and 0 < len(name) <= NAME_CHARS
            and isinstance(key, str) and 0 < len(key) <= SOURCE_KEY_CHARS}

    def record(self, filename: str, source_key: str) -> None:
        self._data[filename] = source_key

    def came_from(self, filename: str, source_key: str) -> bool:
        return self._data.get(filename) == source_key

    def save(self, staging_dir: Path) -> None:
        if staging_dir.is_dir():
            present = {p.name for p in staging_dir.iterdir()}
            self._data = {name: key for name, key in self._data.items() if name in present}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            statefile.replace(self.path, json.dumps(self._data).encode("utf-8"))
        except OSError as exc:
            # losing the ledger only costs a re-download, never a wrong import
            log.debug("could not save the staging ledger: %s", exc)


def _rejections(sonarr, remote: str) -> list[str]:
    """Why Sonarr won't take a file, in its own words — best effort. A scan's
    command only says it finished; the per-file reasons ("Not an upgrade for
    existing episode file(s)", ...) are only exposed by the manual-import preview."""
    ask = getattr(sonarr, "import_rejections", None)
    if ask is None:
        return []
    try:
        return ask(remote)
    except Exception as exc:
        log.debug("couldn't ask Sonarr why it refused %s: %s", remote, exc)
        return []


def import_file(sonarr, path: Path, sonarr_dir: str, *, timeout: float = IMPORT_TIMEOUT_SECONDS,
                attempts: int = IMPORT_ATTEMPTS, tick=None) -> Import:
    """Hand one file to Sonarr and confirm it went.

    `path` is where this container sees the file and `sonarr_dir` is where Sonarr
    sees the same directory — see Config.sonarr_staging_dir. `tick` is called
    between polls, so whatever is watching (the web UI's progress strip) can see
    that the wait is a wait and not a hang.
    """
    remote = f"{sonarr_dir.rstrip('/')}/{path.name}"
    wait_kw = {}
    if tick is not None:
        def _sleep(seconds):
            tick()
            time.sleep(seconds)
        wait_kw["sleep"] = _sleep
    last = ""
    for attempt in range(1, attempts + 1):
        command = sonarr.scan(remote) or {}
        why = f"Sonarr's import hadn't finished after {int(timeout)}s"
        if command.get("id") is None:
            why = "Sonarr gave back no command to follow"
        try:
            done = sonarr.wait_for_command(command.get("id"), timeout, **wait_kw)
        except Exception as exc:
            # the scan was sent; losing sight of it isn't the same as it failing.
            # Treat it like a slow import — the file tells the truth either way.
            # `why` reaches the tracked-series rows and the download queue's
            # results, pages with no login, so it says the type and status
            # only; the log keeps the message with the address cut to host and
            # path (addresses)
            log.warning("  lost track of Sonarr's import of %s: %s", path.name,
                        without_secrets(str(exc)))
            why = f"lost track of Sonarr's import ({network_failure(exc) or type(exc).__name__})"
            done = None
        if not path.exists():
            return Import("imported", "imported" if attempt == 1 else f"imported on scan {attempt}")
        if done is None:
            # Still running, or nothing to follow. A big file on its way to the NAS
            # is still in staging mid-copy, so this is not "stuck". There's nothing
            # to gain from scanning again now — Sonarr folds an identical scan into
            # the one it already has — so leave it for the next sweep to look at.
            return Import("pending", why)
        last = (done.get("message") or done.get("status") or "").strip()
        log.warning("  Sonarr finished scan %d of %s but didn't take it%s",
                    attempt, path.name, f" ({last})" if last else "")
    reasons = _rejections(sonarr, remote)
    said = "; ".join(reasons) if reasons else last
    return Import(
        "stuck",
        f"Sonarr didn't import it after {attempts} scan(s)"
        + (f" — Sonarr says: {said}" if said else "")
        + "; it's still in staging",
    )


def sweep(sonarr, staging_dir: Path, sonarr_dir: str, tick=None, skip=frozenset(),
          **kw) -> list[tuple[Path, Import]]:
    """Give everything still sitting in staging one more try.

    Runs at the start of every full cycle, so a restart counts too. One scan per
    file per cycle: a file that's still stuck gets another go next cycle, and if
    its episode is still wanted, _fulfil tries again and reports it as a problem.
    `tick(path)` is called as each file is handed over, and between polls.
    `skip` goes straight to leftovers(), which says what it's for.
    """
    outcomes = []
    for path in leftovers(staging_dir, skip=skip):
        per_file = (lambda p=path: tick(p)) if tick is not None else None
        if per_file is not None:
            per_file()
        outcome = import_file(sonarr, path, sonarr_dir, attempts=1, tick=per_file, **kw)
        outcomes.append((path, outcome))
        if outcome.state == "imported":
            log.info("staging sweep: %s had been left behind; Sonarr has it now", path.name)
        else:
            log.warning("staging sweep: %s — %s", path.name, outcome.detail)
    return outcomes
