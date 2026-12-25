"""Two kinds of source, two different questions to ask before saving one.

An iview slug *is* a show. The listing behind it is that show's episodes, and
their titles are episode titles — Walking With Dinosaurs lists "The Orphan",
"Band of Brothers", "Island of Giants". Asking how many of those mention
"Walking With Dinosaurs (2025)" gets zero, and zero used to render as a warning
about a source that was completely correct.

A YouTube channel is the opposite. It carries nine shows, the listing mixes
them, and whether a title names the series is the only thing that tells them
apart. So the mentions count belongs there, and only there.
"""

from __future__ import annotations

import pytest

from reefarr import validate
from reefarr.matcher import strip_year, titles_agree
from reefarr.sources import REGISTRY
from reefarr.sources.base import Verdict


# ── which sources are which ────────────────────────────────────────────────


@pytest.mark.parametrize("name, scoped", [
    ("iview", True),
    ("curiositystream", True),
    ("tenplay", True),
    ("youtube", False),
])
def test_a_source_says_whether_its_address_names_one_show(name, scoped):
    assert REGISTRY[name].scoped_to_one_show is scoped


# ── comparing two show titles ──────────────────────────────────────────────


def test_a_trailing_year_is_stripped():
    """TVDB disambiguates a remake that way; ABC just calls it the show."""
    assert strip_year("Walking With Dinosaurs (2025)") == "Walking With Dinosaurs"
    assert strip_year("Planet America") == "Planet America"


def test_a_year_inside_the_title_is_left_alone():
    assert strip_year("1917 (2019)") == "1917"
    assert strip_year("2001: A Space Odyssey") == "2001: A Space Odyssey"


def test_a_country_qualifier_is_stripped_too():
    """TVDB disambiguates by country the same way it does by year. iview calls
    it "Utopia"; Sonarr has "Utopia (AU)"; they are the same show."""
    assert strip_year("Utopia (AU)") == "Utopia"
    assert titles_agree("Utopia", "Utopia (AU)")


def test_something_that_is_not_a_qualifier_survives():
    assert strip_year("Would I Lie to You? (Series 2)") == "Would I Lie to You? (Series 2)"
    assert strip_year("Bluey") == "Bluey"


@pytest.mark.parametrize("one, other", [
    ("Walking With Dinosaurs", "Walking With Dinosaurs (2025)"),
    ("Walking with dinosaurs", "Walking With Dinosaurs"),
    ("Junior Vets", "Junior Vets on Call"),
    ("Junior Vets on Call", "Junior Vets"),
])
def test_titles_that_are_the_same_show(one, other):
    assert titles_agree(one, other)


@pytest.mark.parametrize("one, other", [
    ("Bluey", "Walking With Dinosaurs"),
    ("Planet America", "Media Watch"),
    ("", "Planet America"),
    ("Planet America", None),
])
def test_titles_that_are_not(one, other):
    assert not titles_agree(one, other)


# ── what check_source does with each ───────────────────────────────────────


class _Scoped:
    scoped_to_one_show = True
    NETRC_SERVICE = None
    ytdl_opts: dict = {}

    def __init__(self, verdict):
        self._verdict = verdict

    def validate(self, limit):
        return self._verdict


class _Unscoped(_Scoped):
    scoped_to_one_show = False


def check(cls, verdict, expect, monkeypatch):
    monkeypatch.setitem(REGISTRY, "fake", cls)
    monkeypatch.setattr(validate, "build", lambda *a, **k: cls(verdict))
    return validate.check_source("fake", {}, limit=40, expect=expect)


# A function, not a constant: check_source fills show_matches/mentions in on
# the verdict it was given, so a shared instance would carry one test's answer
# into the next.
def dinosaurs() -> Verdict:
    return Verdict(
        ok=True, usable=True,
        summary="iview: 'Walking With Dinosaurs' — 6 episode(s) available",
        titles=["The Orphan", "The River Dragon", "Band of Brothers",
                "The Pack", "The Journey North", "Island of Giants"],
        counted=6,
        show_title="Walking With Dinosaurs",
    )


def test_a_scoped_source_is_judged_on_the_show_it_resolved(monkeypatch):
    verdict = check(_Scoped, dinosaurs(), "Walking With Dinosaurs (2025)", monkeypatch)
    assert verdict.show_matches is True


def test_a_scoped_source_is_never_asked_how_many_titles_mention_the_series(monkeypatch):
    """The regression this file exists for. Every one of those six titles is a
    perfectly good episode title that says nothing about the series."""
    verdict = check(_Scoped, dinosaurs(), "Walking With Dinosaurs (2025)", monkeypatch)
    assert verdict.mentions is None


def test_a_scoped_source_pointing_at_the_wrong_show_is_caught(monkeypatch):
    """The check episode-title counting could never do: a slug that resolves
    perfectly well, to an entirely different programme."""
    wrong = Verdict(ok=True, usable=True, summary="iview: 'Bluey' — 40 episode(s) available",
                    titles=["Cubby", "Exercise"], counted=40, show_title="Bluey")
    verdict = check(_Scoped, wrong, "Walking With Dinosaurs (2025)", monkeypatch)
    assert verdict.show_matches is False


def test_a_scoped_source_that_resolved_no_title_is_not_judged(monkeypatch):
    nameless = Verdict(ok=True, usable=True, summary="whatever", titles=["a"], counted=1)
    verdict = check(_Scoped, nameless, "Walking With Dinosaurs", monkeypatch)
    assert verdict.show_matches is None
    assert verdict.mentions is None


def test_an_unscoped_source_still_counts_mentions(monkeypatch):
    channel = Verdict(
        ok=True, usable=True, summary="youtube: listed 4 video(s)",
        titles=["Junior Vets | S1E1", "Junior Vets | S1E2", "Let's Play", "Something Else"],
        counted=4,
    )
    verdict = check(_Unscoped, channel, "Junior Vets", monkeypatch)
    assert verdict.mentions == 2
    assert verdict.show_matches is None


def test_nobody_is_judged_when_no_series_was_named(monkeypatch):
    verdict = check(_Scoped, dinosaurs(), None, monkeypatch)
    assert verdict.show_matches is None
    assert verdict.mentions is None
