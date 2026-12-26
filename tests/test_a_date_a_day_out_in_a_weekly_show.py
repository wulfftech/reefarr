"""A numbered card dated one day from Sonarr's episode is matched, in a weekly show only.

The case is Have You Been Paying Attention?'s S14E12: 10 has it on Tuesday 21 July 2026 and TVDB
on Monday the 20th, so its number agreed and its date didn't, and it never matched. The tolerance
is not safe in general. A daily show that 10 counts one off from Sonarr has every card a day from
the episode its number names, so matcher._a_day_out asks for a week between episodes, and the
sweep below checks every small offset over several timetables against what each card really is.
"""

from __future__ import annotations

import datetime as dt

import pytest
from helpers import candidate, episode
from test_tenplay import replaying

from reefarr import matcher

MONDAY = dt.date(2026, 5, 4)


def _ep(number, day, season=14):
    return episode(season=season, number=number, title=f"Episode {number}",
                   air=day.isoformat() if day else None, ident=season * 1000 + number)


def _card(number, day, season=14, **kw):
    return candidate(source="tenplay", ident=f"c{season}-{number}-{day}", air=day.isoformat(),
                     numbering=(season, number), **{"date_authoritative": True, **kw})


def _weekly(count=6):
    return [_ep(n, MONDAY + dt.timedelta(weeks=n - 1)) for n in range(1, count + 1)]


def _match(ep, cards, episodes):
    return matcher.numbering_match(ep, cards, "A Panel Show", listing=cards, episodes=episodes)


# ── the recorded case ───────────────────────────────────────────────────────


def test_the_recorded_season_matches_whole_with_the_one_that_was_a_day_out():
    """TVDB's season 14 is 24 Mondays in a row from 4 May 2026."""
    episodes = [_ep(n, MONDAY + dt.timedelta(weeks=n - 1)) for n in range(1, 25)]
    cards = [c for c in replaying("tenplay_hybpa_2026_10_08.json").enumerate(10_000)
             if c.numbering[0] == 2026]
    assert matcher.seasons_by_year(cards, episodes) == len(cards) == 23

    landed = {ep.number: _match(ep, cards, episodes) for ep in episodes}

    assert {n for n, hit in landed.items() if hit} == set(range(1, 24))
    assert all(hit[0].numbering == (14, n) for n, hit in landed.items() if hit)
    assert [n for n, hit in landed.items()
            if hit and hit[0].air_date != episodes[n - 1].air_date] == [12]


# ── what a weekly show is, and what it isn't ────────────────────────────────


@pytest.mark.parametrize("days, taken", [(0, True), (1, True), (-1, True), (2, False), (-2, False), (7, False)])
def test_a_day_either_way_and_no_more(days, taken):
    episodes = _weekly()
    card = _card(3, episodes[2].air_date + dt.timedelta(days=days))
    assert (_match(episodes[2], [card], episodes) is not None) is taken


def test_its_number_still_has_to_be_the_episodes():
    episodes = _weekly()
    card = _card(4, episodes[2].air_date + dt.timedelta(days=1))
    assert _match(episodes[2], [card], episodes) is None


@pytest.mark.parametrize("extra", [
    pytest.param(_ep(7, MONDAY + dt.timedelta(weeks=5, days=6)), id="two episodes six days apart, elsewhere in the season"),
    pytest.param(_ep(7, None), id="an episode of the season with no date"),
    pytest.param(_ep(1, MONDAY + dt.timedelta(weeks=2, days=3), season=0), id="a special that week"),
])
def test_a_season_that_isnt_weekly_through_and_through_keeps_the_exact_day(extra):
    episodes = _weekly()
    card = _card(3, episodes[2].air_date + dt.timedelta(days=1))
    assert _match(episodes[2], [card], episodes) is not None, "precondition"
    assert _match(episodes[2], [card], episodes + [extra]) is None


def test_one_episode_is_no_timetable():
    only = _weekly(1)
    assert _match(only[0], [_card(1, MONDAY + dt.timedelta(days=1))], only) is None


def test_a_card_on_the_episodes_own_day_means_this_one_isnt_a_day_out():
    episodes = _weekly()
    late, on_the_day = _card(3, episodes[2].air_date + dt.timedelta(days=1)), _card(9, episodes[2].air_date)
    assert _match(episodes[2], [late, on_the_day], episodes) is None


# ── nothing lands on a neighbour ────────────────────────────────────────────

# the days of the week each show airs on, Monday 0
TIMETABLES = {"daily": range(7), "weeknights": range(5), "Sunday to Tuesday": (0, 1, 6),
              "two nights running": (0, 1), "Monday and Thursday": (0, 3), "weekly": (0,)}


@pytest.mark.parametrize("shift", [-2, -1, 0, 1, 2], ids="counts {:+d}".format)
@pytest.mark.parametrize("days", [-1, 0, 1], ids="dates {:+d}".format)
@pytest.mark.parametrize("nights", TIMETABLES.values(), ids=TIMETABLES)
def test_no_card_is_given_to_an_episode_it_isnt(nights, days, shift):
    """10 counting `shift` off Sonarr and dating every card `days` off, for five weeks. Where
    a shifted card's number and day do meet an episode's, it was so before the tolerance too
    (test_tenplay_date_titled_shows_match_by_date): nothing in a listing can show it. So the
    claim here is only about what the tolerance adds."""
    air = [MONDAY + dt.timedelta(weeks=w, days=d) for w in range(5) for d in sorted(nights)]
    episodes = [_ep(n, day) for n, day in enumerate(air, 1)]
    really = {}
    cards = []
    for ep in episodes:
        card = _card(ep.number + shift, ep.air_date + dt.timedelta(days=days))
        really[card.id] = ep
        cards.append(card)

    added = {ep.number: hit[0] for ep in episodes
             if (hit := _match(ep, cards, episodes)) and hit[0].air_date != ep.air_date}

    assert all(really[card.id].number == number for number, card in added.items())
    if len(nights) > 1:
        assert added == {}
    elif shift == 0 and days:
        assert len(added) == len(episodes)
