"""`split_at_break: true` on a 10 source marks which story of two each episode keeps.

10 lists a two-story half-hour as one candidate per story, each at the
half-hour's address, so each episode downloaded the whole half-hour and both
stories. With the switch on, each of a two-story half-hour's candidates carries
its `half` (1 or 2), which the download reads to keep only that story
(halves.keep_half). Off by default, and off for anything but a real true. Only
a title naming exactly two stories is marked: the one-story specials have ad
breaks in the same places, and a break near the middle of three stories is
inside the second. What the switch changes is what a listing holds, so it is in
the listing cache's key, and `half` is kept with a cached listing.
"""

from __future__ import annotations

import pytest
from helpers import candidate
from test_tenplay import card, carousel, page, season, source
from test_tenplay_segments_pinned import _replayed

from reefarr.cataloguecache import LISTED_WITH, CatalogueCache, _candidate
from reefarr.config import SOURCE_OPTIONS
from reefarr.sources.tenplay import TenplaySource


def test_off_by_default_nothing_is_marked():
    assert {c.half for c in _replayed("the_loud_house").enumerate(10_000)} == {None}


def test_on_each_story_of_a_two_story_half_hour_is_marked_by_its_place():
    listed = _replayed("the_loud_house", split_at_break=True).enumerate(10_000)
    by_id = {c.id: c for c in listed}
    first, second = by_id["tpv220616upbok-1"], by_id["tpv220616upbok-2"]
    assert (first.title, first.half) == ("Left In The Dark", 1)
    assert (second.title, second.half) == ("Get The Message", 2)
    # every story of two, and nothing else: the 2026-10-08 recording has 58
    # half-hours of two stories and 4 one-story specials
    marked = [c for c in listed if c.half is not None]
    assert len(marked) == 116 and all(c.half == int(c.id.rsplit("-", 1)[1]) for c in marked)
    assert len([c for c in listed if c.half is None]) == 4


def test_a_one_story_special_is_never_marked():
    listed = _replayed("the_loud_house", split_at_break=True).enumerate(10_000)
    assert all(c.half is None for c in listed if "-" not in c.id)


def test_three_stories_are_not_two():
    src = source({"/show": page(),
                  "/api/shows/show/episodes/season-1": season(carousel(
                      "Episodes",
                      card("tpv260103aaaaa", "S1 Ep. 3 - One Thing / Another Thing / A Third Thing", ident=3),
                      card("tpv260102aaaaa", "S1 Ep. 2 - Left Out / Taken In", ident=2),
                      card("tpv260101aaaaa", "S1 Ep. 1 - Upstairs / Down Below", ident=1)))})
    src.split_at_break = True
    halves = {c.id: c.half for c in src.enumerate(40)}
    assert halves == {"tpv260103aaaaa-1": None, "tpv260103aaaaa-2": None, "tpv260103aaaaa-3": None,
                      "tpv260102aaaaa-1": 1, "tpv260102aaaaa-2": 2,
                      "tpv260101aaaaa-1": 1, "tpv260101aaaaa-2": 2}


def test_a_show_not_in_segments_has_no_stories_to_split():
    assert {c.half for c in _replayed("masterchef", split_at_break=True).enumerate(10_000)} == {None}
    # pinned as not in segments, a half-hour is one candidate, and that is whole
    pinned = _replayed("the_loud_house", segments=False, split_at_break=True).enumerate(10_000)
    assert {c.half for c in pinned} == {None}


@pytest.mark.parametrize("value", ["yes", 1, None, "true"])
def test_anything_but_a_real_true_is_off(value):
    assert TenplaySource(show="x", split_at_break=value).split_at_break is False


def test_config_takes_it_as_true_or_false_and_a_change_lists_again():
    kind = SOURCE_OPTIONS["split_at_break"]
    assert kind.takes(True) and kind.takes(False) and not kind.takes("yes") and not kind.takes(1)
    assert "split_at_break" in LISTED_WITH


def test_a_cached_listing_keeps_each_story_s_half(tmp_path):
    cache = CatalogueCache(tmp_path / ".catalogue-cache.json")
    cache.store("1:tenplay", [candidate(source="tenplay", ident="tpv220616upbok-1", title="A", half=1),
                              candidate(source="tenplay", ident="tpv220616upbok-2", title="B", half=2),
                              candidate(source="tenplay", ident="tpv220616upbbb", title="C")], "with")
    cache.save()
    served = CatalogueCache(tmp_path / ".catalogue-cache.json").lookup("1:tenplay", 24, "with")
    assert [c.half for c in served] == [1, 2, None]


@pytest.mark.parametrize("half", [True, False, 0, 3, "1", 1.0, [1]])
def test_a_cached_half_that_isn_t_one_is_no_candidate(half):
    raw = {"source": "tenplay", "id": "tpv220616upbok-1", "url": "https://10.com.au/x", "half": half}
    assert _candidate(raw) is None


def test_a_cached_candidate_from_before_it_is_whole():
    assert "half" not in _candidate({"source": "tenplay", "id": "tpv1", "url": "https://10.com.au/x"})
