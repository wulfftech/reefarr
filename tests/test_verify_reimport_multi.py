"""Reimport of a file on more than one episode, as a whole (reimport.py).

A two-story file (The Loud House season 6 has 26 files for 49 episodes) is one file on two episodes
whose stories are two other episodes' stories, in order. It goes onto the episodes it is, as one
copy named for them and one ManualImport with every target in its `episodeIds`. Sonarr is faked as
test_verify_reimport has it, taught that one file may be on several episodes.

The fixture: file 3 (it holds episode 3's pictures) is on episodes 5 and 6 in Sonarr, and file 4 is
on episode 4. Episode 6 has no row from the real check, so it is added to the results by hand, as
the results of a two-story file would have it: 1x05 looks like 1x03 and 1x06 like 1x04.
"""

from __future__ import annotations

import copy
import re

import pytest

from reefarr.verify import reimport, state
from reefarr.verify import verdict as v
from test_verify_daemon import NOW  # noqa: F401
from test_verify_reimport import (STAGING, _checked, _idents, _left, _log, _reimport, _row,  # noqa: F401
                                  _skipped, rbox)

TWO_STORY = {1: 1, 2: 2, 3: 5, 4: 4, 7: 7, 8: 8}


def _results(box, edit=None):
    path = state.results_path(box.d.cfg.verify_file, 77)
    got = state.read_results(path)
    season = got["seasons"][1]
    first = next(e for e in season["episodes"] if e["ident"] == "1x05")
    second = copy.deepcopy(first)
    second.update(episode_id=506, ident="1x06", title="The 6", other="1x04", other_id=504,
                  other_title="The 4")
    season["episodes"].insert(0, second)  # the later episode first: the reimport sorts them
    if edit:
        edit(season)
    state.write_results(path, got)


def _two_story(box):
    _checked(box, TWO_STORY)
    box.sonarr.on[6] = 903
    _results(box)
    first = _row(box, "1x05")
    assert (first["verdict"], first["other_id"], first["file_id"]) == (v.LOOKS_LIKE, 503, 903)


def _new_file(box, *numbers):
    """The one file Sonarr has on every episode of `numbers`, or None where they are on different ones."""
    got = {box.sonarr.on.get(n) for n in numbers}
    return got.pop() if len(got) == 1 else None


# ── a two-story file goes onto both of its targets ───────────────────────────


def test_a_two_story_file_is_imported_onto_both_targets_at_once_as_a_multi_episode_file(rbox):
    _two_story(rbox)
    _reimport(rbox, (903, [503, 504]))
    (posted,) = rbox.sonarr.posted
    (item,) = posted["files"]
    assert item["episodeIds"] == [503, 504] and item["seriesId"] == 77
    assert item["releaseType"] == "multiEpisode"
    assert item["quality"] and item["releaseGroup"] == "GRP"
    assert posted["importMode"] == "move"


def test_the_copy_is_named_for_the_consecutive_targets_as_a_range_and_sonarr_reads_it_back(rbox):
    _two_story(rbox)
    _reimport(rbox, (903, [503, 504]))
    (item,) = rbox.sonarr.posted[0]["files"]
    assert re.fullmatch(rf"{STAGING}/\.reimport/77-\d+/Seinfeld - S01E03-E04 - The 3 \+ The 4\.mkv",
                        item["path"]), item["path"]
    assert _log(rbox)[0] == "Seinfeld: reimported 1x05+1x06 as 1x03+1x04"


def test_a_scene_names_episode_range_is_replaced_by_the_targets(rbox):
    _two_story(rbox)
    rbox.sonarr.scene[903] = "Seinfeld.S01E05-E06.720p.HDTV.x264-GRP"
    _reimport(rbox, (903, [503, 504]))
    (item,) = rbox.sonarr.posted[0]["files"]
    assert item["path"].endswith("/Seinfeld.S01E03-E04.720p.HDTV.x264-GRP.mkv")


def test_targets_that_are_not_next_to_each_other_are_named_with_each_episode_tag(rbox):
    _two_story(rbox)
    _reimport(rbox, (903, [503, 507]))
    (item,) = rbox.sonarr.posted[0]["files"]
    assert item["path"].endswith("/Seinfeld - S01E03E07 - The 3 + The 7.mkv")


def test_both_targets_have_the_copy_and_the_original_is_released_once(rbox):
    _two_story(rbox)
    _reimport(rbox, (903, [503, 504]))
    new = _new_file(rbox, 3, 4)
    assert new is not None and new >= 2000, "one new file on both targets"
    assert rbox.sonarr.info[new]["size"] == 1 + 3 + 3
    assert rbox.sonarr.deleted == [903], "the original once, though it is on two episodes"
    assert 5 not in rbox.sonarr.on and 6 not in rbox.sonarr.on
    assert rbox.sonarr.calls == ["preview", "import", "delete"]
    assert _left(rbox) == []


