"""A placeholder-titled episode isn't given a video by another show's printed number.

"The Mr Men Show" names "Mr Men" too, so the 2008 reboot's "(S1 E1)" reads as the classic
series' S01E01. _outranked_by_title saves a titled episode from it, because the classic video is
there and looks far more like it. "Episode 1" can't look like anything, so it was taken. The
season's titled episodes show whose numbers they are (matcher._numbered_by_another_show).

No setting turns this on, so most of what is pinned is what it must leave alone, on every
recorded listing and in a small world.
"""

from __future__ import annotations

import dataclasses

import pytest
from helpers import candidate, episode
from test_numbering_placeholder_veto import _bondi_vet, _recorded

from reefarr import matcher

SHOW = "Harbour Vet"


def _e(number, title, season=1):
    return episode(season=season, number=number, title=title, air="2015-07-06", ident=season * 100 + number)


def _vid(title, **kw):
    return candidate(source="youtube", ident=title, title=title, duration=2600, **kw)


def _match(videos, episodes, number=1):
    slot = next(e for e in episodes if e.number == number and e.season == 1)
    return matcher.numbering_match(slot, videos, SHOW, listing=videos, episodes=episodes)


SEASON = [_e(1, "Episode 1"), _e(2, "Shark Bay"), _e(3, "Cook Islands"), _e(4, "Koala Hospital")]
# a second show on the channel, whose name holds this one's, and the only one that prints numbers
OTHERS = [_vid(f'The Harbour Vet Nurses "{name}" (S1 E{n})')
          for n, name in enumerate(("Pilot", "Night Shift", "Long Weekend", "Rosters"), 1)]
OURS = [_vid(f"Harbour Vet, {name}") for name in ("Shark Bay", "Cook Islands", "Koala Hospital")]


def test_the_other_shows_number_is_refused():
    assert _match(OTHERS, SEASON)[0] is OTHERS[0], "precondition: nothing else refuses it"
    assert _match(OTHERS + OURS, SEASON) is None


def test_one_titled_episode_is_not_enough():
    assert _match(OTHERS + OURS[:1], SEASON) is not None
    assert _match(OTHERS + OURS[:2], SEASON) is None


def test_a_bare_label_keeps_its_claim():
    """It names nothing, so it may be this show's own upload beside the other's."""
    label = _vid("Harbour Vet | S1E1")
    assert _match([label] + OTHERS[1:] + OURS, SEASON)[0] is label


def test_a_channel_of_labels_shows_nothing():
    named = _vid('Harbour Vet "Turtle Tide" (S1 E1)')
    labels = [_vid(f"Harbour Vet | S1E{n}") for n in (2, 3, 4)]
    assert _match([named] + labels + OURS, SEASON)[0] is named


def test_a_season_with_a_number_that_is_this_shows_keeps_its_claims():
    right = _vid('Harbour Vet "Koala Hospital" (S1 E4)')
    listing = OTHERS[:3] + [right] + OURS[:2]
    assert _match(listing, SEASON)[0] is OTHERS[0]


def test_a_channel_that_misnumbers_this_show_is_left_to_the_series_own_setting():
    drifted = [_vid(f'Harbour Vet "{name}" (S1 E{n})')
               for n, name in ((1, "Shark Bay"), (2, "Cook Islands"), (3, "Koala Hospital"))]
    assert _match(drifted + OURS, SEASON)[0] is drifted[0]


def test_another_season_says_nothing_about_this_one():
    second = [_e(n, f"{name} Again", season=2) for n, name in ((2, "Shark Bay"), (3, "Cook Islands"))]
    others = [OTHERS[0]] + [_vid(f'The Harbour Vet Nurses "{name}" (S2 E{n})')
                            for n, name in ((2, "Holiday"), (3, "Return"))]
    ours = [_vid(f"Harbour Vet, {name} Again") for name in ("Shark Bay", "Cook Islands")]
    assert _match(others + ours, SEASON + second)[0] is OTHERS[0]


