"""A number is not believed when the claimant's own title names a different episode.

The incident of 2026-09-28. The Mr. Men Show's two playlists held only videos
that had already been imported, and every one of them prints an "(S1 En)" number
that is not TVDB's number for the episode the video is named after. Eight of
those numbers landed on wanted episodes: 'The Mr Men Show "Booboos" (S1 E7)'
went onto S01E07 "Farm", 'The Mr Men Show "Sleep" (S1 E47)' onto S01E47
"Sightseeing", and so on. _outranked_by_title only asks whether another video
in the *listing* looks more like the episode, and the true "Farm" was not in the
listing, so nothing spoke up. The one thing that could was Sonarr: "Booboos" is
S01E01, "Sleep" is S01E04, and both of those have files. But the runner only
ever handed the matcher the wanted episodes, so it could not see them.

Three halves, all pinned here:

* the matcher refuses a claimant whose own title matches another episode and
  does not match the one its number names (and only that)
* the cases the older docstrings promise still work: a channel that labels, a
  placeholder Sonarr title, the classic-versus-reboot Mr Men listing
* the runner actually hands the matcher the series' whole episode list. The
  matcher can only refuse what it can see, so a matcher-only test would pass
  on a runner that never handed it over.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from helpers import candidate, episode

import reefarr.runner as runner_mod
from reefarr import matcher, numbering
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Runner

FIXTURE = Path(__file__).parent / "fixtures" / "mrmen_2026_09_28.json"


# ── the incident, as recorded ────────────────────────────────────────────────


def _incident():
    """(series title, the eight claimants, the trimmed TVDB list) from the fixture."""
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    claimants = [candidate(source="youtube", ident=c["id"], title=c["title"], duration=c["duration"])
                 for c in data["claimants"]]
    episodes = [episode(season=e["season"], number=e["number"], title=e["title"], air=e["air_date"],
                        ident=e["season"] * 100 + e["number"], monitored=e["monitored"],
                        has_file=e["has_file"])
                for e in data["episodes"]]
    return data["series_title"], claimants, episodes


def _wanted(episodes):
    """What Sonarr.wanted() hands the runner: monitored, no file, not a special."""
    return [e for e in episodes if e.season and e.monitored and not e.has_file]


def test_the_fixture_is_the_incident():
    """Eight wanted episodes, eight claimants, and a home with a file for each
    of the eight titles — or the tests below prove nothing about the real thing."""
    _series, claimants, episodes = _incident()
    wanted = _wanted(episodes)
    assert len(wanted) == 8 and len(claimants) == 8
    for cand in claimants:
        assert numbering.parse(cand.title) in {(e.season, e.number) for e in wanted}


def test_without_the_full_list_every_one_of_the_eight_still_lands():
    """Without the whole episode list all eight land, which is what the refusal
    below is measured against. The claimant list is what the listing held; the
    true videos for the wanted episodes were never in it."""
    series, claimants, episodes = _incident()
    for ep in _wanted(episodes):
        hit = matcher.numbering_match(ep, claimants, series, listing=claimants)
        assert hit is not None, f"S{ep.season:02d}E{ep.number:02d} {ep.title!r} was not claimed"
        assert numbering.parse(hit[0].title) == (ep.season, ep.number)


def test_none_of_the_eight_is_believed_once_the_matcher_can_see_the_series():
    series, claimants, episodes = _incident()
    for ep in _wanted(episodes):
        assert matcher.numbering_match(
            ep, claimants, series, listing=claimants, episodes=episodes) is None, \
            f"S{ep.season:02d}E{ep.number:02d} {ep.title!r} took a video named for another episode"


def test_booboos_is_caught_through_tvdbs_two_names_for_one_episode():
    """The one of the eight that is not an exact title anywhere. TVDB keeps
    S01E01's US and UK names in one string, "Boo Boos (US); Doctors and Nurses
    (UK)", so the whole string is nowhere near "Booboos" (0.35); it is the
    "Boo Boos" half that is (0.93)."""
    series, claimants, episodes = _incident()
    farm = next(e for e in episodes if e.title == "Farm")
    booboos = next(c for c in claimants if '"Booboos"' in c.title)
    boo_boos = next(e for e in episodes if e.title.startswith("Boo Boos"))

    assert boo_boos.has_file
    assert matcher.title_ratio(boo_boos.title, "Booboos") < 0.5, "precondition: the whole string is no match"
    assert matcher.numbering_match(farm, [booboos], series, episodes=episodes) is None


def test_the_refusal_says_which_episode_the_title_names(caplog):
    series, claimants, episodes = _incident()
    sleep = next(c for c in claimants if '"Sleep"' in c.title)
    sightseeing = next(e for e in episodes if e.title == "Sightseeing")

    with caplog.at_level("DEBUG", logger=matcher.log.name):
        matcher.numbering_match(sightseeing, [sleep], series, episodes=episodes)

    said = " ".join(r.getMessage() for r in caplog.records)
    assert "S01E04" in said and "Sleep" in said, said


# ── a small world for the rest ───────────────────────────────────────────────

SHOW = "Dilly Dale"


def _e(number, title, season=1, **kw):
    return episode(season=season, number=number, title=title, air="2010-01-01",
                   ident=season * 100 + number, **kw)


def _vid(title, number, season=1):
    return candidate(source="youtube", ident=f"v{season}-{number}-{title.replace(' ', '_')}",
                     title=f'{SHOW} "{title}" (S{season} E{number})', duration=600)


def _match(wanted, cand, episodes, **kw):
    return matcher.numbering_match(wanted, [cand], SHOW, listing=[cand], episodes=episodes, **kw)


# ── what is refused ──────────────────────────────────────────────────────────


def test_a_title_that_exactly_names_another_episode_is_refused():
    farm = _e(9, "Farm")
    eps = [_e(4, "Sleep", has_file=True), farm]
    claimant = _vid("Sleep", 9)

    assert _match(farm, claimant, None) is not None, "precondition: the number alone stands"
    assert _match(farm, claimant, eps) is None


def test_a_title_past_the_fuzzy_bar_of_another_episode_is_refused():
    farm = _e(9, "Farm")
    eps = [_e(4, "Snow Days", has_file=True), farm]
    claimant = _vid("Snow Day", 9)

    assert matcher.title_ratio("Snow Days", "Snow Day") >= 0.82, "precondition"
    assert _match(farm, claimant, eps) is None


def test_a_title_short_of_the_bar_names_nothing_and_the_number_stands():
    farm = _e(9, "Farm")
    eps = [_e(4, "Snow Days", has_file=True), farm]
    claimant = _vid("Snowy", 9)

    assert matcher.title_ratio("Snow Days", "Snowy") < 0.82, "precondition"
    assert _match(farm, claimant, eps) is not None


def test_the_bar_is_the_one_the_caller_passes():
    """fuzzy_threshold is the operator's, so it is the runner's to hand over."""
    farm = _e(9, "Farm")
    eps = [_e(4, "Snow Days", has_file=True), farm]

    close = _vid("Snow Day", 9)      # 0.94 against "Snow Days"
    assert _match(farm, close, eps, fuzzy_threshold=0.95) is not None
    assert _match(farm, close, eps, fuzzy_threshold=0.90) is None

    looser = _vid("Snowy", 9)        # 0.57
    assert _match(farm, looser, eps, fuzzy_threshold=0.82) is not None
    assert _match(farm, looser, eps, fuzzy_threshold=0.50) is None


def test_the_bar_is_inclusive_and_an_exact_title_needs_none():
    """A title exactly the bar's distance from another episode's is past it, as
    it is for fuzzy_match. And an exact title is a match whatever the bar is,
    so an operator who turns fuzzy matching off by setting it out of reach
    still has a title that says outright which episode it is refused."""
    farm = _e(9, "Farm")
    eps = [_e(4, "Snow Days", has_file=True), farm]
    on_the_line = matcher.title_ratio("Snow Days", "Snow Day")
    assert _match(farm, _vid("Snow Day", 9), eps, fuzzy_threshold=on_the_line) is None
    assert _match(farm, _vid("Snow Day", 9), eps, fuzzy_threshold=on_the_line + 0.001) is not None

    sleeps = [_e(4, "Sleep", has_file=True), farm]
    assert _match(farm, _vid("Sleep", 9), sleeps, fuzzy_threshold=1.5) is None


def test_the_show_name_comes_out_with_or_without_its_the_and_its_qualifier():
    """"The Dilly Dale" is what Sonarr calls it and "Dilly Dale" is what the
    channel does, and "(2025)" is TVDB telling two remakes apart. Neither is
    part of what the video is called."""
    farm = _e(9, "Farm")
    eps = [_e(4, "Sleep", has_file=True), farm]
    # the title a channel would give each: the qualifier stays in the title only
    # where names_series would insist on finding it there
    for show, called in {"The Dilly Dale": "Dilly Dale", "Dilly Dale (2025)": "Dilly Dale 2025",
                         "The Dilly Dale (AU)": "Dilly Dale"}.items():
        video = candidate(source="youtube", ident="x", title=f'{called} "Sleep" (S1 E9)', duration=600)
        assert matcher.numbering_match(farm, [video], show) is not None, f"{show}: precondition"
        assert matcher.numbering_match(farm, [video], show, episodes=eps) is None, show


def test_a_title_that_is_tvdbs_whole_two_name_string_names_that_episode():
    farm = _e(9, "Farm")
    both = _e(1, "Boo Boos (US); Doctors and Nurses (UK)")
    video = _vid("Boo Boos (US); Doctors and Nurses (UK)", 9)
    assert _match(farm, video, [both, farm]) is None


def test_the_whole_series_counts_not_only_the_episodes_still_wanted():
    """What the runner never handed over. A special, an unmonitored episode and
    one with a file are all episodes a video can be named after."""
    farm = _e(9, "Farm")
    claimant = _vid("Sleep", 9)
    for name, other in {
        "has a file": _e(4, "Sleep", has_file=True),
        "unmonitored": _e(4, "Sleep", monitored=False),
        "a special": _e(1, "Sleep", season=0, monitored=False),
        "in another season": _e(4, "Sleep", season=2),
    }.items():
        assert _match(farm, claimant, [other, farm]) is None, f"an episode that {name} was not counted"


# ── what is not ──────────────────────────────────────────────────────────────


def test_a_title_that_matches_its_own_episode_is_never_refused_for_matching_another_too():
    """The same title legitimately appearing twice. It matches both slots, and
    the number names one of them, so it is exactly where it says it is."""
    eps = [_e(5, "Christmas", season=1), _e(5, "Christmas", season=2)]
    claimant = _vid("Christmas", 5, season=2)
    assert _match(eps[1], claimant, eps) is not None


def test_near_duplicate_titles_do_not_refuse_each_other():
    """"Part 1" and "Part 2" are 0.83 alike, "Rescue" and "Rescue 2" 0.86: past
    the bar both ways, so each matches the other's slot as well as its own. A
    claimant is only refused when the episode its number names is not a match."""
    assert matcher.title_ratio("Part 2", "Part 1") >= 0.82, "precondition"
    assert matcher.title_ratio("Rescue 2", "Rescue") >= 0.82, "precondition"

    parts = [_e(1, "Part 1"), _e(2, "Part 2")]
    assert _match(parts[1], _vid("Part 1", 2), parts) is not None
    assert _match(parts[0], _vid("Part 2", 1), parts) is not None

    rescues = [_e(3, "Rescue"), _e(4, "Rescue 2")]
    assert _match(rescues[1], _vid("Rescue", 4), rescues) is not None
    assert _match(rescues[1], _vid("Rescue 2", 4), rescues) is not None
    assert _match(rescues[0], _vid("Rescue 2", 3), rescues) is not None


def test_a_title_that_matches_no_episode_is_not_refused():
    """The claimant has to name something. One that names nothing is what a
    channel that renames its uploads looks like, and the number is all there is."""
    eps = [_e(4, "Sleep", has_file=True), _e(9, "Farm")]
    assert _match(eps[1], _vid("Barnyard Bonanza", 9), eps) is not None


def test_a_channel_that_labels_names_no_episode_so_nothing_is_refused():
    """Junior Vets: 'Junior Vets | S1E1'. Once the show's name and the number are
    taken out there is no title left to name anything, and that is not a
    difference between this channel and TVDB having real titles."""
    eps = [_e(1, "Puppy Rescue"), _e(2, "Kitten Rescue"), _e(3, "Episode 3")]
    for title in ("Junior Vets | S1E1", "Junior Vets | S1E1 | FULL EPISODE | ZeeKay Education",
                  "Junior Vets S1E1"):
        label = candidate(source="youtube", ident="jv", title=title, duration=1600)
        hit = matcher.numbering_match(eps[0], [label], "Junior Vets", listing=[label], episodes=eps)
        assert hit is not None, title


def test_a_label_shaped_like_a_placeholder_names_nothing():
    """"Junior Vets | Episode 4 | S1E3": a label that is a number in words. It
    is 0.95 alike a real title of "Episode 4b" and still names nothing."""
    three = _e(3, "Puppy Rescue")
    eps = [_e(4, "Episode 4b"), three]
    label = candidate(source="youtube", ident="jv", title="Junior Vets | Episode 4 | S1E3", duration=600)

    assert matcher.title_ratio("Episode 4b", "Episode 4") >= 0.82, "precondition"
    assert matcher.numbering_match(three, [label], "Junior Vets", episodes=eps) is not None


def test_a_title_that_is_only_the_show_and_a_number_names_nothing():
    farm = _e(9, "Farm")
    bare = candidate(source="youtube", ident="bare", title=f"{SHOW} (S1 E9)", duration=600)
    assert matcher.numbering_match(farm, [bare], SHOW, episodes=[_e(4, "Sleep"), farm]) is not None


def test_a_placeholder_sonarr_title_opts_out():
    """"Episode 3" says nothing about which episode it is, so there is nothing
    for the claimant to disagree with — the case numbering was written for.
    Sonarr may well have real titles for the other episodes."""
    three = _e(3, "Episode 3")
    eps = [_e(4, "Sleep"), three]
    assert _match(three, _vid("Sleep", 3), eps) is not None


def test_a_placeholder_is_not_another_episode_a_title_can_name():
    """"Episode 4b" is 0.95 alike "Episode 4", and neither is a name."""
    farm = _e(3, "Farm")
    eps = [_e(4, "Episode 4"), farm]
    claimant = _vid("Episode 4b", 3)

    assert matcher.title_ratio("Episode 4", "Episode 4b") >= 0.82, "precondition"
    assert _match(farm, claimant, eps) is not None


def test_two_names_in_one_tvdb_title_only_split_where_tvdb_marks_them():
    """"X (US); Y (UK)" is TVDB's own convention for an episode with two names.
    A semicolon in an ordinary title is just punctuation, and splitting it
    would turn "Rock; Paper; Scissors" into three names it does not have."""
    farm = _e(9, "Farm")
    both = _e(1, "Boo Boos (US); Doctors and Nurses (UK)")
    assert _match(both, _vid("Doctors and Nurses", 1), [both, farm]) is not None
    assert _match(farm, _vid("Doctors and Nurses", 9), [both, farm]) is None

    game = _e(4, "Rock; Paper; Scissors")
    assert _match(farm, _vid("Paper", 9), [game, farm]) is not None


@pytest.mark.parametrize("title, piece", [
    # one piece of three carries a marker, and it is the middle one
    ("Rock; Paper (US); Scissors", "Paper"),
    # the first and the last do and the middle does not
    ("Rock (US); Paper; Scissors (UK)", "Paper"),
    # and the one that has it is the one a claimant is named for
    ("Rock; Paper (US); Scissors", "Rock"),
    ("Rock (US); Paper", "Paper"),
])
def test_a_semicolon_title_is_split_only_where_every_piece_carries_a_marker(title, piece):
    """"Every", and not "any": a marker on one piece of a title is no more a sign
    that TVDB is listing two names than the semicolon alone is. Split on that,
    and a title that is punctuated like a list of things has a name for each."""
    farm = _e(9, "Farm")
    game = _e(4, title)
    assert _match(farm, _vid(piece, 9), [game, farm]) is not None
    # whereas the whole of it, said as it is written, is that episode
    assert _match(farm, _vid(title, 9), [game, farm]) is None


@pytest.mark.parametrize("show, own, other, title", [
    # the slot's title is the show's name and a word, and another episode is the word
    ("Junior Vets", "Junior Vets Rescue", "Rescue", "Junior Vets Rescue S1E5"),
    ("Junior Vets", "Junior Vets Rescue", "Rescue", "Junior Vets Rescue (S1 E5)"),
    # the show's name and an apostrophe: "Franklin" comes out and "s big day" is left
    ("Franklin", "Franklin's Big Day", "Big Day", "Franklin's Big Day (S1E5)"),
    # printed twice, once as the channel's label and once inside the title
    ("Franklin", "Franklin's Big Day", "Big Day", "Franklin | Franklin's Big Day | S1E5"),
    # a title that is the slot's to within the fuzzy bar is where it says it is too
    ("Franklin", "Franklin's Big Day", "Big Day", "Franklin's Big Days (S1E5)"),
])
def test_a_title_that_is_its_own_slots_title_is_not_refused_for_what_is_left_of_it(
        show, own, other, title):
    """The show's name comes out of the title before another episode is looked for,
    so a slot whose own title begins with it loses it too: "Junior Vets Rescue"
    is 'rescue' once "Junior Vets" is gone, and S01E09 is "Rescue". The claimant
    is exactly the episode its number names. Only a title that does not match
    its own slot may be refused, and the slot is judged with the name left in."""
    five, nine = _e(5, own), _e(9, other)
    video = candidate(source="youtube", ident="x", title=title, duration=600)

    assert matcher.numbering_match(five, [video], show, listing=[video]) is not None, "precondition"
    assert matcher.numbering_match(five, [video], show, listing=[video], episodes=[five, nine]) is not None


def test_keeping_the_show_name_in_does_not_save_a_title_that_is_not_its_slots():
    """The other half of that: the whole title is only a second chance for the
    slot the number names. 'Franklin's Big Day (S1E9)' is nothing like "Franklin
    Goes Fishing", and it is 0.88 like S01E05's "Big Day" once the name is out."""
    fishing, big_day = _e(9, "Franklin Goes Fishing"), _e(5, "Big Day", has_file=True)
    video = candidate(source="youtube", ident="x", title="Franklin's Big Day (S1E9)", duration=600)

    assert matcher.numbering_match(fishing, [video], "Franklin", episodes=None) is not None
    assert matcher.numbering_match(fishing, [video], "Franklin", episodes=[fishing, big_day]) is None


