"""A video whose source states it is another episode is never given to this one by a
title.

The date pass already refused one (matcher._numbered_otherwise); the exact-title and
fuzzy passes didn't check, so a titled, non-segmented 10 card "S18 Ep. 60 - Pressure
Test" could go to a wanted E65 of the same title when E65's own card wasn't up. A video claiming an episode it isn't is a
bug fix, not a matching change.
"""

from __future__ import annotations

import pytest

from helpers import candidate, episode

from reefarr import matcher

E65 = episode(season=18, number=65, title="Pressure Test", air=None)


def _card(numbering):
    return candidate(source="tenplay", ident="tpv60", title="Pressure Test", numbering=numbering)


def test_the_exact_pass_refuses_a_card_stated_as_another_episode():
    assert matcher.cheap_match(E65, [_card((18, 60))]) is None


def test_the_exact_pass_takes_a_card_stated_as_this_one_or_stating_nothing():
    assert matcher.cheap_match(E65, [_card((18, 65))])[1] == "title-exact"
    assert matcher.cheap_match(E65, [_card(None)])[1] == "title-exact"


def test_the_fuzzy_pass_refuses_one_too():
    near = candidate(source="tenplay", ident="tpv60", title="Pressure Tests", numbering=(18, 60))
    assert matcher.fuzzy_match(E65, [near], 0.82) is None
    near.numbering = None
    assert matcher.fuzzy_match(E65, [near], 0.82) is not None


@pytest.mark.parametrize("numbering", [19, (18,), "18-60", (18, 60, 1)])
def test_a_number_that_isnt_a_pair_states_nothing(numbering):
    assert not matcher._numbered_otherwise(E65, _card(numbering))
