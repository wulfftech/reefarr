"""A video labelled for several episodes is none of them by its number. Bondi Vet's channel has "Bondi
Vet Season 6 Episode 13-15", two hours long, which read as S06E13 and took it."""

from __future__ import annotations

import datetime as dt

import pytest
from helpers import candidate, episode

from reefarr import matcher, numbering


@pytest.mark.parametrize("title", [
    # as a channel that puts up two at a time has them
    "Backyard Science  S1E3-4   Make An Oil Sleeve Double FULL EPISODE | ZeeKay Education",
    "Backyard Science  S2E49-50 What are Dust Mites? Double FULL EPISODE | ZeeKay Education",
    "Backyard Science S2E9-10 Make your own Marshmallow Double FULL EPISODE | ZeeKay Education",
    "Bondi Vet Season 6 Episodes 13-15",
    "Bondi Vet Season 6 Episode 13-15 | Full Episodes",
    "Bondi Vet Season 6 Eps 13-15",
    "Bondi Vet Season 6 Eps 13 - 15",
    "Bondi Vet S6 E13-E15",
    "Bondi Vet S06E13-14",
    "Bondi Vet S06E13E14",
    "Bondi Vet S06E13\u201315",
    "Bondi Vet 6x13-15",
    "Bondi Vet 6x13-6x15",
    "Bondi Vet Season 6 Ep 13 & 15",
    "Bondi Vet Season 6 Ep 13, 14 and 15",
    "Bondi Vet Season 6 Episode 13 and 14",
    "Bondi Vet S6E13 + S6E15",
    "Bondi Vet S6E13, E14",
    "Bondi Vet S6E15 & E13",
    "Bondi Vet S6E13 & S7E1",
    "Bondi Vet Season 6 Episode 13 to 15",
    "Bondi Vet Season 6 Episode 13 to Season 6 Episode 15",
    "Bondi Vet Season 6 Episode 13 - Episode 15",
    "MasterChef Canada Season 1 | Episode 13 - 15 | Full Episode Compilation",
    "Moomin 90s | Season 1, Episode 13 - 15 | TRIPLE FULL EPISODES",
    "Show Season 3 Episode 10-12 FINAL",
    "Show S1E1/E2",
    "Show S1E3-4 Make An Oil Sleeve",
    "Maggie and the Ferocious Beast S01E01-02-03",
    "Show S01E01-02-03 Three Stories",
    "Show S1 E1-E40 Full Season",
    "Show S1E1 - E50",
    "Show S1E5-E50",
    "Show Season 1 Episode 1-52",
    "Show S6E13-15 (6x13)",                     # nor by another spelling further on
])
def test_a_range_or_a_list_states_no_number(title):
    assert numbering.parse(title) is None
    assert numbering.strip(title) == title


@pytest.mark.parametrize("title, said", [
    ("Show S2E3 - 101 Dalmatians", (2, 3)),
    ("Show S2E3-101 Dalmatians", (2, 3)),       # past the longest range
    ("Show S1E1-101 Dalmatians", (1, 1)),
    ("Show S1E5-12 Angry Men", (1, 5)),
    ("Show S1E3-24 Hours in A&E", (1, 3)),
    ("Show S01E04-5.1", (1, 4)),
    ("Show S1E1-2024", (1, 1)),
    ("Show S2026E1 - Episode 490", (2026, 1)),  # a season that is a year numbers on
    ("Show S3E1 - Episode 53", (3, 1)),         # and so does one that isn't the first
    ("Show S01E01-02-2024", (1, 1)),
    ("dti series season 1 episode 3/10", (1, 3)),
    ("Show Season 1 Episode 2/3", (1, 2)),
    ("Show S1E12 / 24", (1, 12)),
    ("Show S1E3, 2024 | FULL EPISODE", (1, 3)),
    ("Show S1E3/2024", (1, 3)),
    ("Show S01E03, 12/03/2024", (1, 3)),
    ("Show S01E03, 4.5 stars", (1, 3)),
    ("Show S01E03, 2024-03-12", (1, 3)),
    ("Show S01E03 / 103", (1, 3)),
    ("Show S1E3 to 5 Little Ducks", (1, 3)),
    ("Show S1E3 & 5 Little Ducks", (1, 3)),
    ("Show S1E3, 2 Fast", (1, 3)),
    ("Show S1E7 - 24", (1, 7)),                 # "24" can be its title
    ("Show S1E10-2 Fast", (1, 10)),             # a range goes up
    ("Show S2026E23 - Episode 512", (2026, 23)),
    ("Show S2026E23-12-2026", (2026, 23)),
    ("Show S1E1 - S01E01", (1, 1)),             # the one number twice
    ("Show S1E5 / Episode 5", (1, 5)),
    ("Show S1E3 - 640x480", (1, 3)),
    ("Show S1E3 to the Moon", (1, 3)),
    ("Get Squiggling | Series 2, Episode 10 | FULL EPISODE", (2, 10)),
    ("Adiboo Mission Earth S1 EP46 FULL EPISODE", (1, 46)),
])
def test_one_episodes_label_still_states_it(title, said):
    assert numbering.parse(title) == said


def test_a_title_says_whether_its_label_is_for_several():
    assert numbering.several("Show S1E3-4 Double") and numbering.several("Show 1x03-1x04")
    for title in ("Show S1E3", "Show", "", None, "Show S0E1-2"):
        assert not numbering.several(title)


def test_a_double_is_no_word_on_whose_numbers_the_channel_has():
    """A placeholder's number is another show's where two titled episodes' numbers are taken by one
    show and videos without a number are named for them. A double's label isn't no number."""
    sleeve, face = "How to Make a Sleeve That Holds Oil", "What Makes the Most Perfect Face"
    eps = [episode(season=1, number=n, title=t, ident=n) for n, t in
           [(3, sleeve), (5, face), (9, "Episode 9")]]
    singles = ["Backyard Science S1E3 Making a Lamp", "Backyard Science S1E5 Flying a Kite",
               "Backyard Science S1E9 Growing a Bean"]

    def nine(*others):
        listing = [candidate(ident=str(k), title=t) for k, t in enumerate((*singles, *others))]
        got = matcher.numbering_match(eps[2], listing, "Backyard Science", episodes=eps)
        return got and got[0].title
    assert nine(f"Backyard Science S1E3-4 {sleeve}", f"Backyard Science S1E5-6 {face}") == singles[2]
    # the same two with no number at all are that word
    assert nine(f"Backyard Science {sleeve}", f"Backyard Science {face}") is None


def test_it_takes_no_episode_and_one_labelled_for_one_still_does():
    eps = [episode(season=6, number=n, title=f"Episode {n}", air=f"2015-03-{n:02d}") for n in (13, 14)]
    several = candidate(ident="a", title="Bondi Vet Season 6 Episode 13-15", duration=7200)
    one = candidate(ident="b", title="Bondi Vet Season 6 Episode 14", duration=2600)
    took = [matcher.numbering_match(ep, [several, one], "Bondi Vet", episodes=eps) for ep in eps]
    assert took == [None, (one, "numbering")]


def test_beside_a_video_of_its_own_it_is_no_second_claim():
    """Two claims on one number are a coin toss, and neither is taken."""
    ep = episode(season=6, number=13, title="Episode 13", air=str(dt.date(2015, 3, 13)))
    several = candidate(ident="a", title="Bondi Vet Season 6 Episode 13-15")
    one = candidate(ident="b", title="Bondi Vet Season 6 Episode 13")
    assert matcher.numbering_match(ep, [several, one], "Bondi Vet", episodes=[ep]) == (one, "numbering")
