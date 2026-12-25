"""Title cards read by a vision model (verify/vision.py) through the reefarr-verify container's
turn: the opening read in every file, a title that counts only when read twice, a queue that
stays full (not a failed file: the same file is read again), and the token kept out of everything
said. More than one model, and OpenRouter's, are test_verify_vision_models'.

The library, ffmpeg and the card's place are test_verify_cards_daemon's. The model is a fake POST:
it decodes the frame the fake ffmpeg cut ("<episode>:<second>:p") and answers that episode's title
inside the card's place, and NONE elsewhere.
"""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest

from reefarr.verify import cards, state, vision
from reefarr.verify import verdict as v
from test_verify_cards_daemon import TITLES, cardbox, tesseract  # noqa: F401
from test_verify_daemon import _ask, _episodes, _until_idle, box  # noqa: F401

TOKEN = "canary-vision-token-7f3a"


# requests' exceptions, as the library has them (the suite stubs requests): all OSErrors, and the
# ones for a URL it won't take ValueErrors too
class RequestException(OSError):
    pass


class RequestsConnectionError(RequestException):
    pass


class ReadTimeout(RequestException):
    pass


class ChunkedEncodingError(RequestException):
    pass


class InvalidURL(RequestException, ValueError):
    pass
CONF = {"url": "http://gate.test:11500", "model": "seer:9b", "token": TOKEN}


class Model:
    """A fake model server. `card` is (from, to) seconds where each file shows its own title;
    `late` gives a file (by the episode it holds) its card elsewhere; `made_up` is {(episode,
    second): title} read on that one frame only; `full` answers 503 to that many calls; `down`
    refuses that many connections."""

    def __init__(self, card=(2.0, 5.0), late=None, made_up=None, full=0, full_after=None, down=0):
        self.card, self.late, self.made_up, self.full = card, late or {}, made_up or {}, full
        self.full_after, self.down = full_after, down
        self.calls = []
        self.answered = []

    def __call__(self, url, body, headers, timeout):
        self.calls.append((url, body, headers))
        if self.down:
            self.down -= 1
            raise RequestsConnectionError("http://gate.test:11500 refused")
        if self.full_after is not None and len([c for c in self.calls if c[1] is not None]) > self.full_after:
            return SimpleNamespace(status_code=503, headers={"Retry-After": "7"}, content=b"{}")
        if self.full:
            self.full -= 1
            return SimpleNamespace(status_code=503, headers={"Retry-After": "7"}, content=b"{}")
        held, at, _ = base64.b64decode(body["images"][0]).decode().split(":")
        held, at = int(held), float(at)
        lo, hi = self.late.get(held, self.card)
        answer = (self.made_up.get((held, at)) or (TITLES[held] if lo <= at <= hi else "NONE"))
        self.answered.append((held, at))
        data = json.dumps({"response": answer}).encode()
        return SimpleNamespace(status_code=200, headers={}, content=data,
                               json=lambda: json.loads(data))


@pytest.fixture
def seer(cardbox):  # noqa: F811
    cardbox.d.vision = dict(CONF)
    cardbox.d.vision_post = Model()
    cardbox.d.ocr_run = tesseract()
    cardbox.d.sleep = lambda s: cardbox.slept.append(s)
    cardbox.slept = []
    return cardbox


def _log(b):
    return [line["line"] for line in state.read(b.d.cfg.verify_file)["log"]]


def test_with_a_model_set_up_the_cards_are_its_and_tesseract_reads_nothing(seer):
    _ask(seer, "77:1")
    _until_idle(seer.d, limit=200)
    eps = _episodes(seer)
    assert all(e["card"]["verdict"] == v.MATCHES for e in eps.values())
    assert eps["1x03"]["card"]["text"] == "Glacier Biscuit"
    assert seer.d.ocr_run.seen == []
    kept = state.read_cards(state.cards_path(seer.d.cfg.verify_file, 903, 1003), "vision2-seer-9b")
    assert kept and any(line[0] == "Glacier Biscuit" for f in kept for line in f["lines"])


