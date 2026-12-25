"""Checking a source points at something real, before config.yml is written.

Two production surprises made this exist, and from the outside they looked
identical — a series at 0 present, every episode "no source has it", for a week:

  * `junior-vets` is a real iview slug whose page still loads publicly. The show
    is out of its catch-up window, so the API answers 200 with an
    `unavailableMessage` and no seriesList. Nothing was misconfigured.
  * a YouTube channel that does carry the show, 500 videos deep, past a
    catalogue_limit of 40. Right URL, working listing, wrong slice of it.

So "does the URL respond" is not the question. These tests pin the three
outcomes apart, and pin the `expect` check that catches the second case.
"""

from __future__ import annotations

import pytest

from reefarr.sources.base import Source, Verdict
from reefarr.validate import check_source
from reefarr.sources.iview import IviewSource


# ── the generic enumerate-and-count check ────────────────────────────────────


class _Listing(Source):
    name = "fake"

    def __init__(self, titles=(), **_kw):
        self.titles = list(titles)

    def enumerate(self, limit):
        from reefarr.sources import Candidate
        return [
            Candidate(source=self.name, id=str(i), url=f"u{i}", title=t)
            for i, t in enumerate(self.titles[:limit])
        ]


def test_a_source_that_lists_nothing_is_not_ok():
    v = _Listing().validate(40)
    assert v.ok is False and v.usable is False
    assert "listed nothing" in v.summary


def test_a_source_that_lists_something_is_ok():
    v = _Listing(["a", "b"]).validate(40)
    assert v.ok is True and v.usable is True
    assert v.counted == 2


def test_samples_are_capped_but_titles_are_not():
    """The form shows a handful; `expect` needs the whole listing to count over."""
    v = _Listing([f"vid {i}" for i in range(30)]).validate(40)
    assert len(v.samples) == 8
    assert len(v.titles) == 30


def test_hitting_the_limit_is_reported_as_truncated():
    """The signal that a bigger catalogue_limit might find more."""
    v = _Listing([f"vid {i}" for i in range(50)]).validate(10)
    assert v.truncated is True


def test_a_short_listing_is_not_truncated():
    assert _Listing(["a", "b"]).validate(40).truncated is False


# ── iview's three outcomes ───────────────────────────────────────────────────


def _iview(show_payload, series_payload=None):
    src = IviewSource(show="thing")
    routes = {"/show/thing": show_payload, "/series/thing/1": series_payload}
    src._get = lambda path: routes.get(path)
    return src


def test_a_slug_that_does_not_resolve_is_refused():
    v = _iview(None).validate(40)
    assert v.ok is False
    assert "no show with the slug" in v.summary


def test_a_real_show_with_nothing_available_saves_but_warns():
    """junior-vets. The slug is right; refusing to save it would be wrong."""
    v = _iview({
        "title": "Junior Vets",
        "unavailableMessage": "This program is not currently available in ABC iview.",
        "_embedded": {},
    }).validate(40)
    assert v.ok is True, "the slug is correct — this must still be savable"
    assert v.usable is False
    assert "no episodes available right now" in v.summary
    assert "not currently available" in v.summary


def test_a_show_with_no_serieslist_and_no_message_also_warns():
    v = _iview({"title": "Junior Vets", "_embedded": {}}).validate(40)
    assert (v.ok, v.usable) == (True, False)


def test_a_live_show_lists_its_episodes():
    v = _iview(
        {"title": "Little Lunch", "_embedded": {"seriesList": [
            {"_links": {"self": {"href": "/series/thing/1"}}}]}},
        {"_embedded": {"videoEpisodes": [
            {"houseNumber": "CH1302V024S00", "displaySubtitle": "The Corridor Outside 6 E",
             "pubDate": "2026-02-01 00:00:00", "duration": 756},
        ]}},
    ).validate(40)
    assert (v.ok, v.usable) == (True, True)
    assert "Little Lunch" in v.summary
    assert v.titles == ["The Corridor Outside 6 E"]


def test_a_date_titled_show_says_so_rather_than_showing_blanks():
    """Planet America hands over no title at all — an empty list on screen reads
    as a broken check rather than as the show being one of those."""
    v = _iview(
        {"title": "Planet America", "_embedded": {"seriesList": [
            {"_links": {"self": {"href": "/series/thing/1"}}}]}},
        {"_embedded": {"videoEpisodes": [
            {"houseNumber": "NC2607H023S00", "displaySubtitle": "Monday 31/8/2026",
             "pubDate": "2026-08-31 21:00:00", "duration": 1800},
        ]}},
    ).validate(40)
    assert v.usable is True
    assert v.titles == ["(date-titled, 2026-08-31)"]


# ── check_source: the bit the form calls ─────────────────────────────────────


def test_an_unknown_type_is_a_verdict_not_an_exception():
    v = check_source("netflix", {})
    assert v.ok is False
    assert "unknown source type" in v.summary


def test_a_missing_option_is_a_verdict_not_an_exception():
    """`show` for iview, `url` for youtube. A typo'd key lands here."""
    v = check_source("iview", {"slug": "junior-vets"})
    assert v.ok is False
    assert "iview" in v.summary


def test_a_source_that_raises_while_checking_is_a_verdict_not_a_500():
    v = check_source("iview", {"show": "x"}, limit=1)
    assert isinstance(v, Verdict)


# ── `expect`: is the show I meant in the part that gets read? ────────────────


ZEEKAY = [
    "Backyard Science | Series 1, Episode 4 | ZeeKay Education",
    "Get Squiggling | Series 1, Episode 25 | Penguin | ZeeKay Education",
    "Junior Vets | S1E1",
    "Junior Vets | S2E10",
    "Let's Play | Series 1, Episode 20 | Vet | ZeeKay Education",
]


def _mentions(titles, expect):
    from reefarr.validate import _mentions as m
    return m(titles, expect)


def test_expect_counts_only_titles_carrying_the_whole_name():
    """"Junior Vets" must not match "Let's Play ... | Vet" on one word."""
    assert _mentions(ZEEKAY, "Junior Vets") == 2


def test_expect_finds_a_name_buried_in_decoration():
    """The whole reason this exists: "Junior Vets | S1E1"."""
    assert _mentions(["Junior Vets | S1E1 | FULL EPISODE | ZK"], "Junior Vets") == 1


def test_expect_ignores_case_and_punctuation():
    assert _mentions(["JUNIOR-VETS: s1e1"], "Junior Vets") == 1


def test_expect_of_nothing_counts_nothing():
    assert _mentions(ZEEKAY, "") == 0


def test_a_name_made_only_of_stopwords_counts_nothing():
    """Otherwise "The Season" would match every title on a channel."""
    assert _mentions(ZEEKAY, "The Series") == 0


def test_mentions_is_none_when_nobody_asked():
    v = _Listing(["a"]).validate(40)
    assert v.mentions is None


def test_check_source_fills_mentions_when_expect_is_given(monkeypatch):
    import reefarr.validate as mod
    monkeypatch.setitem(mod.REGISTRY, "fake", _Listing)
    v = check_source("fake", {"titles": ZEEKAY}, expect="Junior Vets")
    assert v.mentions == 2


def test_zero_mentions_is_a_warning_not_a_refusal(monkeypatch):
    """The listing works and the URL is right — it's the wrong slice of it.
    That's for a human to read off the samples, not for this to veto."""
    import reefarr.validate as mod
    monkeypatch.setitem(mod.REGISTRY, "fake", _Listing)
    v = check_source("fake", {"titles": ZEEKAY[:2]}, expect="Junior Vets")
    assert v.mentions == 0
    assert v.ok is True
