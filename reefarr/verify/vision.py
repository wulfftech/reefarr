"""Reading a title card with a vision model: the frame is sent, the title on it comes back.

Tesseract reads a plain card well and a drawn one badly. On SpongeBob SquarePants season 2, whose
every card is lettered by hand on a different background, it read 5 of 34 files' own titles, and
the settings that read more also called two correctly named files other episodes. A vision model read 31 of the 34, named the one swapped pair, and
called nothing wrongly, in either stress test.

- **Where.** A model server that speaks Ollama's `POST /api/generate` with images, usually through
  a gate that queues calls to a shared GPU: its address, model and token (sent as a bearer) are
  set on Settings' Episode Verification tab. None set is no vision, and the card stage uses
  Tesseract as before. The address and the token are never put in what is said, nor in a log.
- **More than one model.** An OpenRouter API key and a list of its models, set there too, add
  models asked through OpenRouter's OpenAI-style chat API, as well as or instead of the gate.
  Each model takes one frame at a time from the same pile, so a model that is busy leaves its
  frames to the others. An OpenRouter model is asked at most every verify.openrouter_gap seconds
  (Settings, 0 by default), and a free one (":free") never sooner than OPENROUTER_GAP, its
  per-minute limit. An OpenRouter model whose day's limit is spent (a reset hours away) rests
  until then. The cache is one for all of them, named after the first: a frame read is read,
  whoever read it.
- **Kept where.** In `.vision.json` beside the credentials file, at mode 0600, as Bazarr's are
  (bazarr.py): never config.yml, which people paste into issues, and never the environment. A
  page is told whether a token or key is set, never what it is. The daemon reads the file every
  time it starts a season's cards, so a model saved in Settings is used from the next season.
- **What is asked.** One frame, and to write the title on the card or NONE. The answer is a line of
  text at full confidence, which cards.py matches against the season's titles exactly as it
  matches what Tesseract reads. The model is not given the titles: a model shown a list picks
  from it, and a frame with no card must be able to say nothing.
- **A queue that is full.** A gate answers 503 or 429 with Retry-After when its queue is past the
  wait the call allows, and OpenRouter answers 429 past a limit. That is waited out, up to RETRIES
  times a model, and is then VisionBusy: the frames read so far are kept, nothing is said, and the
  check comes back to the same file. A busy gate is not a failed file. A server that does not
  answer at all (refused, dropped, timed out) is busy the same way, asked again every
  NO_ANSWER_WAIT seconds: a gate restarting overnight is not a failed file either. Nothing
  answering is told apart from a full queue (`silent`), so the check can give the cards up when it
  goes on: an address with a mistake in it never answers. A frame is
  never kept as read when no model answered for it.
- **The second a frame is filed under is the second it shows.** Each frame is cut by its own seek
  to that second, as the page's pictures are. ffmpeg's fps filter, which cuts Tesseract's runs,
  keeps the last frame that rounds to each slot, so a frame it files under 1 s shows about 1.5 s:
  on SpongeBob season 2 the cards read at 1 s were black when the page cut its picture at 1 s.
  A seek costs about 0.15 s against the model's 2 s.
"""

from __future__ import annotations

import base64
import json
import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from .. import statefile
from ..bazarr import server
from . import ocr

PROMPT = ("This is a frame from a TV episode. If it shows an episode title card, write the episode "
          "title exactly as written on it, and nothing else. If there is no title card, write NONE.")
# a call queued behind the GPU's other work: the gate's own cap on the wait, and ours on the call
QUEUE_WAIT = "60s"
TIMEOUT = 180
RETRIES = 3
# what a Retry-After may make us wait, at most
RETRY_MOST = 120.0
# a server that did not answer is asked again after this many seconds
NO_ANSWER_WAIT = 30.0
# a wait longer than this (a day's limit spent) rests the model until then, at most a day
REST_AFTER = 600.0
REST_MOST = 86400.0
ANSWER_BYTES = 64 * 1024
OPENROUTER_URL = "https://openrouter.ai/api/v1"
# a free OpenRouter model takes 20 calls a minute: one call starts at most every this many
# seconds. A paid one has no such limit
OPENROUTER_GAP = 3.1
# a model that thinks before it answers spends tokens on it: room for the title after them
CHAT_TOKENS = 400
# a title is short: the answer kept is at most this many tokens and characters
PREDICT = 40
# the cache's name for frames cut by a seek: frames cut by the fps filter were filed under
# a second they did not show, and are read again
CUT = "vision2"
_NONE = re.compile(r"\A\W*none\W*\Z", re.I)


