"""Where a file is cut, by the series' rule, from its measurement.

The real cases are measurements of real files (tests/fixtures/split_measure.json): the trial file, Arthur's interstitial, Ready Jet Go!'s one-frame
blacks, The Loud House's hard cut, and a Rugrats file whose encoder put a keyframe on nearly
every black frame. Each is held to what the design measured for its series.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from reefarr.config import SplitRule
from reefarr.split import measure, rules

FIXTURE = Path(__file__).parent / "fixtures" / "split_measure.json"


@pytest.fixture(scope="module")
def box():
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    # through the cache's own reader, as the process reads it
    path = Path(__file__).parent / "fixtures" / "split_measure.json"
    read = measure.read_cache(path)
    assert sorted(read) == sorted(int(k) for k in raw), "every fixture entry reads as a measurement"
    return read


ARTHUR = SplitRule(rule="two_cuts", at=757.2, gap_min=60, gap_max=150, stretch="first")
READY_JET_GO = SplitRule(rule="two_cuts", at=725.8, gap_min=60, gap_max=130, min_black=0.04,
                         needs_silence=False)
LOUD_HOUSE = SplitRule(rule="fixed", at=675)


# ── the real files ───────────────────────────────────────────────────────────


def test_the_trial_file_starts_piece_two_on_the_last_keyframe_in_its_black(box):
    """Cut on the first keyframe in the black (708.608), piece 2 opened on "Beaned" still
    fading out; on the last (710.009), on "Old Iron Man" fading in. The trial imported this."""
    got = rules.propose(107, box[107], 2, SplitRule(), 2)
    (cut,) = got.cuts
    assert got.proposed and (cut.start, cut.kind, cut.opens) == (710.009, "clean", 0.0)
    assert cut.black == [708.575, 710.176] and cut.end == pytest.approx(709.375, abs=0.001)
    assert got.pieces == [[0.0, cut.end], [710.009, 1418.417]]


def test_arthur_opens_on_the_end_of_its_interstitial(box):
    """Keyframes every 10.43 s: none in the black at 14:20, so piece 2 starts on the last one
    after the first story ends, 4.588 s from the end of "A Word From Us Kids"."""
    got = rules.propose(101, box[101], 2, ARTHUR, 2)
    (cut,) = got.cuts
    assert (cut.start, cut.kind, cut.opens) == (855.104, "stretch", 4.588)
    assert cut.stretch == [758.383, 859.692] and cut.end == pytest.approx(860.297, abs=0.001)
    assert cut.off == pytest.approx(0.057, abs=0.001)


def test_arthur_by_middle_is_not_proposed(box):
    """The nearest moment to the middle is the first story's end, with no keyframe within 2 s."""
    got = rules.propose(101, box[101], 2, SplitRule(), 2)
    assert got.reason == "no keyframe within 2 s of the black at 12:37"


def test_arthurs_stretch_on_the_second_episode_opens_with_story_one(box):
    got = rules.propose(101, box[101], 2, SplitRule(**{**ARTHUR.__dict__, "stretch": "second"}), 2)
    assert got.reason == "no keyframe within 2 s of the black at 12:37"
    # with a lead long enough, it opens with 6.4 s of the first story
    got = rules.propose(101, box[101], 2, SplitRule(**{**ARTHUR.__dict__, "stretch": "second"}), 10)
    assert (got.cuts[0].start, got.cuts[0].kind, got.cuts[0].opens) == (750.833, "lead", 6.424)


def test_arthurs_stretch_dropped_ends_piece_one_at_the_first_story(box):
    got = rules.propose(101, box[101], 2, SplitRule(**{**ARTHUR.__dict__, "stretch": "dropped"}), 2)
    (cut,) = got.cuts
    assert cut.end == pytest.approx(757.82, abs=0.001) and cut.start == 855.104
    assert got.pieces[0][1] < got.pieces[1][0]


def test_an_arthur_file_with_no_moment_near_twelve_thirty_seven(box):
    assert rules.propose(103, box[103], 2, ARTHUR, 2).reason == \
        "no moment within 8 s of 12:37"


def test_ready_jet_go_needs_one_frame_blacks_and_no_silence(box):
    assert rules.propose(105, box[105], 2, SplitRule(**{**READY_JET_GO.__dict__,
                                                             "min_black": 0.10,
                                                             "needs_silence": True}), 2).reason \
        == "no moment within 8 s of 12:06"
    got = rules.propose(105, box[105], 2, READY_JET_GO, 2)
    (cut,) = got.cuts
    assert (cut.start, cut.kind, cut.opens) == (814.772, "stretch", 1.085)
    assert cut.stretch[0] == pytest.approx(725.77, abs=0.01) and cut.stretch[1] == 815.857


def test_the_loud_house_is_cut_on_the_keyframe_at_its_hard_cut(box):
    got = rules.propose(108, box[108], 2, LOUD_HOUSE, 2)
    (cut,) = got.cuts
    assert (cut.end, cut.start, cut.kind) == (675.3, 675.3, "clean")


