"""A removal Bazarr was asked for and never answered: Bazarr deletes the file before it answers, and
its blacklist call waits for a search, so no answer is not "not removed"."""

from __future__ import annotations

import pytest

from reefarr import bazarr
from reefarr.verify import state
from test_bazarr import EP, SERIES, FakeSession, _bz
from test_verify_reimport import _log, rbox  # noqa: F401
from test_verify_unsub import _queue, _setup, _unsub

NAME = "01x05-06 - D.W. All Wet.en.srt"


class Silent(FakeSession):
    """Bazarr taking a call of one method and giving no answer to it."""

    def __init__(self, method, **kw):
        super().__init__(**kw)
        self.method = method

    def request(self, method, url, *args, **kw):
        got = super().request(method, url, *args, **kw)
        if method == self.method:
            raise TimeoutError("read timed out")
        return got


@pytest.mark.parametrize("method, history", [("POST", None), ("DELETE", [])])
def test_a_change_with_no_answer_is_not_known(method, history):
    s = Silent(method, history=history)
    with pytest.raises(bazarr.BazarrUnknown):
        _bz(s).remove(SERIES, [EP], NAME)
    assert len(s.changes()) == 1


def test_a_read_with_no_answer_is_a_removal_not_made():
    s = Silent("GET")
    with pytest.raises(bazarr.BazarrError) as got:
        _bz(s).remove(SERIES, [EP], NAME)
    assert not isinstance(got.value, bazarr.BazarrUnknown) and s.changes() == []


class Unanswered:
    calls = 0

    def remove(self, series_id, episode_ids, name):
        self.calls += 1
        raise bazarr.BazarrUnknown("Bazarr didn't answer (ReadTimeout)")


def test_the_season_is_checked_again_and_the_file_is_not_removed_twice(rbox):  # noqa: F811
    box = _setup(rbox, bz=Unanswered())
    _unsub(box)
    assert _queue(box) == [(77, 1)]
    assert not any("not removed" in line for line in _log(box))
    assert any("ReadTimeout" in line for line in _log(box))
    box.d.store.data["queue"] = []
    assert state.ask(state.asks_path(box.d.cfg.verify_file), "unsub", "77:903")
    box.d.step()
    assert box.bazarr.calls == 1
