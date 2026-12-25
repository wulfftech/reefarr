"""A premiere only a fuzzy title names gives way to a later source's exact one.

Runner._plan parks each source's premieres and takes what is parked only once
every source has been looked at. A premiere a free key names (an exact title, a
number the listing printed) holds its episode against every source's date and
fuzzy passes; one only a fuzzy title names is a guess and holds nothing. So an
earlier source's guess is what a later source's free-key premiere replaces:

    episode   "Foo Show Part 5"   air 2026-08-17
    source A  "Foo Show Part 5x"  upcoming    -> fuzzy, parked, holds nothing
    source B  "Foo Show Part 5"   upcoming    -> exact: takes the row, holds
              "Foo Show Part 4"   aired 2026-08-16

If the guess kept the row, B's exact premiere would hold nothing, the date pass
would find 'Part 4' one day before the air date, and it would be grabbed as
S01E05. The hold is there to stop exactly that.

Pinned here:

* the exact premiere in the later source replaces the fuzzy one and holds
* the same for a number the listing printed
* the same video in both listings: the second one's title is what upgrades the
  guess parked from the first
* the mirror: an exact premiere first keeps the hold against a fuzzy one after
  it, and a fuzzy one does not replace another fuzzy one
* of two premieres that hold, the first stays, whichever key each one holds by
* one premiere is one episode's wait. A guess for another episode does not keep
  a free-key claim out (fuzzy_match picks the best video for an episode, so the
  neighbour walked first is the one that guesses): the claim takes the video and
  holds. Another episode's hold is never taken, and one guess does not take
  another's video. A playable copy taking an episode frees what was parked for it
* a playable copy still beats either premiere (the hold is against the date and
  fuzzy passes only), and title_strip is how a channel's own "(full episode)"
  upload becomes that copy, which is the way a cancelled premiere is got round
"""

from __future__ import annotations

from helpers import episode
from test_probecache import make_runner, queue_listing

from reefarr.config import SeriesSpec, SourceSpec
from reefarr.probecache import cache_key

FOO = "Foo Show Part 5"
AIR = "2026-08-17"


def _two_sources() -> SeriesSpec:
    return SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="youtube", options={"url": "https://example.invalid/a"}),
        SourceSpec(type="youtube", options={"url": "https://example.invalid/b"}),
    ])


def _one_source(**options) -> SeriesSpec:
    return SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="youtube", options={"url": "https://example.invalid/a", **options})])


def _playlist_and_its_channel() -> SeriesSpec:
    """One video in both listings, and only the channel's has a title_strip."""
    return SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="youtube", options={"url": "https://example.invalid/a"}),
        SourceSpec(type="youtube", options={"url": "https://example.invalid/b", "title_strip": " xx"}),
    ])


def _premiere(ident: str, title: str) -> dict:
    return {"id": ident, "title": title, "url": f"https://y/watch?v={ident}",
            "live_status": "is_upcoming"}


def _aired(ident: str, title: str) -> dict:
    return {"id": ident, "title": title, "url": f"https://y/watch?v={ident}"}


def _neighbour_probe(ydl) -> None:
    """What the date pass would learn about 'Part 4', if it were let run."""
    ydl.queue.append({"upload_date": "20260816", "duration": 1800})


# ── the exact premiere comes second ──────────────────────────────────────────