def test_a_loud_house_file_with_its_keyframe_early_opens_with_a_lead(box):
    got = rules.propose(110, box[110], 2, LOUD_HOUSE, 2)
    (cut,) = got.cuts
    assert (cut.end, cut.start, cut.kind, cut.opens) == (675.0, 674.382, "lead", 0.618)
    assert rules.propose(110, box[110], 2, LOUD_HOUSE, 0).reason == \
        "no keyframe within 0 s of 11:15"


def test_a_loud_house_file_with_no_keyframe_near_the_cut(box):
    assert rules.propose(109, box[109], 2, LOUD_HOUSE, 2).reason == \
        "no keyframe within 2 s of 11:15"


def test_rugrats_keyframes_on_every_black_frame_start_on_the_last(box):
    got = rules.propose(106, box[106], 2, SplitRule(), 2)
    (cut,) = got.cuts
    b = box[106]["boundaries"][0]
    inside = [k for k in b["keys"] if cut.black[0] - rules.KEY_SLACK <= k <= cut.black[1] + rules.KEY_SLACK]
    assert len(inside) >= 3 and cut.start == max(inside) and cut.kind == "clean"


# ── where a piece starts ─────────────────────────────────────────────────────


@pytest.mark.parametrize("keys, lead, got", [
    ([10.0, 14.98, 15.5, 16.04, 20.0], 2, (16.04, "clean", 0.0)),     # a frame after the black
    ([10.0, 14.96], 2, (14.96, "clean", 0.0)),                        # a frame before it
    ([10.0, 13.0], 2, (13.0, "lead", 2.0)),                           # a lead of exactly 2 s
    ([10.0, 12.99], 2, None),
    ([10.0, 14.9], 0, None),                                          # no lead allowed
    ([16.1, 20.0], 2, None),                                          # after the black: never
    ([], 2, None),
])
def test_where_a_piece_starts(keys, lead, got):
    assert rules.piece_start(keys, [15.0, 16.0], lead) == got


def test_a_stretch_lead_has_no_limit_but_its_floor():
    assert rules.piece_start([5.0, 40.0], [100.0, 101.0], 2, floor=30.0) == (40.0, "stretch", 60.0)
    assert rules.piece_start([5.0, 20.0], [100.0, 101.0], 2, floor=30.0) is None


def test_a_moment_needs_its_length_and_its_silence():
    b = {"black": [[10.0, 10.05], [20.0, 20.5], [30.0, 30.5]], "silence": [[20.4, 21.0]]}
    assert rules.moments(b) == [[20.0, 20.5]]
    assert rules.moments(b, needs_silence=False) == [[20.0, 20.5], [30.0, 30.5]]
    assert rules.moments(b, min_black=0.04, needs_silence=False) == [[10.0, 10.05], [20.0, 20.5],
                                                                    [30.0, 30.5]]
    # touching is not overlapping
    assert rules.moments({"black": [[20.0, 20.5]], "silence": [[20.5, 21.0]]}) == []


# ── a file of more than two episodes ─────────────────────────────────────────


def _three(keys_at):
    windows = measure.windows(3000.0, 3)
    return {"duration": 3000.0, "boundaries": [
        {**w, "black": [[w["expect"] + 10, w["expect"] + 11]], "silence": [[w["expect"] + 9, w["expect"] + 12]],
         "keys": [w["expect"] + keys_at]} for w in windows]}


def test_every_join_of_a_three_episode_file_is_cut():
    got = rules.propose(7, _three(10.5), 3, SplitRule(), 2)
    assert [c.start for c in got.cuts] == [1010.5, 2010.5]
    assert got.pieces == [[0.0, 1010.5], [1010.5, 2010.5], [2010.5, 3000.0]]


def test_a_join_that_fails_names_itself_in_a_file_of_three():
    m = _three(10.5)
    m["boundaries"][1]["keys"] = [2000.0]
    assert rules.propose(7, m, 3, SplitRule(), 2).reason == \
        "join 2: no keyframe within 2 s of the black at 33:30"


def test_a_three_episode_files_at_is_the_first_joins():
    m = _three(10.5)
    got = rules.propose(7, m, 3, SplitRule(rule="fixed", at=1010.0), 2)
    assert [c.start for c in got.cuts] == [1010.5, 2010.5]
    # without one it aims at k·D/n, 10.5 s before the keyframes, and none is before it
    assert rules.propose(7, m, 3, SplitRule(rule="fixed"), 2).reason ==         "join 1: no keyframe within 2 s of 16:40"


def test_a_measurement_for_another_number_of_episodes_is_not_used():
    assert rules.propose(7, _three(10.5), 2, SplitRule(), 2).reason == \
        "measured for a different number of episodes"


def test_a_measurement_error_is_the_reason():
    assert rules.propose(111, {"size": 1, "measured": "x", "error": "ffprobe can't read the file"},
                         2, SplitRule(), 2).reason == "ffprobe can't read the file"


