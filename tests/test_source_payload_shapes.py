"""iview's and CuriosityStream's payloads, drifted to another shape, are refused, not raised.

Each payload was read as if every level were the shape ABC or CuriosityStream sends
today: a string where a mapping was, a number where an id was, and the listing raised
an AttributeError or a TypeError partway through. The runner contains it per series,
so it cost that series its cycle, every cycle, as a crash where 10's source says what
it found. Now a level of the wrong shape is no level: a season that can't be read is a
season that didn't list (test_a_half_listing_is_no_listing), and a row is no row.
"""

from __future__ import annotations

import pytest

from reefarr.sources.curiositystream import CuriositystreamSource
from reefarr.sources.iview import IviewSource

_HREF = "/series/gruen/16"


def _row(**kw):
    row = {"id": "LE2427H001S00", "houseNumber": "LE2427H001S00", "displaySubtitle": "Episode 1",
           "pubDate": "2024-05-01 21:00:00", "duration": 1800,
           "shareUrl": "https://iview.abc.net.au/show/gruen/series/16/video/LE2427H001S00"}
    row.update(kw)
    return row


def _iview(show=None, episodes=None):
    if show is None:
        show = {"title": "Gruen", "_embedded": {"seriesList": [{"_links": {"self": {"href": _HREF}}}]}}
    answers = {"/show/gruen": show,
               _HREF: {"_embedded": {"videoEpisodes": [_row()] if episodes is None else episodes}}}
    src = IviewSource(show="gruen")
    src._get = lambda path: answers.get(path)
    return src


# ── iview: the show and its seasons ─────────────────────────────────────────


@pytest.mark.parametrize("show", [
    {"title": "Gruen", "_embedded": "seasons"},
    {"title": "Gruen", "_embedded": ["seasons"]},
    {"title": "Gruen", "_embedded": {"seriesList": "season 16"}},
    {"title": "Gruen", "_embedded": {"seriesList": {"href": _HREF}}},
])
def test_an_iview_show_whose_seasons_are_the_wrong_shape_lists_nothing(show):
    """No list of seasons is no seasons, and none of them failed: the form says the
    show has nothing available, as for a show out of its catch-up window."""
    src = _iview(show=show)

    assert src.enumerate(40) == []
    assert src.short is False
    verdict = src.validate(40)
    assert verdict.ok is True and verdict.usable is False
    assert "has no episodes available right now" in verdict.summary


@pytest.mark.parametrize("season", ["season 16", 16, ["_links"], {"_links": "self"},
                                    {"_links": {"self": "href"}}])
def test_an_iview_season_of_the_wrong_shape_is_a_season_that_didnt_list(season):
    src = _iview(show={"title": "Gruen", "_embedded": {"seriesList": [
        {"_links": {"self": {"href": _HREF}}}, season]}})

    assert src.enumerate(40) == []
    assert src.short is True


@pytest.mark.parametrize("episodes", ["rows", 5, {"items": "rows"}, {"items": {"a": 1}}])
def test_an_iview_season_whose_episodes_are_the_wrong_shape_has_none(episodes):
    assert _iview(episodes=episodes).enumerate(40) == []


@pytest.mark.parametrize("title", [5, ["Gruen"], {"x": 1}, "   "])
def test_an_iview_show_whose_title_isnt_text_is_no_show(title):
    verdict = _iview(show={"title": title, "_embedded": {"seriesList": []}}).validate(40)

    assert verdict.ok is False and "no show with the slug" in verdict.summary


def test_an_iview_unavailable_message_that_isnt_text_is_none():
    verdict = _iview(show={"title": "Gruen", "unavailableMessage": ["gone"],
                           "_embedded": {"seriesList": []}}).validate(40)

    assert verdict.ok is True and verdict.usable is False
    assert "ABC says" not in verdict.summary


# ── iview: a row ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", ["a row", 5, None, ["id"]])
def test_an_iview_row_that_isnt_a_mapping_is_left_out_and_the_rest_kept(bad):
    cands = _iview(episodes=[bad, _row()]).enumerate(40)

    assert [c.id for c in cands] == ["LE2427H001S00"]