def test_an_episode_called_after_the_show_is_not_what_every_title_of_the_show_names():
    """Only the slot gets the whole title. TVDB has a pilot or a special called
    "The Mr Men Show", and with the show's name left in, 'The Mr Men Show "Barn"
    (S1 E7)' is 0.86 like it: every title on the channel would name that one
    episode and be refused for it. The name is out when other episodes are
    looked for, so "Barn" names nothing and the number stands."""
    farm = _e(7, "Farm")
    pilot = _e(1, "The Mr Men Show", season=0, monitored=False)
    video = candidate(source="youtube", ident="x", title='The Mr Men Show "Barn" (S1 E7)', duration=600)

    assert matcher.title_ratio("The Mr Men Show", "The Mr Men Show Barn") >= 0.82, "precondition"
    assert matcher.numbering_match(farm, [video], "The Mr Men Show", episodes=[pilot, farm]) is not None


def test_the_show_name_comes_out_once_not_wherever_it_occurs():
    """"Junior Vets Rescue | Junior Vets" is the episode's own title with the
    channel's name after it. Taking the phrase out everywhere leaves 'rescue',
    which is S01E09, and refuses a video that is S01E05 to the letter. One
    removal leaves 'rescue junior vets': a miss, and a miss leaves the number
    standing, which is the safe way for this to be wrong."""
    five, nine = _e(5, "Junior Vets Rescue"), _e(9, "Rescue")
    video = candidate(source="youtube", ident="x", duration=600,
                      title="Junior Vets Rescue | Junior Vets | S1E5")

    assert matcher.numbering_match(five, [video], "Junior Vets", episodes=[five, nine]) is not None


