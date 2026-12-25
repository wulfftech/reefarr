"""From scores to verdicts: each kind of evidence's, and one overall.

**Normalised.** A raw score says little on its own. A still of the opening titles correlates well
with every file of the season; a description full of the show's usual words scores well against
every file's dialogue. So each still's (and each description's) score for a file is set against
the median and spread (the median absolute deviation) of its scores across the season's files:
z = (score - median) / spread. A still that is a frame of this episode stands out on this file
alone. The spread is floored, or a description that shares no words with most files turns one
stray word into a huge z.

**Each kind's verdict**, per episode, the same rule for stills and dialogue with their own
thresholds (set on Hey Arnold! season 5 and Seinfeld season 3):

- **matches** when its own z beats every other episode's by MARGIN;
- **looks like X** when X's z is STRONG or more and beats its own by MARGIN;
- **can't tell** otherwise, and whenever the episode has no still (or no description) of its own.

The other episodes a file is mapped to (a two-story file) are neither its own nor a rival.

**A still that accuses has to be a real match, and this file's alone.** A z says a still stands
out, not that it matches: a still whose scores barely vary across the season (spread at its floor)
turns a poor 0.42 into z 9.7, as The Loud House 2x44's did against 2x19 and 2x45. So a still says
"looks like X" only when X's still scores as well on X's own file (within SHARED_GAP): that is a
picture two files share, a reused shot or one picture TVDB gave two episodes (The Loud House 2x44
scores 0.999 on its own file, 7x18 and 7x23 0.997 on both), and only when X's still correlates
ACCUSE_RAW or more with this file. The floor is low because keyframes are seldom the still's own
frame: Seinfeld season 3's real matches are 0.40 to 0.85. A higher one, or a higher spread floor,
silences the still where the misnamed Seinfeld files need it, and the audio alone then points
three of them at the wrong episode (tests/test_verify_seinfeld.py). A two-story
file has as many accusers as stories: the strongest that pass, set in episode order against its
episodes in episode order, the first to the first. With fewer than that, each is set against the
episode of the part of the file it is in (`where`): the one still found of 1x01 and 1x02, on a file
linked to 1x03 and 1x04, is 1x02's, and it is in the second half.

**Nor does a still that its own file shows as it is overrule the audio.** SpongeBob 6x17's still, a
title card, is 0.995 on its own file and 0.766 on 6x16's, which is ACCUSE_RAW and a z of 11 there,
while 6x16's audio is sure it is 6x16. X's still at OWN_RAW or more on X's file and under it on
this one is X's file's picture and only like one of this file's, so where the audio is sure of the
file's own episode the still says nothing (_yield_to_audio).

**A file can hold a story Sonarr doesn't link it to.** A release of two stories is often imported
as one episode when the other already has a file: The Loud House's
S01E36E35-Lincoln.Loud-Girl.Guru+Come.Sale.Away is 22.5 minutes, linked to 1x36 only, and its
second half is all of 1x35, whose still and dialogue then outscore its own. So a file that runs a
story or more past its episodes' run times (`extra`) holds that many more: while its own episode's
evidence is there, the strongest rivals that could accuse it, up to `extra` of them, are stories
it holds (`holds`), neither its own nor a rival, as a two-story file's other episodes are.
Dialogue finds a story held only where that story takes over: in one of the file's parts, its
dialogue cut into as many as it would have stories, the story's description scores above its own
episodes' (dialogue.Descriptions.leads). Length is no proof of a second story, and a synopsis can be
the show's usual names: SpongeBob 1x17 Squeaky Boots is 11 minutes and then 7 of credits, and its
dialogue held 1x24, which scores 0.02 and 0.18 on its halves against its own 0.42 and 0.32. A real
one leads its half (3x05 in 3x06's file, 0.35 against 0.17, whose still is at 0.57, so the still
can't be what decides).

**Overall** (combine), from the stills, the subtitle file and the audio (speech-to-text):

- the video is its own episode when its still or its audio says matches;
- the video is X when its still or its audio says looks like X;
- both at once is the evidence disagreeing: can't tell;
- a subtitle file never says what the video is: it can be wrong on its own, as Seinfeld 3x19 to
  3x22's are. When it picks X and the video is its own, the subtitles are X's;
- with nothing said about the video, subtitles that pick their own episode are a match.

On Seinfeld season 3 that gave 17 matches, 4 "its subtitles are the next episode's", 2 can't
tell and none wrong (tests/test_verify_seinfeld.py).
"""

