"""10 numbers Neighbours its own way ("episode-9361" for Sonarr's S41E229), so not one card of it
matches. `match_by_day: true` on the source gives a card the number of the one episode Sonarr has
on its day (matcher.numbers_by_day)."""

from __future__ import annotations

import collections
import datetime as dt

import pytest
from helpers import candidate, episode
from test_tenplay_date_titled_shows_match_by_date import _listing
from test_tenplay_segments_match_sonarr import _Listing, _Sonarr

import reefarr.runner as runner_mod
from reefarr import matcher
from reefarr.config import SOURCE_OPTIONS, Config, SeriesSpec, SourceSpec
from reefarr.runner import Runner

DAY = "2025-12-09"


def _card(number=9361, air=DAY, ident="a", season=42, **kw):
    return candidate(source="tenplay", ident=ident, title=None, air=air, numbering=(season, number),
                     date_authoritative=True, **kw)


def _ep(number=229, air=DAY, season=41, title=None, ident=1):
    return episode(season=season, number=number, title=title or f"Episode {number}", air=air, ident=ident)


def test_the_one_card_of_a_day_takes_the_number_of_its_one_episode():
    card = _card()
    assert matcher.numbers_by_day([card], [_ep(), _ep(230, "2025-12-10")]) == 1
    assert card.numbering == (41, 229)
    ep = _ep()
    assert matcher.numbering_match(ep, [card], "Neighbours", episodes=[ep]) == (card, "numbering")


@pytest.mark.parametrize("episodes", [
    [],
    [_ep(230, "2025-12-10")],
    [_ep(), _ep(230, DAY, ident=2)],                    # two episodes that day
    [_ep(), _ep(3, DAY, season=0, title="Special")],    # one is a special
    [_ep(3, DAY, season=0, title="Special")],           # a special is given no card
    [_ep(air=None)],
    [_ep(title="Episode 9362")],                        # TVDB's count says it is another
])
def test_a_day_that_does_not_name_one_episode_leaves_the_card_as_it_was(episodes):
    card = _card()
    assert matcher.numbers_by_day([card], episodes) == 0
    assert card.numbering == (42, 9361)


@pytest.mark.parametrize("title", ["Episode 9361", "episode #9361", "Episode 229", "Toadie's Return"])
def test_a_title_that_agrees_or_says_nothing_of_10s_count_is_no_bar(title):
    card = _card()
    assert matcher.numbers_by_day([card], [_ep(title=title)]) == 1


def test_two_cards_of_one_day_are_left():
    cards = [_card(), _card(9362, ident="b")]
    assert matcher.numbers_by_day(cards, [_ep()]) == 0


@pytest.mark.parametrize("change", [
    {"date_authoritative": False}, {"air_date": None}, {"numbering": None}, {"numbering": (42,)},
    {"numbering": 9361}])
def test_a_card_that_does_not_state_its_number_and_its_day_is_left(change):
    card = _card()
    for key, value in change.items():
        setattr(card, key, value)
    assert matcher.numbers_by_day([card], [_ep()]) == 0
    assert card.numbering == change.get("numbering", (42, 9361))


def test_a_number_that_is_sonarrs_already_is_not_counted():
    card = _card(229, season=41)
    assert matcher.numbers_by_day([card], [_ep()]) == 0 and card.numbering == (41, 229)


def test_a_number_sonarr_has_on_another_day_is_left_to_disagree():
    """10 and Sonarr count alike and are a day apart: the 9th's card is S41E229's, and Sonarr has
    S41E228 on the 9th."""
    card = _card(229, season=41)
    assert matcher.numbers_by_day([card], [_ep(228), _ep(229, "2025-12-10", ident=2)]) == 0
    assert card.numbering == (41, 229)


def test_the_oldest_day_of_a_listing_that_was_cut_is_left():
    """The day's second card may be past the end of it."""
    def cards():
        return [_card(9362, "2025-12-10", ident="b"), _card()]
    episodes = [_ep(), _ep(230, "2025-12-10", ident=2)]
    whole, cut = cards(), cards()
    assert matcher.numbers_by_day(whole, episodes) == 2
    assert matcher.numbers_by_day(cut, episodes, cut=True) == 1
    assert [c.numbering for c in cut] == [(41, 230), (42, 9361)]
    assert matcher.numbers_by_day([], episodes, cut=True) == 0


# ── the recorded listing, through the runner ─────────────────────────────────


def _sonarrs(cards):
    """Sonarr's own numbering of the days the listing has: one episode a card, S41E001 on, titled
    by its place in the season."""
    days = sorted(c.air_date for c in cards)
    return [_ep(n, str(day), ident=n) for n, day in enumerate(days, 1)]