class VisionError(Exception):
    """A frame the model did not read, said in a few words for the page. `done` holds the frames
    read before it."""

    def __init__(self, message: str, done: list | None = None):
        super().__init__(message)
        self.done = done or []


class VisionBusy(VisionError):
    """Every model was busy (a full queue, a rate limit) for the frames not read: try again later.
    `wait` is the seconds the last answer asked for, `silent` whether nothing answered at all: a
    server that is down, or no server."""

    def __init__(self, message: str, done: list | None = None, wait: float = 0.0,
                 silent: bool = False):
        super().__init__(message, done)
        self.wait = wait
        self.silent = silent


QUEUE_FULL = "the vision model's queue stayed full"
# (url, model) -> the time.time() a model with its day's limit spent is asked again
_RESTING: dict = {}
_RESTING_LOCK = threading.Lock()


_GATE_URL = re.compile(r"\Ahttps?://[^\s/?#@]+(?:/[^\s?#@]*)?\Z")
_MODEL = re.compile(r"\A[^\s,]{1,100}\Z")
# a gate's bearer token or an OpenRouter key: no spaces, and short enough for a header
_TOKEN = re.compile(r"\A[\x21-\x7e]{8,256}\Z")
# the OpenRouter models kept, at most
MODELS_KEPT = 10
_lock = threading.Lock()


def gate_url_ok(url) -> bool:
    """An http(s) address with no login in it, a path allowed (a gate under a prefix)."""
    return isinstance(url, str) and bool(_GATE_URL.match(url))


def model_ok(name) -> bool:
    return isinstance(name, str) and bool(_MODEL.match(name))


def token_ok(token) -> bool:
    return isinstance(token, str) and bool(_TOKEN.match(token))


def names(text) -> list:
    """The OpenRouter models in a field: one a line or comma-separated, each once, in order;
    anything that is not one model_ok takes is left out."""
    seen: list = []
    for name in re.split(r"[,\n]", str(text or "")):
        name = name.strip()
        if model_ok(name) and name not in seen:
            seen.append(name)
    return seen[:MODELS_KEPT]


def path_for(credentials_file) -> Path:
    """Settings' file for the vision models: beside the credentials file, on the same volume, as
    Bazarr's is (bazarr.py). Never config.yml: it holds the gate's token and OpenRouter's key."""
    return Path(credentials_file).with_name(".vision.json")


def _read(path: Path) -> dict:
    """The stored settings, each there only where it is what it should be."""
    raw = statefile.load(path)
    raw = raw if isinstance(raw, dict) else {}
    out = {k: raw[k] for k, ok in (("gate_url", gate_url_ok), ("gate_model", model_ok),
                                   ("gate_token", token_ok), ("openrouter_key", token_ok))
           if ok(raw.get(k))}
    if isinstance(raw.get("openrouter_models"), list):
        out["openrouter_models"] = names(",".join(m for m in raw["openrouter_models"]
                                                  if isinstance(m, str)))
    return out


def save(path, **fields) -> None:
    """Keep the fields given; None leaves what is stored, "" forgets it. Each value must be one
    its *_ok takes (the caller refuses anything else first); openrouter_models is a list. A gate
    address on another server, or none, forgets a stored gate token that isn't given again with it:
    the token is that gate's, and the page that changes the address has no login."""
    path = Path(path)
    with _lock:
        data = _read(path)
        url = fields.get("gate_url")
        if url is not None and server(url) != server(data.get("gate_url")):
            data.pop("gate_token", None)
        for key, value in fields.items():
            if value is None:
                continue
            if value in ("", []):
                data.pop(key, None)
            else:
                data[key] = value.rstrip("/") if key == "gate_url" else value
        path.parent.mkdir(parents=True, exist_ok=True)
        statefile.replace(path, json.dumps(data).encode("utf-8"), mode=0o600)


