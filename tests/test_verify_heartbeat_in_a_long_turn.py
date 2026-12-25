"""The heartbeat goes on through a turn of many long programs: a file's keyframes can be followed by
three more looks at it, each a decode with half an hour of its own, and QUIET is 45 minutes."""

from __future__ import annotations

import datetime as dt

import pytest

from reefarr.verify import daemon, stills, vision
from test_verify_cards_daemon import cardbox  # noqa: F401
from test_verify_cards_vision import seer  # noqa: F401
from test_verify_daemon import _ask, _until_idle, box  # noqa: F401


class Watch:
    """The longest the heartbeat went unwritten, with each program or call taking all the time it
    is allowed."""

    def __init__(self, box):  # noqa: F811
        self.box, self.gap, self.at = box, dt.timedelta(0), box.clock.now
        box.d.store.save = lambda: setattr(self, "at", box.clock.now)

    def slow(self, call, timeout=lambda command, timeout, data=None: timeout):
        def run(*args):
            self.box.clock.now += dt.timedelta(seconds=timeout(*args))
            self.gap = max(self.gap, self.box.clock.now - self.at)
            return call(*args)
        return run


LONGEST = dt.timedelta(seconds=stills.DECODE_TIMEOUT)


@pytest.mark.parametrize("sure", [True, False])
def test_a_files_looks_each_write_it(box, monkeypatch, sure):  # noqa: F811
    if not sure:
        # no still is ever found, so every further look at the file is taken
        monkeypatch.setattr(stills, "SWEEP_BELOW", 2.0)
    watch = Watch(box)
    box.d.run = watch.slow(box.run)
    _ask(box, "77:1/s")
    _until_idle(box.d)
    assert box.run.windows, "it was looked at again"
    assert LONGEST <= watch.gap < daemon.QUIET


def test_a_files_cards_each_write_it(cardbox):  # noqa: F811
    watch = Watch(cardbox)
    cardbox.d.run = watch.slow(cardbox.d.run)
    cardbox.d.ocr_run = watch.slow(cardbox.d.ocr_run)
    _ask(cardbox, "77:1/c")
    _until_idle(cardbox.d, limit=80)
    assert LONGEST <= watch.gap < daemon.QUIET


def test_each_call_to_a_vision_model_writes_it(seer):  # noqa: F811
    watch = Watch(seer)
    seer.d.vision_post = watch.slow(seer.d.vision_post, lambda url, body, headers, timeout: timeout)
    _ask(seer, "77:1/c")
    _until_idle(seer.d, limit=200)
    assert dt.timedelta(seconds=vision.TIMEOUT) <= watch.gap < daemon.QUIET


def test_a_turn_of_many_short_programs_writes_it_once_a_minute(box):  # noqa: F811
    saved = []
    box.d.store.save = lambda: saved.append(1)
    run = box.d._beating(lambda: None)
    for _ in range(50):
        run()
    assert len(saved) == 1
    box.clock.now += daemon.BEAT
    run()
    assert len(saved) == 2
    # a clock put back is no reason to go quiet
    box.clock.now -= dt.timedelta(days=1)
    run()
    assert len(saved) == 3