# ── the number is read out of the title, and only the number ─────────────────


@pytest.mark.parametrize("title, left", [
    ('Dilly Dale "Sleep" (S1 E9)', 'Dilly Dale "Sleep" ( )'),                  # last
    ('Dilly Dale S1E9 "Sleep"', 'Dilly Dale "Sleep"'),                         # in the middle
    ("Dilly Dale - Season 1 Episode 9: Sleep", "Dilly Dale - : Sleep"),
    ("1x09 Dilly Dale Sleep", "Dilly Dale Sleep"),                             # first
    ("S1E9 Dilly Dale Sleep", "Dilly Dale Sleep"),
    ("Dilly Dale Sleep", "Dilly Dale Sleep"),                                  # none: as it came
    ("  Dilly Dale Sleep  ", "Dilly Dale Sleep"),
    ("", ""),
    (None, ""),
])
def test_strip_takes_out_the_number_and_keeps_everything_around_it(title, left):
    assert " ".join(numbering.strip(title).split()) == left


def test_strip_takes_out_what_parse_read_and_no_more():
    """Two claims in one title: parse() acts on the more explicit spelling, so
    that is the one that goes and the other stays where it was."""
    title = "Dilly Dale S1E9 also 2x03"
    assert numbering.parse(title) == (1, 9)
    assert "S1E9" not in numbering.strip(title) and "2x03" in numbering.strip(title)