# ── the digest an approval is bound to ──────────────────────────────────────


def test_the_digest_moves_with_any_change_to_what_would_be_done(box):
    a = [rules.propose(107, box[107], 2, SplitRule(), 2),
         rules.propose(110, box[110], 2, LOUD_HOUSE, 2)]
    same = [rules.propose(110, box[110], 2, LOUD_HOUSE, 2),
            rules.propose(107, box[107], 2, SplitRule(), 2)]
    assert rules.digest(a) == rules.digest(same) and len(rules.digest(a)) == 64
    # a file left out, a lead changed, a file not proposed: each is another proposal
    assert rules.digest(a[:1]) != rules.digest(a)
    assert rules.digest([a[0], rules.propose(110, box[110], 2, LOUD_HOUSE, 0)]) != rules.digest(a)
    moved = rules.propose(107, box[107], 2, SplitRule(), 2)
    moved.cuts[0].start = 708.608
    assert rules.digest([moved, a[1]]) != rules.digest(a)


@pytest.mark.parametrize("seconds, said", [(0, "0:00"), (757.2, "12:37"), (3723, "1:02:03"),
                                           (59.6, "1:00")])
def test_a_time_in_a_file_is_written_as_the_page_writes_it(seconds, said):
    assert rules.clock(seconds) == said


# ── two_cuts' search, and what can't be cut ──────────────────────────────────


def _one(blacks, keys):
    """A two-episode file of 1600 s with these blacks, each in a silence, and these keyframes."""
    (w,) = measure.windows(1600.0, 2)
    return {"duration": 1600.0, "boundaries": [{**w, "black": blacks, "keys": keys,
                                                "silence": [[b[0] - 0.1, b[1] + 0.1] for b in blacks]}]}


@pytest.mark.parametrize("first_at, said", [(795.0, None), (791.0, "no moment within 8 s of 13:20")])
def test_two_cuts_looks_for_its_first_moment_within_8_s(first_at, said):
    m = _one([[first_at, first_at + 1], [first_at + 100, first_at + 101]], [first_at + 100.5])
    got = rules.propose(1, m, 2, SplitRule(rule="two_cuts", at=800.0), 2)
    assert got.reason == said


def test_two_cuts_second_moment_is_the_first_inside_its_gap():
    # 30 s after the first is too soon, 110 s is the stretch's end, 140 s is later still
    m = _one([[700.0, 701.0], [731.0, 732.0], [811.0, 812.0], [841.0, 842.0]],
             [731.5, 811.5, 841.5])
    got = rules.propose(1, m, 2, SplitRule(rule="two_cuts", at=700.0), 2)
    assert got.cuts[0].start == 811.5 and got.cuts[0].stretch == [701.0, 811.0]


def test_two_cuts_with_nothing_inside_its_gap():
    m = _one([[700.0, 701.0], [871.0, 872.0]], [871.5])
    assert rules.propose(1, m, 2, SplitRule(rule="two_cuts", at=700.0), 2).reason == \
        "no second moment 60 to 150 s after 11:41"


def test_middle_takes_the_moment_nearest_the_middle():
    m = _one([[600.0, 601.0], [795.0, 796.0], [850.0, 851.0]], [600.5, 795.5, 850.5])
    assert rules.propose(1, m, 2, SplitRule(), 2).cuts[0].black == [795.0, 796.0]


def test_cuts_that_would_overlap_are_not_proposed():
    """Only a hand-edited cache can say it, but a second join before the first is no file."""
    windows = measure.windows(3000.0, 3)
    m = {"duration": 3000.0, "boundaries": [
        {**windows[0], "black": [[1150.0, 1151.0]], "silence": [[1149.0, 1152.0]], "keys": [1150.5]},
        {**windows[1], "black": [[1100.0, 1101.0]], "silence": [[1099.0, 1102.0]], "keys": [1100.5]}]}
    windows[1]["lo"] = 1000.0
    assert rules.propose(1, m, 3, SplitRule(), 2).reason == "its cuts overlap"


def test_a_file_not_proposed_is_no_part_of_the_digest(box):
    a = rules.propose(107, box[107], 2, SplitRule(), 2)
    left = rules.propose(109, box[109], 2, LOUD_HOUSE, 2)
    assert not left.proposed
    assert rules.digest([a, left]) == rules.digest([a])


def test_two_cuts_looks_for_a_later_join_a_share_of_the_file_on():
    windows = measure.windows(3000.0, 3)

    def join(w, at):
        blacks = [[at, at + 1], [at + 101, at + 102]]
        return {**w, "black": blacks, "silence": [[b[0] - 0.1, b[1] + 0.1] for b in blacks],
                "keys": [at + 101.5]}

    m = {"duration": 3000.0, "boundaries": [join(windows[0], 990.0), join(windows[1], 1990.0)]}
    got = rules.propose(1, m, 3, SplitRule(rule="two_cuts", at=990.0), 2)
    assert [c.start for c in got.cuts] == [1091.5, 2091.5]