from __future__ import annotations

import statistics

MARGIN = 1.0
STILL_STRONG = 8.0
DIALOGUE_STRONG = 4.0
# the floors under each kind's spread: a correlation's spread across a season is 0.05 or more,
# a cosine's can be nothing at all
STILL_FLOOR = 0.01
# what a still has to correlate with a file to say the file is its episode, and how close its own
# file has to come to that for the picture to be a shared one (see the module's note)
ACCUSE_RAW = 0.6
SHARED_GAP = 0.02
# a still this close to the file's own frame, and this far above every other still, is a match
# however few files the season has to give its z a spread
OWN_RAW = 0.9
OWN_RAW_GAP = 0.25
DIALOGUE_FLOOR = 0.02
# how many of a season's files need dialogue before a description's median and spread mean
# anything: eight, or every file of a smaller season, and never fewer than three. With two, every
# z is one or minus one, and the margin rule reads noise as a match
BASELINE = 8
BASELINE_LEAST = 3

MATCHES, LOOKS_LIKE, CANT_TELL = "matches", "looks like", "can't tell"
SUBTITLES_ARE = "subtitles are"
OVERALL = (MATCHES, LOOKS_LIKE, SUBTITLES_ARE, CANT_TELL)


def centres(matrix: dict, floor: float) -> dict:
    """{episode: (median, spread)} of each episode's column of {file: {episode: score}}, across
    the files that have a score for it, the spread floored at `floor`."""
    columns: dict = {}
    for row in matrix.values():
        for episode, value in row.items():
            columns.setdefault(episode, []).append(value)
    out = {}
    for episode, column in columns.items():
        median = statistics.median(column)
        spread = statistics.median(abs(v - median) for v in column)
        out[episode] = (median, max(spread, floor))
    return out


def zs(row: dict, centre: dict) -> dict:
    """One file's {episode: z} against the season's centres. A score for an episode the centres
    have no column for is left out."""
    return {e: round((v - centre[e][0]) / centre[e][1], 3) for e, v in row.items() if e in centre}


def normalise(matrix: dict, floor: float) -> dict:
    """{file: {episode: z}} from {file: {episode: score}}: each episode's column set against its
    own median and spread across the files that have a score for it."""
    centre = centres(matrix, floor)
    return {f: zs(row, centre) for f, row in matrix.items()}