def test_a_later_exact_premiere_replaces_an_earlier_fuzzy_one_and_holds(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode(title=FOO, air=AIR)
    queue_listing(ydl, [_premiere("p1", "Foo Show Part 5x")])
    queue_listing(ydl, [_premiere("p2", FOO), _aired("r4", "Foo Show Part 4")])
    _neighbour_probe(ydl)

    plan = runner._plan(_two_sources(), [ep])

    cand, strategy = plan.assignments[ep.id]
    assert (cand.id, strategy) == ("p2", "title-exact")
    assert runner.probes_used == 0  # 'Part 4' was never asked about
    assert runner.cache.lookup(cache_key("youtube", "r4"), retry_days=7) is None


def test_a_later_numbered_premiere_replaces_an_earlier_fuzzy_one_and_holds(tmp_path, ydl):
    """The same pair by the other free key. The neighbour has to be one the
    numbering pass leaves alone (its title looks nothing like the episode) so
    that only the date pass could reach for it."""
    runner = make_runner(tmp_path)
    ep = episode(season=1, number=5, title="Something Else Entirely", air=AIR)
    queue_listing(ydl, [_premiere("p1", "Something Else Entirelyx")])
    queue_listing(ydl, [_premiere("p2", "Test Show S1E5"), _aired("r4", "Wholly Unrelated")])
    _neighbour_probe(ydl)

    plan = runner._plan(_two_sources(), [ep], "Test Show")

    cand, strategy = plan.assignments[ep.id]
    assert (cand.id, strategy) == ("p2", "numbering")
    assert runner.probes_used == 0


# ── the exact premiere comes first ───────────────────────────────────────────


def test_an_earlier_exact_premiere_keeps_its_hold_against_a_later_fuzzy_one(tmp_path, ydl):
    """The mirror. The later source's guess neither takes the row nor releases
    the hold, so 'Part 4' in that same source is still kept out."""
    runner = make_runner(tmp_path)
    ep = episode(title=FOO, air=AIR)
    queue_listing(ydl, [_premiere("p1", FOO)])
    queue_listing(ydl, [_premiere("p2", "Foo Show Part 5x"), _aired("r4", "Foo Show Part 4")])
    _neighbour_probe(ydl)

    plan = runner._plan(_two_sources(), [ep])

    cand, strategy = plan.assignments[ep.id]
    assert (cand.id, strategy) == ("p1", "title-exact")
    assert runner.probes_used == 0


def test_of_two_numbered_premieres_the_first_stays(tmp_path, ydl):
    """Pass 1c's numbering half is its own call, and it walks the episodes no
    premiere holds. Both listings' premieres print the number the episode is
    waiting on, and the row keeps naming the first."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    ep = episode(season=1, number=5, title="Something Else Entirely", air=AIR)
    queue_listing(ydl, [_premiere("p1", "Test Show S1E5")])
    queue_listing(ydl, [_premiere("p2", "Test Show S1E5 encore")])

    plan = runner._plan(_two_sources(), [ep], "Test Show")

    cand, strategy = plan.assignments[ep.id]
    assert (cand.id, strategy) == ("p1", "numbering")
    assert runner.probes_used == 0


def test_a_numbered_premiere_does_not_replace_an_earlier_exact_one(tmp_path, ydl):
    """The two free keys are separate calls in pass 1c and share one hold."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    ep = episode(season=1, number=5, title=FOO, air=AIR)
    queue_listing(ydl, [_premiere("p1", FOO)])
    queue_listing(ydl, [_premiere("p2", "Test Show S1E5")])

    plan = runner._plan(_two_sources(), [ep], "Test Show")

    cand, strategy = plan.assignments[ep.id]
    assert (cand.id, strategy) == ("p1", "title-exact")
    assert runner.probes_used == 0


def test_an_exact_premiere_does_not_replace_an_earlier_numbered_one(tmp_path, ydl):
    runner = make_runner(tmp_path, max_probes_per_run=0)
    ep = episode(season=1, number=5, title=FOO, air=AIR)
    queue_listing(ydl, [_premiere("p1", "Test Show S1E5")])
    queue_listing(ydl, [_premiere("p2", FOO)])

    plan = runner._plan(_two_sources(), [ep], "Test Show")

    cand, strategy = plan.assignments[ep.id]
    assert (cand.id, strategy) == ("p1", "numbering")
    assert runner.probes_used == 0


def test_a_later_fuzzy_premiere_does_not_replace_an_earlier_fuzzy_one(tmp_path, ydl):
    """Only a free key replaces a guess. One guess after another leaves the
    first, the one the row already names."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    ep = episode(title=FOO, air=AIR)
    queue_listing(ydl, [_premiere("p1", "Foo Show Part 5x")])
    queue_listing(ydl, [_premiere("p2", "Foo Show Part 5y")])

    plan = runner._plan(_two_sources(), [ep])

    cand, strategy = plan.assignments[ep.id]
    assert cand.id == "p1" and strategy.startswith("title-fuzzy")


# ── the same video in both listings ──────────────────────────────────────────


def test_the_same_video_under_a_title_that_now_matches_upgrades_its_own_guess(tmp_path, ydl):
    """A playlist and the channel it came from list one video, and one of them
    has a title_strip. The guess parked from the first listing is that video's
    own, so the second listing's exact title upgrades it to a hold instead of
    finding it spoken for. Left a guess, the date pass would give 'Part 4' the
    episode."""
    runner = make_runner(tmp_path)
    ep = episode(title=FOO, air=AIR)
    queue_listing(ydl, [_premiere("p1", "Foo Show Part 5 xx")])
    queue_listing(ydl, [_premiere("p1", "Foo Show Part 5 xx"), _aired("r4", "Foo Show Part 4")])
    _neighbour_probe(ydl)

    plan = runner._plan(_playlist_and_its_channel(), [ep])

    cand, strategy = plan.assignments[ep.id]
    assert (cand.id, strategy) == ("p1", "title-exact")
    assert runner.probes_used == 0


def test_the_same_video_upgraded_by_a_number_still_asks_sonarr_for_the_whole_list(tmp_path, ydl):
    """The list is what stops a video whose own title names an episode Sonarr
    already has from being taken for the wanted one its number happens to name.
    It is fetched when a premiere claims a number a wanted episode waits on, and
    the claimant here is the very video the episode has parked as a guess."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    ep = episode(season=1, number=5, title="Something Else Entirely", air=AIR)
    asked = []
    queue_listing(ydl, [_premiere("p1", "Something Else Entirelyx")])
    queue_listing(ydl, [_premiere("p1", "Test Show S1E5")])

    plan = runner._plan(_two_sources(), [ep], "Test Show", lambda: asked.append(1) or [ep])

    cand, strategy = plan.assignments[ep.id]
    assert (cand.id, strategy) == ("p1", "numbering")
    assert asked == [1]


# ── what the replacement leaves behind ───────────────────────────────────────


def test_the_premiere_a_hold_displaced_can_be_the_wait_for_another_episode(tmp_path, ydl):
    """One premiere is one episode's wait, and while p1 is parked for Part 5 it
    is not offered to Part 6. Once p2 has replaced it there, p1 is nobody's, and
    Part 6 (which p1 also resembles) is where the last pass parks it. Only a
    video both listings carry (a playlist and the channel it came from) is in
    front of a second source to be offered again, so source B lists p1 too."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    five = episode(number=23, title=FOO, air=AIR)
    six = episode(number=24, title="Foo Show Part 6", air="2026-08-24")
    queue_listing(ydl, [_premiere("p1", "Foo Show Part 5x")])
    queue_listing(ydl, [_premiere("p1", "Foo Show Part 5x"), _premiere("p2", FOO)])

    plan = runner._plan(_two_sources(), [five, six])

    assert plan.assignments[five.id][0].id == "p2"
    assert plan.assignments[six.id][0].id == "p1"


def test_a_premiere_that_holds_one_episode_is_not_also_the_wait_for_another(tmp_path, ydl):
    """One premiere is one episode's wait. The uploader retitled it between two
    listings, so the second one names Part 6 exactly, but the first one named
    Part 5 exactly and holds it: Part 6 is left with nothing to wait on."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    five = episode(number=23, title=FOO, air=AIR)
    six = episode(number=24, title="Foo Show Part 6", air="2026-08-24")
    queue_listing(ydl, [_premiere("p1", FOO)])
    queue_listing(ydl, [_premiere("p1", "Foo Show Part 6")])

    plan = runner._plan(_two_sources(), [five, six])

    assert plan.assignments[five.id][0].id == "p1"
    assert six.id not in plan.assignments


def test_a_numbered_claim_does_not_take_the_premiere_another_episode_holds(tmp_path, ydl):
    """The same by the other free key: the second listing prints the number Part 6
    is waiting on, on the video the first listing named Part 5 exactly."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    five = episode(season=1, number=5, title=FOO, air=AIR)
    six = episode(season=1, number=6, title="Wholly Unrelated", air="2026-08-24")
    queue_listing(ydl, [_premiere("p1", FOO)])
    queue_listing(ydl, [_premiere("p1", "Test Show S1E6")])

    plan = runner._plan(_two_sources(), [five, six], "Test Show")

    assert plan.assignments[five.id][0].id == "p1"
    assert six.id not in plan.assignments


def test_two_episodes_do_not_both_guess_at_one_premiere(tmp_path, ydl):
    """A guess for one episode is spoken for as far as another guess goes, even
    though it holds nothing: Part 6 resembles 'Foo Show Part 5x' too, and one
    premiere is not two rows saying 'waiting' for the same video."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    five = episode(number=23, title=FOO, air=AIR)
    six = episode(number=24, title="Foo Show Part 6", air="2026-08-24")
    queue_listing(ydl, [_premiere("p1", "Foo Show Part 5x")])

    plan = runner._plan(_one_source(), [five, six])

    assert plan.assignments[five.id][0].id == "p1"
    assert six.id not in plan.assignments


# ── a guess for another episode ──────────────────────────────────────────────


def _part_four_and_five():
    return (episode(number=22, title="Foo Show Part 4", air="2026-08-10"),
            episode(number=23, title=FOO, air=AIR))


def test_a_guess_for_the_neighbour_does_not_keep_the_exact_claim_out(tmp_path, ydl):
    """Part 4 is walked first, and fuzzy_match picks the best video for an
    episode and not the best episode for a video, so 'Foo Show Part 5 xx' is
    parked as Part 4's guess. The channel's listing strips the suffix and names
    it Part 5 exactly, beside an aired 'Part 4 re-upload' from the day before
    Part 5's air date. The exact claim takes the video from the guess and holds
    Part 5, and 'Part 4' is not grabbed as S01E05."""
    runner = make_runner(tmp_path)
    four, five = _part_four_and_five()
    queue_listing(ydl, [_premiere("x", "Foo Show Part 5 xx")])
    queue_listing(ydl, [_premiere("x", "Foo Show Part 5 xx"),
                        _aired("r4", "Foo Show Part 4 re-upload")])
    _neighbour_probe(ydl)

    plan = runner._plan(_playlist_and_its_channel(), [four, five])

    cand, strategy = plan.assignments[five.id]
    assert (cand.id, strategy) == ("x", "title-exact")
    # nobody has 'Part 4' as S01E05, and the video is not two rows' wait
    named = [c.id for c, _ in plan.assignments.values()]
    assert "r4" not in named
    assert named.count("x") == 1


def test_the_video_a_claim_took_from_a_guess_is_not_left_as_that_guess_too(tmp_path, ydl):
    """One premiere is one episode's wait. With nothing else to offer Part 4,
    the guess that gave way leaves it with no row, and not a second one for the
    video Part 5 now holds."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    four, five = _part_four_and_five()
    queue_listing(ydl, [_premiere("x", "Foo Show Part 5 xx")])
    queue_listing(ydl, [_premiere("x", "Foo Show Part 5 xx")])

    plan = runner._plan(_playlist_and_its_channel(), [four, five])

    assert plan.assignments[five.id][0].id == "x"
    assert four.id not in plan.assignments


def test_a_numbered_claim_takes_the_video_from_a_guess_for_another_episode(tmp_path, ydl):
    """The other free key, through pass 1c's numbering half. The video that the
    playlist's title only fuzzily gave to Part 4 is the number 5 the channel's
    listing prints."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    four = episode(season=1, number=4, title="Foo Show Part 4", air="2026-08-10")
    five = episode(season=1, number=5, title="Wholly Unrelated", air=AIR)
    queue_listing(ydl, [_premiere("x", "Foo Show Part 5 xx")])
    queue_listing(ydl, [_premiere("x", "Test Show S1E5")])

    plan = runner._plan(_two_sources(), [four, five], "Test Show")

    cand, strategy = plan.assignments[five.id]
    assert (cand.id, strategy) == ("x", "numbering")
    assert four.id not in plan.assignments


def test_a_guess_is_not_kept_for_an_episode_an_aired_copy_has_taken(tmp_path, ydl):
    """Part 4's guess at 'Foo Show Part 5 xx' is parked in the first source, and
    the second one has Part 4 itself, aired. That copy has the episode, so the
    video is nobody's any more and Part 5 may wait on it."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    four, five = _part_four_and_five()
    queue_listing(ydl, [_premiere("x", "Foo Show Part 5 xx")])
    queue_listing(ydl, [_premiere("x", "Foo Show Part 5 xx"), _aired("r4", "Foo Show Part 4")])

    plan = runner._plan(_two_sources(), [four, five])

    assert plan.assignments[four.id][0].id == "r4"
    cand, strategy = plan.assignments[five.id]
    assert cand.id == "x" and strategy.startswith("title-fuzzy")


def test_a_playable_copy_in_the_same_later_source_still_beats_the_premiere(tmp_path, ydl):
    """The hold is against the date and fuzzy passes. A video that is a free
    match itself has had the episode before the premiere is looked at."""
    runner = make_runner(tmp_path)
    ep = episode(title=FOO, air=AIR)
    queue_listing(ydl, [_premiere("p1", "Foo Show Part 5x")])
    queue_listing(ydl, [_premiere("p2", FOO), _aired("r5", FOO)])

    plan = runner._plan(_two_sources(), [ep])

    assert plan.assignments[ep.id][0].id == "r5"
    assert plan.assignments[ep.id][1] == "title-exact"


# ── a stuck premiere ─────────────────────────────────────────────────────────


def test_a_cancelled_premiere_holds_the_episode_against_a_differently_titled_upload(tmp_path, ydl):
    """The cost of the hold: a scheduled stream that never started keeps saying
    upcoming, and the real upload under another title is not matched by date or
    by fuzzy title while it does. The row keeps naming the premiere, which is
    how a stuck one gets noticed."""
    runner = make_runner(tmp_path)
    ep = episode(title=FOO, air=AIR)
    queue_listing(ydl, [_premiere("p1", FOO), _aired("r5", "Foo Show Part 5 (full episode)")])
    ydl.queue.append({"upload_date": "20260817", "duration": 1800})

    plan = runner._plan(_one_source(), [ep])

    assert plan.assignments[ep.id][0].id == "p1"
    assert runner.probes_used == 0


def test_title_strip_turns_the_full_episode_upload_into_the_exact_match_that_wins(tmp_path, ydl):
    """The way round it: with the suffix stripped the upload is title-exact,
    which is a free match on a video that can be grabbed, and that takes the
    episode before the premiere is looked at."""
    runner = make_runner(tmp_path)
    ep = episode(title=FOO, air=AIR)
    queue_listing(ydl, [_premiere("p1", FOO), _aired("r5", "Foo Show Part 5 (full episode)")])

    plan = runner._plan(_one_source(title_strip=" (full episode)"), [ep])

    assert plan.assignments[ep.id][0].id == "r5"
    assert plan.assignments[ep.id][1] == "title-exact"
