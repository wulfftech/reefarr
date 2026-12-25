"""Reading a season/episode number a source states outright.

The README's rule is that a season/episode number is the exception, because
Sonarr owns the numbering and a show's own channel calls a video what the
episode is called. A re-upload channel doesn't name, it labels — and for a show
whose TVDB entries are "Episode 1".."Episode 10" there is no title on either
side to match. Junior Vets sat at 0 of 20 for a week on exactly that.

Titles below are real, off the channel that was configured for it. So are the
numbers in test_the_name_guard_is_what_makes_a_mixed_channel_safe: seven
different videos on that channel state S1E1.
"""

from __future__ import annotations

import datetime as dt

import pytest

from reefarr import matcher, numbering

from helpers import candidate, episode


# ── parsing the shapes that turn up ──────────────────────────────────────────


@pytest.mark.parametrize("title,expected", [
    ("Junior Vets | S1E1", (1, 1)),
    ("Junior Vets | S2E10", (2, 10)),
    ("S01E01 Something", (1, 1)),
    ("S2026E23 Socialist States of America", (2026, 23)),
    ("Adiboo Mission Earth S1 EP46 FULL EPISODE | ZK Education", (1, 46)),
    ("Get Squiggling | Series 2, Episode 10 | FULL EPISODE", (2, 10)),
    ("Milly, Molly Season 1 Episode 26 | FULL EPISODE", (1, 26)),
    ("Maddie's Do You Know | Road Sweeper | Series 4 Episode 9", (4, 9)),
    ("Some Show 1x04", (1, 4)),
])
def test_the_shapes_channels_actually_use(title, expected):
    assert numbering.parse(title) == expected


@pytest.mark.parametrize("title", [
    "Socialist States of America?",
    "The Corridor Outside 6E",   # must not read "6E" as a number
    "Panda's Date",
    "",
    None,
])
def test_titles_that_state_no_numbering(title):
    assert numbering.parse(title) is None


def test_a_bare_episode_number_is_not_enough():
    """"Episode 11" can't be placed without guessing its season, and that guess
    is what episode_hint already makes carefully, with a date to check it
    against. This key has no such excuse available."""
    assert numbering.parse("Episode 11") is None
    assert numbering.parse("Junior Vets | Episode 11") is None


@pytest.mark.parametrize("title", ["S0E1 thing", "S1E0 thing", "Season 0 Episode 0"])
def test_zeroes_are_not_numbering(title):
    """E0 doesn't exist, and season 0 is specials — which wanted() filters out
    before matching ever happens."""
    assert numbering.parse(title) is None


def test_the_most_explicit_spelling_wins_when_a_title_carries_two():
    assert numbering.parse("S1E1 (was 2x03)") == (1, 1)


# ── the key itself ───────────────────────────────────────────────────────────


def _jv(number, season=1):
    return candidate(source="youtube", ident=f"v{season}{number}",
                     title=f"Junior Vets | S{season}E{number}", duration=1600)


def _ep(season, number):
    """Junior Vets as Sonarr really has it: placeholder titles, 2013 air dates."""
    return episode(season=season, number=number, title=f"Episode {number}",
                   air="2013-01-21", ident=season * 100 + number)


def test_a_stated_number_matches_the_episode():
    hit = matcher.numbering_match(_ep(1, 1), [_jv(1), _jv(2)], "Junior Vets")
    assert hit is not None
    cand, strategy = hit
    assert strategy == "numbering"
    assert cand.title == "Junior Vets | S1E1"


def test_the_season_has_to_agree_too():
    """S2E1 is not S1E1. Numbering carries both halves for exactly this reason."""
    assert matcher.numbering_match(_ep(1, 1), [_jv(1, season=2)], "Junior Vets") is None


def test_the_name_guard_is_what_makes_a_mixed_channel_safe():
    """Seven videos on the real channel state S1E1. Without the name guard this
    key would hand Junior Vets whichever one happened to be listed first."""
    listing = [
        candidate(source="youtube", ident="a", title="Backyard Science | S1E1", duration=600),
        candidate(source="youtube", ident="b", title="Kid Detectives | S1E1 | Spilt Milk", duration=600),
        _jv(1),
        candidate(source="youtube", ident="d", title="Get Well Soon | Series 1, Episode 1", duration=600),
    ]
    cand, _ = matcher.numbering_match(_ep(1, 1), listing, "Junior Vets")
    assert cand.title == "Junior Vets | S1E1"

    cand, _ = matcher.numbering_match(_ep(1, 1), listing, "Kid Detectives")
    assert cand.title.startswith("Kid Detectives")


