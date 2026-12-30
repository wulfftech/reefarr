"""What the Episode verification page and a series' page draw, from config.yml and verification's
files.

Nothing here asks Sonarr anything or reads a library file, so both pages draw with Sonarr down and
the container stopped. The series in the picker are the ones the container last listed from
Sonarr. Whether verification is on is config.yml's to say; what it is doing within that is its
file's; and the file's age decides whether anybody is there to do it, by the rule Docker's health
check uses (verify/daemon.py's QUIET).

Every value a page gets has been through verify/state.py's readers, and the one path this builds,
a picture's, is made from an episode id and a word from state.PICTURES, and only for a picture the
series' results list for that episode.
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

from .. import statefile
from ..split import daemon as splitter
from ..split import rules
from ..split import state as split_state
from ..verify import daemon, state
from ..verify import verdict as v

# (word, class, mark) for each overall verdict's pill. Every mark is one the app already draws
PILLS = {
    v.MATCHES: ("matches", "pill-grabbed", "check"),
    v.LOOKS_LIKE: ("misfiled", "pill-failed", "x"),
    v.SUBTITLES_ARE: ("sub mismatch", "pill-new", "alert"),
    v.CANT_TELL: ("unable to determine", "", "help"),
}
# (word, class, mark) for what one kind of evidence says in its column: the row's own episode, or
# another
CHECKS = {
    "match": ("match", "pill-grabbed", "check"),
    "mismatch": ("mismatch", "pill-failed", "x"),
}
# the order a series' page draws its episodes in: what wants a look first
ORDER = (v.LOOKS_LIKE, v.SUBTITLES_ARE, v.CANT_TELL, v.MATCHES)
SHOWS = ("all", "problems")


def status(cfg, data: dict, now: dt.datetime) -> str:
    if data["updated"] is None:
        return "never"
    if daemon.quiet(data, now):
        return "quiet"
    if not cfg.verify.enabled:
        return "off"
    return data["state"] or "idle"


def _problems(entry: dict) -> int:
    """A checked series' files that want a look: a video that is another episode, or subtitles
    that are another episode's, or two files that are one video, or one on more episodes than it has
    the length of. The page sorts on it, and the rail counts it."""
    return (entry["counts"][v.LOOKS_LIKE] + entry["counts"][v.SUBTITLES_ARE] + entry["same_video"]
            + entry["overlinked"])


def _total(entry: dict) -> int:
    """The episodes a series' check judged: every one lands in exactly one overall verdict."""
    return sum(entry["counts"].values())


def problems(cfg) -> int:
    """Every checked series' problems, for the rail's link to the page. The page's own file and
    rule, so the two say the same thing."""
    return sum(_problems(entry) for entry in state.read(cfg.verify_file)["series"].values())


# the log's lines a page of it draws
LOG_PAGE = 25


