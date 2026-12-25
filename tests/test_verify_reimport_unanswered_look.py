"""A reimport's import goes on in Sonarr whether or not a look at it is answered (reimport.py)."""

from __future__ import annotations

import datetime as dt

import pytest

from reefarr.verify import reimport, state
from test_verify_reimport import ONE_WAY, _checked, _left, _reimport, rbox  # noqa: F401


def _silent(box, times, takes=0):  # noqa: F811
    """Sonarr not answering the first `times` looks at the command, each taking `takes` seconds."""
    real, looks = box.sonarr.wait_for_command, []

    def look(command_id, timeout, **kw):
        looks.append(timeout)
        if len(looks) <= times:
            box.clock.now += dt.timedelta(seconds=takes)
            raise ConnectionError("Sonarr went away")
        return real(command_id, timeout, **kw)
    box.sonarr.wait_for_command = look
    return looks


def test_a_look_that_got_no_answer_does_not_stop_the_job(rbox):  # noqa: F811
    _checked(rbox, ONE_WAY)
    looks = _silent(rbox, 3)
    slept = len(rbox.slept)
    _reimport(rbox, (903, 503))
    assert len(looks) == 4 and rbox.slept[slept:] == [reimport.POLL] * 3
    assert state.read(rbox.d.cfg.verify_file)["reimport"] is None
    assert rbox.sonarr.deleted == [903] and _left(rbox) == []


@pytest.mark.parametrize("takes", [0, 60])
def test_a_sonarr_that_never_answers_stops_it_after_the_imports_half_hour(rbox, takes):  # noqa: F811
    _checked(rbox, ONE_WAY)
    looks = _silent(rbox, 10 ** 6, takes)
    _reimport(rbox, (903, 503))
    block = state.read(rbox.d.cfg.verify_file)["reimport"]
    assert (block["state"], block["step"]) == ("stopped", "import")
    assert len(looks) == reimport.IMPORT_TIMEOUT / (takes or reimport.POLL)
    assert looks == sorted(looks, reverse=True) and looks[-1] == (takes or reimport.POLL)
    assert [p.suffix for p in _left(rbox)].count(".mkv") == 1, "the copy is kept"


def test_a_command_sonarr_gave_no_id_for_is_not_looked_at(rbox):  # noqa: F811
    _checked(rbox, ONE_WAY)
    looks = _silent(rbox, 0)
    rbox.sonarr._post = lambda path, payload: {}
    _reimport(rbox, (903, 503))
    assert looks == [] and state.read(rbox.d.cfg.verify_file)["reimport"]["step"] == "import"