def judge(z: dict | None, own, also=(), strong: float = STILL_STRONG, raw: dict | None = None,
          homes: dict | None = None, home_z: dict | None = None, extra: int = 0,
          leads: set | None = None, where: dict | None = None) -> dict:
    """One kind's verdict for one episode from its file's z row: {verdict, other, own, best,
    sure}. `also` is the file's other episodes. `other` is the episode it looks like, or None;
    `own` and `best` are the z values, None where there is none. `sure` is a match whose own z
    is as strong as one that may accuse: a still that matches by the margin alone can be a set
    two episodes share (Seinfeld's parking garage and parking space), so it is asked about.

    With `raw` (the file's raw correlations, stills only) an accuser also has to pass the raw
    rules of the module's note, and the verdict carries {own_raw, best_raw, home_raw, shared}:
    the raw scores of the own still and of the rival `best` names, that rival's still against its
    own file (`homes`, {episode: that score}, None where it has no file), and whether a rival
    strong enough to accuse was turned down for scoring as well on its own file.

    With `home_z` (dialogue: {episode: its description's z on its own file}) a rival does not
    accuse when its description does as well on its own file, the dialogue's form of a shared
    picture; nor, while this file's dialogue finds its own episode (STRONG or more), when its
    own file has no dialogue to say. Either way a two-story file gets as many accusers as stories (the module's note).
    A still whose raw score is OWN_RAW or more and beats every rival's by OWN_RAW_GAP is a match
    whatever its z: a season of four files gives a z nothing to stand on (The Loud House 10x12,
    0.996 against 0.32 at best, was "can't tell").

    `extra` is how many stories the file holds past its episodes (the module's note); the ones
    found are `holds`, a list of episodes, on every verdict. `leads` (dialogue) is the episodes
    that lead a part of it, the only ones it can be found to hold; None asks for no part.

    `where` is {episode: how far into the file its evidence is, as a share of it} (_placed)."""
    held = _held(z, own, also, strong, raw, extra, leads)
    if held:
        return {**judge(z, own, {*also, *held}, strong, raw, homes, home_z, where=where),
                "holds": held}
    blank = {"verdict": CANT_TELL, "other": None, "own": None, "best": None, "sure": False,
             "holds": [], "rival": None}
    if not z or own not in z:
        return _raws(blank, raw, homes, own, None)
    rivals = [(v, e) for e, v in z.items() if e != own and e not in also]
    if not rivals:
        return _raws({**blank, "own": z[own]}, raw, homes, own, None)
    best, other = max(rivals, key=lambda r: (r[0], -_order(r[1])))
    mine = z[own]
    shared = False
    strong_ones = [(b, e) for b, e in rivals if b >= strong and b - mine >= MARGIN
                   and (raw is None or raw.get(e, -1.0) >= ACCUSE_RAW)]
    # a rival's evidence that its own file shows as well is a shared shot (or one TVDB picture for
    # two episodes) only while this file shows its own episode too; a file that shows none of
    # its own and all of another's is that other's video again, a copy, and is said to be it
    if raw is not None:
        present = raw.get(own, -1.0) >= ACCUSE_RAW
        accusers = [(b, e) for b, e in strong_ones if not (present and _shared(raw, homes, e))]
    else:
        # dialogue that finds its own episode too accuses another only when that other's own
        # file is known to sound less like it: a description with a word or two this file's
        # dialogue repeats outscores a short one of its own (SpongeBob 1x01's "spatula", in
        # 1x39 Neptune's Spatula's title), and with no dialogue from 1x39's file that is all
        present = mine >= strong
        accusers = [(b, e) for b, e in strong_ones
                    if not present or ((home_z or {}).get(e) is not None
                                       and home_z[e] < b - MARGIN)]
    shared = len(accusers) < len(strong_ones)
    accusers.sort(key=lambda r: (-r[0], _order(r[1])))
    # a two-story file: as many accusers as stories, in episode order against its episodes
    stories = sorted({own, *also}, key=_order)
    accuser = _placed(accusers[:len(stories)], len(stories), where or {}).get(stories.index(own))
    clear = (raw is not None and raw.get(own, -1.0) >= OWN_RAW
             and all(raw.get(own) - raw.get(e, -1.0) >= OWN_RAW_GAP for _, e in rivals))
    if mine - best >= MARGIN or clear:
        verdict = MATCHES
    elif accuser is not None:
        verdict, (best, other) = LOOKS_LIKE, accuser
    else:
        verdict = CANT_TELL
    named = other
    other = other if verdict == LOOKS_LIKE else None
    return _raws({"verdict": verdict, "other": other, "own": mine, "best": best,
                  "sure": verdict == MATCHES and (mine >= strong or clear), "holds": [],
                  "rival": named},
                 raw, homes, own, named, shared and verdict != LOOKS_LIKE)


def _held(z: dict | None, own, also, strong: float, raw: dict | None, extra: int,
          leads: set | None = None) -> list:
    """The stories past its episodes a file holds (the module's note): with its own episode's
    evidence there (a still that correlates ACCUSE_RAW or more, dialogue STRONG or more), the
    strongest rivals, up to `extra`, that are strong enough to accuse it, in episode order."""
    if extra <= 0 or not z or own not in z:
        return []
    present = raw.get(own, -1.0) >= ACCUSE_RAW if raw is not None else z[own] >= strong
    if not present:
        return []
    strong_ones = [(b, e) for e, b in z.items() if e != own and e not in also and b >= strong
                   and (raw is None or raw.get(e, -1.0) >= ACCUSE_RAW)
                   and (leads is None or e in leads)]
    strong_ones.sort(key=lambda r: (-r[0], _order(r[1])))
    return sorted((e for _, e in strong_ones[:extra]), key=_order)


