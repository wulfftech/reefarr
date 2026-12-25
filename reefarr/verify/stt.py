"""A file's audio, cut small here and transcribed by the speech-to-text service.

The service (stt/ in this repo) runs Whisper `small` on a GPU elsewhere on the LAN, because on
a media server's CPUs the same work would fight Plex. It answers OpenAI's
`POST /v1/audio/transcriptions` with the audio as a multipart `file`. The trial measured it on
a mid-range card at 26 times real time: about 51 s for a 22-minute episode.

What is sent is one audio stream, cut to 16 kHz mono Opus at 24 kbit/s: about 4 MB for a
22-minute episode, and all Whisper hears anyway. The whole episode, not a sample of it: three
two-minute windows wrongly accused four of Seinfeld season 3's 23 episodes, because in a sitcom
six minutes can land on a subplot the description never mentions.

The descriptions are English, so the stream is the first tagged English that isn't a commentary
(track), and the service is told it is English. With none tagged so, it is the first, and what
Whisper takes for another language is no evidence: a dub scored against English descriptions
accuses whatever episode shares its few names.

Anything that goes wrong (no audio stream, the service down, the GPU gone after a driver update,
a timeout) is an SttError said in a few words, and the episode goes on without its audio: can't
tell, said as such, never a stopped check. The service's address is config.yml's and is never put
in what is said, nor in a log.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

PROBE_TIMEOUT = 120
CUT_TIMEOUT = 1800
# a two-hour file at the trial's speed is five minutes; the GPU is shared, so far more than that
TRANSCRIBE_TIMEOUT = 1800
MODEL = "small"
LANGUAGE = "en"
# what a kept transcript was made from and by: the language of its track (track) and the model. Part
# of its name (state.transcript_path), so one made another way is not read
HEARD = f"{LANGUAGE}-{MODEL}"
# what an answer may be: a feature film's dialogue is about 100 KB of text
ANSWER_BYTES = 2 * 1024 * 1024


class SttError(Exception):
    """Speech-to-text that didn't happen, said in a few words for the page."""


def _run(command: list, timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, timeout=timeout)


def track(path: str, run) -> tuple:
    """(which of the file's audio streams to hear, from 0; whether it is tagged English). The
    first tagged English that isn't a commentary or a description for the blind, else the first
    that isn't, else the first. (0, False) for a file ffprobe can't read: cutting it says why."""
    command = ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams",
               "-select_streams", "a", "-i", path]
    try:
        info = json.loads((run(command, PROBE_TIMEOUT).stdout or b"{}").decode("utf-8", "replace"))
        streams = [s for s in info["streams"] if s.get("codec_type") == "audio"]
        told = [(_english(s), _aside(s)) for s in streams]
    except (subprocess.TimeoutExpired, OSError, ValueError, KeyError, TypeError, AttributeError):
        return 0, False
    plain = [(n, english) for n, (english, aside) in enumerate(told) if not aside]
    return next((t for t in plain if t[1]), plain[0] if plain else (0, False))


def _english(stream: dict) -> bool:
    tag = str((stream.get("tags") or {}).get("language") or "").lower()
    return tag.split("-")[0] in ("en", "eng")


def _aside(stream: dict) -> bool:
    """A stream that talks about the episode rather than being it."""
    marks = stream.get("disposition") or {}
    return bool(marks.get("comment") or marks.get("visual_impaired")
                or "commentary" in str((stream.get("tags") or {}).get("title") or "").lower())


def cut(path: str, out: Path, run=_run, stream: int = 0) -> None:
    """One audio stream of `path` as 16 kHz mono Opus in `out`."""
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", path,
               "-map", f"0:a:{stream}", "-vn", "-sn", "-dn", "-ac", "1", "-ar", "16000",
               "-c:a", "libopus", "-b:a", "24k", "-f", "ogg", str(out)]
    try:
        done = run(command, CUT_TIMEOUT)
    except subprocess.TimeoutExpired:
        raise SttError("cutting the audio took too long") from None
    except OSError as exc:
        raise SttError(f"ffmpeg couldn't run ({type(exc).__name__})") from None
    if done.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
        raise SttError("ffmpeg couldn't cut its audio (is there an audio stream?)")


def _post(url: str, audio: Path, timeout: float, language: str | None = None):
    import requests

    with open(audio, "rb") as fh:
        return requests.post(f"{url}/v1/audio/transcriptions",
                             files={"file": (audio.name, fh, "audio/ogg")},
                             data={"model": MODEL, "response_format": "json",
                                   **({"language": language} if language else {})},
                             timeout=timeout)


def transcribe(url: str, audio: Path, post=_post, language: str | None = None) -> dict:
    """{text, language} for the audio in `audio`, from the service at `url`, which is told its
    `language` or, with None, works it out."""
    try:
        answer = post(url, audio, TRANSCRIBE_TIMEOUT, *([language] if language else []))
    except Exception as exc:  # noqa: BLE001 - whatever the network does, it's no transcript
        raise SttError(f"the speech-to-text service didn't answer ({type(exc).__name__})") from None
    status = getattr(answer, "status_code", None)
    if status != 200:
        raise SttError(f"the speech-to-text service said {status}")
    body = getattr(answer, "content", b"") or b""
    if len(body) > ANSWER_BYTES:
        raise SttError("the speech-to-text service's answer is too big to be a transcript")
    try:
        got = answer.json()
    except Exception:  # noqa: BLE001 - not JSON is not an answer
        raise SttError("the speech-to-text service's answer isn't one") from None
    text = got.get("text") if isinstance(got, dict) else None
    if not isinstance(text, str):
        raise SttError("the speech-to-text service's answer isn't one")
    language = got.get("language")
    return {"text": text.strip(),
            "language": language if isinstance(language, str) and language.isalpha()
            and len(language) <= 8 else None}
