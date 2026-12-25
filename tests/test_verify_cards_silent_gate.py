"""A vision model's address nothing answers at (a mistake in it, a server gone) must not hold a check
for good, and every check behind it. A gate that is busy or restarting is waited for."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from reefarr.verify import daemon, state, vision
from reefarr.verify import verdict as v
from test_verify_cards_daemon import cardbox  # noqa: F401
from test_verify_cards_vision import CONF, Model, RequestsConnectionError, _log, _steps_until, seer  # noqa: F401
from test_verify_daemon import _ask, _episodes, _until_idle, box  # noqa: F401


@pytest.fixture(autouse=True)
def few(monkeypatch):
    # the real number is hours of turns; an address no turn was answered at is as wrong after 3
    monkeypatch.setattr(daemon, "SILENT_TURNS", 3)
    monkeypatch.setattr(vision, "RETRIES", 0)


def _turns(box, model, n):  # noqa: F811
    _steps_until(box.d, lambda: len(model.calls) >= n)


def test_a_gate_that_never_answers_ends_the_seasons_cards_and_is_said(seer):  # noqa: F811
    seer.d.vision_post = down = Model(down=10 ** 6)
    _ask(seer, "77:1")
    _until_idle(seer.d, limit=200)
    assert len(down.calls) == 3
    eps = _episodes(seer)
    assert len(eps) == 8 and all(e["card"] is None and e["verdict"] == v.MATCHES for e in eps.values())
    (said,) = [line for line in _log(seer) if "title cards" in line]
    assert "gate.test" not in said, "the address is never put in what is said"


def test_the_next_check_asks_it_once_and_reads_it_once_it_answers(seer):  # noqa: F811
    seer.d.vision_post = down = Model(down=10 ** 6)
    for _ in range(2):
        _ask(seer, "77:1")
        _until_idle(seer.d, limit=200)
    assert len(down.calls) == 3 + 1
    seer.d.vision_post = Model()
    _ask(seer, "77:1")
    _until_idle(seer.d, limit=400)
    assert all(e["card"]["verdict"] == v.MATCHES for e in _episodes(seer).values())
    assert seer.d._silent == 0


def test_a_queue_that_stays_full_is_waited_for_past_that(seer):  # noqa: F811
    seer.d.vision_post = full = Model(full=10 ** 6)
    _ask(seer, "77:1")
    _turns(seer, full, 10)
    assert seer.d.store.data["check"]["phase"] == "cards"


def test_an_answer_between_two_silences_starts_the_count_again(seer):  # noqa: F811
    seer.d.vision_post = down = Model(down=2, full=10 ** 6)
    _ask(seer, "77:1")
    _turns(seer, down, 3)
    down.full, down.down = 0, 2
    _turns(seer, down, 5)
    assert seer.d.store.data["check"]["phase"] == "cards" and seer.d._silent == 2


def _frames(posts, models):
    def run(command, timeout):
        open(command[-1], "wb").write(b"jpeg")
        return SimpleNamespace(returncode=0)
    with pytest.raises(vision.VisionBusy) as got:
        vision.frames("/a.mkv", [1.0, 2.0], models, run, posts, lambda s: None)
    return got.value.silent


def test_one_model_with_a_full_queue_among_silent_ones_is_not_silence():
    other = {**CONF, "url": "http://other.test", "model": "other"}

    def post(url, body, headers, timeout):
        if url.startswith("http://other.test"):
            return SimpleNamespace(status_code=503, headers={}, content=b"")
        raise RequestsConnectionError("refused")
    assert _frames(post, [dict(CONF)]) is True
    assert _frames(post, [dict(CONF), other]) is False


def test_models_resting_until_tomorrow_are_not_silence(monkeypatch):
    monkeypatch.setattr(vision, "resting", lambda c: True)
    assert _frames(lambda *a: None, [dict(CONF)]) is False
