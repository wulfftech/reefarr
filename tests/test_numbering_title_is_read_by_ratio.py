"""A title is said to name an episode by how it reads, not by which letters it has.

The matcher's cheap upper bounds (real_quick_ratio, quick_ratio) only ever rule
a title out: quick_ratio counts letters, so an anagram scores 1.0 on it. What
decides is ratio(), the same bar title_ratio holds a title to everywhere else.
"""

from __future__ import annotations

import difflib

from helpers import candidate, episode
from test_numbering_names_another_episode import SHOW

from reefarr import matcher

WANTED = "Cat Flap Mystery"
ANAGRAM = "Mystery Flap Cat"


def _episodes(*others):
    ep = episode(season=1, number=1, title=WANTED, air="2010-01-01", ident=101)
    rest = [episode(season=1, number=n + 2, title=t, air="2010-01-01", has_file=True, ident=102 + n)
            for n, t in enumerate(others)]
    return ep, [ep, *rest]


def _claimant(title):
    return candidate(source="youtube", ident="a", title=f'{SHOW} "{title}" (S1 E1)', duration=600)


def test_an_anagram_of_the_numbered_episodes_title_does_not_name_it():
    """Same letters, another order, and the exact title of another episode: the
    number is not believed, because what the video is called is that other one."""
    seq = difflib.SequenceMatcher(None, WANTED.lower(), ANAGRAM.lower())
    assert seq.quick_ratio() == 1.0 and seq.ratio() < 0.82, "precondition: only ratio() tells them apart"
    ep, episodes = _episodes(ANAGRAM)
    cand = _claimant(ANAGRAM)

    assert matcher.numbering_match(ep, [cand], SHOW, listing=[cand], episodes=episodes) is None


def test_the_numbered_episodes_own_title_still_names_it():
    ep, episodes = _episodes("Something Else Entirely", ANAGRAM)
    cand = _claimant(WANTED)

    hit = matcher.numbering_match(ep, [cand], SHOW, listing=[cand], episodes=episodes)

    assert hit is not None and hit[0] is cand