def _landed(tmp_path, monkeypatch, episodes, **options):
    cfg = Config(
        sonarr_url="http://sonarr.invalid", sonarr_api_key="key",
        staging_dir=tmp_path / "staging", sonarr_staging_dir="/downloads/reefarr",
        series=[SeriesSpec(tvdb_id=309726, sources=[SourceSpec(
            type="tenplay", options={"show": "neighbours", "catalogue_limit": 1000, **options})])],
        probe_cache=tmp_path / "probe-cache.json", catalogue_cache=tmp_path / "catalogue-cache.json",
        max_per_run=10_000)
    cards = _listing()
    monkeypatch.setattr(runner_mod, "build", lambda *a, **kw: _Listing(cards))
    runner = Runner(cfg, _Sonarr("Neighbours", episodes), dry_run=True, verify_parse=False)
    plans, real = [], runner._plan
    runner._plan = lambda *a, **kw: plans.append(real(*a, **kw)) or plans[-1]
    runner.run()
    by_id = {e.id: e for e in episodes}
    return [(by_id[eid], cand) for eid, (cand, _s) in plans[0].assignments.items()]


@pytest.mark.parametrize("options", [{}, {"match_by_day": False}, {"match_by_day": "yes"}, {"match_by_day": 1}])
def test_off_nothing_of_the_recorded_listing_matches(tmp_path, monkeypatch, options):
    assert _landed(tmp_path, monkeypatch, _sonarrs(_listing()), **options) == []


def test_on_every_card_alone_on_its_day_lands_on_that_day(tmp_path, monkeypatch):
    cards = _listing()
    alone = [d for d, n in collections.Counter(c.air_date for c in cards).items() if n == 1]
    landed = _landed(tmp_path, monkeypatch, _sonarrs(cards), match_by_day=True)
    assert (len(cards), len(alone)) == (260, 258)
    assert sorted(e.air_date for e, _ in landed) == sorted(alone)
    assert all(e.air_date == c.air_date for e, c in landed)


def test_a_show_numbered_alike_and_dated_a_day_later_matches_nothing(tmp_path, monkeypatch):
    """As without the option: with it, 193 cards went to the episode before their own."""
    cards = _listing()
    alone = {d for d, n in collections.Counter(c.air_date for c in cards).items() if n == 1}
    episodes = [episode(season=c.numbering[0], number=c.numbering[1], title=f"Episode {c.numbering[1]}",
                        air=str(c.air_date + dt.timedelta(days=1)), ident=n)
                for n, c in enumerate(cards, 1) if c.air_date in alone]
    assert _landed(tmp_path, monkeypatch, episodes, match_by_day=True) == []


def test_nor_where_sonarr_has_not_got_the_newest_yet(tmp_path, monkeypatch):
    """The newest cards state numbers Sonarr hasn't, on days it has the episode before. And what is
    missing is the one of those days: the numbers that show the two count alike are of files."""
    cards = sorted(_listing(), key=lambda c: c.air_date)
    alone = {d for d, n in collections.Counter(c.air_date for c in cards).items() if n == 1}
    cards = [c for c in cards if c.air_date in alone]
    episodes = [episode(season=c.numbering[0], number=c.numbering[1], title=f"Episode {c.numbering[1]}",
                        air=str(c.air_date + dt.timedelta(days=1)), ident=n, has_file=True)
                for n, c in enumerate(cards[:-20], 1)]
    missing = _ep(500, str(cards[-1].air_date), ident=900)
    monkeypatch.setattr(_Sonarr, "wanted", lambda self, *a, **k: [e for e in self.all if not e.has_file])
    assert _landed(tmp_path, monkeypatch, episodes + [missing], match_by_day=True) == []
    # with none of those numbers in Sonarr, the day is all there is, and it is that day's
    (got,) = _landed(tmp_path, monkeypatch, [missing], match_by_day=True)
    assert got[1].air_date == missing.air_date


def test_a_listing_as_long_as_its_limit_was_cut(tmp_path, monkeypatch):
    landed = _landed(tmp_path, monkeypatch, _sonarrs(_listing()), match_by_day=True, catalogue_limit=260)
    assert len(landed) == 257


def test_a_special_that_nothing_asks_for_counts_on_its_day(tmp_path, monkeypatch):
    """The runner asks for what is missing, which a special isn't; the day is judged on all Sonarr has."""
    cards = _listing()
    episodes = _sonarrs(cards)
    day = next(d for d, n in collections.Counter(c.air_date for c in cards).items() if n == 1)
    extra = _ep(900, str(day), season=0, ident=900)
    landed = _landed(tmp_path, monkeypatch, episodes + [extra], match_by_day=True)
    assert day not in [e.air_date for e, _ in landed] and len(landed) == 257


def test_it_is_a_true_or_false_the_config_checks():
    kind = SOURCE_OPTIONS["match_by_day"]
    assert kind.takes(True) and kind.takes(False) and not kind.takes("true") and not kind.takes(1)
