"""More than one vision model (verify/vision.py): models on OpenRouter beside the gate, set up from
the environment, asked through the OpenAI-style chat API, all reading from one pile of frames so a
busy or failing model leaves its frames to the others, a free model spaced to its per-minute limit,
and a model whose day's limit is spent left to rest.

The frames are test_verify_cards_daemon's fake ffmpeg's ("<episode>:<second>:p").
"""

from __future__ import annotations

import base64
import json
import threading
import time
from types import SimpleNamespace

import pytest

from reefarr.verify import vision
from test_verify_cards_daemon import TITLES, CardRun

KEY = "sk-or-canary-5d1e"
GATE = {"url": "http://gate.test:11500", "model": "seer:9b", "token": "t", "kind": "ollama", "gap": 0.0}
FREE = {"url": vision.OPENROUTER_URL, "model": "nv/eye-vl:free", "token": KEY, "kind": "chat",
        "gap": 0.0}


@pytest.fixture(autouse=True)
def _rested():
    vision._RESTING.clear()
    yield
    vision._RESTING.clear()


def _frame(url, body):
    if url.endswith("/chat/completions"):
        image = body["messages"][0]["content"][1]["image_url"]["url"]
        return base64.b64decode(image.split(",", 1)[1]).decode()
    return base64.b64decode(body["images"][0]).decode()


def _ok(url, text):
    if url.endswith("/chat/completions"):
        data = json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}]})
    else:
        data = json.dumps({"response": text})
    data = data.encode()
    return SimpleNamespace(status_code=200, headers={}, content=data, json=lambda: json.loads(data))


def _status(code, headers=None):
    return SimpleNamespace(status_code=code, headers=headers or {}, content=b"{}",
                           json=lambda: {})


class Models:
    """A fake POST for several models: `say` is {model: callable(frame) -> answer or None for the
    title}. Records (model, frame) per call."""

    def __init__(self, **say):
        self.say = say
        self.calls = []
        self.lock = threading.Lock()

    def __call__(self, url, body, headers, timeout):
        frame = _frame(url, body)
        with self.lock:
            self.calls.append((body["model"], frame, url, headers))
        got = self.say.get(body["model"], lambda f: None)(frame)
        if isinstance(got, SimpleNamespace):
            return got
        held = int(frame.split(":")[0])
        return _ok(url, TITLES[held] if got is None else got)


@pytest.fixture
def film(tmp_path):
    path = tmp_path / "f.mkv"
    path.write_text("3", encoding="utf-8")
    run = CardRun(None)
    run.length = 600.0
    return str(path), run


def _read(got):
    return {f["t"]: [l[0] for l in f["lines"]] for f in got}


# ── the settings ─────────────────────────────────────────────────────────────


def test_openrouter_models_come_after_the_gate_each_with_the_key_and_its_gap():
    data = {"gate_url": "http://gate:1", "gate_model": "m", "openrouter_key": f" {KEY} ",
            "openrouter_models": " a/b-vl:free , ,c/d:free,a/b-vl:free,bad name"}
    got = vision.models(data)
    assert [(c["kind"], c["model"]) for c in got] == [
        ("ollama", "m"), ("chat", "a/b-vl:free"), ("chat", "c/d:free")]
    assert all(c["url"] == vision.OPENROUTER_URL and c["token"] == KEY
               and c["gap"] == vision.OPENROUTER_GAP for c in got[1:])
    assert vision.engine(got) == "vision2-m"


def test_a_paid_openrouter_model_has_no_gap_and_a_free_one_keeps_its_limit():
    got = vision.models({"openrouter_key": KEY, "openrouter_models": ["q/q-35b", "f/f:free"]})
    assert [c["gap"] for c in got] == [0.0, vision.OPENROUTER_GAP]


def test_the_settings_gap_spaces_openrouter_models_and_never_the_gate():
    paid = dict(FREE, model="q/q-35b", gap=0.0)
    free = dict(FREE, gap=vision.OPENROUTER_GAP)
    got = vision.spaced([GATE, paid, free], 2.0)
    assert [c["gap"] for c in got] == [0.0, 2.0, vision.OPENROUTER_GAP]
    assert [c["gap"] for c in vision.spaced([GATE, paid, free], 9.0)] == [0.0, 9.0, 9.0]
    assert [c["gap"] for c in vision.spaced([GATE, paid], None)] == [0.0, 0.0]
    assert [c["gap"] for c in vision.spaced([paid], "junk")] == [0.0]
    assert paid["gap"] == 0.0, "the models set up are not changed"
    assert vision.spaced(None, 2.0) is None