@pytest.mark.parametrize("title", [
    'Dilly Dale S1E9 "Sleep"',
    "Dilly Dale - Season 1 Episode 9: Sleep",
    "1x09 Dilly Dale Sleep",
    "S1E9 Dilly Dale Sleep",
])
def test_a_number_ahead_of_the_name_is_taken_out_before_the_name_is_read(title):
    """Every title above puts the number last, and a strip() that dropped
    whatever followed it would pass them all. These would lose the show's name
    and everything after the number, and 'Sleep' would go with them."""
    farm = _e(9, "Farm")
    eps = [_e(4, "Sleep", has_file=True), farm]
    video = candidate(source="youtube", ident="x", title=title, duration=600)

    assert numbering.parse(title) == (1, 9), "precondition"
    assert matcher.numbering_match(farm, [video], SHOW, listing=[video]) is not None, "precondition"
    assert matcher.numbering_match(farm, [video], SHOW, listing=[video], episodes=eps) is None


# ── one of several claimants ─────────────────────────────────────────────────


def test_a_refused_claimant_can_leave_one_that_names_the_episode_and_it_stands():
    """Two videos claim S1E9, one of them named for S1E4. Two claimants of one
    number are a coin toss and nothing is taken, until the one named for another
    episode is refused. The other one is called "Farm", which is what S01E09
    is, and its number and its name say the same thing."""
    farm = _e(9, "Farm")
    eps = [_e(4, "Sleep", has_file=True), farm]
    sleep, real = _vid("Sleep", 9), _vid("Farm", 9)

    assert matcher.numbering_match(farm, [sleep, real], SHOW, listing=[sleep, real]) is None, "precondition"
    hit = matcher.numbering_match(farm, [sleep, real], SHOW, listing=[sleep, real], episodes=eps)
    assert hit is not None and hit[0] is real


