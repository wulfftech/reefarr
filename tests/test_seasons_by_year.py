"""A source whose seasons are years, against a series whose seasons Sonarr counts.

10 lists Have You Been Paying Attention?'s 2026 episodes as season "2026", and
every card states it: (2026, 23). Sonarr has them as season 14, and a stated
number that isn't Sonarr's is never matched (matcher._numbered_otherwise), so
not one of the 46 wanted episodes matched. With
year_seasons on the source, or on its provider in providers.toml, a number that
Sonarr's list can place in one season is restated in it (matcher.seasons_by_year);
one it can't place keeps the year and still matches nothing.
"""

from __future__ import annotations

import pytest
from helpers import candidate, episode

import reefarr.runner as runner_mod
from reefarr import matcher
from reefarr.config import SeriesSpec, SourceSpec
from test_probecache import make_runner

SHOW = "Have You Been Paying Attention?"


def _card(number, air, year=2026):
    return candidate(source="tenplay", ident=f"tpv{number:02d}{air.replace('-', '')}", title=None,
                     air=air, numbering=(year, number), date_authoritative=True)


def _ep(season, number, air):
    return episode(season=season, number=number, title=f"Episode {number}", air=air)


def test_a_number_sonarr_places_in_one_season_is_restated():
    card = _card(23, "2026-10-05")
    everything = [_ep(14, 23, "2026-10-05"), _ep(13, 23, "2025-10-06"), _ep(14, 22, "2026-09-28")]
    assert matcher.seasons_by_year([card], everything) == 1
    assert card.numbering == (14, 23)


@pytest.mark.parametrize("everything", [
    [],                                                        # Sonarr has no such episode
    [_ep(14, 22, "2026-09-28")],                               # nor that number
    [_ep(13, 23, "2025-10-06")],                               # nor that year's
    [_ep(14, 23, "2026-10-05"), _ep(15, 23, "2026-12-30")],    # two seasons have one: no telling
    [_ep(0, 23, "2026-10-05")],                                # a special is no season
    [_ep(14, 23, None)],                                       # nor is an episode with no date
])
def test_a_number_sonarr_cant_place_keeps_its_year(everything):
    card = _card(23, "2026-10-05")
    assert matcher.seasons_by_year([card], everything) == 0
    assert card.numbering == (2026, 23)


@pytest.mark.parametrize("numbering", [None, (14, 23), (2026,), (2026, "23"), (2026, True),
                                       (2026, [23]), (True, 23), "2026x23"])
def test_a_number_that_isnt_a_year_and_a_number_is_left(numbering):
    card = _card(23, "2026-10-05")
    card.numbering = numbering
    assert matcher.seasons_by_year([card], [_ep(14, 23, "2026-10-05")]) == 0
    assert card.numbering == numbering


def test_a_season_sonarr_numbers_by_year_needs_nothing():
    """Planet America's seasons are years in Sonarr too, and its numbers already agree."""
    card = _card(23, "2026-08-17")
    assert matcher.seasons_by_year([card], [_ep(2026, 23, "2026-08-17")]) == 0
    assert card.numbering == (2026, 23)


def test_the_restated_card_matches_by_its_date_and_number():
    ep = _ep(14, 23, "2026-10-05")
    card = _card(23, "2026-10-05")
    assert matcher.numbering_match(ep, [card], SHOW, episodes=[ep]) is None, "as 10 states it"
    matcher.seasons_by_year([card], [ep])
    assert matcher.numbering_match(ep, [card], SHOW, episodes=[ep]) is not None


def test_a_restated_card_still_wants_the_episodes_day():
    """Restating changes the number a card states, not what else it has to agree with."""
    ep = _ep(14, 23, "2026-10-05")
    card = _card(23, "2026-10-12")
    other = _ep(14, 24, "2026-10-12")
    matcher.seasons_by_year([card], [ep, other])
    assert card.numbering == (14, 23)
    assert matcher.numbering_match(ep, [card], SHOW, episodes=[ep, other]) is None
    assert matcher.date_match(other, [card]) is None


class _Listing:
    def __init__(self, cands):
        self.name = "tenplay"
        self._cands = cands
        self.ytdl_opts = {}

    def enumerate(self, limit):
        return self._cands

    def resolve(self, cand):
        return cand


def _plan(tmp_path, monkeypatch, options, provider_default=False):
    cards = [_card(23, "2026-10-05"), _card(24, "2026-10-12")]
    everything = [_ep(14, 23, "2026-10-05"), _ep(14, 24, "2026-10-12"), _ep(13, 23, "2025-10-06")]
    monkeypatch.setattr(runner_mod, "build", lambda *a, **kw: _Listing(cards))
    reference = runner_mod.providers.PROVIDERS["tenplay"]
    monkeypatch.setitem(runner_mod.providers.PROVIDERS, "tenplay",
                        type(reference)(**{**reference.__dict__, "year_seasons": provider_default}))
    runner = make_runner(tmp_path)
    spec = SeriesSpec(tvdb_id=275413, sources=[SourceSpec(type="tenplay",
                                                          options={"show": "x", **options})])
    plan = runner._plan(spec, everything[:2], SHOW, lambda: everything)
    return {everything[0].id: "S14E23", everything[1].id: "S14E24"}, plan


def test_off_by_default_nothing_matches(tmp_path, monkeypatch):
    _, plan = _plan(tmp_path, monkeypatch, {})
    assert not plan.assignments


def test_on_for_the_source_both_episodes_match(tmp_path, monkeypatch):
    names, plan = _plan(tmp_path, monkeypatch, {"year_seasons": True})
    assert set(plan.assignments) == set(names)
    for ep_id, (cand, _strategy) in plan.assignments.items():
        assert cand.numbering == (14, int(names[ep_id][-2:]))


def test_on_for_the_provider_and_off_for_the_source_is_off(tmp_path, monkeypatch):
    _, plan = _plan(tmp_path, monkeypatch, {"year_seasons": False}, provider_default=True)
    assert not plan.assignments


def test_on_for_the_provider_is_on_for_a_source_that_doesnt_say(tmp_path, monkeypatch):
    names, plan = _plan(tmp_path, monkeypatch, {}, provider_default=True)
    assert set(plan.assignments) == set(names)