def _placed(picked: list, stories: int, where: dict) -> dict:
    """{which of a file's `stories` episodes, from 0: its accuser} for the accusers `picked`,
    [(z, episode)], strongest first: in episode order where there is one for each, or where it is not
    known where one is; else each at the part of the file it is in, the stronger where two share one."""
    if len(picked) >= stories or any(e not in where for _, e in picked):
        return dict(enumerate(sorted(picked, key=lambda r: _order(r[1]))))
    out: dict = {}
    for accuser in picked:
        out.setdefault(min(int(where[accuser[1]] * stories), stories - 1), accuser)
    return out


def _shared(raw: dict, homes: dict | None, episode) -> bool:
    """Whether an episode's still scores as well on its own file as on this one."""
    home = (homes or {}).get(episode)
    return home is not None and home >= raw[episode] - SHARED_GAP


def _raws(judged: dict, raw: dict | None, homes: dict | None, own, rival, shared=False) -> dict:
    if raw is None:
        return judged
    return {**judged, "own_raw": raw.get(own), "best_raw": raw.get(rival) if rival is not None else None,
            "home_raw": (homes or {}).get(rival) if rival is not None else None, "shared": shared}


def homes(files: dict, raw: dict) -> dict:
    """{episode: its still's best raw score on a file it is on}, for the episodes that have a
    file with a score for their still."""
    out = {}
    for fid, episodes in files.items():
        row = raw.get(fid) or {}
        for e in episodes:
            if e in row:
                out[e] = max(out.get(e, -1.0), row[e])
    return out


def _order(episode) -> int:
    """Ties go to the lower id, so the same scores always give the same answer."""
    return episode if isinstance(episode, int) else 0


def wants_speech(still: dict) -> bool:
    """Whether speech-to-text is wanted for one episode: whenever its still doesn't already say
    for sure that the video is its own. Subtitles can't stand in for it. Bazarr fetches them by
    the file's name as often as by its contents, so a misnamed video's subtitles agree with the
    wrong name. Claiming each of Seinfeld season 3's files as each other episode, subtitles alone
    passed two of the 483 as matches, and a still by its margin alone one; with the audio, none."""
    return not still["sure"]


def combine(still: dict, subtitles: dict | None, audio: dict | None, card: dict | None = None) -> dict:
    """The overall verdict for one episode: {verdict, other, basis}. `other` is the episode the
    video looks like, or whose subtitles these are. `basis` names what says so: "still",
    "audio", "card" (the title on screen, cards.py), or "subtitles" for a match the subtitle file
    alone makes, which the page says is the weakest kind (a file fetched by name agrees with the
    name). A card says what the video is, as audio does, and is combined with the still and the
    audio the same way: two that agree say it, two that disagree are can't tell. It never stands
    in for the audio in the subtitle rule below, nor makes a still sure."""
    kinds = {name: k for name, k in (("still", still), ("audio", audio), ("card", card))
             if k is not None}
    own = [name for name, k in kinds.items() if k["verdict"] == MATCHES]
    others = {k["other"] for k in kinds.values() if k["verdict"] == LOOKS_LIKE}
    pointing = [name for name, k in kinds.items() if k["verdict"] == LOOKS_LIKE]
    if (own and others) or len(others) > 1:
        return {"verdict": CANT_TELL, "other": None, "basis": []}
    if others:
        return {"verdict": LOOKS_LIKE, "other": others.pop(), "basis": pointing}
    said = subtitles["verdict"] if subtitles else CANT_TELL
    if said == LOOKS_LIKE:
        # the subtitles are another episode's dialogue: either they are wrong or the video is.
        # Only the audio, or a still that is sure, says the video is its own
        if (audio is not None and audio["verdict"] == MATCHES) or still["sure"]:
            return {"verdict": SUBTITLES_ARE, "other": subtitles["other"], "basis": own}
        return {"verdict": CANT_TELL, "other": None, "basis": []}
    if own:
        return {"verdict": MATCHES, "other": None, "basis": own}
    if said == MATCHES:
        return {"verdict": MATCHES, "other": None, "basis": ["subtitles"]}
    return {"verdict": CANT_TELL, "other": None, "basis": []}