def test_a_refused_claimant_does_not_hand_its_number_to_one_that_only_labels():
    """Same two claimants, but the second is 'Dilly Dale | S1E9': a label, which
    names nothing. Two claimants of one number are a coin toss. The first has just
    shown this listing's numbers are not TVDB's, so the label is not promoted into a grab
    on its number alone. The list only ever makes a match harder to get except
    where the survivor's own title vouches for the slot."""
    farm = _e(9, "Farm")
    eps = [_e(4, "Sleep", has_file=True), farm]
    sleep = _vid("Sleep", 9)
    labels = [candidate(source="youtube", ident="lbl", title=f"{SHOW} | S1E9", duration=600),
              candidate(source="youtube", ident="unrelated", title=f'{SHOW} "Barnyard Bonanza" (S1 E9)',
                        duration=600)]

    for survivor in labels:
        both = [sleep, survivor]
        assert matcher.numbering_match(farm, both, SHOW, listing=both) is None, "precondition"
        assert matcher.numbering_match(farm, both, SHOW, listing=both, episodes=eps) is None, survivor.title
        assert matcher.numbering_match(farm, [survivor], SHOW, listing=both, episodes=eps) is not None, \
            "alone, the same video stands"


def test_two_claimants_that_are_each_refused_take_nothing():
    farm = _e(9, "Farm")
    eps = [_e(4, "Sleep", has_file=True), _e(5, "Snow", has_file=True), farm]
    both = [_vid("Sleep", 9), _vid("Snow", 9)]

    assert matcher.numbering_match(farm, both, SHOW, listing=both, episodes=eps) is None


# ── the older promises ───────────────────────────────────────────────────────


def _classic(name):
    return candidate(source="youtube", ident=f"c{name}", title=f"Mr Men, {name}", duration=450)


def _reboot(season, number, name):
    return candidate(source="youtube", ident=f"r{season}{number}",
                     title=f'The Mr Men Show "{name}" (S{season} E{number})', duration=664)


def _named(season, number, title):
    return episode(season=season, number=number, title=title, air="1974-01-01",
                   ident=season * 100 + number)