def test_openrouter_alone_is_vision_and_names_the_cache_and_no_key_is_no_openrouter():
    only = vision.models({"openrouter_key": KEY, "openrouter_models": "x/y:free"})
    assert [c["model"] for c in only] == ["x/y:free"]
    assert vision.engine(only) == "vision2-x-y-free"
    assert vision.models({"openrouter_models": "x/y:free"}) is None
    assert vision.models({"openrouter_key": KEY}) is None


# ── the chat API ─────────────────────────────────────────────────────────────


def test_an_openrouter_model_is_asked_through_chat_with_the_frame_and_the_key_in_a_header():
    model = Models()
    assert vision.call(FREE, b"5:12.0:p", model) == TITLES[5]
    name, frame, url, headers = model.calls[0]
    assert url == vision.OPENROUTER_URL + "/chat/completions" and frame == "5:12.0:p"
    assert headers["Authorization"] == f"Bearer {KEY}" and "x-clank-max-wait" not in headers
    assert KEY not in url


@pytest.mark.parametrize("content, kept", [("NONE", ""), (None, ""), ("  Dumped \n", "Dumped")])
def test_a_chat_answer_is_its_message(content, kept):
    data = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
    reply = SimpleNamespace(status_code=200, headers={}, content=data, json=lambda: json.loads(data))
    assert vision.call(FREE, b"x", lambda *a: reply) == kept


@pytest.mark.parametrize("body", [{}, {"choices": []}, {"choices": [{"message": {"content": 3}}]},
                                  {"error": {"message": "no"}}])
def test_a_chat_answer_with_no_message_is_not_one(body):
    data = json.dumps(body).encode()
    reply = SimpleNamespace(status_code=200, headers={}, content=data, json=lambda: json.loads(data))
    with pytest.raises(vision.VisionError, match="isn't one") as got:
        vision.call(FREE, b"x", lambda *a: reply)
    assert not isinstance(got.value, vision.VisionBusy)


def test_a_rate_limit_is_busy_and_its_reset_is_the_wait():
    reset = SimpleNamespace(status_code=429, headers={"X-RateLimit-Reset": "1000060000"})
    assert vision._retry_after(reset, now=1000000.0) == 60.0
    assert vision._retry_after(SimpleNamespace(headers={"X-RateLimit-Reset": "nope"}), now=0) == 1.0
    with pytest.raises(vision.VisionBusy):
        vision.call(FREE, b"x", lambda *a: _status(429))


# ── one pile, many readers ───────────────────────────────────────────────────


def test_two_models_share_the_frames_and_each_frame_is_asked_once(film):
    path, run = film
    model = Models()
    times = [float(t) for t in range(0, 40, 2)]
    got = vision.frames(path, times, [GATE, FREE], run, model, lambda s: None)
    assert [f["t"] for f in got] == times
    assert all(lines == [TITLES[3]] for lines in _read(got).values())
    frames = [f for _, f, _, _ in model.calls]
    assert len(frames) == len(set(frames)) == len(times)


def test_a_busy_model_leaves_its_frames_to_the_other(film):
    path, run = film
    model = Models(**{"seer:9b": lambda f: _status(503, {"Retry-After": "2"})})
    times = [0.0, 2.0, 4.0, 6.0]
    got = vision.frames(path, times, [GATE, FREE], run, model, lambda s: None)
    assert [f["t"] for f in got] == times and all(_read(got).values())
    answered = [m for m, *_ in model.calls if m == FREE["model"]]
    assert len(answered) == len(times)


def test_a_gate_that_does_not_answer_leaves_its_frames_to_the_other(film):
    path, run = film

    def gone(frame):
        raise ConnectionRefusedError("refused")

    model = Models(**{"seer:9b": gone})
    times = [0.0, 2.0, 4.0, 6.0]
    got = vision.frames(path, times, [GATE, FREE], run, model, lambda s: None)
    assert [f["t"] for f in got] == times and all(_read(got).values())
    assert [m for m, *_ in model.calls].count(FREE["model"]) == len(times)