def test_a_title_that_does_not_name_the_series_is_ignored():
    assert matcher.numbering_match(_ep(1, 1), [
        candidate(source="youtube", ident="x", title="S1E1", duration=600),
    ], "Junior Vets") is None


def test_one_word_of_the_series_name_is_not_enough():
    """A "Let's Play" episode subtitled "Vet" shares a word with "Junior Vets"
    and is a different show entirely."""
    assert matcher.numbering_match(_ep(1, 20), [
        candidate(source="youtube", ident="x",
                  title="Let's Play | Series 1, Episode 20 | Vet | ZeeKay", duration=600),
    ], "Junior Vets") is None


def test_two_candidates_claiming_the_number_is_a_coin_toss_not_a_match():
    dupe = candidate(source="youtube", ident="dupe",
                     title="Junior Vets | S1E1 (reupload)", duration=1600)
    assert matcher.numbering_match(_ep(1, 1), [_jv(1), dupe], "Junior Vets") is None


# ── the veto: a candidate that names a different episode ─────────────────────
#
# Measured against the real @mrmenofficial listing, tvdb 81339. The channel
# carries the classic series Sonarr tracks (40 videos, named "Mr Men, Mr
# Happy") and the 2008 CGI reboot (107 videos, named 'The Mr Men Show "Flying"
# (S1 E1)'). Only the reboot prints numbering, and all 103 of its numbered
# titles passed names_series for "Mr Men" — so with the whole channel listed,
# all 28 wanted episodes matched the wrong show and would have been imported
# under the right episode names.


def _classic(name):
    """The classic series as its own official channel names it."""
    return candidate(source="youtube", ident=f"c{name}", title=f"Mr Men, {name}",
                     duration=450)


def _reboot(season, number, name):
    """The 2008 reboot on that same channel: a different TVDB series, and the
    only one of the two that prints a season and episode number."""
    return candidate(source="youtube", ident=f"r{season}{number}",
                     title=f'The Mr Men Show "{name}" (S{season} E{number})',
                     duration=664)


def _named_ep(season, number, title):
    """A series whose Sonarr titles are real names, unlike Junior Vets'."""
    return episode(season=season, number=number, title=title, air="1974-01-01",
                   ident=season * 100 + number)


def test_a_candidate_naming_a_different_episode_does_not_claim_the_number():
    """The whole bug in one assertion. The number is the only thing agreeing,
    and the video the episode is actually named after is sitting in the same
    listing saying so."""
    listing = [_reboot(1, 1, "Flying"), _classic("Mr Happy"), _classic("Mr Silly")]
    assert matcher.numbering_match(
        _named_ep(1, 1, "Mr Happy"), listing, "Mr Men") is None


def test_the_number_stands_when_the_listing_offers_nothing_better():
    """The other side of the same rule, and a real limitation worth stating.

    The key is "is there better evidence here", so it can only answer with what
    is in the window. On the channel this came from, the numbered videos start
    at position 56 of 215 and the videos they are wrong about start at 125 — so
    a catalogue_limit anywhere between those two lists the claimants without
    the evidence against them, and the number is believed. That is not a bug in
    this rule, it is the reason the limit for such a source has to clear the
    whole channel rather than land in the middle.
    """
    assert matcher.numbering_match(
        _named_ep(1, 1, "Mr Happy"), [_reboot(1, 1, "Flying")], "Mr Men") is not None


def test_the_name_guard_alone_cannot_catch_it():
    """Why the veto had to exist: one show's name is a subset of the other's,
    so the guard that makes a mixed channel safe reports both as fine."""
    assert matcher.names_series('The Mr Men Show "Flying" (S1 E1)', "Mr Men")
    assert matcher.names_series("Mr Men, Mr Happy", "Mr Men")