def test_a_card_after_the_opening_titles_is_read_where_the_survey_found_none(seer):
    # every file shows its card 2 s in but 1x04's, which is 44 s in, after a theme song; the
    # files are swapped, so its card is the only thing that can say which it is
    seer.sonarr.maps = {1: 1, 2: 2, 3: 4, 4: 3, 5: 5, 6: 6, 7: 7, 8: 8}
    seer.d.vision_post = Model(late={3: (44.0, 47.0)})
    _ask(seer, "77:1")
    _until_idle(seer.d, limit=200)
    eps = _episodes(seer)
    assert (eps["1x04"]["card"]["verdict"], eps["1x04"]["card"]["other"]) == (v.LOOKS_LIKE, "1x03")
    assert eps["1x04"]["card"]["at"] in (44.0, 45.0, 46.0, 47.0)
    assert (eps["1x03"]["card"]["verdict"], eps["1x03"]["card"]["other"]) == (v.LOOKS_LIKE, "1x04")


def test_a_title_read_on_one_frame_only_is_not_a_title(seer):
    # 1x05's file shows no card of its own, and one frame of it reads as another episode's title
    seer.d.vision_post = Model(late={5: (900.0, 900.0)}, made_up={(5, 38.0): TITLES[7]})
    _ask(seer, "77:1")
    _until_idle(seer.d, limit=200)
    eps = _episodes(seer)
    assert eps["1x05"]["card"] is None
    assert eps["1x05"]["verdict"] == v.MATCHES, "the still still says it"
    # the seconds either side of it were asked about, and said nothing
    asked = {b["images"][0] for _, b, _ in seer.d.vision_post.calls}
    for at in (37.0, 39.0):
        assert base64.b64encode(f"5:{at}:p".encode()).decode() in asked


def test_a_card_on_one_frame_only_is_no_card(seer):
    # each file's card is on screen at 4 s alone: the seconds either side read nothing
    seer.d.vision_post = Model(card=(4.0, 4.0))
    _ask(seer, "77:1")
    _until_idle(seer.d, limit=200)
    assert all(e["card"] is None for e in _episodes(seer).values())


def test_a_card_on_two_frames_is_a_card(seer):
    seer.d.vision_post = Model(card=(4.0, 5.0))
    _ask(seer, "77:1")
    _until_idle(seer.d, limit=200)
    assert all(e["card"]["verdict"] == v.MATCHES for e in _episodes(seer).values())


def _steps_until(d, done, limit=400):
    for _ in range(limit):
        if done():
            return
        assert d.step() != "idle"
    raise AssertionError("never got there")


def test_a_queue_that_stays_full_is_not_a_failed_file_and_is_read_when_it_clears(seer, caplog):
    seer.d.vision_post = full = Model(full=10 ** 6)
    with caplog.at_level("INFO"):
        _ask(seer, "77:1")
        _steps_until(seer.d, lambda: len(full.calls) >= 5 * (vision.RETRIES + 1))
    assert "queue stayed full" not in caplog.text
    assert "queue stayed full" not in json.dumps(state.read(seer.d.cfg.verify_file))
    assert sum(seer.slept) >= 7.0 * vision.RETRIES * 5, "each retry waits the Retry-After"
    asked = {base64.b64decode(b["images"][0]).decode() for _, b, _ in full.calls}
    assert len({a.split(":")[0] for a in asked}) == 1, "the same file, again and again"
    for fid in range(901, 909):
        assert not state.read_cards(state.cards_path(seer.d.cfg.verify_file, fid, 1000 + fid - 900),
                                    "vision2-seer-9b")
    seer.d.vision_post = Model()
    _until_idle(seer.d, limit=400)
    assert all(e["card"]["verdict"] == v.MATCHES for e in _episodes(seer).values())


def test_a_gate_that_does_not_answer_is_not_a_failed_file_and_is_read_when_it_is_back(seer, caplog):
    seer.d.vision_post = down = Model(down=10 ** 6)
    with caplog.at_level("INFO"):
        _ask(seer, "77:1")
        _steps_until(seer.d, lambda: len(down.calls) >= 3 * (vision.RETRIES + 1))
    assert "didn't answer" not in caplog.text
    assert "didn't answer" not in json.dumps(state.read(seer.d.cfg.verify_file))
    assert seer.slept.count(1.0) >= vision.NO_ANSWER_WAIT * vision.RETRIES * 3, "each retry waits"
    asked = {base64.b64decode(b["images"][0]).decode() for _, b, _ in down.calls}
    assert len({a.split(":")[0] for a in asked}) == 1, "the same file, again and again"
    seer.d.vision_post = Model()
    _until_idle(seer.d, limit=400)
    eps = _episodes(seer)
    assert all(e["card"]["verdict"] == v.MATCHES for e in eps.values())
    assert not any(e["card_said"] for e in eps.values())