def test_a_failing_model_leaves_its_frames_to_the_other_and_is_not_asked_again(film):
    path, run = film
    asked = threading.Event()

    def free(frame):
        asked.set()
        return _status(402)

    # the gate waits for OpenRouter's first answer, so OpenRouter is sure to get a frame
    model = Models(**{"nv/eye-vl:free": free, "seer:9b": lambda f: asked.wait(5) and None})
    got = vision.frames(path, [0.0, 2.0, 4.0], [GATE, FREE], run, model, lambda s: None)
    assert all(_read(got).values())
    assert [m for m, *_ in model.calls].count(FREE["model"]) == 1


def test_frames_no_model_reads_are_busy_when_the_models_were_and_carry_what_was_read(film):
    path, run = film
    seen = []

    def gate(frame):
        seen.append(frame)
        return None if len(seen) == 1 else _status(503, {"Retry-After": "3"})

    model = Models(**{"seer:9b": gate, "nv/eye-vl:free": lambda f: _status(500)})
    with pytest.raises(vision.VisionBusy) as got:
        vision.frames(path, [0.0, 2.0, 4.0], [GATE, FREE], run, model, lambda s: None)
    assert len(got.value.done) == 1, "the one frame the gate read, whichever it was"


def test_frames_no_model_reads_are_a_failure_when_every_model_failed(film):
    path, run = film
    model = Models(**{"seer:9b": lambda f: _status(500), "nv/eye-vl:free": lambda f: _status(400)})
    with pytest.raises(vision.VisionError) as got:
        vision.frames(path, [0.0, 2.0], [GATE, FREE], run, model, lambda s: None)
    assert not isinstance(got.value, vision.VisionBusy)


def test_a_free_model_is_asked_no_sooner_than_its_gap(film):
    path, run = film
    now = [100.0]
    slept = []

    def sleep(s):
        slept.append(s)
        now[0] += s

    spaced = dict(FREE, gap=3.0)
    vision.frames(path, [0.0, 2.0, 4.0], spaced, run, Models(), sleep, clock=lambda: now[0])
    assert slept == [3.0, 3.0]


def test_a_model_whose_day_is_spent_rests_and_the_gate_reads_on(film):
    path, run = film
    spent = SimpleNamespace(status_code=429, content=b"{}", json=lambda: {},
                            headers={"Retry-After": str(6 * 3600)})
    asked = threading.Event()

    def free(frame):
        asked.set()
        return spent

    model = Models(**{"nv/eye-vl:free": free, "seer:9b": lambda f: asked.wait(5) and None})
    got = vision.frames(path, [0.0, 2.0], [GATE, FREE], run, model, lambda s: None)
    assert all(_read(got).values())
    assert vision.resting(FREE) and not vision.resting(GATE)
    before = len(model.calls)
    vision.frames(path, [4.0, 6.0], [GATE, FREE], run, model, lambda s: None)
    assert all(m == GATE["model"] for m, *_ in model.calls[before:])


def test_a_gate_asking_for_a_long_wait_is_never_rested(film):
    path, run = film
    model = Models(**{"seer:9b": lambda f: _status(503, {"Retry-After": str(6 * 3600)})})
    with pytest.raises(vision.VisionBusy):
        vision.frames(path, [0.0], GATE, run, model, lambda s: None)
    assert not vision.resting(GATE)


def test_with_every_model_resting_nothing_is_asked_and_the_check_pauses(film):
    path, run = film
    vision._rest(FREE, 3600.0)
    model, slept = Models(), []
    with pytest.raises(vision.VisionBusy):
        vision.frames(path, [0.0], FREE, run, model, slept.append)
    assert not model.calls and slept == [vision.RETRY_MOST]


def test_a_busy_model_stops_waiting_once_the_others_have_read_everything(film):
    path, run = film
    slept = []

    def sleep(s):
        slept.append(s)
        time.sleep(0.005)

    model = Models(**{"seer:9b": lambda f: _status(503, {"Retry-After": "100"})})
    vision.frames(path, [0.0], [GATE, FREE], run, model, sleep)
    assert sum(slept) < 100.0