def status(path) -> dict:
    """What a page may know: the addresses and models, and whether each secret is set. Never
    a secret."""
    data = _read(Path(path))
    return {"gate_url": data.get("gate_url", ""), "gate_model": data.get("gate_model", ""),
            "gate_token_set": "gate_token" in data,
            "openrouter_key_set": "openrouter_key" in data,
            "openrouter_models": data.get("openrouter_models", []),
            "models": [c["model"] for c in models(data) or []]}


def settings(path) -> list | None:
    """The models Settings has set up (models()), read from its file now."""
    return models(_read(Path(path)))


def models(data: dict) -> list | None:
    """[{url, model, token, kind, gap}] from stored settings, the gate first, or None when no
    model is set up. The gate needs its address and model, OpenRouter its key and a model."""
    out = []
    url = str(data.get("gate_url") or "").strip().rstrip("/")
    model = str(data.get("gate_model") or "").strip()
    if gate_url_ok(url) and model_ok(model):
        out.append({"url": url, "model": model, "token": str(data.get("gate_token") or "").strip(),
                    "kind": "ollama", "gap": 0.0})
    key = str(data.get("openrouter_key") or "").strip()
    listed = data.get("openrouter_models") or []
    for name in names(",".join(listed) if isinstance(listed, list) else listed):
        if key:
            out.append({"url": OPENROUTER_URL, "model": name, "token": key, "kind": "chat",
                        "gap": OPENROUTER_GAP if name.endswith(":free") else 0.0})
    return out or None


def spaced(conf, gap) -> list | None:
    """The models in `conf` with each OpenRouter model asked at most every `gap` seconds, a free
    one's own floor kept. The gate's calls queue at the gate, and are never spaced here."""
    if not conf:
        return conf
    try:
        gap = max(float(gap or 0.0), 0.0)
    except (TypeError, ValueError):
        gap = 0.0
    return [dict(c, gap=max(c.get("gap") or 0.0, gap)) if c.get("kind") == "chat" else c
            for c in _models(conf)]


def _models(conf) -> list:
    return list(conf) if isinstance(conf, (list, tuple)) else [conf]


def engine(conf) -> str:
    """The name the card cache keys the reads by ("vision2-qwen4-35b"), after the first model: a
    frame read by another first model, or cut another way, is read again."""
    return CUT + "-" + re.sub(r"[^A-Za-z0-9.-]+", "-", _models(conf)[0]["model"])[:60]


def _post(url: str, body: dict, headers: dict, timeout: float):
    import requests

    return requests.post(url, json=body, headers=headers, timeout=timeout)


def clean(answer: str) -> str:
    """The title in an answer, on one line, or "" for no card."""
    text = " ".join(str(answer or "").split())
    text = text.strip(" \"'`*_")
    if not text or _NONE.match(text):
        return ""
    return text[:ocr.MAX_LINE_CHARS]


def _request(conf: dict, picture: bytes) -> tuple:
    """(path, body, headers) of one call for this model's kind."""
    image = base64.b64encode(picture).decode("ascii")
    headers = {"Content-Type": "application/json"}
    if conf.get("token"):
        headers["Authorization"] = f"Bearer {conf['token']}"
    if conf.get("kind") == "chat":
        body = {"model": conf["model"], "temperature": 0, "max_tokens": CHAT_TOKENS,
                "reasoning": {"enabled": False},
                "messages": [{"role": "user", "content": [
                    {"type": "text", "text": PROMPT},
                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + image}}]}]}
        return "/chat/completions", body, headers
    headers["x-clank-max-wait"] = QUEUE_WAIT
    body = {"model": conf["model"], "prompt": PROMPT, "stream": False, "think": False,
            "images": [image], "options": {"temperature": 0, "num_predict": PREDICT}}
    return "/api/generate", body, headers