def enough(baseline: int, files: int) -> bool:
    """Whether `baseline` files with dialogue, of a season's `files`, are enough to judge any
    dialogue by (BASELINE)."""
    return baseline >= max(BASELINE_LEAST, min(BASELINE, files))


def _heard(raw: dict) -> dict:
    """The files of one kind of dialogue whose words are in any description. One with none scores
    0 for every episode, which is nothing said and not a poor match: its own 0 beats the others'
    where their descriptions usually score more."""
    return {fid: row for fid, row in raw.items() if any(row.values())}


def dialogue_centres(files: dict, subtitles_raw: dict, audio_raw: dict) -> dict:
    """The season's centres for dialogue: each file's subtitle file where it has one, else its
    transcript. {} where too few files have either (enough), not counting one that was listened to
    or read and says nothing."""
    subtitles, audio, baseline = _heard(subtitles_raw), _heard(audio_raw), {}
    for fid in files:
        row = subtitles.get(fid) or audio.get(fid)
        if row:
            baseline[fid] = row
    silent = {fid for fid in files if fid not in baseline and (subtitles_raw.get(fid) or audio_raw.get(fid))}
    return centres(baseline, DIALOGUE_FLOOR) if enough(len(baseline), len(files) - len(silent)) else {}


def judge_season(files: dict, stills_raw: dict, subtitles_raw: dict, audio_raw: dict,
                 cards_raw: dict | None = None, extra: dict | None = None,
                 leads: dict | None = None, where: dict | None = None) -> dict:
    """Every episode of one season's files, judged: {episode id: {file, still, subtitles, audio,
    speech, overall, holds}}. `files` is {file id: [its episode ids]}; each *_raw is {file id: {episode
    id: score}} for the files that have that kind of evidence (a still's correlation, a
    description's cosine). `speech` is whether speech-to-text is wanted for the episode.

    The stills are normalised across the files that were decoded. The subtitles and the audio
    are both normalised against one baseline: each file's subtitle file where it has one, else
    its transcript. Speech-to-text runs for only some of a season's files, too few to give a
    description's usual score, and a description that does well against any of the show's
    dialogue does as well against its subtitles as against its audio. Too few files with
    dialogue (enough) and every dialogue verdict is can't tell.

    `cards_raw` is {file id: {episode id: [similarity, seconds, text]}} (cards.reads) for the files
    whose title cards were read, and each episode's card is cards.judge's, or None.

    `extra` is {file id: how many stories it runs past its episodes} (the module's note), and
    `holds` the episodes the file is found to hold besides its own, from the still and the audio.
    `leads` is {file id: the episodes that lead a part of its audio}, which the audio holds by.
    `where` is {"still" and "audio": {file id: {episode: how far into the file it is}}} (_placed).
    A story held is taken out of the rivals only for an episode whose overall verdict then says
    the video is its own; any other episode is judged as if its file held nothing more, so
    holding a story never settles a disagreement the other way (SpongeBob 3x05's still held 3x02
    and its audio, left alone, called it 3x01's)."""
    plain = _judge_all(files, stills_raw, subtitles_raw, audio_raw, cards_raw, None,
                       where=where)
    if not any((extra or {}).values()):
        return plain
    wide = _judge_all(files, stills_raw, subtitles_raw, audio_raw, cards_raw, extra, leads, where)
    return {e: (wide[e] if wide[e]["holds"] else plain[e]) for e in plain}


