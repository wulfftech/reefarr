"""The date pass never hands a video to an episode its source says it isn't.

10 is the first source that states a number and lists a date. MasterChef's
"S18 Ep. 60" goes up the night it airs; once S18E60 has its file, that card is
free, and the next night's S18E61 (not on 10 yet) is within the approximate
pass's ±3 days of it. Without this the card took S18E61 every cycle until 10
posted the real one. A placeholder card has no title, so _titles_contradict
can't say no.
"""

from __future__ import annotations

from helpers import candidate, episode

from reefarr import matcher


def _card(number, air, authoritative=False):
    return candidate(source="tenplay", ident=f"tpv2610{number:02d}aaaaa", title=None, air=air,
                     numbering=(18, number), date_authoritative=authoritative)


def test_last_nights_card_doesnt_take_tonights_episode():
    tonight = episode(season=18, number=61, title="Episode 61", air="2026-10-07")
    assert matcher.date_match(tonight, [_card(60, "2026-10-06"), _card(59, "2026-10-05")]) is None


def test_nor_on_the_exact_day():
    """A card dated the same day as an episode it says it isn't (two episodes
    that night, one not on 10 yet) is not that episode either."""
    second = episode(season=18, number=62, title="Episode 62", air="2026-10-06")
    assert matcher.date_match(second, [_card(61, "2026-10-06")]) is None


def test_a_card_stating_the_episode_still_matches_by_date():
    ep = episode(season=18, number=60, title="Episode 60", air="2026-10-06")
    hit = matcher.date_match(ep, [_card(60, "2026-10-06")])
    assert hit is not None and hit[1] == "air-date"


def test_a_candidate_stating_no_number_is_as_it_was():
    """iview's date-titled rows and YouTube's uploads state none."""
    ep = episode(season=2026, number=23, title="Episode 23", air="2026-08-17")
    row = candidate(source="iview", ident="NC2607H023S00", air="2026-08-17", date_authoritative=True)
    assert matcher.date_match(ep, [row]) == (row, "air-date")
    upload = candidate(source="youtube", ident="v", title="Episode 23", air="2026-08-18")
    assert matcher.date_match(ep, [upload]) == (upload, "air-date-approx")


def test_a_number_stored_as_a_list_is_read_as_the_pair():
    """The catalogue cache reads them back as tuples, and a hand-built list is
    the same claim."""
    ep = episode(season=18, number=60, title="Episode 60", air="2026-10-06")
    card = _card(60, "2026-10-06")
    card.numbering = [18, 60]
    assert matcher.date_match(ep, [card]) is not None


def test_a_number_with_a_date_of_its_own_is_believed_only_on_that_date():
    """An authoritative date is the day; a number that would put the card on
    another day's episode is not believed (matcher._dated_otherwise)."""
    ep = episode(season=2025, number=19, title="Episode 19", air="2025-09-08")
    card = candidate(source="tenplay", ident="tpv250915hqztm", air="2025-09-15", numbering=(2025, 19),
                     date_authoritative=True)
    show = "Have You Been Paying Attention?"
    assert matcher.numbering_match(ep, [card], show, episodes=[ep]) is None
    card.air_date = ep.air_date
    assert matcher.numbering_match(ep, [card], show, episodes=[ep]) is not None
    # and not on a day Sonarr has another episode, nor without the list to say
    other = episode(season=2025, number=20, title="Episode 20", air="2025-09-08")
    assert matcher.numbering_match(ep, [card], show, episodes=[ep, other]) is None
    assert matcher.numbering_match(ep, [card], show) is None
    assert matcher.date_match(ep, [card]) is None, "matched by its number, and only there"


def test_a_number_with_a_publish_date_is_believed_whatever_the_date():
    """MasterChef's season went up years after it aired; its publish date says
    nothing about the broadcast, and the number stands."""
    ep = episode(season=15, number=1, title="Episode 1", air="2023-05-01")
    card = candidate(source="tenplay", ident="tpv230505eoiks", air="2026-07-31", numbering=(15, 1))
    assert matcher.numbering_match(ep, [card], "MasterChef") is not None
