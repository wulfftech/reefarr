"""What a reimport may replace (reimport.py's check).

Sonarr recycles the file a target episode has, whole, when the copy imports. The Loud House 5x37's
file is also 5x36's to 5x44's: a reimport onto 5x37 would have left the other eight with no file.
"""

from __future__ import annotations

import pytest

from reefarr.verify import state
from test_verify_reimport import ONE_WAY, SWAPPED, _checked, _log, _reimport, _skipped, rbox  # noqa: F401

# file 3 is on episode 4, and episode 3 has file 5, which is nobody's in the job
TAKEN = {1: 1, 2: 2, 3: 4, 5: 3, 6: 6, 7: 7, 8: 8}


def test_a_target_whose_file_is_on_another_episode_too_is_refused(rbox):  # noqa: F811
    _checked(rbox, TAKEN)
    rbox.sonarr.on[5] = 905
    before = dict(rbox.sonarr.on)

    _reimport(rbox, (903, 503))

    _skipped(rbox, "check")
    assert rbox.sonarr.on == before
    assert "1x05" in _log(rbox)[0], "the episode that would be left with no file is named"


def test_a_target_whose_file_is_its_own_alone_is_replaced(rbox):  # noqa: F811
    _checked(rbox, TAKEN)
    _reimport(rbox, (903, 503))
    assert len(rbox.sonarr.posted) == 1 and rbox.sonarr.on[3] >= 2000


def test_a_file_on_two_episodes_is_replaced_when_the_job_gives_both_a_file(rbox):  # noqa: F811
    # files 3 and 4 are on 5 and 6, and one file (905) is on 3 and 4: each is sent its own
    _checked(rbox, {1: 1, 2: 2, 3: 5, 4: 6, 5: 3, 7: 7, 8: 8})
    rbox.sonarr.on[4] = 905
    path = state.results_path(rbox.d.cfg.verify_file, 77)
    results = state.read_results(path)
    rows = results["seasons"][1]["episodes"]
    rows.append({**next(e for e in rows if e["ident"] == "1x03"), "episode_id": 504, "ident": "1x04"})
    state.write_results(path, results)

    _reimport(rbox, (903, 503), (904, 504))

    assert len(rbox.sonarr.posted) == 1
    assert rbox.sonarr.on[3] >= 2000 and rbox.sonarr.on[4] >= 2000


def test_a_replaced_file_the_job_itself_moves_is_not_refused(rbox):  # noqa: F811
    # file 4 is on 3 and 5 and goes to 4 and 5; file 3 takes 3. Nothing of file 4 is lost
    _checked(rbox, {1: 1, 2: 2, 3: 4, 4: 3, 6: 6, 7: 7, 8: 8})
    rbox.sonarr.on[5] = 904
    path = state.results_path(rbox.d.cfg.verify_file, 77)
    results = state.read_results(path)
    rows = results["seasons"][1]["episodes"]
    three = next(e for e in rows if e["ident"] == "1x03")
    rows.append({**three, "episode_id": 505, "ident": "1x05"})
    state.write_results(path, results)

    assert state.ask(state.asks_path(rbox.d.cfg.verify_file), "reimport",
                     state.reimport_key(77, [(903, 503), (904, [504, 505])]))
    rbox.d.step()

    assert len(rbox.sonarr.posted) == 1, _log(rbox)[0]


@pytest.mark.parametrize("held", ["", None, OSError("no answer")])
def test_a_file_is_replaced_only_into_a_recycle_bin(rbox, held):  # noqa: F811
    _checked(rbox, TAKEN)
    rbox.sonarr.bin = held
    _reimport(rbox, (903, 503))
    _skipped(rbox, "check")


@pytest.mark.parametrize("maps, pairs", [(ONE_WAY, [(903, 503)]), (SWAPPED, [(903, 503), (904, 504)])])
def test_a_job_that_replaces_no_file_but_its_own_needs_no_recycle_bin(rbox, maps, pairs):  # noqa: F811
    _checked(rbox, maps)
    rbox.sonarr.bin = ""
    _reimport(rbox, *pairs)
    assert len(rbox.sonarr.posted) == 1