def test_what_the_model_read_before_its_queue_filled_is_kept_and_not_asked_again(seer):
    seer.d.vision_post = busy = Model(full_after=3)
    _ask(seer, "77:1")
    _steps_until(seer.d, lambda: len(busy.calls) >= 3 + 3 * (vision.RETRIES + 1))
    kept = [state.read_cards(state.cards_path(seer.d.cfg.verify_file, fid, 1000 + fid - 900),
                             "vision2-seer-9b") or [] for fid in range(901, 909)]
    read = [f["t"] for frames in kept for f in frames]
    assert len(read) == 3, "the three frames answered, and nothing for the ones that were not"
    first = next(fid for fid, frames in zip(range(901, 909), kept) if frames)
    seer.d.vision_post = Model()
    _until_idle(seer.d, limit=400)
    asked = {base64.b64decode(b["images"][0]).decode() for _, b, _ in seer.d.vision_post.calls}
    held = first - 900
    assert not {f"{held}:{t}:p" for t in read} & asked
    assert all(e["card"]["verdict"] == v.MATCHES for e in _episodes(seer).values())


def test_the_settings_gap_reaches_the_openrouter_models_and_follows_a_change(seer, monkeypatch):
    paid = {"url": vision.OPENROUTER_URL, "model": "q/q-35b", "token": "k", "kind": "chat",
            "gap": 0.0}
    seer.d.vision = [dict(CONF, kind="ollama", gap=0.0), paid]
    seen = []

    def frames(path, times, conf, *a, **k):
        seen.append([c["gap"] for c in conf])
        return [{"t": t, "lines": []} for t in times]

    monkeypatch.setattr(vision, "frames", frames)
    seer.raw["verify"]["openrouter_gap"] = 2.5
    _ask(seer, "77:1")
    _steps_until(seer.d, lambda: seen)
    assert seen[-1] == [0.0, 2.5]
    seer.raw["verify"]["openrouter_gap"] = 0
    count = len(seen)
    _steps_until(seer.d, lambda: len(seen) > count)
    assert seen[-1] == [0.0, 0.0]


def test_the_token_goes_in_a_header_and_nowhere_else(seer):
    _ask(seer, "77:1")
    _until_idle(seer.d, limit=200)
    url, body, headers = seer.d.vision_post.calls[0]
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in url and TOKEN not in json.dumps(body)
    folder = seer.d.cfg.verify_file.parent
    for path in folder.rglob("*"):
        if path.is_file():
            assert TOKEN.encode() not in path.read_bytes(), path


# ── the client ───────────────────────────────────────────────────────────────


def test_settings_need_a_url_and_a_model():
    assert vision.models({}) is None
    assert vision.models({"gate_url": "http://gate:1", "gate_model": ""}) is None
    assert vision.models({"gate_url": "ftp://gate", "gate_model": "m"}) is None
    assert vision.models({"gate_url": "http://gate:1/ x", "gate_model": "m"}) is None
    assert vision.models({"gate_url": "http://me:pw@gate:1", "gate_model": "m"}) is None
    got = vision.models({"gate_url": " http://gate:1/ ", "gate_model": "m:4b"})
    assert got == [{"url": "http://gate:1", "model": "m:4b", "token": "", "kind": "ollama",
                    "gap": 0.0}]
    assert vision.engine(got) == "vision2-m-4b"


@pytest.mark.parametrize("answer, kept", [
    ("NONE", ""), ("none.", ""), ("  **None**  ", ""), ("", ""),
    ("Big Pink Loser", "Big Pink Loser"), ('"Bubble Buddy"', "Bubble Buddy"),
    ("Mermaid Man and\nBarnacle Boy III", "Mermaid Man and Barnacle Boy III"),
    ("None of the Above", "None of the Above"),
])
def test_an_answer_is_one_line_or_no_card(answer, kept):
    assert vision.clean(answer) == kept


def _answer(status, body=b"{}", headers=None):
    return SimpleNamespace(status_code=status, headers=headers or {}, content=body,
                           json=lambda: json.loads(body))


