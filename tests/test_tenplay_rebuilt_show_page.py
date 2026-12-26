"""10's site, rebuilt in December 2026: the seasons come off the new page, and a page they
can't be read off is said.

The show page used to carry its season list in `showPageData`. It is now a Next.js app, whose
state is one text handed over in pieces, and the seasons are in its `tabSeasons`. 10's JSON for
a season is as it was. Until this was read both 10 shows listed nothing, and all a row said was
that every source listed 0 candidates.

The fixtures are what 10 answered on 2026-12-27 with no login, trimmed as each one's note says.
"""

from __future__ import annotations

import datetime as dt
import json
import logging

import pytest
from helpers import episode
from test_tenplay import card, carousel, page, replaying, season, source

from reefarr import matcher

HYBPA = "tenplay_hybpa_2026_12_27.json"
LOUD_HOUSE = "tenplay_the_loud_house_2026_12_27.json"


def _new_page(tabs, *, pieces=1, before="", title="The Show"):
    """A show page as 10 sends it now: `tabs` as its tabSeasons, its state in `pieces`."""
    state = f'1:{{{before}"tabSeasons":{json.dumps(tabs)}}}\n'
    step = -(-len(state) // pieces)
    about = json.dumps({"@type": "TVSeries", "name": title})
    return (f'<script type="application/ld+json">{about}</script><script>self.__next_f.push([0])</script>'
            + "".join(f"<script>self.__next_f.push({json.dumps([1, state[n:n + step]])})</script>"
                      for n in range(0, len(state), step)))


def _tabs(*seasons):
    return {"episodes": {"seasonOptions": [{"slug": s, "episodeCount": n} for s, n in seasons]},
            "extras": {"seasonOptions": [{"slug": "season-9", "episodeCount": 4}]}}


ONE = season(carousel("Episodes", card("tpv260101aaaaa", "S1 Ep. 1 - A")))


# ── the two shows, as recorded ──────────────────────────────────────────────


def test_the_date_titled_show_lists_its_season_with_its_broadcast_days():
    src = replaying(HYBPA)
    cands = src.enumerate(10_000)

    assert sorted(c.numbering for c in cands) == [(2026, n) for n in range(1, 25)]
    assert all(c.date_authoritative and c.air_date.year == 2026 for c in cands)
    assert src.unread == ""
    assert replaying(HYBPA).validate(10_000).show_title == "Have You Been Paying Attention?"


def test_the_show_in_segments_lists_every_season_with_dates():
    cands = replaying(LOUD_HOUSE).enumerate(10_000)

    assert {c.url.split("/")[5] for c in cands} == {"season-1", "season-2", "season-7", "season-8"}
    assert len(cands) == 117 and all(c.title and c.air_date for c in cands)


def test_the_episode_10_dates_a_day_late_is_matched_and_its_neighbours_keep_their_own():
    """TVDB's season 14 is 24 Mondays from 4 May 2026; 10 has S14E12 on Tuesday 21 July."""
    monday = dt.date(2026, 5, 4)
    episodes = [episode(season=14, number=n, title=f"Episode {n}", ident=n,
                        air=(monday + dt.timedelta(weeks=n - 1)).isoformat()) for n in range(1, 25)]
    cands = replaying(HYBPA).enumerate(10_000)
    matcher.seasons_by_year(cands, episodes)

    def match(ep, listing):
        hit = matcher.numbering_match(ep, listing, "Have You Been Paying Attention?",
                                      listing=listing, episodes=episodes)
        return hit and hit[0].id
    twelfth = next(c for c in cands if c.numbering == (14, 12))

    assert (twelfth.id, twelfth.air_date) == ("tpv260720wzrvj", dt.date(2026, 7, 21))
    landed = {ep.number: match(ep, cands) for ep in episodes}
    assert landed[12] == twelfth.id
    assert [n for n, vid in landed.items() if vid == twelfth.id] == [12]
    assert len(set(landed.values())) == 24 and None not in landed.values()
    others = [c for c in cands if c is not twelfth]
    assert match(episodes[11], others) is None, "with its own card gone, E12 takes no neighbour's"
    assert [match(episodes[n], [twelfth]) for n in (10, 12)] == [None, None]


# ── reading the page ────────────────────────────────────────────────────────


@pytest.mark.parametrize("pieces", [1, 2, 7, 40])
def test_the_state_is_read_wherever_the_page_cuts_it(pieces):
    src = source({"/show": _new_page(_tabs(("season-1", 1)), pieces=pieces),
                  "/api/shows/show/episodes/season-1": ONE})
    assert [c.id for c in src.enumerate(40)] == ["tpv260101aaaaa"]
    assert [p for p, _ in src.asked] == ["/show", "/api/shows/show/episodes/season-1"], "never the extras' seasons"


def test_a_reference_to_the_seasons_is_passed_over_for_the_seasons():
    html = _new_page(_tabs(("season-1", 1)), before='"tabSeasons":"$8b:props:tabSeasons",')
    src = source({"/show": html, "/api/shows/show/episodes/season-1": ONE})
    assert len(src.enumerate(40)) == 1


def test_a_film_has_no_seasons_and_that_is_not_a_fault():
    src = source({"/show": _new_page({})})
    assert src.enumerate(40) == [] and src.unread == ""


def test_the_old_page_is_still_read():
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": ONE})
    assert len(src.enumerate(40)) == 1 and src.unread == ""


# ── a page or a listing it can't read ───────────────────────────────────────


@pytest.mark.parametrize("html", [
    "<html>rebuilt again</html>",
    "<script>self.__next_f.push([1,\"nothing about seasons\"])</script>",
    "<script>self.__next_f.push(not json)</script>",
    "<script>self.__next_f.push(" + "[" * 100_000 + ")</script>",
    _new_page("$8b:props:tabSeasons"),
    _new_page({"episodes": {"seasonOptions": "$8b"}}),
    _new_page({"episodes": None}),
], ids=["no state", "state with no seasons", "not json", "nested too deep", "only a reference",
        "options a reference", "no episodes object"])
def test_a_page_with_no_season_list_is_said_and_never_a_quiet_nothing(html, caplog):
    src = source({"/show": html})
    with caplog.at_level(logging.WARNING, logger="reefarr.sources.tenplay"):
        assert src.enumerate(40) == []
    assert "no season list" in caplog.text
    assert "no season list" in src.unread


@pytest.mark.parametrize("answers", [
    pytest.param({}, id="the page didn't load"),
    pytest.param({"/show": _new_page(_tabs(("season-1", 3)))}, id="a season didn't list"),
    pytest.param({"/show": _new_page(_tabs(("Season One", 3)))}, id="no season has a usable slug"),
    pytest.param({"/show": _new_page(_tabs(("season-1", 3))), "/api/shows/show/episodes/season-1": season(
        carousel("Episodes", {"href": "/show/x", "name": "Ep.1"}))}, id="none of its episodes can be read"),
])
def test_every_other_way_of_reading_nothing_is_said_too(answers, caplog):
    src = source(answers)
    with caplog.at_level(logging.WARNING, logger="reefarr.sources.tenplay"):
        assert src.enumerate(40) == []
    assert src.unread and (caplog.records or not answers)


def test_the_form_says_why_nothing_was_read():
    src = source({"/show": _new_page(_tabs(("season-1", 3))),
                  "/api/shows/show/episodes/season-1": season(carousel("Episodes"))})
    verdict = src.validate(40)
    assert (verdict.ok, verdict.usable, verdict.show_title) == (True, False, "The Show")
    assert src.unread in verdict.summary


def test_a_listing_that_comes_back_forgets_the_last_ones_trouble():
    answers = {}
    src = source(answers)
    src.enumerate(40)
    assert src.unread
    answers.update({"/show": page(), "/api/shows/show/episodes/season-1": ONE})
    assert src.enumerate(40) and src.unread == ""


@pytest.mark.parametrize("count", [None, "3", True, -1, 0])
def test_a_count_that_isnt_one_is_no_evidence(count):
    """A season of nothing but articles lists nothing, and that is no fault."""
    src = source({"/show": _new_page(_tabs(("season-1", count))),
                  "/api/shows/show/episodes/season-1": season(carousel("Articles"))})
    assert src.enumerate(40) == [] and src.unread == ""
