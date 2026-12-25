"""A reimport replaces only the file the operator saw on its target (reimport.py): one that arrived
since the check, before the job or while its copies were made, is left alone."""

from __future__ import annotations

import pytest

from reefarr.verify import state
from test_verify_reimport import ONE_WAY, _checked, _log, _reimport, _skipped, rbox  # noqa: F401
from test_verify_reimport_replaces import TAKEN


def _arrives(box, episode):  # noqa: F811
    """A file of nobody's in the job on the episode, as Sonarr imports one."""
    (box.root / "Seinfeld" / "New.mkv").write_text("3", encoding="utf-8")
    box.sonarr.info[1500] = {"path": str(box.root / "Seinfeld" / "New.mkv"), "size": 1}
    box.sonarr.on[episode] = 1500


@pytest.mark.parametrize("maps", [ONE_WAY, TAKEN])
def test_a_target_that_got_a_file_since_the_check_is_refused(rbox, maps):  # noqa: F811
    _checked(rbox, maps)
    _arrives(rbox, 3)
    _reimport(rbox, (903, 503))
    _skipped(rbox, "check")
    assert rbox.sonarr.on[3] == 1500 and "1x03" in _log(rbox)[0]


def test_a_target_that_lost_the_file_it_had_is_refused(rbox):  # noqa: F811
    _checked(rbox, TAKEN)
    del rbox.sonarr.on[3]
    _reimport(rbox, (903, 503))
    _skipped(rbox, "check")


def _during_the_preview(box, change):  # noqa: F811
    """`change` made on Sonarr's side after the job's check, as its copies are looked at."""
    asked = box.sonarr._get

    def get(path, **params):
        got = asked(path, **params)
        if path == "manualimport":
            change()
        return got
    box.sonarr._get = get


@pytest.mark.parametrize("maps", [ONE_WAY, TAKEN])
def test_a_target_that_gets_a_file_while_the_copies_are_made_is_left(rbox, maps):  # noqa: F811
    _checked(rbox, maps)
    _during_the_preview(rbox, lambda: _arrives(rbox, 3))
    _reimport(rbox, (903, 503))
    _skipped(rbox, "import")
    assert rbox.sonarr.on[3] == 1500


@pytest.mark.parametrize("file_id", [903, 905])
def test_a_file_of_the_job_put_on_one_more_episode_meanwhile_stops_it(rbox, file_id):  # noqa: F811
    # 903 is the file moved, 905 the one it replaces, which Sonarr would recycle whole
    _checked(rbox, TAKEN)
    _during_the_preview(rbox, lambda: rbox.sonarr.on.__setitem__(5, file_id))
    _reimport(rbox, (903, 503))
    _skipped(rbox, "import")


def test_a_change_that_is_not_the_jobs_does_not_stop_it(rbox):  # noqa: F811
    _checked(rbox, TAKEN)
    _during_the_preview(rbox, lambda: _arrives(rbox, 8))
    _reimport(rbox, (903, 503))
    assert len(rbox.sonarr.posted) == 1 and state.read(rbox.d.cfg.verify_file)["reimport"] is None