def _text(conf: dict, got) -> str | None:
    if not isinstance(got, dict):
        return None
    if conf.get("kind") != "chat":
        text = got.get("response")
        return text if isinstance(text, str) else None
    try:
        text = got["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return None
    if text is None:
        return ""
    return text if isinstance(text, str) else None


def call(conf: dict, picture: bytes, post=_post) -> str:
    """The title one model reads on one JPEG, or "" for none, in one call. VisionBusy when it is
    busy or did not answer, VisionError when it answered something else."""
    path, body, headers = _request(conf, picture)
    try:
        answer = post(conf["url"] + path, body, headers, TIMEOUT)
    except Exception as exc:  # noqa: BLE001 - whatever the network does, it's no answer
        said = f"the vision model didn't answer ({type(exc).__name__})"
        # a refused or dropped connection, or a timeout (requests' are OSErrors), is a server
        # that is down for now; a URL requests won't take (a ValueError too) never will be
        if isinstance(exc, OSError) and not isinstance(exc, ValueError):
            raise VisionBusy(said, wait=NO_ANSWER_WAIT, silent=True) from None
        raise VisionError(said) from None
    status = getattr(answer, "status_code", None)
    if status in (429, 503):
        raise VisionBusy(QUEUE_FULL, wait=_retry_after(answer))
    if status != 200:
        raise VisionError(f"the vision model said {status}")
    if len(getattr(answer, "content", b"") or b"") > ANSWER_BYTES:
        raise VisionError("the vision model's answer is too big to be a title")
    try:
        got = answer.json()
    except Exception:  # noqa: BLE001 - not JSON is not an answer
        raise VisionError("the vision model's answer isn't one") from None
    text = _text(conf, got)
    if text is None:
        raise VisionError("the vision model's answer isn't one")
    return clean(text)


def ask(conf: dict, picture: bytes, post=_post, sleep=time.sleep) -> str:
    """The title one model reads on one JPEG, or "" for none, a full queue waited out up to
    RETRIES times."""
    for attempt in range(RETRIES + 1):
        try:
            return call(conf, picture, post)
        except VisionBusy as exc:
            if attempt == RETRIES:
                raise
            sleep(min(exc.wait, RETRY_MOST))
    raise VisionBusy(QUEUE_FULL)  # pragma: no cover - the loop returns or raises


def _retry_after(answer, now=None) -> float:
    """The seconds an answer asks to wait: Retry-After, else OpenRouter's X-RateLimit-Reset (a time
    in milliseconds), at least a second and at most REST_MOST."""
    headers = getattr(answer, "headers", None) or {}
    now = time.time() if now is None else now
    try:
        seconds = float(headers.get("Retry-After") or headers.get("retry-after") or 0)
    except (TypeError, ValueError):
        seconds = 0.0
    if not seconds:
        try:
            reset = float(headers.get("X-RateLimit-Reset") or headers.get("x-ratelimit-reset") or 0)
        except (TypeError, ValueError):
            reset = 0.0
        if reset:
            seconds = reset / 1000.0 - now
    return min(max(seconds, 1.0), REST_MOST)


def resting(conf: dict, now=None) -> bool:
    """Whether this model's day's limit is spent."""
    now = time.time() if now is None else now
    with _RESTING_LOCK:
        return _RESTING.get((conf["url"], conf["model"]), 0.0) > now


def _rest(conf: dict, seconds: float, now=None) -> None:
    now = time.time() if now is None else now
    with _RESTING_LOCK:
        _RESTING[(conf["url"], conf["model"])] = now + min(seconds, REST_MOST)


def cut(path: str, at: float, out: Path, run=ocr._run) -> bool | None:
    """The frame `at` seconds into `path`, ocr.WIDTH wide, cut by a seek to it. Whether it was
    made: past the file's end it is not. None where ffmpeg took too long or couldn't run."""
    command = ["nice", "-n", "19", "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-y",
               "-ss", f"{max(at, 0.0):.3f}", "-i", path, "-map", "0:V:0", "-frames:v", "1",
               "-vf", f"scale={ocr.WIDTH}:-2", "-q:v", "3", str(out)]
    try:
        done = run(command, ocr.PROBE_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError):
        return None
    return done.returncode == 0 and out.is_file() and out.stat().st_size > 0


def frames(path: str, times: list, conf, run=ocr._run, post=_post,
           sleep=time.sleep, clock=time.monotonic) -> list:
    """[{t, lines}] for each second in `times`, as ocr.frames gives them: the frame cut at that
    second and read by a model, its answer one line at full confidence or none. Each model in
    `conf` (one, or a list) reads one frame at a time, all from the same pile. A frame that cannot
    be cut (the file's end) has nothing on it, and one ffmpeg took too long over is marked `failed`, as
    ocr.frames marks one; a file none of whose frames can be cut is an
    OcrError. A frame no model read is VisionBusy when the models were busy, else a VisionError;
    either carries the frames read, in order."""
    models = [c for c in _models(conf) if not resting(c)]
    out: dict = {}
    with tempfile.TemporaryDirectory(prefix="reefarr-vision-") as tmp:
        todo: deque = deque()
        for i, at in enumerate(times):
            picture = Path(tmp) / f"frame-{i}.jpg"
            made = cut(path, at, picture, run)
            if made:
                todo.append((at, picture))
            else:
                out[at] = {"t": at, "lines": [], **({"failed": True} if made is None else {})}
        if times and not todo:
            raise ocr.OcrError("ffmpeg could not cut frames from the file")
        # a frame another model holds may come back to the pile: a model leaves only when the
        # pile is empty and no frame is out
        pile = threading.Condition()
        out_now = [0]
        busy: list = []
        failed: list = []
        # set by a frame read and by a full queue: what says that waiting can help
        heard = threading.Event()

        def left() -> bool:
            with pile:
                return bool(todo)

        def pause(seconds: float) -> None:
            # in short steps, so a model waiting out a full queue stops when the others are done
            while seconds > 0 and left():
                step = min(seconds, 1.0)
                sleep(step)
                seconds -= step

        def back(at, picture) -> None:
            with pile:
                todo.appendleft((at, picture))
                out_now[0] -= 1
                pile.notify_all()

        def reader(c: dict) -> None:
            misses, last = 0, None
            while True:
                with pile:
                    while not todo and out_now[0]:
                        pile.wait()
                    if not todo:
                        return
                    at, picture = todo.popleft()
                    out_now[0] += 1
                if c.get("gap") and last is not None and clock() - last < c["gap"]:
                    sleep(c["gap"] - (clock() - last))
                last = clock()
                try:
                    text = call(c, picture.read_bytes(), post)
                    heard.set()
                except VisionBusy as exc:
                    if not exc.silent:
                        heard.set()
                    misses += 1
                    spent = c.get("kind") == "chat" and exc.wait > REST_AFTER
                    if spent:
                        _rest(c, exc.wait)
                    if spent or misses > RETRIES:
                        with pile:
                            busy.append(exc.wait)
                        back(at, picture)
                        return
                    back(at, picture)
                    pause(min(exc.wait, RETRY_MOST))
                    continue
                except VisionError as exc:
                    with pile:
                        failed.append(str(exc))
                    back(at, picture)
                    return
                misses = 0
                with pile:
                    out[at] = {"t": at, "lines": [[text, 100.0, 0, 0]] if text else []}
                    out_now[0] -= 1
                    pile.notify_all()

        if not models:
            # every model's day is spent: a pause, so the check that comes back is not a spin
            sleep(RETRY_MOST)
        elif len(models) == 1:
            reader(models[0])
        else:
            threads = [threading.Thread(target=reader, args=(c,), daemon=True) for c in models]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        done = [out[at] for at in sorted(out)]
        if todo:
            if busy or not models:
                raise VisionBusy(QUEUE_FULL, done, max(busy, default=RETRY_MOST),
                                 silent=bool(models) and not heard.is_set())
            raise VisionError(failed[0], done)
    return done