def test_a_full_queue_is_waited_out_then_answered():
    replies = [_answer(503, headers={"Retry-After": "30"}), _answer(429),
               _answer(200, json.dumps({"response": "Dumped"}).encode())]
    slept = []
    got = vision.ask(CONF, b"jpeg", lambda *a: replies.pop(0), slept.append)
    assert got == "Dumped" and slept == [30.0, 1.0]


def test_a_long_retry_after_is_cut_short():
    replies = [_answer(503, headers={"Retry-After": "86400"}),
               _answer(200, json.dumps({"response": "x"}).encode())]
    slept = []
    vision.ask(CONF, b"jpeg", lambda *a: replies.pop(0), slept.append)
    assert slept == [vision.RETRY_MOST]


@pytest.mark.parametrize("reply, said", [
    (_answer(500), "said 500"),
    (_answer(200, b"not json"), "isn't one"),
    (_answer(200, b'{"response": 3}'), "isn't one"),
    (_answer(200, b"x" * (vision.ANSWER_BYTES + 1)), "too big"),
])
def test_an_answer_that_is_not_one_is_said(reply, said):
    with pytest.raises(vision.VisionError, match=said):
        vision.ask(CONF, b"jpeg", lambda *a: reply, lambda s: None)


def test_a_server_that_is_not_there_is_said_without_its_address():
    def down(*a):
        raise OSError("http://gate.test:11500 refused")

    with pytest.raises(vision.VisionError) as got:
        vision.ask(CONF, b"jpeg", down, lambda s: None)
    assert "gate.test" not in str(got.value) and TOKEN not in str(got.value)


@pytest.mark.parametrize("gone", [
    RequestsConnectionError("refused"), ReadTimeout("slow"), ChunkedEncodingError("dropped"),
    ConnectionResetError("reset"),
])
def test_a_server_that_does_not_answer_is_busy_and_asked_again_after_a_wait(gone):
    replies = [gone, _answer(200, json.dumps({"response": "Dumped"}).encode())]

    def post(*a):
        got = replies.pop(0)
        if isinstance(got, Exception):
            raise got
        return got

    slept = []
    assert vision.ask(CONF, b"jpeg", post, slept.append) == "Dumped"
    assert slept == [vision.NO_ANSWER_WAIT]

    def never(*a):
        raise gone

    with pytest.raises(vision.VisionBusy) as got:
        vision.ask(CONF, b"jpeg", never, lambda s: None)
    assert got.value.wait == vision.NO_ANSWER_WAIT


@pytest.mark.parametrize("bad", [InvalidURL("x"), TypeError("x")])
def test_a_call_that_can_never_be_made_is_a_failure_not_busy(bad):
    def post(*a):
        raise bad

    slept = []
    with pytest.raises(vision.VisionError) as got:
        vision.ask(CONF, b"jpeg", post, slept.append)
    assert not isinstance(got.value, vision.VisionBusy) and slept == []


# ── the rules ────────────────────────────────────────────────────────────────


def _f(t, *texts):
    return {"t": t, "lines": [[x, 100.0, 0, 0] for x in texts]}


def test_a_line_counts_where_a_frame_beside_it_reads_alike():
    frames = [_f(2.0, "BIG PINK LOSER"), _f(3.0, "Big Pink Loser."), _f(38.0, "Sponge's Big Brawl"),
              _f(39.0), _f(60.0, "Dumped"), _f(62.0, "Dumped")]
    got = {f["t"]: [l[0] for l in f["lines"]] for f in cards.agreed(frames)}
    assert got[2.0] == ["BIG PINK LOSER"] and got[3.0] == ["Big Pink Loser."]
    assert got[38.0] == [] and got[39.0] == []
    assert got[60.0] == [] and got[62.0] == [], "two seconds apart is too far"


def test_the_seconds_beside_a_read_are_wanted():
    frames = [_f(0.0, "x"), _f(2.0), _f(4.0, "y"), _f(598.0, "z")]
    assert cards.neighbours(frames, 600.0, {0.0, 2.0, 4.0, 598.0, 5.0}) == [1.0, 3.0, 597.0, 599.0]
    assert cards.neighbours(frames, 599.0, set()) == [1.0, 3.0, 5.0, 597.0]


