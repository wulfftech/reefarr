"""iview and CuriosityStream ask only for addresses they have checked.

A source's `_get` logs the path it asked for and requests' own text when the request
fails, and requests quotes the whole address it asked. An operator's `show:` or
`series:` went into that address unchecked (a pasted address, a query string with it),
and so did the season links in iview's own payloads. Now each is checked before it is
asked for, and one that fails is said without being repeated. 10 already did this
(_SLUG, _SEASON_SLUG, _LOAD_MORE).
"""

from __future__ import annotations

import logging

import pytest

from reefarr.sources.curiositystream import CuriositystreamSource
from reefarr.sources.iview import IviewSource

SECRET = "token=s3cret"


def _asking(src, answers):
    src.asked = []

    def get(path):
        src.asked.append(path)
        return answers.get(path)

    src._get = get
    return src


# ── iview: the show slug ────────────────────────────────────────────────────


@pytest.mark.parametrize("show", [
    f"planet-america?{SECRET}",
    f"https://iview.abc.net.au/show/planet-america?{SECRET}",
    f"../{SECRET}",
    f"Planet America {SECRET}",
    "",
    None,
])
def test_an_iview_show_that_isnt_a_slug_is_never_asked_for(show, caplog):
    src = _asking(IviewSource(show=show), {})

    with caplog.at_level(logging.WARNING):
        assert src.enumerate(40) == []
    verdict = src.validate(40)

    assert src.asked == []
    assert "a show: that isn't a slug" in caplog.text
    assert verdict.ok is False and "that isn't a show slug" in verdict.summary
    assert SECRET not in caplog.text and SECRET not in verdict.summary


def test_an_iview_slug_with_a_space_either_side_is_the_slug():
    src = _asking(IviewSource(show="  gruen "), {})

    src.enumerate(40)

    assert src.asked == ["/show/gruen"]


# ── iview: a season's address off the payload ───────────────────────────────


@pytest.mark.parametrize("href", [
    f"/series/gruen/16?{SECRET}",
    "https://elsewhere.example/series/gruen/16",
    "//elsewhere.example/series/gruen/16",
    "/series/../../admin",
    "/series",
    5,
])
def test_an_iview_season_address_that_isnt_one_is_never_asked_for(href, caplog):
    show = {"title": "Gruen", "_embedded": {"seriesList": [{"_links": {"self": {"href": href}}}]}}
    src = _asking(IviewSource(show="gruen"), {"/show/gruen": show})

    with caplog.at_level(logging.WARNING):
        assert src.enumerate(40) == []

    assert src.asked == ["/show/gruen"]
    assert src.short is True
    assert "gruen: a season's address isn't one this source asks for" in caplog.text
    assert SECRET not in caplog.text


@pytest.mark.parametrize("href", ["/series/gruen/16", "/series/planet-america/0",
                                  "/series/gardening-australia/31"])
def test_the_season_addresses_abc_really_gives_are_asked_for(href):
    show = {"title": "X", "_embedded": {"seriesList": [{"_links": {"self": {"href": href}}}]}}
    src = _asking(IviewSource(show="gruen"), {"/show/gruen": show})

    src.enumerate(40)

    assert src.asked == ["/show/gruen", href]


# ── CuriosityStream: the series id ──────────────────────────────────────────


@pytest.mark.parametrize("series", ["curious-minds", f"https://curiositystream.com/video/2?{SECRET}",
                                    "", None])
def test_a_curiositystream_series_with_no_id_in_it_is_never_asked_for(series, caplog, monkeypatch):
    asked = []
    monkeypatch.setattr("reefarr.sources.curiositystream.requests.get",
                        lambda url, **kw: asked.append(url), raising=False)
    src = CuriositystreamSource(series=series)

    with caplog.at_level(logging.WARNING):
        assert src.enumerate(40) == []
    verdict = src.validate(40)

    assert asked == []
    assert "neither an id nor an address with one in it" in caplog.text
    assert verdict.ok is False and "that isn't a series id" in verdict.summary
    assert SECRET not in caplog.text and SECRET not in verdict.summary


def test_a_pasted_curiositystream_address_is_asked_for_by_its_id_alone(monkeypatch):
    asked = []

    def get(url, **kw):
        asked.append(url)
        raise OSError("no network in tests")

    monkeypatch.setattr("reefarr.sources.curiositystream.requests.get", get, raising=False)
    src = CuriositystreamSource(series=f"https://curiositystream.com/series/2?{SECRET}")

    src.enumerate(40)

    assert asked == ["https://api.curiositystream.com/v2/series/2"]