def test_the_classic_series_still_refuses_the_reboots_numbers():
    """The reboot's 'The Mr Men Show "Flying" (S1 E1)' contains both words of
    "Mr Men", so names_series lets it claim a classic slot, and it is the
    listing's better answer that stops it. Handing over the series changes
    nothing about that."""
    classic_eps = [_named(1, 1, "Mr Happy"), _named(1, 2, "Mr Silly")]
    listing = [_reboot(1, 1, "Flying"), _classic("Mr Happy"), _classic("Mr Silly")]

    for eps in (None, classic_eps):
        assert matcher.numbering_match(classic_eps[0], listing, "Mr Men", episodes=eps) is None

    right = candidate(source="youtube", ident="ok", title="Mr Men, Mr Happy (S1 E1)", duration=450)
    hit = matcher.numbering_match(classic_eps[0], [right, _reboot(1, 1, "Flying")], "Mr Men",
                                  episodes=classic_eps)
    assert hit is not None and hit[0].title == "Mr Men, Mr Happy (S1 E1)"


def test_the_reboots_number_still_stands_when_nothing_in_sight_argues():
    """The documented limit of the listing rule, unchanged: with none of the
    classic titles anywhere in the window and none of them in the video's own
    title either, there is nothing to name."""
    happy = _named(1, 1, "Mr Happy")
    assert matcher.numbering_match(happy, [_reboot(1, 1, "Flying")], "Mr Men",
                                   episodes=[happy, _named(1, 2, "Mr Silly")]) is not None


def test_stated_numbering_from_a_source_is_believed_when_its_title_agrees():
    """CuriosityStream states 'Episode 3' and the config states the season. The
    title is a real one, and where it is the numbered episode's it is fine."""
    three = _e(3, "The Deep")
    deep = candidate(source="curiositystream", ident="cs3", title="The Deep", numbering=(1, 3))
    assert matcher.numbering_match(three, [deep], None, episodes=[_e(1, "Lost Cities"), three]) is not None


def test_stated_numbering_is_believed_when_sonarr_has_no_titles():
    """The case the key is for: TVDB says 'Episode 3' and the source says 'Episode 3'."""
    three = _e(3, "Episode 3")
    deep = candidate(source="curiositystream", ident="cs3", title="The Deep", numbering=(1, 3))
    eps = [_e(1, "Episode 1"), _e(2, "Episode 2"), three]
    assert matcher.numbering_match(three, [deep], None, episodes=eps) is not None


def test_stated_numbering_is_believed_when_its_title_names_nothing_in_sonarr():
    three = _e(3, "Lost Cities")
    deep = candidate(source="curiositystream", ident="cs3", title="The Deep", numbering=(1, 3))
    assert matcher.numbering_match(three, [deep], None, episodes=[_e(1, "Sleep"), three]) is not None


def test_stated_numbering_is_refused_too_when_its_own_title_names_a_different_episode():
    """A wrong `season:` on a CuriosityStream entry claims every episode of the
    collection by number, and the collection's titles are real ones."""
    three = _e(3, "Lost Cities")
    deep = candidate(source="curiositystream", ident="cs3", title="The Deep", numbering=(1, 3))
    assert matcher.numbering_match(three, [deep], None, episodes=[_e(7, "The Deep"), three]) is None


def test_a_wrong_season_is_caught_only_where_the_collections_titles_are_tvdbs():
    """What the README, config.example.yml, manage.sourceable and
    claimed_numbering all say about a wrong CuriosityStream `season:`, said
    once as behaviour. The title check is a net under it and not a guard: a
    collection of the right series under the wrong season is refused row by
    row, and a collection of some other show under any season is not, because
    none of its titles is an episode Sonarr has."""
    one = [_e(n, t, season=1) for n, t in enumerate(["Lost Cities", "The Deep", "Sky Roads"], 1)]
    two = [_e(n, t, season=2) for n, t in enumerate(["Ice Worlds", "Salt Flats", "The Canyon"], 1)]
    episodes = one + two

    def collection(titles, season):
        return [candidate(source="curiositystream", ident=f"cs{season}-{n}", title=t,
                          numbering=(season, n)) for n, t in enumerate(titles, 1)]

    def believed(wanted, cands):
        # each claimant is asked alone, so that what refuses one can only be its
        # own title: with the rest of the collection as the listing, the video
        # that looks most like an episode is sometimes another row's, and
        # _outranked_by_title would answer for some of these
        return [matcher.numbering_match(ep, [c], None, listing=[c], episodes=episodes) is not None
                for ep, c in zip(wanted, cands)]

    seasons_titles = [e.title for e in two]
    assert believed(two, collection(seasons_titles, 2)) == [True, True, True], "the right season"
    assert believed(one, collection(seasons_titles, 1)) == [False, False, False], "the wrong one"

    another_show = ["Reef Sharks", "Night Trains", "The Long Road"]
    assert believed(one, collection(another_show, 1)) == [True, True, True], "not this series' titles"


def test_callers_with_no_list_are_unchanged():
    farm = _e(9, "Farm")
    claimant = _vid("Sleep", 9)
    for nothing in (None, []):
        assert _match(farm, claimant, nothing) is not None


def test_the_check_is_only_paid_when_something_claims_the_number(monkeypatch):
    """A channel that names its episodes claims nothing, and that is most of them."""
    asked = []
    real = matcher._title_names
    monkeypatch.setattr(matcher, "_title_names",
                        lambda *a, **kw: asked.append(1) or real(*a, **kw))
    farm = _e(9, "Farm")
    eps = [_e(4, "Sleep"), farm]

    plain = candidate(source="youtube", ident="p", title=f"{SHOW} Sleep", duration=600)
    assert matcher.numbering_match(farm, [plain], SHOW, episodes=eps) is None
    assert asked == []

    matcher.numbering_match(farm, [_vid("Sleep", 9)], SHOW, episodes=eps)
    assert asked == [1]