def _judge_all(files: dict, stills_raw: dict, subtitles_raw: dict, audio_raw: dict,
               cards_raw: dict | None, extra: dict | None, leads: dict | None = None,
               where: dict | None = None) -> dict:
    from . import cards as cards_mod

    centre = dialogue_centres(files, subtitles_raw, audio_raw)
    subtitles_raw, audio_raw = _heard(subtitles_raw), _heard(audio_raw)
    still_z = normalise(stills_raw, STILL_FLOOR)
    still_homes = homes(files, stills_raw)
    sub_z = {fid: zs(row, centre) for fid, row in subtitles_raw.items()} if centre else {}
    audio_z = {fid: zs(row, centre) for fid, row in audio_raw.items()} if centre else {}
    out = {}
    for fid, episodes in files.items():
        for episode in episodes:
            also = set(episodes) - {episode}
            more = (extra or {}).get(fid, 0)
            still = judge(still_z.get(fid), episode, also, STILL_STRONG,
                          stills_raw.get(fid) or {}, still_homes, extra=more,
                          where=(where or {}).get("still", {}).get(fid))
            # a subtitle file that is another episode's is what the page looks for (Seinfeld
            # 3x22's is 3x23's, and 3x23's own file is right): no home rule for subtitles
            subtitles = (judge(sub_z.get(fid), episode, also, DIALOGUE_STRONG)
                         if fid in subtitles_raw else None)
            audio = (judge(audio_z.get(fid), episode, also, DIALOGUE_STRONG,
                           home_z=_home_z(files, audio_z), extra=more,
                           leads=None if leads is None else leads.get(fid, set()),
                           where=(where or {}).get("audio", {}).get(fid))
                     if fid in audio_raw else None)
            card = (cards_mod.judge(cards_raw[fid], episode, also)
                    if cards_raw and fid in cards_raw and len(episodes) <= cards_mod.MAX_STORIES
                    else None)
            out[episode] = {"file": fid, "still": still, "subtitles": subtitles, "audio": audio,
                            "card": card, "speech": wants_speech(still)}
    for kind in ("subtitles", "audio"):
        _uncrowd(out, kind)
    _yield_to_audio(out)
    for r in out.values():
        r["overall"] = combine(r["still"], r["subtitles"], r["audio"], r["card"])
        own = r["overall"]["verdict"] in (MATCHES, SUBTITLES_ARE)
        r["holds"] = sorted({e for k in (r["still"], r["audio"]) if own and k is not None
                             for e in k.get("holds", [])}, key=_order)
    return out


def _home_z(files: dict, z: dict) -> dict:
    """{episode: its description's best z on a file it is on}, from {file: {episode: z}}."""
    out = {}
    for fid, episodes in files.items():
        row = z.get(fid) or {}
        for e in episodes:
            if e in row:
                out[e] = max(out.get(e, row[e]), row[e])
    return out


def _yield_to_audio(judged: dict) -> None:
    """A still that names another episode, whose own file shows it as it is and this one doesn't,
    says nothing where the audio is sure of this file's own (the module's note). Its scores stay."""
    for r in judged.values():
        still, audio = r["still"], r["audio"]
        if (still["verdict"] == LOOKS_LIKE and audio is not None and audio["sure"]
                and still["home_raw"] is not None
                and still["home_raw"] >= OWN_RAW > still["best_raw"]):
            r["still"] = {**still, "verdict": CANT_TELL, "other": None}


def _uncrowd(judged: dict, kind: str) -> None:
    """Dialogue that names one episode from more than one file names none: an episode is one
    file's at most, and a description that reads like several files' dialogue (The Loud House
    5x07, named by seven files' audio) is the show's usual words, not that episode. Each such
    verdict becomes can't tell, marked `crowded`."""
    files_for: dict = {}
    for r in judged.values():
        k = r[kind]
        if k is not None and k["verdict"] == LOOKS_LIKE:
            files_for.setdefault(k["other"], set()).add(r["file"])
    for r in judged.values():
        k = r[kind]
        if k is not None and k["verdict"] == LOOKS_LIKE and len(files_for[k["other"]]) > 1:
            r[kind] = {**k, "verdict": CANT_TELL, "other": None, "crowded": True}
