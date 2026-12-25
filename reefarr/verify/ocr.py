"""Reading text off a file's frames: ffmpeg cuts them, Tesseract reads them.

`cards.py` says which seconds to read and what the text means; this is the part that touches a
file and a program. Both are run by the container's own binaries (`tesseract` is in the image),
nothing is sent anywhere, and nothing but the text is kept.

- **Frames.** ffmpeg is told to seek to the start of a run of seconds and take one picture every
  `step` seconds from there, 640 wide, as JPEG; a second output negates it. A card is dark text
  on a light panel or light on dark, and Tesseract reads one polarity far better than the other.
  A frame the file has no picture for (the last second) is kept as a frame with no lines, so it is
  not cut again.
- **Reading.** `tesseract <picture> stdout --psm 11 tsv`: sparse text, wherever it is. The words
  of a line are one line, with the line's mean confidence and its corner.
- **Failures.** A program that is not there, a file ffmpeg cannot read, a timeout: an OcrError
  in a few words, which the check says and goes on without. A frame that reads nothing is a
  frame with no lines, and is kept as such so it is not read again.

Tesseract and ffmpeg are not given a path to anywhere but a file in a temporary folder of ours
and the library file the check is on.
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

EXTRACT_TIMEOUT = 1800
READ_TIMEOUT = 60
PROBE_TIMEOUT = 120
# a picture this wide: a card's title is large, and it is what the trial read at
WIDTH = 640
# seconds more than one step apart start a new run
GAP = 1.5
MAX_LINE_CHARS = 120
# what a frame keeps: its lines of at least this confidence, at most this many. Credits are dense,
# and what is kept is what the cache file holds (state.CARD_LINES clamps it on the way back)
MIN_CONFIDENCE = 30
MAX_LINES = 40


class OcrError(Exception):
    """Reading frames that did not happen, said in a few words for the page."""


def _run(command: list, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, timeout=timeout)


def engine(run=_run) -> str:
    """The engine's name and version as the cache keys it ("tesseract-5.3.0"), or an OcrError
    when there is none."""
    try:
        done = run(["tesseract", "--version"], READ_TIMEOUT)
    except FileNotFoundError:
        raise OcrError("tesseract is not installed in this container") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise OcrError(f"tesseract could not run ({type(exc).__name__})") from None
    first = ((done.stdout or done.stderr or b"").decode("utf-8", "replace").splitlines() or [""])[0]
    parts = first.split()
    if done.returncode != 0 or len(parts) < 2 or parts[0].lower() != "tesseract":
        raise OcrError("tesseract did not say what it is")
    return "tesseract-" + "".join(c for c in parts[1] if c.isalnum() or c in ".-")[:20]


def duration(path: str, run=_run) -> float:
    """The length of a file in seconds, or an OcrError."""
    command = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
               "default=noprint_wrappers=1:nokey=1", "-i", path]
    try:
        done = run(command, PROBE_TIMEOUT)
        seconds = float((done.stdout or b"").decode("utf-8", "replace").strip())
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise OcrError("ffprobe could not say how long the file is") from None
    if not 0 < seconds < 10 ** 6:
        raise OcrError("the file has no length")
    return seconds


def runs(times: list, step: float) -> list:
    """[(first, last)] for the seconds in `times` (sorted), a new run where two are further apart
    than GAP steps."""
    out: list = []
    for t in times:
        if out and t - out[-1][1] <= GAP * step:
            out[-1][1] = t
        else:
            out.append([t, t])
    return [(a, b) for a, b in out]


def extract(path: str, first: float, last: float, step: float, folder: Path, run=_run) -> list:
    """[(seconds, picture, negated picture)] for a picture every `step` seconds from `first` to
    `last` in `path`, written to `folder`. An OcrError for a file ffmpeg cannot read."""
    count = int((last - first) / step + 1e-6) + 1
    graph = (f"[0:V:0]fps=1/{step:g},scale={WIDTH}:-2,split[a][b];[b]negate[n]")
    plain, negated = str(folder / "p%05d.jpg"), str(folder / "n%05d.jpg")
    command = ["nice", "-n", "19", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
               "-ss", f"{max(first, 0):.3f}", "-t", f"{count * step:.3f}", "-i", path,
               "-filter_complex", graph, "-map", "[a]", "-frames:v", str(count), "-q:v", "3", plain,
               "-map", "[n]", "-frames:v", str(count), "-q:v", "3", negated]
    try:
        done = run(command, EXTRACT_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise OcrError("cutting the frames took too long") from None
    except OSError as exc:
        raise OcrError(f"ffmpeg could not run ({type(exc).__name__})") from None
    if done.returncode != 0:
        raise OcrError("ffmpeg could not cut frames from the file")
    out = []
    for k in range(count):
        p, n = folder / f"p{k + 1:05d}.jpg", folder / f"n{k + 1:05d}.jpg"
        if p.is_file() and n.is_file():
            out.append((round(first + k * step, 3), p, n))
    return out


def lines_of(tsv: str) -> list:
    """[[text, confidence, x, y]] from Tesseract's TSV: the words of a block, paragraph and line
    as one line, with the mean confidence of its words and the corner of its first."""
    rows: dict = {}
    for row in tsv.splitlines()[1:]:
        cells = row.split("\t")
        if len(cells) < 12 or cells[0] != "5":
            continue
        try:
            conf = float(cells[10])
            x, y = int(cells[6]), int(cells[7])
        except ValueError:
            continue
        text = cells[11].strip()
        if conf < 0 or not text:
            continue
        line = rows.setdefault(tuple(cells[2:5]), {"words": [], "conf": [], "x": x, "y": y})
        line["words"].append(text)
        line["conf"].append(conf)
    kept = [[" ".join(r["words"])[:MAX_LINE_CHARS], round(sum(r["conf"]) / len(r["conf"]), 1),
             max(r["x"], 0), max(r["y"], 0)] for r in rows.values()]
    kept = [line for line in kept if line[1] >= MIN_CONFIDENCE]
    return sorted(kept, key=lambda line: -line[1])[:MAX_LINES]


def read(picture: Path, run=_run) -> list | None:
    """The lines Tesseract reads off one picture, or None when it failed on it or took too long:
    that is not a picture with no text. An OcrError when it cannot run."""
    try:
        # one thread: the container's two CPUs are shared, and Tesseract's own threads fight on them
        done = run(["nice", "-n", "19", "env", "OMP_THREAD_LIMIT=1", "tesseract", str(picture),
                    "stdout", "--psm", "11", "tsv"], READ_TIMEOUT)
    except FileNotFoundError:
        raise OcrError("tesseract is not installed in this container") from None
    except subprocess.TimeoutExpired:
        return None
    except OSError as exc:
        raise OcrError(f"tesseract could not run ({type(exc).__name__})") from None
    if done.returncode != 0:
        return None
    return lines_of((done.stdout or b"").decode("utf-8", "replace"))


def frames(path: str, times: list, step: float, run=_run, read_run=_run) -> list:
    """[{t, lines}] for each second in `times` (sorted, `step` apart where they run on): the
    frame cut at that second and read both ways up. The lines of the two readings are joined,
    a line both give once. A frame a reading failed on is marked `failed`: it isn't asked for again
    this check, and isn't kept for the next (state.write_cards)."""
    out = []
    for first, last in runs(times, step):
        with tempfile.TemporaryDirectory(prefix="reefarr-cards-") as tmp:
            cut = {at: (plain, negated)
                   for at, plain, negated in extract(path, first, last, step, Path(tmp), run)}
            for at in (t for t in times if first <= t <= last):
                seen, lines, failed = set(), [], False
                for picture in cut.get(at, ()):
                    got = read(picture, read_run)
                    failed |= got is None
                    for line in got or ():
                        if line[0].lower() not in seen:
                            seen.add(line[0].lower())
                            lines.append(line)
                out.append({"t": at, "lines": lines, **({"failed": True} if failed else {})})
    return out
