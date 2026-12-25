"""The splitter approves one file at a time: each file's own digest is in its entry, and an
`approve_files` ask approves that file alone, while it is still the proposal the page held.

The series-wide `approve` ask stays readable, so one queued across a deploy still acts.
"""

from __future__ import annotations

import datetime as dt

from reefarr.split import daemon, state
from test_split_daemon import NOW, _until_idle, box  # noqa: F401


def _entry(d):
    return state.read(d.cfg.split_file)["series"][295]


def _approve_files(d, *file_ids, digests=None, sid=295):
    entry = _entry(d)
    by_id = {f["file_id"]: f for f in entry["files"]}
    for fid in file_ids:
        digest = (digests or {}).get(fid) or by_id[fid]["digest"]
        state.ask(state.asks_path(d.cfg.split_file), "approve_files", f"{sid}:{fid}:{digest}", NOW)
    d.step()
    return _entry(d)


def test_each_proposed_file_carries_its_own_digest(box):  # noqa: F811
    d, *_ = box
    _until_idle(d)
    files = _entry(d)["files"]
    assert [f["proposed"] for f in files] == [True, True]
    for f in files:
        assert f["digest"] == daemon.file_digest(d.proposals[295][f["file_id"]])
    assert files[0]["digest"] != files[1]["digest"]


def test_a_file_that_is_not_proposed_has_no_digest(box):  # noqa: F811
    d, *_ = box
    d.step()  # found, and one file measured: the other has nothing to propose yet
    files = _entry(d)["files"]
    assert [f["proposed"] for f in files].count(False) == 1
    assert all((f["digest"] is None) == (not f["proposed"]) for f in files)


def test_one_file_is_approved_and_the_other_left_proposed(box):  # noqa: F811
    d, *_ = box
    _until_idle(d)
    got = _approve_files(d, 116547)
    assert sorted(got["approved_files"]) == [116547]
    assert got["state"] == "approved" and got["approved"] == got["digest"]
    assert got["approved_at"] is not None
    other = next(f for f in got["files"] if f["file_id"] == 116548)
    assert other["proposed"] and not other["left_out"], "still proposed, for later"


def test_a_second_approval_keeps_the_first_and_the_series_its_place(box):  # noqa: F811
    d, _, _, clock, *_ = box
    _until_idle(d)
    first = _approve_files(d, 116547)
    clock.now = clock.now + dt.timedelta(hours=1)
    second = _approve_files(d, 116548)
    assert sorted(second["approved_files"]) == [116547, 116548]
    assert second["approved_at"] == first["approved_at"], "a later tick does not send it to the back"


def test_several_files_in_one_ask_batch_are_all_approved(box):  # noqa: F811
    d, *_ = box
    _until_idle(d)
    assert sorted(_approve_files(d, 116547, 116548)["approved_files"]) == [116547, 116548]


def test_a_file_whose_digest_moved_is_not_approved(box):  # noqa: F811
    d, *_ = box
    _until_idle(d)
    got = _approve_files(d, 116547, 116548, digests={116547: "b" * 64})
    assert sorted(got["approved_files"]) == [116548], "the other file in the same batch is not lost"
    assert state.read(d.cfg.split_file)["log"][0]["line"] != ""


def test_a_digest_of_another_file_is_not_this_files(box):  # noqa: F811
    d, *_ = box
    _until_idle(d)
    other = next(f for f in _entry(d)["files"] if f["file_id"] == 116548)["digest"]
    assert _approve_files(d, 116547, digests={116547: other})["approved_files"] == {}


def test_a_file_left_out_is_not_approved(box):  # noqa: F811
    d, raw, *_ = box
    raw["split"]["series"] = {76271: {"leave_out": [116548]}}
    _until_idle(d)
    state.ask(state.asks_path(d.cfg.split_file), "approve_files",
              f"295:116548:{daemon.file_digest(d.proposals[295][116548])}", NOW)
    d.step()
    assert _entry(d)["approved_files"] == {}


def test_an_ask_for_a_series_or_file_that_isnt_there_approves_nothing(box):  # noqa: F811
    d, *_ = box
    _until_idle(d)
    digest = "c" * 64
    for key in (f"999:116547:{digest}", f"295:424242:{digest}"):
        state.ask(state.asks_path(d.cfg.split_file), "approve_files", key, NOW)
    d.step()
    assert _entry(d)["approved_files"] == {} and _entry(d)["state"] == "to approve"


def test_an_approved_file_that_is_then_ignored_drops_out_of_the_approval(box):  # noqa: F811
    d, raw, *_ = box
    _until_idle(d)
    _approve_files(d, 116547, 116548)
    raw["split"]["series"] = {76271: {"leave_out": [116547]}}
    d.step()
    assert sorted(_entry(d)["approved_files"]) == [116548]


def test_the_series_wide_approval_still_acts(box):  # noqa: F811
    d, *_ = box
    _until_idle(d)
    state.ask(state.asks_path(d.cfg.split_file), "approve", f"295:{_entry(d)['digest']}", NOW)
    d.step()
    assert sorted(_entry(d)["approved_files"]) == [116547, 116548]


def _watch_approvals(d):
    """Every approved_files the splitter ever saves, in order: the next propose_all would drop a file
    that should not have been approved, so the end state alone can't tell a refused approval from
    one made and taken back."""
    seen = []
    real = d.store.series

    def series(sid, entry):
        seen.append(set(entry["approved_files"]))
        return real(sid, entry)

    d.store.series = series
    return seen


def test_a_file_whose_digest_moved_is_never_saved_as_approved(box):  # noqa: F811
    d, *_ = box
    _until_idle(d)
    seen = _watch_approvals(d)
    _approve_files(d, 116547, digests={116547: "b" * 64})
    assert not any(seen), "not for an instant"


def test_a_file_left_out_is_never_saved_as_approved(box):  # noqa: F811
    d, raw, *_ = box
    raw["split"]["series"] = {76271: {"leave_out": [116548]}}
    _until_idle(d)
    seen = _watch_approvals(d)
    state.ask(state.asks_path(d.cfg.split_file), "approve_files",
              f"295:116548:{daemon.file_digest(d.proposals[295][116548])}", NOW)
    d.step()
    assert not any(seen), "not for an instant"
