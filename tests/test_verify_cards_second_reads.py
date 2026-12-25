"""How much of a file a vision model is asked about: a model that says something on every frame
("No title card", a channel's mark in the corner) had the seconds beside each read read too, and
those beside them, until it had the whole file, a paid call a second."""

from __future__ import annotations

from collections import Counter
from types import SimpleNamespace

from reefarr.verify import cards
from reefarr.verify import verdict as v
from reefarr.verify.daemon import Daemon
from test_verify_cards_daemon import cardbox  # noqa: F401
from test_verify_cards_vision import Model, seer  # noqa: F401
from test_verify_daemon import _ask, _episodes, _until_idle, box  # noqa: F401

LENGTH = 1320.0


def _read(says, survey, slots=(), frames=(), card_vision=True):
    """Every second of one file asked about, until no more is wanted. `says` is the seconds that
    read something."""
    s = SimpleNamespace(card_frames={1: list(frames)}, card_slots=list(slots), card_vision=card_vision)
    asked = []
    while times := Daemon._card_times(None, s, 1, LENGTH, survey):
        assert len(asked) < 5000
        asked += times
        s.card_frames[1] += [{"t": t, "lines": [["x", 100.0, 0, 0]] if says(t) else []} for t in times]
    assert len(asked) == len(set(asked))
    return asked, s.card_frames[1]


def test_a_model_that_reads_something_on_every_frame_reads_the_opening_and_the_seconds_beside_it():
    asked, _ = _read(lambda t: True, survey=False)
    assert max(asked) == cards.OPENING + 1 and len(asked) == 122


def test_second_reads_stop_at_the_cap_and_the_survey_is_still_read_whole():
    asked, frames = _read(lambda t: True, survey=True)
    assert len(asked) == len(cards.survey_times(LENGTH)) + cards.SECOND_READS
    # with its places learned the file is read again there, and has had its second reads
    more, _ = _read(lambda t: True, survey=False, slots=[(0.5, 0.52)], frames=frames)
    a, b = cards.window((0.5, 0.52), LENGTH)
    assert more and all(a <= t <= b for t in more)


def test_a_surveyed_files_own_frames_are_not_its_second_reads():
    _, frames = _read(lambda t: False, survey=True)
    for f in frames:
        if f["t"] == 4.0:
            f["lines"] = [["x", 100.0, 0, 0]]
    more, _ = _read(lambda t: False, survey=False, frames=frames)
    assert sorted(more) == [3.0, 5.0]


def test_a_card_is_still_read_twice():
    asked, frames = _read(lambda t: 43.5 <= t <= 45.5, survey=False)
    assert {43.0, 44.0, 45.0} <= set(asked)
    assert any(f["lines"] for f in cards.agreed(frames))


def test_tesseract_is_given_no_second_reads():
    asked, _ = _read(lambda t: True, survey=False, slots=[(0.5, 0.52)], card_vision=False)
    a, b = cards.window((0.5, 0.52), LENGTH)
    assert all(a <= t <= b for t in asked)


def test_a_check_with_a_model_that_never_says_none_ends_well_short_of_the_files(seer):  # noqa: F811
    class Chatty(Model):
        def __call__(self, url, body, headers, timeout):
            got = super().__call__(url, body, headers, timeout)
            held, at = self.answered[-1]
            if not 2.0 <= at <= 5.0:
                got.json = lambda: {"response": "No title card"}
            return got

    seer.d.vision_post = model = Chatty()
    _ask(seer, "77:1/c")
    _until_idle(seer.d, limit=400)
    per_file = Counter(held for held, _ in model.answered)
    surveyed = len(cards.survey_times(LENGTH))
    assert max(per_file.values()) <= surveyed + cards.SECOND_READS + 60
    assert all(e["card"]["verdict"] == v.MATCHES for e in _episodes(seer).values())