def test_the_right_video_still_wins_when_it_is_the_one_claiming():
    """The veto drops contradicting candidates before the uniqueness count
    rather than disqualifying the number outright, so a listing carrying both
    still resolves instead of going quiet."""
    right = candidate(source="youtube", ident="ok",
                      title="Mr Men, Mr Happy (S1 E1)", duration=450)
    hit = matcher.numbering_match(
        _named_ep(1, 1, "Mr Happy"), [right, _reboot(1, 1, "Flying")], "Mr Men")
    assert hit is not None
    cand, strategy = hit
    assert strategy == "numbering"
    assert cand.title == "Mr Men, Mr Happy (S1 E1)"


def test_a_placeholder_episode_title_cannot_contradict_anything():
    """The case this key was written for, unchanged. Sonarr has "Episode 1" and
    the channel labels rather than names, so there is no title on either side
    to disagree — which is why the veto costs the re-upload channels nothing."""
    hit = matcher.numbering_match(_ep(1, 1), [_jv(1)], "Junior Vets")
    assert hit is not None and hit[0].title == "Junior Vets | S1E1"


def test_a_label_channel_still_matches_when_sonarr_has_real_titles():
    """The regression this rule was rewritten to avoid, pinned.

    A re-upload channel labels rather than names, so its rows carry no episode
    name to compare against — and Sonarr having a real title for the episode
    doesn't change that. The blunt version of this guard asked only whether the
    claimant's title disagreed with the episode, which "Puppy Rescue" against
    "Junior Vets | S1E1" does (0.357, under the 0.5 floor), and that would have
    broken every channel this key exists for the moment TVDB had real titles.

    What makes it safe is that every row on such a channel scores alike, so
    nothing outranks the claimant.
    """
    ep = _named_ep(1, 1, "Puppy Rescue")
    listing = [candidate(source="youtube", ident="jv1", title="Junior Vets | S1E1", duration=1600),
               candidate(source="youtube", ident="jv2", title="Junior Vets | S1E2", duration=1600),
               candidate(source="youtube", ident="bs", title="Backyard Science | S1E1", duration=600)]

    assert matcher._titles_contradict(ep, listing[0]), \
        "precondition: the blunt veto would have refused this one"

    hit = matcher.numbering_match(ep, listing, "Junior Vets")
    assert hit is not None and hit[0].title == "Junior Vets | S1E1"


def test_a_placeholder_sonarr_title_cannot_outrank_anything():
    """"Episode 1" is the absence of a title, so it can't be evidence that some
    other video is the better match.

    It resembles a video literally called "Episode 1" almost perfectly and the
    correctly-labelled "Junior Vets | S1E1" much less — which, taken at face
    value, would veto the right answer in favour of a row that says nothing
    about which show it belongs to. cheap_match already refuses to match those
    rows for the same reason; this is the same refusal one key along.
    """
    ep = _ep(1, 1)  # Sonarr's title is "Episode 1"
    labelled = _jv(1)
    generic = candidate(source="youtube", ident="g", title="Episode 1", duration=600)

    assert matcher.title_ratio(ep.title, generic.title) \
        - matcher.title_ratio(ep.title, labelled.title) >= 0.25, \
        "precondition: without the opt-out the generic row would outrank the label"

    hit = matcher.numbering_match(ep, [labelled], "Junior Vets", listing=[labelled, generic])
    assert hit is not None and hit[0].title == "Junior Vets | S1E1"


def test_the_evidence_is_the_whole_listing_not_what_is_left_of_it():
    """The last episode has to get the same answer as the first.

    The real case: one episode of the series is not on the channel at all. By
    the time the numbering pass reaches it, every classic upload whose name
    resembles it has already been claimed by the episode it actually belongs
    to — so a `free()` list has nothing left to argue with, and the wrong
    show's numbered video took the slot. Asked of the whole listing, the
    channel still plainly names its episodes and the number is still not
    believed.
    """
    listing = [_reboot(2, 6, "Shoes"), _classic("Mr Noisy"), _classic("Mr Fussy"),
               _classic("Mr Silly")]
    # every classic upload is spoken for; only the wrong show's video is free
    still_free = [c for c in listing if c.title.startswith("The Mr Men Show")]
    absent = _named_ep(2, 6, "Mr Dizzy")

    assert matcher.numbering_match(absent, still_free, "Mr Men") is not None, \
        "precondition: with nothing to compare against, the number stands"
    assert matcher.numbering_match(absent, still_free, "Mr Men", listing=listing) is None