def _pages(count: int, size: int, asked) -> tuple[int, int]:
    """(page, pages): anything not a whole number is page 1, and a page past the end is the last."""
    pages = max(1, -(-count // size))
    try:
        got = int(asked)
    except (TypeError, ValueError):
        got = 1
    return min(max(got, 1), pages), pages


# seconds a file takes each way of checking before any check has been timed (daemon._rate), and
# what every check does besides. Listening is only for the files whose stills are not sure
RATE_GUESS = {"still": 45.0, "card": 60.0, "subtitles": 1.0, "audio": 90.0, "same": 40.0,
              "base": 1.0}
# the duplicate video check beside stills decodes a file the stills already decode: a share of
# the stills' time
SAME_WITH_STILL = 0.15
# the share of a series' episodes that match, at or above which its Correct is good, and below
# the second, bad
CORRECT_GOOD, CORRECT_FAIR = 95, 80


def rates(data: dict) -> dict:
    """{method or "base": seconds a file}: what checks have taken, else RATE_GUESS."""
    return {m: round(data["rates"][m][0] / data["rates"][m][1], 2) if m in data["rates"] else guess
            for m, guess in RATE_GUESS.items()}


def methods_offered(cfg) -> list:
    """[{method, label, ticked}] for Check Series: the ways Settings offers, Default ones ticked."""
    return [{"method": m, "label": METHOD_LABELS[m], "ticked": mode == "default"}
            for m, mode in daemon.offered(cfg).items()]


def methods_asked(cfg, form):
    """The ways Check Series' dialog ticked, in state.METHODS' order; None where the form came
    without it (no script), which takes Settings' defaults; False where none was ticked or one
    is not offered."""
    if not form.get("picked"):
        return None
    ticked = form.getlist("method")
    can = daemon.offered(cfg)
    if not ticked or len(ticked) > len(state.METHODS) or any(m not in can for m in ticked):
        return False
    return state.methods_of(list(dict.fromkeys(ticked)))


def correct(entry: dict) -> dict | None:
    """{percent, grade}: the share of a series' episodes that match, and whether that is good,
    fair or bad (CORRECT_GOOD, CORRECT_FAIR). None with nothing judged."""
    total = _total(entry)
    if not total:
        return None
    percent = 100 * entry["counts"][v.MATCHES] / total
    grade = "good" if percent >= CORRECT_GOOD else "fair" if percent >= CORRECT_FAIR else "bad"
    return {"percent": int(percent) if percent < 100 else 100, "grade": grade}


def series_files(listed: dict, season: int | None = None) -> int:
    """A listed series' files: one season's, or every season's from 1, as a whole check takes."""
    if season is not None:
        return listed["files"].get(season, 0)
    return sum(n for k, n in listed["files"].items() if k >= 1)


def page(cfg, now: dt.datetime, log_page=None) -> dict:
    data = state.read(cfg.verify_file)
    lp, log_pages = _pages(len(data["log"]), LOG_PAGE, log_page)
    checked = [{"id": sid, **entry, "problems": _problems(entry), "total": _total(entry),
                "correct": correct(entry),
                "method_names": [METHOD_LABELS[m] for m in entry["methods"] or ()]}
               for sid, entry in data["series"].items()]
    checked.sort(key=lambda s: (-s["problems"], s["title"].lower()))
    check = data["check"]
    return {
        "episodes": sum(s["total"] for s in checked),
        "problems": sum(s["problems"] for s in checked),
        "status": status(cfg, data, now),
        "updated": data["updated"],
        "progress": data["progress"],
        "stt": bool(cfg.verify.stt_url),
        "check": check,
        "percent": (round(100 * check["done"] / check["of"], 1)
                    if check and check["of"] else None),
        "queue": data["queue"],
        "library": [{**s, "file_count": series_files(s)} for s in data["library"]],
        "methods": methods_offered(cfg),
        "rates": rates(data),
        "same_share": SAME_WITH_STILL,
        "checked": checked,
        "log": data["log"][(lp - 1) * LOG_PAGE:lp * LOG_PAGE],
        "log_page": lp,
        "log_pages": log_pages,
    }


def numbers(ident: str) -> tuple:
    """(season, episode) from an ident ("6x14")."""
    return _order({"ident": ident})


def clock(seconds: float) -> str:
    """A time in a file as the page says it: 21:10, or 1:02:05 past an hour."""
    whole = int(seconds)
    hours, rest = divmod(whole, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _twin(t: dict) -> dict:
    return {**t, "percent": round(100 * t["share"]),
            "span": f"{clock(t['at'][0])} to {clock(t['at'][1])}" if t["at"] else ""}


def problem(row: dict) -> bool:
    """Whether a row is something to fix: another episode's video or subtitles, a file that is
    the same video as another episode's, one that holds a story Sonarr doesn't link it to, or one
    on more episodes than it has the length of."""
    return (row["verdict"] in (v.LOOKS_LIKE, v.SUBTITLES_ARE) or bool(row["same_video"])
            or bool(row["holds"]) or bool(row["overlinked"]))


def _order(e: dict) -> tuple:
    """A row's place in its season, from its ident ("6x14"), for a file's episodes in order."""
    season, _, number = e["ident"].partition("x")
    return int(season), int(number)


def worst(verdicts) -> str:
    """The verdict of the lot that wants a look first (ORDER)."""
    return min(verdicts, key=ORDER.index)


def files(rows: list) -> list:
    """A season's rows, one entry for each file: a file on two episodes is two rows that repeat
    one finding. An entry holds the file's rows in episode order and the verdict the file gets, the
    worst of theirs. A row with no file is an entry of its own. The entries keep the order the
    first row of each had."""
    entries, by_file = [], {}
    for row in rows:
        entry = by_file.get(row["file_id"]) if row["file_id"] is not None else None
        if entry is None:
            entry = {"file_id": row["file_id"], "rows": []}
            entries.append(entry)
            if row["file_id"] is not None:
                by_file[row["file_id"]] = entry
        entry["rows"].append(row)
    for entry in entries:
        entry["rows"].sort(key=_order)
        first = entry["rows"][0]
        verdict = worst(r["verdict"] for r in entry["rows"])
        entry.update(verdict=verdict, pill=PILLS[verdict], file=first["file"], ident=first["ident"],
                     idents=[r["ident"] for r in entry["rows"]],
                     multi=len(entry["rows"]) > 1,
                     length=_length(entry["rows"]), holds=_holds(entry["rows"]),
                     overlinked=first["overlinked"],
                     movable=any(r["movable"] for r in entry["rows"]),
                     problem=any(problem(r) for r in entry["rows"]))
    return entries


def _length(rows: list) -> dict | None:
    """A file's length beside TVDB's run time for the episodes it is on: {runs, tvdb, off}, the
    first as the page says a time and the second in minutes, either None, and whether they are
    more than daemon.LENGTH_SLACK apart; None when both are None."""
    seconds = rows[0].get("seconds")
    minutes = [r.get("runtime") for r in rows]
    tvdb = sum(minutes) if minutes and None not in minutes else None
    if not seconds and tvdb is None:
        return None
    # credits, a recap or TVDB's rounding put a file a minute or two either side of its run time;
    # past that the page marks it (daemon.LENGTH_SLACK, the same allowance a story is counted by)
    off = bool(seconds and tvdb is not None and abs(seconds - tvdb * 60) > daemon.LENGTH_SLACK)
    return {"runs": clock(seconds) if seconds else None, "tvdb": tvdb, "off": off}


def _holds(rows: list) -> list:
    """The stories a file holds besides its episodes, once each, in episode order."""
    seen = {}
    for r in rows:
        for h in r["holds"]:
            seen.setdefault(h["episode_id"], h)
    return sorted(seen.values(), key=_order)


def splits(cfg, series_id: int) -> dict:
    """{file id: what the splitter has for it} for the series' files that hold another story
    (split/held.py): {state, ...}, where the state is

      ready      its cut is worked out, so the page offers Split Episodes: `digest`, what an
                 approval is held to, and `pieces`, each with the file it would replace
      queued, splitting, stopped, split, ignored
      waiting    not measured yet
      no cut     the series' Split Rule finds no cut in it
      blocked    no rule would: the splitter's page has why

    From the splitter's own files, read once for a page."""
    data = split_state.read(cfg.split_file)
    entry = data["series"].get(series_id)
    out = {h["file_id"]: {"state": "split"}
           for h in split_state.read_history(split_state.history_path(cfg.split_file))
           if h["series_id"] == series_id and h["result"] == "split"}
    if entry is None:
        return out
    stopped = {r["file_id"] for r in data["stopped"]}
    flying = (data["flight"] or {}).get("file_id")
    asked = set(split_state.pending_asks(split_state.asks_path(cfg.split_file))["approve_files"])
    for f in entry["files"]:
        fid = f["file_id"]
        if not f["held"] or fid in out:
            continue
        if fid in stopped:
            got = {"state": "stopped"}
        elif fid == flying:
            got = {"state": "splitting"}
        elif fid in entry["approved_files"] or f"{series_id}:{fid}:{f['digest']}" in asked:
            got = {"state": "queued"}
        elif f["left_out"]:
            got = {"state": "ignored"}
        elif f["digest"] is not None:
            replaced = {r["id"]: r["file"] for r in f["replaces"]}
            got = {"state": "ready", "digest": f["digest"],
                   "cuts": [{"k": c["k"], "pictures": c["pictures"]} for c in f["cuts"]],
                   "pieces": [{**e, "span": f"{rules.clock(a)} to {rules.clock(b)}",
                               "length": rules.clock(b - a), "replaces": replaced.get(e["id"])}
                              for e, (a, b) in zip(f["episodes"], f["pieces"])]}
        elif f["reason"] == splitter.NOT_MEASURED:
            got = {"state": "waiting"}
        else:
            got = {"state": "blocked" if f["blocked"] else "no cut"}
        out[fid] = got
    return out


def split_key(cfg, series_id: int, value) -> str | None:
    """The splitter's ask for a press of Split Episodes, or None when `value` ("<file id>:<digest>")
    is not a file the page offers it for now, with the cut it showed."""
    text, _, digest = value.partition(":") if isinstance(value, str) else ("", "", "")
    got = splits(cfg, series_id).get(_digits(text)) or {}
    if got.get("state") != "ready" or digest != got["digest"]:
        return None
    return f"{series_id}:{int(text)}:{digest}"


def movable(e: dict) -> bool:
    """Whether a row has a Reimport checkbox: a file that looks like another episode's."""
    return (e["verdict"] == v.LOOKS_LIKE and e["file_id"] is not None and e["other_id"] is not None)


def _options(season: dict) -> list:
    """The episodes a file of this season may be sent to: the season's own list, with or without
    a file. A result written before the list was kept offers the episodes its rows name."""
    if season["roster"]:
        return season["roster"]
    named = {e["episode_id"]: {"episode_id": e["episode_id"], "ident": e["ident"], "title": e["title"]}
             for e in season["episodes"]}
    for e in season["episodes"]:
        if e["other_id"] is not None and e["other"] is not None:
            named.setdefault(e["other_id"], {"episode_id": e["other_id"], "ident": e["other"],
                                             "title": e["other_title"]})
    return sorted(named.values(), key=lambda o: o["ident"])


def _percent(value) -> int | None:
    return None if value is None else round(100 * value)


def _raw(e: dict, k: dict) -> dict | None:
    """A still's correlations as percentages, or None for a result written before they were kept
    (every one of them missing), which the page draws as its z scores."""
    own, best, home = (_percent(k[name]) for name in ("own_raw", "best_raw", "home_raw"))
    if own is None and best is None and home is None:
        return None
    other, ident = k["other"], e["ident"]
    # [(label, value)], short enough to scan in a narrow column: the file against the filed
    # episode's still, the closest other still ("Next Closest: 1x41 (71%)", or "Closest" where it
    # beats the filed one's), and that still on its own file
    lines = []
    if own is not None:
        lines.append((f"{ident} still", f"{own}%"))
    if best is not None:
        named = other if other is not None else k.get("rival")
        label = "Closest" if own is not None and best > own else "Next Closest"
        lines.append((label, f"{named} ({best}%)" if named is not None else f"{best}%"))
    if other is not None and home is not None:
        lines.append((f"{other} still on its file", f"{home}%"))
    return {"own": own, "best": best, "home": home, "other": other, "shared": k["shared"],
            "lines": lines}


# how far a z stands above the season's other files, in words, for a column's hover: at a kind's
# STRONG it is a strong match, from half of that a weak one, and below it none
STRENGTH = (("Strong match", 1.0), ("Weak match", 0.5))


def strength(z: float, strong: float) -> str:
    """A z as the words a column's hover gives it."""
    return next((words for words, part in STRENGTH if z >= strong * part), "No match")


def _strengths(ident: str, k: dict, strong: float) -> list:
    """A kind's z scores in words: the filed episode's, then the closest other's (the one it
    looks like where it does)."""
    lines = []
    if k["own"] is not None:
        lines.append(f"{ident}: {strength(k['own'], strong)}")
    if k["best"] is not None:
        lines.append(f"{k['other'] or k.get('rival') or 'Other'}: {strength(k['best'], strong)}")
    return lines


def _checked(says, own: str, tip: list) -> dict:
    """A kind's column from the episode it says the video is: {says, other, pill, tip}. `pill` is
    CHECKS' match where `says` is the row's own and mismatch where it is another, None where the
    kind can't tell."""
    other = says is not None and says != own
    pill = None if says is None else CHECKS["mismatch" if other else "match"]
    return {"says": says, "other": other, "pill": pill, "tip": "\n".join(tip)}


def cell(e: dict, kind: str, both: str) -> dict | None:
    """One kind's column: {says, other, pill, tip}. `says` is the episode that kind says the video
    is (both stories where they named the file's two), None where it can't tell; `other` is
    whether that is not the row's own, and `pill` says so; `tip` the scores behind it, a line
    each, for the hover. None for a kind that was not taken."""
    k = e[kind]
    if k is None:
        return None
    if both and kind in e["basis"]:
        # what named a file's two stories is said of the two, not of the file set against one
        says = e["ident"] if e["verdict"] != v.LOOKS_LIKE else both
        if says == both:
            # the halves named them: the whole file's scores are not what the column says
            return _checked(says, e["ident"],
                            [f"Half {n}: {s['ident']}" for n, s in enumerate(e["stories"], 1)])
    else:
        says = {v.MATCHES: e["ident"], v.LOOKS_LIKE: k["other"]}.get(k["verdict"])
    raw = _raw(e, k) if kind == "still" else None
    if raw is not None:
        tip = [f"{label}: {value}" for label, value in raw["lines"]]
        if raw["shared"]:
            tip.append("Shared picture")
    else:
        tip = _strengths(e["ident"], k, v.STILL_STRONG if kind == "still" else v.DIALOGUE_STRONG)
    return _checked(says, e["ident"], tip)


def card_cell(e: dict) -> dict | None:
    """The Title Card column, as cell() gives one, or None."""
    card = e["card"]
    if card is None:
        return None
    says = {v.MATCHES: e["ident"], v.LOOKS_LIKE: card["other"]}.get(card["verdict"])
    tip = [f"Read: \u201c{card['text']}\u201d"]
    if card["at"] is not None:
        tip.append(f"At: {clock(card['at'])}")
    tip += [f"{e['ident']}: {round(100 * (card['own'] or 0))}%",
            f"Next Closest: {round(100 * (card['best'] or 0))}%"]
    return _checked(says, e["ident"], tip)


def _row(e: dict) -> dict:
    """One episode's row."""
    both = " + ".join(s["ident"] for s in _in_order(e["stories"]))
    card = e["card"]
    # the name the card gives, for the page to set beside the one the library has: a title read
    # whole is the same name; one read short of it ("barbecue" for "Barbeque") is worth a look
    real = None
    if card is not None and card["verdict"] == v.MATCHES and card["text"]:
        real = {"text": card["text"], "same": (card["own"] or 0) >= 0.999}
    elif card is not None and card["verdict"] == v.LOOKS_LIKE and card["text"]:
        # the card's own episode, not the row's: where the still says otherwise the row has none
        real = {"text": card["text"], "same": False, "other": card["other"]}
    return {**e, "pill": PILLS[e["verdict"]], "real": real,
            "still_cell": cell(e, "still", both), "card_cell": card_cell(e),
            "audio_cell": cell(e, "audio", both), "subtitles_cell": cell(e, "subtitles", both),
            "movable": movable(e), "targets": targets(e), "synopsis": e["description"],
            "by_subtitles": e["verdict"] == v.MATCHES and e["basis"] == ["subtitles"],
            "method": method(e), "beside": beside(e),
            "same_video": [_twin(t) for t in e["same_video"]]}


def _in_order(found: list) -> list:
    return sorted(found, key=_order)


def resolved(e: dict, season_rows: dict, runtimes: dict) -> list:
    """The episodes a row's video is, for the Resolved Episode column, each {ident, title,
    synopsis, minutes}: none where it can't be told, its own where it matches, and where it looks
    like another, that one, or both stories of a file on a single episode that holds two. The
    synopsis is only another episode's: the row's own is under its name."""
    if e["verdict"] == v.CANT_TELL:
        return []
    if e["verdict"] != v.LOOKS_LIKE:
        return [{"ident": e["ident"], "title": e["title"], "synopsis": "", "minutes": 0}]
    named = {s["episode_id"]: s for s in e["stories"]}
    return [{"ident": named[t]["ident"] if t in named else e["other"],
             "title": named[t]["title"] if t in named else e["other_title"],
             "synopsis": (season_rows.get(t) or {}).get("description", ""),
             "minutes": runtimes.get(t) or 0} for t in targets(e)]


def beside(e: dict) -> dict | None:
    """The episode whose TVDB still the row's second pair of pictures shows: the one the file
    looks like, else the first story it holds besides its own. {episode_id, ident}, or None."""
    if e["verdict"] == v.LOOKS_LIKE and e["other_id"] is not None:
        return {"episode_id": e["other_id"], "ident": e["other"]}
    if e["holds"]:
        return {"episode_id": e["holds"][0]["episode_id"], "ident": e["holds"][0]["ident"]}
    return None



# what each kind of evidence is called in the Method column
METHODS = {"still": "Still", "audio": "Audio", "subtitles": "Subtitles", "card": "Title Card"}
# what each way of checking (state.METHODS) is called on Settings, Check Series and Checked
METHOD_LABELS = {**METHODS, "same": "Duplicate Video"}


def method(e: dict) -> str:
    """What a row's verdict rests on, for the Method column: the kinds of evidence its basis
    names, joined; a match the subtitle file alone makes says so, as that file is fetched by the
    file's name. Empty for a verdict that rests on nothing (can't tell)."""
    named = [METHODS.get(b, b) for b in e["basis"]]
    if e["verdict"] == v.MATCHES and e["basis"] == ["subtitles"]:
        return "Subtitles Only"
    return " + ".join(named)


def series_page(cfg, series_id: int, now: dt.datetime, show=None) -> dict | None:
    data = state.read(cfg.verify_file)
    results = state.read_results(state.results_path(cfg.verify_file, series_id))
    listed = next((s for s in data["library"] if s["id"] == series_id), None)
    if not results["seasons"] and listed is None and series_id not in data["series"]:
        return None
    # a series with something to fix opens on what is to fix: SpongeBob's every season is 1.6 MB
    summary = data["series"].get(series_id)
    show = show if show in SHOWS else ("problems" if summary and _problems(summary) else "all")
    cuts = splits(cfg, series_id)
    can_split = cfg.split.enabled and not splitter.quiet(split_state.read(cfg.split_file), now)
    # subtitles that are another episode's, on a file that is its own, can go through Bazarr
    can_unsub = cfg.verify.enabled and data["bazarr"]
    unsubs = set(state.pending_asks(state.asks_path(cfg.verify_file))["unsub"])
    seasons = []
    for number, season in sorted(results["seasons"].items()):
        by_id = {e["episode_id"]: e for e in season["episodes"]}
        runtimes = {o["episode_id"]: o.get("runtime") for o in season["roster"]}
        on: dict = {}
        for e in season["episodes"]:
            on[e["file_id"]] = on.get(e["file_id"], 0) + 1
        # a file on two episodes has a row, and a target, for each of its two stories already
        episodes = [e if on[e["file_id"]] == 1 else {**e, "alone": False} for e in season["episodes"]]
        rows = [{**_row(e), "resolved": resolved(e, by_id, runtimes)} for e in episodes]
        # the counts are the check's, one for each episode; the table is one row for each file
        counts = {k: sum(1 for r in rows if r["verdict"] == k) for k in v.OVERALL}
        twice = sum(1 for r in rows if r["same_video"])
        entries = files(rows)
        verdicts = {r["episode_id"]: r for r in rows}
        for g in entries:
            g["split"] = cuts.get(g["file_id"]) if g["holds"] else None
            g["unsub"] = (None if not any(_unsubbable(e) for e in g["rows"])
                          else "queued" if f"{series_id}:{g['file_id']}" in unsubs
                          else "ready" if can_unsub else None)
            for p in (g["split"] or {}).get("pieces", []):
                # the file a piece replaces may be the only copy of the episode it really is
                theirs = verdicts.get(p["id"])
                p["really"] = (theirs["other"] if p["replaces"] and theirs is not None
                               and theirs["verdict"] == v.LOOKS_LIKE else None)
        if show == "problems":
            entries = [g for g in entries if g["problem"]]
        if not entries:
            continue
        # what to fix first: another episode's video, its subtitles, then a file that is the same
        # video as another (whatever its own verdict), then can't tell, then matches
        entries.sort(key=lambda g: (not g["problem"], ORDER.index(g["verdict"])))
        seasons.append({"number": number, "checked": season["checked"], "stt": season["stt"],
                        "options": _options(season),
                        "movable": sum(1 for g in entries if g["movable"]),
                        # files whose subtitles can go through Bazarr now, ticked like a reimport
                        "unsubbable": sum(1 for g in entries if g["unsub"] == "ready"),
                        "twice": twice,
                        "total": sum(counts.values()),
                        # files to fix, for the season's heading, and whether it ships open
                        "problems": sum(1 for g in entries if g["problem"]),
                        "counts": counts, "rows": entries})
    for season in seasons:
        season["open"] = show == "problems" or len(seasons) == 1 or bool(season["problems"])
    check = data["check"]
    title = results["title"] or (listed or {}).get("title") or \
        (data["series"].get(series_id) or {}).get("title") or f"Series {series_id}"
    return {
        "id": series_id,
        "title": title,
        "status": status(cfg, data, now),
        "stt": bool(cfg.verify.stt_url),
        # the season picker's: every season listed, or where mismatches alone are shown, theirs
        "tvdb": (listed or {}).get("tvdb"),
        "seasons_listed": ([s["number"] for s in seasons] if show == "problems"
                           else (listed or {}).get("seasons", [])),
        # Check Series' dialog: the ways offered, their times, and the files each pick would check
        "methods": methods_offered(cfg),
        "rates": rates(data),
        "same_share": SAME_WITH_STILL,
        "files_all": series_files(listed) if listed else 0,
        "files_by_season": (listed or {}).get("files", {}),
        "seasons": seasons,
        "can_split": can_split,
        # a split asked for or going on: the page reloads until it is done
        "splitting": any(g["split"] and g["split"]["state"] in ("queued", "splitting")
                         for s in seasons for g in s["rows"]),
        "show": show,
        "summary": data["series"].get(series_id),
        "total": _total(data["series"][series_id]) if series_id in data["series"] else 0,
        "check": check if check and check["series_id"] == series_id else None,
        "reimport": mine if (mine := data["reimport"]) and mine["series_id"] == series_id else None,
        "stopped": stopped(cfg, series_id, data),
        "queued": [q for q in data["queue"] if q["series_id"] == series_id],
        "progress": data["progress"],
    }


def stopped(cfg, series_id: int, data: dict | None = None) -> list:
    """The series' reimports that stopped and have not been dismissed, newest first, each with
    `job`, the name it is dismissed by."""
    data = state.read(cfg.verify_file) if data is None else data
    gone = set(state.pending_asks(state.asks_path(cfg.verify_file))["dismiss"])
    kept = [r for r in (data["reimport"], *data["stopped"])
            if r and r["state"] == "stopped" and r["series_id"] == series_id]
    return [{**r, "job": job} for r in kept if (job := state.reimport_job(r)) not in gone]


def _unsubbable(e: dict) -> bool:
    """A row on a subtitle mismatch whose subtitle file is known and not removed since."""
    return e["verdict"] == v.SUBTITLES_ARE and e["subtitle_file"] is not None


def unsub_ok(cfg, series_id: int, file_id: int) -> bool:
    """Whether the file is on a subtitle mismatch in the series' results: the one file the
    page offers Remove Subtitles for."""
    results = state.read_results(state.results_path(cfg.verify_file, series_id))
    return any(e["file_id"] == file_id and _unsubbable(e)
               for season in results["seasons"].values() for e in season["episodes"])


def _digits(value) -> int | None:
    """An id off a form, or None: ASCII digits as a state file spells one, never anything else."""
    return int(value) if statefile.id_key(value) else None


def targets(e: dict) -> list:
    """The episodes a row's file is to go to unless the operator picks others, in episode order:
    the one it looks like, both stories where the file is on this episode alone and holds two
    others, else the episode it is on."""
    if e["verdict"] != v.LOOKS_LIKE or e["other_id"] is None:
        return [e["episode_id"]]
    if e.get("alone", True) and e["other_id"] in {s["episode_id"] for s in e["stories"]}:
        return [s["episode_id"] for s in _in_order(e["stories"])]
    return [e["other_id"]]


def reimport_pairs(cfg, series_id: int, form) -> list | None:
    """[(file id, [episode ids])] for what the form ticked, or None when any of it is not what
    the page offers: the `move` values are file ids, and a file has one `target-<file id>-<episode
    id>` for each episode it is on (`target-<file id>` too, for a file on one), each an episode id
    (the suggested one when the field is missing). A file on one episode that holds two others has
    a second, `target-<file id>-<episode id>-2`, which may be left empty to send the file to one.
    The targets are in episode order. Only a file the series' results list with a row that looks
    like another episode, to episodes of this series, as many as the file is on or holds, not
    those it is on, no episode twice (within a file or between two), at most state.MAX_MOVES
    files. Nothing ticked is []."""
    ticked = form.getlist("move")
    if not ticked:
        return []
    if len(ticked) > state.MAX_MOVES:
        return None
    results = state.read_results(state.results_path(cfg.verify_file, series_id))
    by_file, episodes = {}, {}
    for season in results["seasons"].values():
        episodes.update({o["episode_id"]: _order(o) for o in _options(season)})
        for e in season["episodes"]:
            if e["file_id"] is not None:
                by_file.setdefault(e["file_id"], []).append(e)
    pairs, taken = [], set()
    for text in ticked:
        fid = _digits(text)
        rows = by_file.get(fid)
        if not rows or not any(movable(e) for e in rows) or any(fid == f for f, _ in pairs) \
                or len(rows) > state.MAX_TARGETS:
            return None
        rows.sort(key=_order)
        picked = []
        for e in rows:
            offered = targets(e if len(rows) == 1 else {**e, "alone": False})
            for k, suggested in enumerate(offered):
                name = f"target-{fid}-{e['episode_id']}"
                wanted = form.get(f"{name}-{k + 1}" if k else name)
                if wanted is None and len(rows) == 1 and not k:
                    wanted = form.get(f"target-{fid}")
                if k and wanted == "":
                    continue
                target = suggested if wanted is None else _digits(wanted)
                if target is None or target not in episodes:
                    return None
                picked.append(target)
        if len(rows) == 1:
            picked.sort(key=episodes.get)
        if len(set(picked)) != len(picked) or taken & set(picked) \
                or set(picked) == {e["episode_id"] for e in rows}:
            return None
        taken.update(picked)
        pairs.append((fid, picked))
    return pairs


def listed(cfg, series_id: int, season: int | None) -> bool:
    """Whether the container last listed this series (and this season of it, with files) from
    Sonarr: a check is asked for only of what it listed."""
    for s in state.read(cfg.verify_file)["library"]:
        if s["id"] == series_id:
            return season is None or season in s["seasons"]
    return False


def picture(cfg, series_id: int, episode_id: int, which: str) -> Path | None:
    """The picture's path, or None unless the series' results list it for that episode. "other"
    is the still of an episode some other one looks like (other_still)."""
    if which == "other":
        return other_still(cfg, series_id, episode_id)
    if which not in state.PICTURES:
        return None
    results = state.read_results(state.results_path(cfg.verify_file, series_id))
    for season in results["seasons"].values():
        for e in season["episodes"]:
            if e["episode_id"] != episode_id:
                continue
            if which in e["pictures"]:
                path = state.pictures_dir(cfg.verify_file) / state.picture_name(episode_id, which)
                return path if path.is_file() else None
    return None


def other_still(cfg, series_id: int, episode_id: int) -> Path | None:
    """The still of the episode another one looks like, whose subtitles another carries, or that
    another's file holds besides its own: served only when the series' results name it as some episode's other, and its own still was made."""
    results = state.read_results(state.results_path(cfg.verify_file, series_id))
    named = {e["other_id"] for s in results["seasons"].values() for e in s["episodes"]}
    named |= {h["episode_id"] for s in results["seasons"].values() for e in s["episodes"]
              for h in (*e["holds"], *e["stories"])}
    if episode_id not in named:
        return None
    path = state.pictures_dir(cfg.verify_file) / state.picture_name(episode_id, "still")
    return path if path.is_file() else None