def test_another_seasons_numbers_are_not_held_against_this_seasons_episodes():
    """The other show prints numbers for season 2 only, and this season's own videos are there."""
    second = [_vid(f'The Harbour Vet Nurses "{name}" (S2 E{n})')
              for n, name in ((2, "Holiday"), (3, "Return"), (4, "Farewell"))]
    assert _match([OTHERS[0]] + second + OURS, SEASON)[0] is OTHERS[0]


def test_another_seasons_titles_are_not_this_seasons():
    """The unnumbered videos are named for season 2, and season 1's numbers aren't its."""
    second = [_e(n, name, season=2) for n, name in ((2, "Turtle Tide"), (3, "Parrot Fever"))]
    named = [_vid(f"Harbour Vet, {name}") for name in ("Turtle Tide", "Parrot Fever")]
    assert _match(OTHERS + named, SEASON + second)[0] is OTHERS[0]


def test_a_number_the_source_states_is_not_asked():
    stated = _vid("Turtle Tide", numbering=(1, 1))
    assert _match([stated] + OTHERS[1:] + OURS, SEASON)[0] is stated


def test_a_titled_episode_is_left_to_the_checks_it_has():
    titled = [_e(1, "Turtle Tide")] + SEASON[1:]
    assert _match(OTHERS + OURS, titled)[0] is OTHERS[0]


def test_without_the_series_episode_list_nothing_changes():
    videos = OTHERS + OURS
    assert matcher.numbering_match(SEASON[0], videos, SHOW, listing=videos)[0] is OTHERS[0]


def _with_each_made_a_placeholder(series, listing, episodes):
    """(what stood on its number alone, what stands now), by slot."""
    real, before, now = matcher._numbered_by_another_show, {}, {}
    for i, ep in enumerate(episodes):
        slot = dataclasses.replace(ep, title=f"Episode {ep.number}")
        blanked = [*episodes[:i], slot, *episodes[i + 1:]]
        for hook, out in ((lambda *a: None, before), (real, now)):
            matcher._numbered_by_another_show = hook
            try:
                hit = matcher.numbering_match(slot, listing, series, listing=listing, episodes=blanked)
            finally:
                matcher._numbered_by_another_show = real
            if hit is not None:
                out[(ep.season, ep.number)] = hit[0]
    return before, now


def test_on_the_recorded_channel_every_one_of_the_reboots_claims_is_refused():
    before, now = _with_each_made_a_placeholder(*_recorded()["the Mr Men channel"])
    assert len(before) == 28 and all("The Mr Men Show" in c.title for c in before.values())
    assert now == {}


@pytest.mark.parametrize("what", ["The Mr. Men Show playlists", "the Mr Men channel, 40 deep",
                                  "the Mr Men catalogue cache"])
def test_on_the_other_recorded_listings_it_changes_nothing(what):
    before, now = _with_each_made_a_placeholder(*_recorded()[what])
    assert now == before


def test_the_reboot_keeps_its_own_numbers_on_the_same_channel():
    """Every episode its videos are named for, made a placeholder: the numbers are right there."""
    _, listing, _ = _recorded()["the Mr Men channel"]
    series = "The Mr. Men Show"
    episodes = []
    for video in listing:
        claim = matcher.claimed_numbering(video, series)
        if claim is not None and claim[0] == 1 and claim[1] not in {e.number for e in episodes}:
            episodes.append(_e(claim[1], video.title.split('"')[1]))
    assert len(episodes) > 40
    before, now = _with_each_made_a_placeholder(series, listing, episodes)
    assert before and now == before


def test_bondi_vets_drifted_season_is_still_the_series_own_setting():
    series, videos, episodes, _ = _bondi_vet()
    before, now = _with_each_made_a_placeholder(series, videos, episodes)
    assert before and now == before