def test_the_veto_does_not_fire_when_the_titles_merely_differ_in_decoration():
    """The bar is a veto on nonsense, not a title match — a title that was
    edited or decorated after upload still carries the number."""
    ep = _named_ep(2, 3, "Outer Space")
    cand = candidate(source="youtube", ident="d",
                     title="Outer Space | S2 E3 | FULL EPISODE", duration=664)
    hit = matcher.numbering_match(ep, [cand], "Outer Space")
    assert hit is not None


def test_no_series_title_means_no_numbering_match():
    """Nothing to guard with, so the key declines rather than guessing."""
    assert matcher.numbering_match(_ep(1, 1), [_jv(1)], None) is None
    assert matcher.numbering_match(_ep(1, 1), [_jv(1)], "") is None


# ── how it interacts with the keys either side of it ─────────────────────────


def test_placeholder_titles_no_longer_fuzzy_match():
    """"Episode 1" against a nine-show channel is asking which show you meant
    and getting a confident answer."""
    listing = [candidate(source="youtube", ident="x", title="Episode 1", duration=600)]
    assert matcher.fuzzy_match(_ep(1, 1), listing, 0.82) is None


def test_placeholder_titles_no_longer_exact_match():
    listing = [candidate(source="youtube", ident="x", title="Episode 1", duration=600)]
    assert matcher.cheap_match(_ep(1, 1), listing) is None


def test_a_real_title_still_exact_matches():
    """The guard must not cost the ordinary case."""
    ep = episode(season=4, number=17, title="El Oso", air="2019-04-15")
    listing = [candidate(source="iview", ident="z", title="El Oso", duration=651)]
    _cand, strategy = matcher.cheap_match(ep, listing)
    assert strategy == "title-exact"


def test_an_episode_hint_still_wins_over_numbering():
    """Numbering runs after cheap_match, not instead of it.

    A recent episode, because a hint on a years-old one is refused by
    _hint_season_ok's staleness check — which is itself part of why Junior Vets
    needed numbering: nothing about that show is recent enough to hint on.
    """
    recent = dt.date.today().isoformat()
    ep = episode(season=1, number=5, title="Episode 5", air=recent, ident=105)
    hinted = candidate(source="iview", ident="NC2607H005S00", hint=5, duration=1600)
    assert matcher.cheap_match(ep, [hinted])[1] == "episode-hint"


def test_a_stale_hint_is_why_numbering_had_to_exist():
    """The hint path is unavailable for an old show with no candidate date, so
    for Junior Vets there was genuinely no key left before this."""
    hinted = candidate(source="youtube", ident="x", hint=5, duration=1600)
    assert matcher.cheap_match(_ep(1, 5), [hinted]) is None


# ── the drift, without which the key is useless ──────────────────────────────


def test_a_numbering_match_survives_a_reupload_date():
    """The channels that print numbering are re-upload channels, so the upload
    is years after the broadcast by definition. Junior Vets is a 2013 show
    posted in the 2020s — the real rejection this caused was
    "air date mismatch (source 2024-03-01, sonarr 2013-01-21)".
    """
    ep = _ep(1, 1)
    cand = _jv(1)
    cand.air_date = dt.date(2024, 3, 1)
    drift = matcher.Drift(earlier=14, later=None)
    assert matcher.confirm(ep, cand, drift) is None
    # and what it would have been without it
    assert "air date mismatch" in matcher.confirm(ep, cand, None)


def test_a_video_posted_long_before_the_broadcast_is_still_refused():
    """The asymmetry is the point: catch-up by any amount, but not precognition."""
    ep = _ep(1, 1)
    cand = _jv(1)
    cand.air_date = dt.date(2012, 1, 1)
    drift = matcher.Drift(earlier=14, later=None)
    assert "air date mismatch" in matcher.confirm(ep, cand, drift)
