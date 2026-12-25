"""A date-titled card of a show in segments isn't listed.

A show in segments states no numbers (10 numbers it by the half-hour, Sonarr by the
segment), so a date-titled card in one ("Thu 08 Oct") would have only its day to be
matched on, and that day is two of Sonarr's episodes or more. Its date is the
broadcast day, so it kept date_authoritative while its numbering was None, which the
date pass's exclusion (a stated number and an authoritative date) missed: the half-hour
went to whichever of that day's episodes asked first. None of the recorded listings
has such a card (Paw Patrol and The Loud House have none); this pins the shape.
"""

from __future__ import annotations

from test_tenplay import card, carousel, page, season, source

_SEGMENTS = [
    card("tpv260101aaaaa", "S1 Ep. 1 - Heavy Meddle / Making The Case", ident=1,
         published="2026-10-01T22:55:00"),
    card("tpv260102bbbbb", "S1 Ep. 2 - Get The Message / Driving Miss Hazy", ident=2,
         published="2026-10-02T22:55:00"),
]
_DATED = card("tpv260108ccccc", "Thu 08 Oct", ident=3, published="2026-10-08T22:55:00",
              link="/show/episodes/season-1/episode-3/tpv260108ccccc")


def _listing(*cards):
    return source({"/show": page(),
                   "/api/shows/show/episodes/season-1": season(carousel("Episodes", *cards))})


def test_a_date_titled_card_of_a_show_in_segments_is_not_a_candidate():
    cands = _listing(*_SEGMENTS, _DATED).enumerate(40)

    assert "tpv260108ccccc" not in {c.id for c in cands}
    assert not any(c.date_authoritative and c.numbering is None for c in cands)
    # and the segments are still each a candidate under their own name
    assert {c.title for c in cands} >= {"Heavy Meddle", "Making The Case", "Get The Message",
                                        "Driving Miss Hazy"}


def test_a_date_titled_card_of_a_show_not_in_segments_is_still_listed():
    """Neighbours and Have You Been Paying Attention?: every card date-titled, and
    each states 10's number, which the matcher holds to its day."""
    cands = _listing(_DATED, card("tpv260109ddddd", "Fri 09 Oct", ident=4,
                                  published="2026-10-09T22:55:00",
                                  link="/show/episodes/season-1/episode-4/tpv260109ddddd")
                     ).enumerate(40)

    assert {c.id for c in cands} == {"tpv260108ccccc", "tpv260109ddddd"}
    assert all(c.date_authoritative and c.numbering is not None for c in cands)