# ── the runner has to hand it over ───────────────────────────────────────────


class _Listing:
    """A source that lists exactly what it was handed."""

    def __init__(self, cands):
        self.name = "youtube"
        self._cands = cands
        self.ytdl_opts = {}

    def enumerate(self, limit):
        return self._cands

    def resolve(self, cand):
        return cand


class _Sonarr:
    """Sonarr as the runner sees it: the whole series, and wanted() out of it."""

    def __init__(self, episodes, series_title):
        self.all = episodes
        self.series = {"id": 7, "tvdbId": 85545, "title": series_title, "monitored": True}
        self.episodes_calls = 0

    def series_by_tvdb(self, tvdb_id):
        return self.series

    def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
        return _wanted(self.all)

    def episodes(self, series_id):
        assert series_id == self.series["id"], "the list of some other series"
        self.episodes_calls += 1
        return list(self.all)


def _run(tmp_path, monkeypatch, sonarr, *listings, queue=None, **overrides):
    """Run the series once, dry, against these listings. Returns (results, plans)."""
    cfg = Config(
        sonarr_url="http://sonarr.invalid", sonarr_api_key="key",
        staging_dir=tmp_path / "staging", sonarr_staging_dir="/downloads/reefarr",
        series=[SeriesSpec(tvdb_id=85545, sources=[
            SourceSpec(type="youtube", options={"url": f"https://example.invalid/{n}", "label": f"list {n}"})
            for n, _ in enumerate(listings)])],
        probe_cache=tmp_path / "probe-cache.json", catalogue_cache=tmp_path / "catalogue-cache.json",
        **overrides,
    )
    built = iter([_Listing(cands) for cands in listings])
    monkeypatch.setattr(runner_mod, "build", lambda *a, **kw: next(built))
    runner = Runner(cfg, sonarr, dry_run=True, verify_parse=False, queue=queue)
    plans, real = [], runner._plan
    runner._plan = lambda *a, **kw: plans.append(real(*a, **kw)) or plans[-1]
    return runner.run(), plans


def test_the_runner_hands_the_matcher_the_whole_series(tmp_path, monkeypatch):
    """The incident, end to end: the two playlists' eight claimants, a Sonarr
    whose full list has the episodes they are named after, and nothing planned."""
    series, claimants, episodes = _incident()
    sonarr = _Sonarr(episodes, series)

    results, plans = _run(tmp_path, monkeypatch, sonarr, claimants[:4], claimants[4:])

    assert plans[0].assignments == {}
    assert sorted(r.status for r in results) == ["no-match"] * 8
    assert sonarr.episodes_calls == 1


def test_it_is_the_full_list_that_does_it(tmp_path, monkeypatch):
    """Same run, but the Sonarr behind it can only say what is wanted, so the
    matcher sees no episode with a file. All eight are believed again, which is
    what shows the refusal above came from the episodes with files."""
    series, claimants, episodes = _incident()
    sonarr = _Sonarr(episodes, series)
    sonarr.episodes = lambda series_id: _wanted(episodes)

    _results, plans = _run(tmp_path, monkeypatch, sonarr, claimants)

    assert len(plans[0].assignments) == 8
    assert {strategy for _cand, strategy in plans[0].assignments.values()} == {"numbering"}


def test_the_runner_asks_sonarr_only_when_something_claims_a_number(tmp_path, monkeypatch):
    """One more request per series is cheap and a request per series that never
    needed it is a habit. A channel that names its episodes claims no numbers."""
    farm = _e(9, "Farm")
    sonarr = _Sonarr([_e(4, "Sleep", has_file=True), farm], SHOW)
    plain = [candidate(source="youtube", ident="p1", title=f"{SHOW} Sleep", duration=600),
             candidate(source="youtube", ident="p2", title="Something Else", duration=600)]

    _run(tmp_path, monkeypatch, sonarr, plain)

    assert sonarr.episodes_calls == 0


def test_a_number_no_wanted_episode_is_waiting_on_costs_no_request(tmp_path, monkeypatch):
    """The gate is "a wanted episode's number is claimed", not "some number is"."""
    sonarr = _Sonarr([_e(4, "Sleep", has_file=True), _e(9, "Farm")], SHOW)

    _run(tmp_path, monkeypatch, sonarr, [_vid("Snow", 5, season=3)])

    assert sonarr.episodes_calls == 0


def test_the_download_queue_path_hands_the_list_over_too(tmp_path, monkeypatch):
    """The fetch loop runs with a download queue, and _run_series plans in a
    second place when one is attached."""
    from test_queue_runner import FakeQueue

    series, claimants, episodes = _incident()
    sonarr = _Sonarr(episodes, series)

    results, plans = _run(tmp_path, monkeypatch, sonarr, claimants, queue=FakeQueue())

    assert plans[0].assignments == {}
    assert sorted(r.status for r in results) == ["no-match"] * 8
    assert sonarr.episodes_calls == 1