def test_nothing_is_left_of_the_files_episodes_or_of_the_files_it_replaced(rbox):
    _two_story(rbox)
    _reimport(rbox, (903, [503, 504]))
    assert not {"1x03", "1x04", "1x05", "1x06"} & set(_idents(rbox))
    assert state.read(rbox.d.cfg.verify_file)["reimport"] is None


def test_a_segment_that_stays_where_it_is_keeps_its_episode_and_only_the_other_is_released(rbox):
    _two_story(rbox)
    # 1x05's story is 1x03's; 1x06's story is its own: targets 3 and 6
    _reimport(rbox, (903, [503, 506]))
    (item,) = rbox.sonarr.posted[0]["files"]
    assert item["episodeIds"] == [503, 506]
    new = _new_file(rbox, 3, 6)
    assert new is not None and new >= 2000
    # the original is still on 1x05, which is no target: it goes, and 1x06 is the copy's now
    assert rbox.sonarr.deleted == [903] and 5 not in rbox.sonarr.on
    assert rbox.sonarr.on[6] == new


def test_an_original_left_on_an_episode_another_file_of_the_job_takes_is_not_deleted_with_it(rbox):
    # file 3 on 5+6 goes to 3 and 7; file 7 on 7 goes to 5 (an episode of the first file)
    _checked(rbox, TWO_STORY)
    rbox.sonarr.on[6] = 903

    def edit(season):
        row = next(e for e in season["episodes"] if e["ident"] == "1x07")
        row.update(verdict=v.LOOKS_LIKE, other="1x05", other_id=505)
    _results(rbox, edit)
    _reimport(rbox, (903, [503, 507]), (907, [505]))
    (posted,) = rbox.sonarr.posted
    assert {tuple(f["episodeIds"]) for f in posted["files"]} == {(503, 507), (505,)}
    assert len(rbox.sonarr.at_import) == 2, "both copies held before either was imported"
    # the first file's original is still on 1x06 only, which no copy takes: it goes. 1x07's
    # original was replaced by a copy, and is no target's to delete
    assert rbox.sonarr.deleted == [903]
    assert rbox.sonarr.info[rbox.sonarr.on[5]]["size"] == 1 + 7 + 7
    assert _new_file(rbox, 3, 7) and rbox.sonarr.info[rbox.sonarr.on[3]]["size"] == 1 + 3 + 3
    assert 6 not in rbox.sonarr.on


# ── a job that changes nothing ───────────────────────────────────────────────


def test_a_file_that_is_on_other_episodes_in_sonarr_than_the_check_saw_is_refused(rbox):
    _two_story(rbox)
    del rbox.sonarr.on[6]
    _reimport(rbox, (903, [503, 504]))
    _skipped(rbox, "check")
    rbox.sonarr.on[6], rbox.sonarr.on[7] = 903, 903
    _reimport(rbox, (903, [503, 504]))
    _skipped(rbox, "check")


def test_a_target_for_only_some_of_the_episodes_is_refused(rbox):
    _two_story(rbox)
    _reimport(rbox, (903, [503]))
    _skipped(rbox, "check")


def test_more_targets_than_the_file_has_episodes_is_refused(rbox):
    _two_story(rbox)
    _reimport(rbox, (903, [503, 504, 507]))
    _skipped(rbox, "check")


def test_the_episodes_the_file_is_on_already_are_refused_as_a_target(rbox):
    _two_story(rbox)
    _reimport(rbox, (903, [505, 506]))
    _skipped(rbox, "check")


def test_targets_in_more_than_one_season_are_refused(rbox):
    _two_story(rbox)
    rbox.sonarr.specials = True
    _reimport(rbox, (903, [600, 503]))
    _skipped(rbox, "check")


def test_targets_that_would_name_the_file_for_its_episodes_out_of_order_are_refused(rbox):
    _two_story(rbox)
    _reimport(rbox, (903, [504, 503]))
    _skipped(rbox, "check")


def test_an_episode_two_files_of_one_job_would_both_take_is_refused_by_the_job_itself(rbox):
    _checked(rbox, TWO_STORY)
    rbox.sonarr.on[6] = 903

    def edit(season):
        row = next(e for e in season["episodes"] if e["ident"] == "1x07")
        row.update(verdict=v.LOOKS_LIKE, other="1x04", other_id=504)
    _results(rbox, edit)
    # the ask parser refuses this job; the job refuses it too, were one to be handed to it
    rbox.d.reimporter.run(rbox.sonarr, 77, [(903, [503, 504]), (907, [504])])
    _skipped(rbox, "check")


def test_a_target_not_in_the_series_is_refused(rbox):
    _two_story(rbox)
    _reimport(rbox, (903, [503, 777]))
    _skipped(rbox, "check")


def test_a_two_story_file_with_no_row_that_looks_like_another_is_refused(rbox):
    _two_story(rbox)
    path = state.results_path(rbox.d.cfg.verify_file, 77)
    got = state.read_results(path)
    for e in got["seasons"][1]["episodes"]:
        if e["file_id"] == 903:
            e.update(verdict=v.MATCHES, other=None, other_id=None)
    state.write_results(path, got)
    _reimport(rbox, (903, [503, 504]))
    _skipped(rbox, "check")


