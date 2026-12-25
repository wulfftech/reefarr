"""refuse_date_ties: two parts of one story, uploaded the same day, are two videos. Their titles
differ by one character, which read as one video listed twice, and the first took the episode."""

from __future__ import annotations

import pytest

from reefarr import matcher

from helpers import candidate, episode

DAY = "2022-05-15"


def _tie(*titles):
    return [candidate(ident=f"v{n}", title=t, air=DAY, duration=1500) for n, t in enumerate(titles)]


@pytest.mark.parametrize("one, two", [
    ("The Siege of Riverbank, Part 1", "The Siege of Riverbank, Part 2"),
    ("The Siege of Riverbank, Part One", "The Siege of Riverbank, Part Two"),
    ("The Siege of Riverbank, Part I", "The Siege of Riverbank, Part II"),
    ("The Siege of Riverbank, Part II", "The Siege of Riverbank, Part III"),
    ("The Siege of Riverbank", "The Siege of Riverbank 2"),
    ("The Siege of Riverbank S3E4", "The Siege of Riverbank S3E5"),
])
def test_titles_whose_numbers_differ_are_two_videos(one, two):
    assert matcher.title_ratio(one, two) >= 0.9, "alike enough to have read as one"
    assert not matcher.one_video_twice(_tie(one, two))
    ep = episode(title="The Siege of Riverbank, Part 2", air=DAY)
    assert matcher.date_match(ep, _tie(one, two), refuse_ties=True) is None


@pytest.mark.parametrize("one, two", [
    ("The Siege, Part 1", "The Siege: Part 1"),
    ("The Siege of Riverbank 01", "The Siege of Riverbank 1"),
    ("What I Did at Riverbank", "What I did at Riverbank"),
    ("The Siege of Riverbank", "The Siege of Riverbanks"),
])
def test_the_same_numbers_or_none_are_still_one_video_twice(one, two):
    assert matcher.one_video_twice(_tie(one, two))
    assert matcher.date_match(episode(title=one, air=DAY), _tie(one, two), refuse_ties=True)[0].id == "v0"
