"""Remove Subtitles: the subtitle file beside a video that is its own episode, where that file is
another episode's dialogue (verdict SUBTITLES_ARE), removed through Bazarr (reefarr/bazarr.py).

The page's ask names a series and a Sonarr file, and nothing else: which file is removed is
worked out here, from the series' results as last checked and the disk as it is now. It is
refused unless the file is still on a row whose verdict is a subtitle mismatch, Sonarr's file
is the one that was checked (its name and size), and the subtitle file beside it is the one the
check read (its name, size and time): the operator saw that one's words, and one that has taken its
place since may be the right one. Once removed, the row no longer has a subtitle file to
remove, so a second press before the season is checked again removes nothing. Nothing here deletes a file itself: Bazarr does, so it does not fetch the same one again.

Once it is gone, the file's season is checked again: the cache makes that quick, and Bazarr
may have fetched other subtitles for it by then.
"""

from __future__ import annotations

from pathlib import Path

from ..bazarr import BazarrError, BazarrUnknown
from ..split.daemon import library_file
from . import dialogue, state
from . import verdict as v


class Refused(Exception):
    """A removal not made, said for the page's log."""


def _rows(verify_file, series_id: int, file_id: int):
    """(season, [rows]) for the file in the series' results, or (None, [])."""
    results = state.read_results(state.results_path(verify_file, series_id))
    for number, season in results["seasons"].items():
        rows = [e for e in season["episodes"] if e["file_id"] == file_id]
        if rows:
            return number, rows
    return None, []


def _removed(verify_file, series_id: int, file_id: int) -> None:
    """The file's rows with no subtitle file to remove any more."""
    path = state.results_path(verify_file, series_id)
    results = state.read_results(path)
    for season in results["seasons"].values():
        for e in season["episodes"]:
            if e["file_id"] == file_id:
                e["subtitle_file"] = None
    state.write_results(path, results)


def remove(cfg, sonarr, bazarr, series_id: int, file_id: int) -> tuple[str, int]:
    """Remove the file's subtitles: (what was done, the season to check again). Raises Refused."""
    season, rows = _rows(cfg.verify_file, series_id, file_id)
    if not rows or not any(e["verdict"] == v.SUBTITLES_ARE for e in rows):
        raise Refused(f"file {file_id} is not on a subtitle mismatch in the results any more")
    names = "+".join(e["ident"] for e in rows)
    read = rows[0]["subtitle_file"]
    if read is None:
        raise Refused(f"{names}: the season has to be checked again first")
    if bazarr is None:
        raise Refused(f"{names}: Bazarr isn't set up (BAZARR_URL, BAZARR_API_KEY)")
    try:
        f = sonarr.episode_file(file_id)
        # as they are now: one kept from before would not have a root folder added since
        roots = [r.get("path") for r in sonarr.root_folders() or [] if isinstance(r, dict)]
    except Exception as exc:  # noqa: BLE001 - Sonarr down is a refusal, not a failed turn
        raise Refused(f"{names}: Sonarr didn't answer ({type(exc).__name__})") from None
    if not isinstance(f, dict) or f.get("id") != file_id:
        raise Refused(f"{names}: Sonarr no longer has the file")
    path, size = f.get("path"), f.get("size")
    name = str(path or "").replace("\\", "/").rsplit("/", 1)[-1][:300]
    if name != rows[0]["file"] or (rows[0]["size"] is not None and size != rows[0]["size"]):
        raise Refused(f"{names}: Sonarr's file has changed since it was checked")
    local = library_file(path, roots)
    beside = dialogue.subtitles_beside(local) if local else None
    if beside is None:
        raise Refused(f"{names}: no subtitle file beside the video any more")
    if dialogue.file_mark(beside) != read:
        raise Refused(f"{names}: its subtitle file has changed since it was checked")
    try:
        done = bazarr.remove(series_id, [e["episode_id"] for e in rows], Path(beside).name)
    except BazarrUnknown as exc:
        # taken as removed: pressed again, it could take what Bazarr has put there since
        _removed(cfg.verify_file, series_id, file_id)
        return f"{names}: {Path(beside).name} may have been removed: {exc}", season
    except BazarrError as exc:
        raise Refused(f"{names}: {exc}") from None
    _removed(cfg.verify_file, series_id, file_id)
    return f"{names}: {Path(beside).name} {done} in Bazarr", season
