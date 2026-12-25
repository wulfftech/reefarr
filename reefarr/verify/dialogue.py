"""What is said, against TVDB's descriptions.

A season's descriptions are scored against a file's dialogue (the subtitle file beside it, or
speech-to-text of its audio) by TF-IDF cosine, with no model at all:

- a description is its title twice and its overview, as lower-case words, less the common ones
  (STOP) and any of two letters or fewer;
- each word is weighted by how rare it is across the season's descriptions (IDF), so "Jerry"
  counts for little in Seinfeld and "sneeze" for a lot, and by 1 + log of how often it comes;
- a description's score against the dialogue is the cosine of the two weighted vectors.

On every episode of The Simpsons with a subtitle file, 82% picked their own description first;
Seinfeld's short descriptions, 59%. Ranking raw scores lets a few descriptions win everywhere, so
the verdict (verdict.py) judges each description's score against how it scores on the season's
other files, as it does a still's.

This module also finds the subtitle file beside a video and reads it as plain text.
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from pathlib import Path

from .. import statefile

STOP = frozenset("""a an the and or but if of to in on at by for with from as is are was were be
been being it its this that these those he she they them his her their you your we our i me my not
no so do does did have has had will would can could should just get got go goes going up down out
over about into than then there here what when where who why how all any some one two after before
while yeah okay oh well know like right think come want gonna really tell look mean thing good
""".split())
_WORD = re.compile(r"[a-z][a-z']+")
# a subtitle file past this isn't one: a feature film's is about 100 KB
SUBTITLE_BYTES = 4 * 1024 * 1024
# the language parts of a subtitle file's name that are English: Bazarr writes .en.srt, others
# .eng.srt or .English.srt; .hi and .sdh after one are the hearing-impaired kind, still English
_ENGLISH = frozenset({"en", "eng", "english"})
_KINDS = frozenset({"hi", "sdh", "cc"})


def words(text: str) -> list:
    out = []
    for w in _WORD.findall(text.lower()):
        w = w.strip("'")
        if len(w) > 2 and w not in STOP:
            out.append(w)
    return out


class Descriptions:
    """A season's descriptions, ready to score dialogue against: {episode id: (title, overview)}.
    An episode with no overview has no description and is left out."""

    def __init__(self, episodes: dict):
        docs = {}
        for episode_id, (title, overview) in episodes.items():
            if not isinstance(overview, str) or not overview.strip():
                continue
            title = title if isinstance(title, str) else ""
            counted = Counter(words(f"{title} {title} {overview}"))
            if counted:
                docs[episode_id] = counted
        df = Counter(w for c in docs.values() for w in c)
        self.idf = {w: math.log((len(docs) + 1) / (d + 0.5)) for w, d in df.items()}
        self.vectors = {episode_id: self._vector(c) for episode_id, c in docs.items()}

    def _vector(self, counted: Counter) -> dict:
        v = {w: (1 + math.log(k)) * self.idf[w] for w, k in counted.items() if w in self.idf}
        length = math.sqrt(sum(x * x for x in v.values())) or 1.0
        return {w: x / length for w, x in v.items()}

    def __contains__(self, episode_id) -> bool:
        return episode_id in self.vectors

    def scores(self, text: str) -> dict:
        """{episode id: cosine} of every description against the dialogue."""
        t = self._vector(Counter(words(text)))
        return {episode_id: round(sum(t.get(w, 0.0) * x for w, x in v.items()), 4)
                for episode_id, v in self.vectors.items()}

    def leads(self, text: str, own, parts: int) -> set:
        """The episodes whose description scores above every one of `own`'s on some part of the
        dialogue, cut by its words into `parts` even ones."""
        said = text.split()
        out = set()
        for k in range(parts):
            part = said[len(said) * k // parts:len(said) * (k + 1) // parts]
            got = self.scores(" ".join(part))
            mine = max((got.get(e, 0.0) for e in own), default=0.0)
            out |= {e for e, score in got.items() if e not in own and score > mine}
        return out

    def found(self, text: str, episode_id) -> list:
        """The words of one description that the dialogue has too, rarest first: what the page
        marks in the description."""
        said = set(words(text))
        v = self.vectors.get(episode_id) or {}
        return sorted((w for w in v if w in said), key=lambda w: (-self.idf.get(w, 0.0), w))


# ── subtitle files ───────────────────────────────────────────────────────────

_TIMING = re.compile(r"-->")
_TAG = re.compile(r"<[^>]*>|\{[^}]*\}")


def subtitle_text(raw: str) -> str:
    """An .srt file's dialogue as plain text: the cue numbers, the timings and the tags out."""
    lines = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.isdigit() or _TIMING.search(line):
            continue
        lines.append(line)
    return " ".join(_TAG.sub(" ", " ".join(lines)).split())


def _english(rest: str) -> bool:
    """Whether what comes between a video's name and ".srt" says English, or nothing: "" (the
    file is just "<video>.srt"), "en", "en.hi", "eng.sdh", "English". A forced file holds only
    the lines in another language, so it is never the dialogue: "forced" is not one of _KINDS,
    and that is what leaves out "en.forced"."""
    if not rest:
        return True
    parts = [p.lower() for p in rest.split(".") if p]
    if not parts:
        return False
    return parts[0] in _ENGLISH and all(p in _KINDS for p in parts[1:])


def subtitles_beside(video: str) -> Path | None:
    """The English subtitle file beside a video, named after it, or None. A plain one before a
    hearing-impaired one, which carries [laughs] and the like."""
    path = Path(video)
    stem = path.stem
    try:
        names = os.listdir(path.parent)
    except OSError:
        return None
    found = []
    for name in names:
        if not name.lower().endswith(".srt") or not name.startswith(stem):
            continue
        rest = name[len(stem):-4]
        if rest and not rest.startswith("."):
            continue  # another video's: "Ep 1.srt" is not "Ep 10.srt"'s
        rest = rest[1:]
        if _english(rest):
            found.append((len(rest.split(".")) if rest else 0, name))
    if not found:
        return None
    return path.parent / min(found)[1]


def file_mark(path: Path) -> dict | None:
    """Which subtitle file this is: its {name, size, mtime (in nanoseconds)}, or None where it
    can't be looked at. A check keeps it, so a removal can tell the file it read from one that
    has taken its place."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return {"name": Path(path).name, "size": st.st_size, "mtime": st.st_mtime_ns}


def read_subtitles(path: Path) -> str | None:
    """A subtitle file's dialogue as plain text, or None for one that can't be read or is too
    big to be one. UTF-8 first; failing that, Windows-1252, which never fails and is what an
    older .srt that isn't UTF-8 nearly always is."""
    try:
        data = statefile.read_regular(path, SUBTITLE_BYTES)
    except OSError:
        return None
    if len(data) > SUBTITLE_BYTES:
        return None
    try:
        raw = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raw = data.decode("cp1252", "replace")
    text = subtitle_text(raw)
    return text or None