@pytest.mark.parametrize("vid", [5, ["LE2427H001S00"], "LE2427H001S00?x=1", "../video", "a b", ""])
def test_an_iview_row_whose_id_isnt_plain_is_no_row(vid):
    assert _iview(episodes=[_row(id=vid, houseNumber=vid)]).enumerate(40) == []


@pytest.mark.parametrize("share", [5, "https://elsewhere.example/video/x",
                                   "https://iview.abc.net.au/video/x y", None])
def test_an_iview_share_link_off_iview_is_the_one_built_from_the_id(share):
    [cand] = _iview(episodes=[_row(shareUrl=share)]).enumerate(40)

    assert cand.url == "https://iview.abc.net.au/video/LE2427H001S00"


@pytest.mark.parametrize("subtitle, title", [(5, None), (["Episode 1"], 7), ({"x": 1}, ["t"])])
def test_an_iview_subtitle_or_title_that_isnt_text_is_none(subtitle, title):
    [cand] = _iview(episodes=[_row(displaySubtitle=subtitle, title=title)]).enumerate(40)

    assert cand.title is None


@pytest.mark.parametrize("duration", ["1800", True, float("nan"), float("inf"), -5, [1800]])
def test_an_iview_duration_that_isnt_one_is_none(duration):
    [cand] = _iview(episodes=[_row(duration=duration)]).enumerate(40)

    assert cand.duration is None


def test_an_iview_duration_past_a_floats_range_is_still_a_number():
    """An int is always finite: checked as a float, it would be an OverflowError."""
    [cand] = _iview(episodes=[_row(duration=10 ** 400)]).enumerate(40)

    assert cand.duration == 10 ** 400


# ── CuriosityStream ─────────────────────────────────────────────────────────


def _cs(media):
    src = CuriositystreamSource(series="2", season=1)
    src._get = lambda: {"title": "Curious", "media": media}
    return src


def _media(**kw):
    row = {"id": 101, "title": "The First One", "duration": 1500,
           "episode_number_display": "Episode 1", "collection_order": 0}
    row.update(kw)
    return row


@pytest.mark.parametrize("media", ["rows", 5, {"id": 101}])
def test_curiositystream_media_that_isnt_a_list_is_no_rows(media):
    assert _cs(media).enumerate(40) == []


@pytest.mark.parametrize("bad", ["a row", 5, None, [101]])
def test_a_curiositystream_row_that_isnt_a_mapping_is_left_out_and_the_rest_kept(bad):
    assert [c.id for c in _cs([bad, _media()]).enumerate(40)] == ["101"]


@pytest.mark.parametrize("media_id", [True, [101], {"id": 1}, "101?x=1", "../101", "", 1.5, "١٠١"])
def test_a_curiositystream_row_whose_id_isnt_a_number_is_no_row(media_id):
    assert _cs([_media(id=media_id)]).enumerate(40) == []


def test_a_curiositystream_id_written_as_text_is_the_number():
    [cand] = _cs([_media(id=" 101 ")]).enumerate(40)

    assert cand.id == "101"
    assert cand.url == "https://curiositystream.com/video/101"


@pytest.mark.parametrize("title", [5, ["t"], {"x": 1}])
def test_a_curiositystream_title_that_isnt_text_is_none(title):
    [cand] = _cs([_media(title=title)]).enumerate(40)

    assert cand.title is None


@pytest.mark.parametrize("duration", ["1500", True, float("nan"), -1])
def test_a_curiositystream_duration_that_isnt_one_is_none(duration):
    [cand] = _cs([_media(duration=duration)]).enumerate(40)

    assert cand.duration is None


@pytest.mark.parametrize("order", [True, -5, "0", 0.0])
def test_a_curiositystream_position_that_isnt_one_numbers_nothing(order):
    """With no number displayed, the position is all there is; true is no position."""
    cands = _cs([_media(episode_number_display=None, collection_order=order)]).enumerate(40)

    assert [c.numbering for c in cands] == [None]