def test_the_runner_asks_once_however_many_sources_claim(tmp_path, monkeypatch):
    farm = _e(9, "Farm")
    sonarr = _Sonarr([_e(4, "Sleep", has_file=True), farm], SHOW)

    _results, plans = _run(tmp_path, monkeypatch, sonarr, [_vid("Sleep", 9)], [_vid("Sleep", 9)])

    assert plans[0].assignments == {}
    assert sonarr.episodes_calls == 1


def test_the_runner_passes_the_operators_fuzzy_bar(tmp_path, monkeypatch):
    farm = _e(9, "Farm")
    eps = [_e(4, "Snow Days", has_file=True), farm]
    claimant = _vid("Snow Day", 9)  # 0.94 against "Snow Days"

    _results, plans = _run(tmp_path / "default", monkeypatch, _Sonarr(eps, SHOW), [claimant])
    assert plans[0].assignments == {}, "the default bar is 0.82"

    _results, plans = _run(tmp_path / "strict", monkeypatch, _Sonarr(eps, SHOW), [claimant],
                           fuzzy_threshold=0.95)
    assert farm.id in plans[0].assignments, "a stricter bar leaves 0.94 short of a match"


# ── a stated number that is not a pair of ints ───────────────────────────────


def _stated(title, number, ident="cs9"):
    """What CuriosityStream hands over: the season came off the config and the
    number off the API, and the title is a real one."""
    return candidate(source="curiositystream", ident=ident, title=title, numbering=number,
                     duration=600)


@pytest.mark.parametrize("odd", [[1, 9], (1, [9]), "1x9", 19])
def test_a_number_that_is_not_a_tuple_of_two_ints_never_stops_the_cycle(tmp_path, monkeypatch, odd):
    """A list is not hashable, and nothing this program lists states a number as
    one: the catalogue cache reads a stated [1, 9] back as (1, 9). Whatever hands
    the runner a number like these all the same, the question "is anything
    waiting on it" is answered no, as numbering_match would have, and not by
    raising."""
    farm = _e(9, "Farm")
    sonarr = _Sonarr([_e(4, "Sleep", has_file=True), farm], SHOW)
    weird = _stated("The Deep", odd)

    _results, plans = _run(tmp_path, monkeypatch, sonarr, [weird])

    assert plans[0].assignments == {}
    # answered no: nothing waits on it, so the series' whole list is not asked for
    assert sonarr.episodes_calls == 0


# ── the pointers ─────────────────────────────────────────────────────────────


def test_the_docstrings_point_at_matcher_functions_that_exist():
    """The refusal is documented in one place and pointed at from two others,
    and the function that holds it can be renamed with both pointers left
    behind. A maintainer follows a pointer by grepping for it."""
    import re

    root = Path(matcher.__file__).parent
    pointed_at = set()
    for name in ("matcher.py", "numbering.py"):
        text = (root / name).read_text(encoding="utf-8")
        pointed_at |= set(re.findall(r"\bmatcher\.(_[a-z][a-z_]*)", text))
        if name == "matcher.py":
            pointed_at |= set(re.findall(r"\bsee (_[a-z][a-z_]*)", text))

    assert "_title_names" in pointed_at, "the pointers this test is about have moved"
    assert [n for n in sorted(pointed_at) if not hasattr(matcher, n)] == []


def test_prose_that_says_nothing_checks_a_season_admits_the_title_check():
    """A wrong CuriosityStream `season:` claims every episode of its collection
    by number, and the title check catches some of them (see
    test_a_wrong_season_is_caught_only_where_the_collections_titles_are_tvdbs).
    A place that says nothing checks it, or says so a sentence before it names
    the check, tells somebody deciding whether to relax auto_source's season
    rule that there is no net at all. Each place that
    says it has to say what the net is, or that it is partial, in the same
    breath: a unit here is a paragraph, or the whole of claimed_numbering's
    docstring, which makes its point over three."""
    import inspect
    import re

    root = Path(matcher.__file__).parent.parent
    saying = re.compile(r"nothing (?:here )?checks|needs no guard", re.I)
    naming_it = re.compile(r"title check|_title_names", re.I)

    def units(name):
        text = (root / name).read_text(encoding="utf-8").replace("\r\n", "\n")
        if name == "reefarr/matcher.py":
            yield inspect.getdoc(matcher.claimed_numbering)
            return
        for para in re.split(r"\n\s*\n", text):
            # what a comment or a docstring wraps around, joined back up
            yield " ".join(re.sub(r"(?m)^\s*#+ ?", "", para).split())

    docs = sorted(path.relative_to(root).as_posix()
                  for path in [root / "README.md", *(root / "docs").glob("**/*.md")])
    found = []
    for name in (*docs, "config.example.yml", "reefarr/manage.py", "reefarr/matcher.py"):
        for unit in units(name):
            if "season" in unit and saying.search(unit):
                found.append(name)
                assert naming_it.search(unit), f"{name} says nothing checks a season: {unit[:120]!r}"
    # the places that say it: if one stops matching this test has stopped
    # reading it, which is how the pointers test above is guarded
    assert sorted(found) == sorted([
        "docs/matching.md", "docs/scanning.md", "docs/sources/curiositystream.md",
        "config.example.yml", "reefarr/manage.py", "reefarr/matcher.py",
    ])
    # and the one that contradicted itself: "nothing checks it" beside the check
    for name in docs:
        assert not re.search(r"nothing checks it\b", (root / name).read_text(encoding="utf-8")), name
