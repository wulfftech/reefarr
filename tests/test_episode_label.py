"""A label in front of an episode's name: "Chapter 1:", "Episode 3 -", "Part IV:".

CuriosityStream lists Destination Moon as "Chapter 1: A Matter Of Gravity" and
so on, and TVDB calls it "A Matter Of Gravity". The label kept every episode out
of the exact pass and under the fuzzy bar (0.79-0.81 against 0.82), so none of
the five matched by title. A label is a platform numbering its own list, and
nearly always redundant, so it comes off one side when the other doesn't carry
one (matcher.comparable). Both sides labelled is where it can be the only thing
telling two episodes apart, so then it stays.
"""

from __future__ import annotations

import pytest
from helpers import candidate, episode

from reefarr import matcher
from reefarr.matcher import cheap_match, comparable, fuzzy_match, strip_label, title_ratio


@pytest.mark.parametrize("title, bare", [
    ("Chapter 1: A Matter Of Gravity", "A Matter Of Gravity"),
    ("Episode 3 - The Pilot", "The Pilot"),
    ("Part IV: Return", "Return"),
    ("Part ii) The End", "The End"),
    ("Ep. 12 | Hats", "Hats"),
    ("EP12: Foo", "Foo"),
    ("#7: Moles", "Moles"),
    ("Episode Twelve: Foo", "Foo"),
    ("Chapter One — The Ice", "The Ice"),
    ("Lesson 4. Shapes", "Shapes"),
    ("No. 5: Foo", "Foo"),
])
def test_a_label_comes_off(title, bare):
    assert strip_label(title) == bare


@pytest.mark.parametrize("title", [
    "Part 2 of the Story",    # no punctuation after the number: words, not a label
    "Number Nine Dream",
    "Novi: Sad",              # "no" then a roman-looking "vi" inside one word
    "Nov 3: Foo",
    "Partisans 2: Return",
    "Seven: The Return",      # a number on its own is a name
    "Episode 3",              # the label is the whole title
    "Episode 3: TBA",         # and so it is when what's left is a placeholder
    "Chapter 1:",
    "Part: Foo",
    "The Pilot",
])
def test_a_title_without_a_label_is_left_alone(title):
    assert strip_label(title) is None


def test_it_comes_off_one_side_only():
    assert comparable("A Matter Of Gravity", "Chapter 1: A Matter Of Gravity") == \
        ("A Matter Of Gravity", "A Matter Of Gravity")
    assert comparable("Chapter 1: A Matter Of Gravity", "A Matter Of Gravity") == \
        ("A Matter Of Gravity", "A Matter Of Gravity")


def test_both_sides_labelled_keep_their_labels():
    """"Part 1: The Siege" and "Part 2: The Siege" are told apart by the label."""
    assert comparable("Part 1: The Siege", "Part 2: The Siege") == \
        ("Part 1: The Siege", "Part 2: The Siege")


DESTINATION_MOON = [
    "A Matter Of Gravity", "Water - The Big Question", "From Outpost To Colony",
    "Surviving....And Thriving?", "Mars Direct Or Moon First?",
]
LISTED = [candidate(source="curiositystream", ident=str(1655 + n), title=f"Chapter {n}: {t}")
          for n, t in enumerate(DESTINATION_MOON, start=1)]


@pytest.mark.parametrize("n, title", list(enumerate(DESTINATION_MOON, start=1)))
def test_destination_moon_matches_by_title_exactly(n, title):
    ep = episode(season=1, number=n, title=title, air=None)

    found = cheap_match(ep, LISTED)

    assert found == (LISTED[n - 1], "title-exact")
    assert title_ratio(ep.title, LISTED[n - 1].title) == 1.0


def test_an_episode_titled_with_a_label_matches_a_video_without_one():
    ep = episode(season=1, number=1, title="Chapter 1: A Matter Of Gravity", air=None)
    video = candidate(ident="v1", title="A Matter Of Gravity")

    assert cheap_match(ep, [video, candidate(ident="v2", title="Gravity Falls")]) == \
        (video, "title-exact")


def test_two_videos_that_differ_only_by_label_are_a_coin_toss_not_a_match():
    """Both come out as "the siege" against an unlabelled episode, so neither
    is exact; the exact pass has always refused two, and still does."""
    ep = episode(season=1, number=1, title="The Siege", air=None)
    listed = [candidate(ident="a", title="Part 1: The Siege"),
              candidate(ident="b", title="Part 2: The Siege")]

    assert cheap_match(ep, listed) is None


def test_labels_on_both_sides_pick_the_right_part():
    ep = episode(season=1, number=2, title="Part 2: The Siege", air=None)
    listed = [candidate(ident="a", title="Part 1: The Siege"),
              candidate(ident="b", title="Part 2: The Siege")]

    assert cheap_match(ep, listed) == (listed[1], "title-exact")


def test_the_fuzzy_pass_reads_titles_without_a_one_sided_label():
    """Close but not exact once the label is gone: past the bar now, under it
    before (the label alone cost about 0.15)."""
    ep = episode(season=1, number=4, title="Surviving and Thriving", air=None)
    video = candidate(ident="x", title="Chapter 4: Surviving....And Thriving?")

    found = fuzzy_match(ep, [video], 0.82)

    assert found is not None and found[0] is video
    assert matcher.difflib.SequenceMatcher(
        None, matcher.normalise(ep.title), matcher.normalise(video.title)).ratio() < 0.82


def test_the_fuzzy_pass_holds_the_episode_still_between_candidates():
    """seq1 changes only when a candidate's label means the episode's own label
    comes off; the next candidate is scored against the right one again."""
    ep = episode(season=1, number=1, title="Chapter 1: Gravity Wells", air=None)
    listed = [candidate(ident="a", title="Gravity Wells"),          # bare against bare
              candidate(ident="b", title="Chapter 9: Something Else")]

    assert fuzzy_match(ep, listed, 0.82)[0] is listed[0]
    assert fuzzy_match(ep, list(reversed(listed)), 0.82)[0] is listed[0]


def test_a_near_miss_is_scored_the_way_the_matcher_scored_it():
    """The row's "nearest listed title ... scored" is the number fuzzy_match
    held to the bar, so it is taken with the label off as well."""
    from reefarr import nearmiss

    ep = episode(season=1, number=3, title="From Outpost To Colony", air=None)
    video = candidate(ident="c", title="Chapter 3: From Outpost To Colony | Full Documentary")

    found = nearmiss.nearest([ep], [video])

    assert found[ep.id][0] is video
    assert found[ep.id][1] == pytest.approx(title_ratio(ep.title, video.title))
    assert found[ep.id][1] > matcher.difflib.SequenceMatcher(
        None, matcher.normalise(ep.title), matcher.normalise(video.title)).ratio()
