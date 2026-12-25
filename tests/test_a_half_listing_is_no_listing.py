"""A listing that lost a season to a failed request is no listing.

iview and 10 list a show one season per request (10 a carousel's later pages too).
Used, a listing short of a season makes that season's episodes read as "no source
has it", and the fuzzy pass can give one of them a sibling from a season that did
answer; cached, that lasts catalogue_ttl_hours, since the runner caches any listing
that isn't empty. So nothing from that source this run, nothing cached, and the
next run lists it again, as CuriosityStream's catalogue walk already does with a
page missing. The series form's check says a season didn't list, not that the show
has no episodes.
"""

from __future__ import annotations

import logging

import pytest

from reefarr.sources.iview import IviewSource

from test_tenplay import card, carousel, page, season, source


# ── iview ───────────────────────────────────────────────────────────────────


def _row(vid):
    return {"id": vid, "houseNumber": vid, "title": "Monday 31/8/2026",
            "pubDate": "2026-08-31 21:00:00", "duration": 1870}


def _iview(answers):
    src = IviewSource(show="gruen")
    src._get = lambda path: answers.get(path)
    return src


_SHOW = {"title": "Gruen", "_embedded": {"seriesList": [
    {"_links": {"self": {"href": "/series/gruen/15"}}},
    {"_links": {"self": {"href": "/series/gruen/16"}}},
]}}
_BOTH = {"/show/gruen": _SHOW,
         "/series/gruen/15": {"_embedded": {"videoEpisodes": [_row("LE2327H001S00")]}},
         "/series/gruen/16": {"_embedded": {"videoEpisodes": [_row("LE2427H001S00")]}}}


def test_iview_with_every_season_listed_lists_them_all():
    src = _iview(_BOTH)

    assert sorted(c.id for c in src.enumerate(40)) == ["LE2327H001S00", "LE2427H001S00"]
    assert src.short is False


@pytest.mark.parametrize("answer", [None, [], "x", 5])
def test_iview_with_a_season_that_didnt_list_lists_nothing(answer, caplog):
    src = _iview({**_BOTH, "/series/gruen/15": answer})

    with caplog.at_level(logging.WARNING):
        assert src.enumerate(40) == []
    assert src.short is True
    assert "gruen: a season didn't list, so none of the show is used this run" in caplog.text


def test_iview_with_a_season_that_has_no_address_lists_nothing():
    """The self link is how a season is asked for: one without it is a season
    this can't list, the same as one whose request failed."""
    show = {"title": "Gruen", "_embedded": {"seriesList": [
        {"_links": {"self": {"href": "/series/gruen/15"}}}, {"_links": {}}]}}
    src = _iview({**_BOTH, "/show/gruen": show})

    assert src.enumerate(40) == []
    assert src.short is True


def test_iview_says_so_on_the_form_and_still_lets_it_save():
    src = _iview({**_BOTH, "/series/gruen/16": None})

    verdict = src.validate(40)

    assert verdict.ok is True and verdict.usable is False
    assert "one of its seasons didn't list just now" in verdict.summary
    assert "no playable episodes" not in verdict.summary


def test_iview_a_show_with_nothing_still_says_nothing():
    """Kills `short` set where nothing failed: the old wording stays for a show
    whose seasons all listed and hold nothing playable."""
    src = _iview({**_BOTH, "/series/gruen/15": {"_embedded": {"videoEpisodes": []}},
                  "/series/gruen/16": {"_embedded": {"videoEpisodes": []}}})

    verdict = src.validate(40)

    assert "lists 2 series but no playable episodes" in verdict.summary
    assert src.short is False


def test_iview_a_listing_after_a_short_one_is_judged_on_its_own():
    src = _iview({**_BOTH, "/series/gruen/15": None})
    assert src.enumerate(40) == []

    src._get = lambda path: _BOTH.get(path)

    assert len(src.enumerate(40)) == 2
    assert src.short is False


# ── 10 ──────────────────────────────────────────────────────────────────────

_S1 = "/api/shows/show/episodes/season-1"
_S2 = "/api/shows/show/episodes/season-2"
_MORE = "/api/carousel/1?seasonId=2"


def _ten(**changes):
    answers = {"/show": page(seasons=("season-1", "season-2")),
               _S1: season(carousel("Episodes", card("tpv260101aaaaa", "S1 Ep. 1 - A", ident=1),
                                    more=_MORE, has_more=True)),
               (_MORE, 1): {"items": [card("tpv260101bbbbb", "S1 Ep. 2 - B", ident=2)],
                            "hasMore": False},
               _S2: season(carousel("Episodes", card("tpv260101ccccc", "S2 Ep. 1 - C", ident=3)))}
    answers.update(changes)
    return source(answers)


def test_ten_with_every_season_listed_lists_them_all():
    src = _ten()

    assert sorted(c.id for c in src.enumerate(40)) == ["tpv260101aaaaa", "tpv260101bbbbb",
                                                       "tpv260101ccccc"]
    assert src.short is False


@pytest.mark.parametrize("answer", [None, {}, {"content": []}, {"content": "x"},
                                    {"content": [5]}, [1, 2]])
def test_ten_with_a_season_that_didnt_list_lists_nothing(answer, caplog):
    src = _ten(**{_S2: answer})

    with caplog.at_level(logging.WARNING):
        assert src.enumerate(40) == []
    assert src.short is True
    assert "show: season season-2 didn't list" in caplog.text
    assert "a season didn't list whole, so none of the show is used this run" in caplog.text


@pytest.mark.parametrize("answer", [None, [1, 2], "x"])
def test_ten_with_a_carousel_page_that_didnt_come_back_lists_nothing(answer):
    src = source({"/show": page(seasons=("season-1", "season-2")),
                  _S1: season(carousel("Episodes", card("tpv260101aaaaa", "S1 Ep. 1 - A", ident=1),
                                       more=_MORE, has_more=True)),
                  (_MORE, 1): answer,
                  _S2: season(carousel("Episodes", card("tpv260101ccccc", "S2 Ep. 1 - C", ident=3)))})

    assert src.enumerate(40) == []
    assert src.short is True


def test_ten_says_so_on_the_form_and_still_lets_it_save():
    src = _ten(**{_S1: None})

    verdict = src.validate(40)

    assert verdict.ok is True and verdict.usable is False
    assert "one of its seasons didn't list just now" in verdict.summary
    assert "lists no episodes right now" not in verdict.summary


def test_ten_a_season_with_no_episodes_in_it_is_still_a_season():
    """Listed, and empty: that is an answer, not a failure."""
    src = _ten(**{_S2: season(carousel("Episodes"))})

    assert sorted(c.id for c in src.enumerate(40)) == ["tpv260101aaaaa", "tpv260101bbbbb"]
    assert src.short is False