def test_the_opening_is_read_every_two_seconds_and_stays_inside_the_file():
    assert cards.opening_times(600.0, 10.0) == [0.0, 2.0, 4.0, 6.0, 8.0, 10.0]
    assert cards.opening_times(7.0, 120.0) == [0.0, 2.0, 4.0, 6.0]
    assert cards.opening_times(600.0, 0.0) == []
    assert cards.wanted([], 600.0, {2.0}, 6.0) == [0.0, 4.0, 6.0]
    slot = (0.5, 0.52)
    assert 300.0 in cards.wanted([slot], 600.0, set(), 6.0) and 4.0 in cards.wanted([slot], 600.0, set(), 6.0)


def test_a_frame_in_the_opening_is_in_a_slot():
    frames = [_f(10.0, "a"), _f(130.0, "b"), _f(301.0, "c")]
    assert [f["t"] for f in cards.in_slots(frames, [], 600.0, 120.0)] == [10.0]
    assert [f["t"] for f in cards.in_slots(frames, [(0.5, 0.51)], 600.0, 120.0)] == [10.0, 301.0]
    assert [f["t"] for f in cards.in_slots(frames, [(0.5, 0.51)], 600.0)] == [301.0]


def test_a_season_whose_surveyed_files_show_no_card_still_reads_every_opening(seer):
    # the survey reads files 1, 3, 6 and 8 right through; none shows a card, so no slot is
    # learned, but 1x04's opening still has its title
    seer.d.vision_post = Model(late={n: (900.0, 900.0) for n in (1, 2, 3, 5, 6, 7, 8)})
    _ask(seer, "77:1")
    _until_idle(seer.d, limit=200)
    eps = _episodes(seer)
    assert eps["1x04"]["card"]["verdict"] == v.MATCHES
    assert sum(e["card"] is not None for e in eps.values()) == 1
    season = state.read_results(state.results_path(seer.d.cfg.verify_file, 77))["seasons"][1]
    assert season["cards"] == "read"


def test_each_frame_the_model_reads_is_cut_by_a_seek_to_the_second_it_is_filed_under(seer):
    # the page cuts a card's picture by a seek to its second: the model's frame must be that one,
    # never a frame the fps filter filed under that second but took from later
    _ask(seer, "77:1")
    _until_idle(seer.d, limit=200)
    cuts = seer.d.run.cut
    assert cuts and all(step is None and count == 1 for _, _, step, count in cuts)
    asked = {base64.b64decode(b["images"][0]).decode() for _, b, _ in seer.d.vision_post.calls}
    for fid in range(901, 909):
        kept = state.read_cards(state.cards_path(seer.d.cfg.verify_file, fid, fid + 100),
                                "vision2-seer-9b")
        held = fid - 900
        assert kept and all(f"{held}:{f['t']}:p" in asked for f in kept)


def test_a_frame_past_the_end_is_empty_and_a_file_with_no_frame_at_all_cannot_be_read(tmp_path):
    from test_verify_cards_daemon import CardRun
    from reefarr.verify import ocr

    film = tmp_path / "f.mkv"
    film.write_text("3", encoding="utf-8")
    run = CardRun(None)
    run.length = 10.0
    model = Model(card=(0.0, 100.0))
    got = vision.frames(str(film), [9.0, 11.0], CONF, run, model, lambda s: None)
    assert got == [{"t": 9.0, "lines": [[TITLES[3], 100.0, 0, 0]]}, {"t": 11.0, "lines": []}]
    assert len(model.calls) == 1
    with pytest.raises(ocr.OcrError):
        vision.frames(str(film), [11.0, 12.0], CONF, run, model, lambda s: None)
    assert vision.frames(str(film), [], CONF, run, model, lambda s: None) == []


def test_two_reads_a_little_apart_agree_and_two_far_apart_do_not():
    frames = [_f(2.0, "Sandy, SpongeBob, and the Worm"), _f(3.0, "SANDY SPONGEBOB AND WORM"),
              _f(50.0, "Big Pink Loser"), _f(51.0, "Big Pink")]
    got = {f["t"]: [l[0] for l in f["lines"]] for f in cards.agreed(frames)}
    assert got[2.0] and got[3.0], "0.92 alike is the same line read twice"
    assert not got[50.0] and not got[51.0], "0.73 alike is two lines"
