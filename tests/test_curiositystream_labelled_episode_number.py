"""CuriosityStream's displayed episode number: the one labelled as the episode's.

`episode_number_display` was read as its first number, so "Season 2 Episode 3" was
episode 2, a number the publisher never gave it, claimed outright with the entry's
season. The real collections say "Episode 1"; this keeps that, and every display that
labels nothing, as they were.
"""

from __future__ import annotations

import pytest

from reefarr.sources.curiositystream import CuriositystreamSource


def _number(display):
    src = CuriositystreamSource(series="2", season=2)
    src._get = lambda: {"title": "Curious", "media": [
        {"id": 101, "title": "One", "duration": 1500, "episode_number_display": display,
         "collection_order": 6}]}
    [cand] = src.enumerate(40)
    return cand.numbering


@pytest.mark.parametrize("display, number", [
    ("Season 2 Episode 3", 3),
    ("Season 2, Ep. 3", 3),
    ("S2 Ep 3", 3),
    ("2026 Episode 14", 14),
    ("Part 2 - Episode 5", 5),
])
def test_the_number_labelled_as_the_episodes_wins(display, number):
    assert _number(display) == (2, number)


@pytest.mark.parametrize("display, number", [
    ("Episode 1", 1),
    ("Ep. 12", 12),
    ("ep12", 12),
    ("12", 12),
    ("Part 2 of 3", 2),
])
def test_a_display_that_labels_nothing_or_only_the_episode_reads_as_it_did(display, number):
    assert _number(display) == (2, number)


@pytest.mark.parametrize("display", ["Season 2 Deep 4", "Season 2 Epic 4"])
def test_a_word_that_only_holds_ep_labels_nothing(display):
    """"Deep 4" is not "Ep 4": the label has to stand as a word of its own."""
    assert _number(display) == (2, 2)


def test_a_display_with_no_number_falls_back_to_the_position():
    assert _number("The Finale") == (2, 7)