def test_a_preview_that_reads_the_copy_as_only_one_of_the_two_targets_is_refused(rbox):
    _two_story(rbox)
    rbox.sonarr.preview_reads["Seinfeld - S01E03-E04 - The 3 + The 4.mkv"] = [503]
    _reimport(rbox, (903, [503, 504]))
    _skipped(rbox, "preview")


def test_a_preview_that_reads_both_targets_in_either_order_goes_on(rbox):
    _two_story(rbox)
    rbox.sonarr.preview_reads["Seinfeld - S01E03-E04 - The 3 + The 4.mkv"] = [504, 503]
    _reimport(rbox, (903, [503, 504]))
    assert len(rbox.sonarr.posted) == 1


def test_a_name_sonarr_reads_as_one_episode_of_the_two_is_refused_and_the_copy_cleared(rbox):
    _two_story(rbox)
    rbox.sonarr.read_as["Seinfeld - S01E03-E04 - The 3 + The 4.mkv"] = {
        "series": {"id": 77}, "episodes": [{"id": 503}]}
    _reimport(rbox, (903, [503, 504]))
    _skipped(rbox, "name")


# ── a job that stops ─────────────────────────────────────────────────────────


def test_a_copy_that_only_one_target_took_stops_the_job_at_the_confirm_and_deletes_nothing(rbox):
    _two_story(rbox)
    rbox.sonarr.after_import = lambda s: s.on.__setitem__(4, 904)
    _reimport(rbox, (903, [503, 504]))
    block = state.read(rbox.d.cfg.verify_file)["reimport"]
    assert (block["state"], block["step"]) == ("stopped", "confirm")
    assert rbox.sonarr.deleted == []
    assert _row(rbox, "1x05")["verdict"] == v.LOOKS_LIKE
    assert [m["to"] for m in block["moves"]] == ["1x03+1x04"]
    assert any("1x03" in line for line in block["report"])


def test_targets_that_ended_on_different_files_stop_the_job_at_the_confirm(rbox):
    _two_story(rbox)

    def split_up(s):
        s.info[4242] = {"path": "/x/y.mkv", "size": 1 + 3 + 3}
        s.on[4] = 4242
    rbox.sonarr.after_import = split_up
    _reimport(rbox, (903, [503, 504]))
    block = state.read(rbox.d.cfg.verify_file)["reimport"]
    assert (block["state"], block["step"]) == ("stopped", "confirm")
    assert rbox.sonarr.deleted == []


def test_a_file_of_another_size_on_the_targets_stops_the_job_at_the_confirm(rbox):
    _two_story(rbox)
    rbox.sonarr.after_import = lambda s: s.info[s.on[3]].update(size=999)
    _reimport(rbox, (903, [503, 504]))
    block = state.read(rbox.d.cfg.verify_file)["reimport"]
    assert (block["state"], block["step"]) == ("stopped", "confirm")
    assert rbox.sonarr.deleted == []


# ── the name ─────────────────────────────────────────────────────────────────


def test_the_copy_name_for_several_targets():
    assert reimport.episode_tag(6, [3]) == "S06E03"
    assert reimport.episode_tag(6, [11, 12]) == "S06E11-E12"
    assert reimport.episode_tag(6, [11, 12, 13]) == "S06E11-E13"
    assert reimport.episode_tag(6, [11, 13]) == "S06E11E13"
    assert reimport.copy_name("Show.S06E14-E15.1080p.WEB-DL", "Show", 6, [11, 12], ["A", "B"]) \
        == "Show.S06E11-E12.1080p.WEB-DL"
    assert reimport.copy_name("Show.S06E14E15.1080p", "Show", 6, [11, 13], ["A", "B"]) \
        == "Show.S06E11E13.1080p"
    assert reimport.copy_name(None, "Show", 6, [11, 12], ["A: x", "B?"]) == "Show - S06E11-E12 - A x + B"
    # one episode, as a number and a title, is as it was
    assert reimport.copy_name(None, "Show", 1, 3, "A: B?") == "Show - S01E03 - A B"


# ── a job in the state file ──────────────────────────────────────────────────


@pytest.mark.parametrize("wrong", ["1x05+", "1x05 + 1x06", "5x1", "1x05+1x06+" , "", None, 5, ["1x05"],
                                   "1x05+1x06\n"])
def test_a_move_of_a_reimport_block_whose_episodes_are_not_idents_is_not_read(tmp_path, wrong):
    path = tmp_path / ".verify.json"
    store = state.Store(path, clock=lambda: NOW)
    store.reimport(series_id=77, title="Seinfeld", state="stopped", step="import", said="",
                   started=NOW.isoformat(), report=[],
                   moves=[{"file_id": 903, "from": "1x05+1x06", "to": "1x03+1x04"},
                          {"file_id": 904, "from": wrong, "to": "1x03"}])
    assert state.read(path)["reimport"]["moves"] == [
        {"file_id": 903, "from": "1x05+1x06", "to": "1x03+1x04"}]
