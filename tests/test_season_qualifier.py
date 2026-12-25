"""Reading "(Season N)" off the end of a CuriosityStream collection's title.

About 62 of CuriosityStream's collections are called things like "Deadly
Science (Season 2)" — one season of a show, with the season written into the
name because the API has nowhere else to put it. matcher.season_qualifier reads
that, and only that: every form it doesn't recognise has to come back None, so
the title carrying it is looked up exactly as it was before any of this existed.
That strictness is most of what is tested here.
"""

from __future__ import annotations

import pytest

from reefarr.matcher import season_qualifier, strip_qualifier, titles_agree


def test_a_trailing_season_is_read():
    assert season_qualifier("Deadly Science (Season 2)") == ("Deadly Science", 2)


@pytest.mark.parametrize("title", ["Deadly Science (season 2)", "Deadly Science (SEASON 2)"])
def test_the_word_season_is_read_in_any_case(title):
    assert season_qualifier(title) == ("Deadly Science", 2)


def test_a_leading_zero_is_the_same_season():
    assert season_qualifier("Deadly Science (Season 02)") == ("Deadly Science", 2)
    assert season_qualifier("Deadly Science (Season 1)") == ("Deadly Science", 1)


@pytest.mark.parametrize("title", ["Deadly Science (Season 0)", "Deadly Science (Season 00)"])
def test_season_zero_is_not_read(title):
    """Season 0 is TVDB's specials, which no collection is."""
    assert season_qualifier(title) is None


def test_whitespace_around_the_title_is_not_part_of_it():
    assert season_qualifier("  Deadly Science (Season 2)  ") == ("Deadly Science", 2)
    assert season_qualifier("Deadly Science (Season 2)\n") == ("Deadly Science", 2)


@pytest.mark.parametrize("title", [
    "Deadly Science (Season 2) (AU)",   # not at the very end
    "Deadly Science (Series 2)",        # a different word — see strip_qualifier's tests
    "Deadly Science (Seasons 1-3)",     # several seasons, which one `season:` can't say
    "Deadly Science (Seasons 2)",       # the plural, even with one number
    "Deadly Science Season 2",          # no brackets
    "Deadly Science: Season 2",
    "Deadly Science (Season Two)",      # a word, not a number
    "Deadly Science ( Season 2 )",
    "Deadly Science (Season 2 )",
    "Deadly Science (Season  2)",
    "Deadly Science(Season 2)",         # no space before the bracket
    "Deadly Science  (Season 2)",       # two
    "Deadly Science\n(Season 2)",
    "Deadly Science (Season 2)",   # a non-breaking space is not the space
    "Deadly Science (Season ２)",   # a full-width digit
    "Deadly Science (ſeason 2)",   # long s, which re.I alone folds to "s"
    "Deadly Science (Season 12345)",    # no show has that many; a year is four digits
    "(Season 2)",                       # nothing left to look up
    ". (Season 2)",                     # nor here: "." normalises to nothing
    "",
    None,
    "Deadly Science",
])
def test_other_forms_are_not_read(title):
    assert season_qualifier(title) is None


def test_an_earlier_qualifier_stays_in_the_base():
    """Only the trailing one is read. What comes before it is part of the name
    as far as this is concerned, and the lookup's own strip_qualifier deals with
    a year or a country the way it always has."""
    assert season_qualifier("Cosmos (2014) (Season 2)") == ("Cosmos (2014)", 2)
    assert season_qualifier("Utopia (AU) (Season 1)") == ("Utopia (AU)", 1)


def test_a_year_numbered_season_is_read():
    """TVDB numbers some shows by calendar year, and four digits say so."""
    assert season_qualifier("Planet America (Season 2026)") == ("Planet America", 2026)


def test_strip_qualifier_still_leaves_a_season_alone():
    """A season is read, not dropped. strip_qualifier is what titles_agree and
    the scan's exact name match lean on, and folding "(Season 2)" into it would
    make every season of a show the show, everywhere, whatever the platform."""
    assert strip_qualifier("Deadly Science (Season 2)") == "Deadly Science (Season 2)"


def test_titles_agree_is_not_changed_by_any_of_this():
    """The add form's check. It already found "Deadly Science" inside "Deadly
    Science (Season 2)" on its own, one-way, and still does."""
    assert titles_agree("Deadly Science (Season 2)", "Deadly Science")
