"""Files Sonarr has on one episode that Episode Verification found to hold others as well.

Verification says which stories a file holds besides its own episode's (verify/verdict.py's
`holds`) and where in the file each one's TVDB still was found (`found_at`). Each such file is a
candidate beside find.py's, with two differences:

- its pieces go in the order the stories run in the file, which need not be the episodes' order:
  The Loud House's S01E36E35 plays 1x36 and then 1x35. The stills say which comes first, or
  verification's two stories in the order they run (verify/stories.py). A file where a still was
  not found and the order isn't known either is listed and not proposed;
- importing a piece onto an episode that has a file of its own makes Sonarr recycle that file,
  whole. Where it is on episodes this one doesn't hold, those would be left with none (5x37's
  file is nine episodes'), so that is not proposed either.

Pure functions over Sonarr's answers and verification's results: a result the library has moved
on from (another size, another episode, reimported since) is no candidate.
"""

from __future__ import annotations

from . import find


def candidates(series_id: int, episodes, files, results: dict, taken) -> list:
    """The series' files that hold more than the one episode Sonarr has them on, as `results`
    (verify/state.read_results) found them. `taken` is the file ids find.candidates gave."""
    by_file = {f["id"]: f for f in files if isinstance(f, dict) and find._id(f.get("id"))} \
        if isinstance(files, list) else {}
    known, on = {}, {}
    for e in episodes if isinstance(episodes, list) else []:
        if not isinstance(e, dict) or find._id(e.get("id")) is None:
            continue
        season, number = find._count(e.get("seasonNumber")), find._count(e.get("episodeNumber"))
        if season is None or number is None:
            continue
        title = e.get("title") if isinstance(e.get("title"), str) else ""
        known[e["id"]] = find.Episode(e["id"], season, number, title, e.get("monitored") is True)
        if find._id(e.get("episodeFileId")) is not None:
            on.setdefault(e["episodeFileId"], set()).add(e["id"])
    rows: dict = {}
    for season in results["seasons"].values():
        for row in season["episodes"]:
            if row["file_id"] is not None:
                rows.setdefault(row["file_id"], []).append(row)
    out = []
    for fid, judged in rows.items():
        f, row = by_file.get(fid), judged[0]
        if (len(judged) != 1 or not row["holds"] or fid in taken or f is None
                or on.get(fid) != {row["episode_id"]} or row["size"] is None
                or f.get("size") != row["size"]):
            continue
        at = {row["episode_id"]: row["found_at"],
              **{h["episode_id"]: h["found_at"] for h in row["holds"]}}
        if len(at) < 2 or any(eid not in known for eid in at):
            continue
        if all(seconds is None for seconds in at.values()):
            continue  # a result from before places were kept says nothing about where they are
        runs = [s["episode_id"] for s in row.get("stories") or []]
        out.append(_candidate(series_id, f, row["episode_id"], at, known, on, by_file,
                              runs if set(runs) == set(at) else None))
    out.sort(key=lambda c: (c.episodes[0].season, c.episodes[0].number, c.file_id))
    return out


def _candidate(series_id, f, own, at, known, on, by_file, runs=None):
    unseen = [known[e].ident for e in at if at[e] is None]
    if unseen and runs:
        unseen, order = [], runs
    else:
        order = sorted(at, key=lambda e: (known[e].season, known[e].number) if unseen else at[e])
    blocked, replaces = None, []
    if unseen:
        blocked = f"{', '.join(unseen)} not located"
    for eid in order:
        theirs = next((fid for fid, ids in on.items() if eid in ids), None)
        if eid == own or theirs is None:
            continue
        others = sorted((known[e] for e in on[theirs] - set(at)), key=lambda e: (e.season, e.number))
        if others and blocked is None:
            blocked = f"{known[eid].ident}'s file also holds {', '.join(e.ident for e in others)}"
        path = (by_file.get(theirs) or {}).get("path")
        name = path.replace("\\", "/").rsplit("/", 1)[-1] if isinstance(path, str) else ""
        replaces.append({"id": eid, "ident": known[eid].ident, "file_id": theirs, "file": name})
    path = f.get("path") if isinstance(f.get("path"), str) else ""
    return find.Candidate(f["id"], series_id, path, f["size"], [known[e] for e in order],
                          find._file_length(f), linked=own, at=[at[e] for e in order],
                          replaces=replaces, blocked=blocked)


def misplaced(c, pieces: list) -> str | None:
    """Why a held file's cuts can't be right, or None: each story's still, where
    it was found, has to be in the piece that goes to its episode."""
    for e, seconds, (start, end) in zip(c.episodes, c.at, pieces):
        if seconds is not None and not start <= seconds <= end:
            return f"cut misplaces {e.ident}"
    return None
