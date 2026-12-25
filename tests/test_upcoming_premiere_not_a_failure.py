"""A premiere that has not aired is waited for, never recorded as a failed probe.

The trap. A channel's /videos tab lists its scheduled premieres, yt-dlp's flat
entry says so in live_status, and Candidate.upcoming carries it. A runner
that matched a premiere to an episode like any other video would probe it, be
told "Premieres in 2 days", and record that as a failed probe: known-dead for
probe_retry_days (7), counted from the day it *failed*, so a premiere that
aired the next morning would still be refused for another six. The one video
that most obviously is about to be the episode would be the one the cache kept
away from it.

The rule is to not ask: an upcoming candidate is never probed, so there is
nothing to record, and it is picked up by an ordinary probe on the first run
after it airs. These are pinned here, so that the rule does not rest on any one
of them alone:

* pass 2 spends no probe on a premiere, and leaves the cache without an entry
* _fulfil, reached by a free match (an exact title needs no probe to be made),
  says plainly that it is waiting for the premiere, and probes nothing
* the flag survives the catalogue cache, without trusting what the file says
* a failure that is not a premiere is still recorded. The cache is no weaker.
* a failure an older version cached for a premiere is deleted while the video
  is upcoming, so it cannot come back as a dead video the day the premiere airs
* a premiere is a placeholder against a playable video that is a free match, in its
  own listing or a later source: it is matched after those, only for an episode
  they left open, so it is never the reason an aired copy went untried
* but a premiere a title or a number names holds its episode against every
  source's date and fuzzy passes, so an aired neighbour ('Part 4' for 'Part 5')
  is not grabbed as the wrong episode; one only a fuzzy title names holds nothing
"""

from __future__ import annotations

import datetime as dt
import json
import time

from helpers import candidate, episode
from test_probecache import make_runner, queue_listing, youtube_spec

from reefarr.cataloguecache import CatalogueCache
from reefarr.probecache import cache_key
from reefarr.runner import Plan

# near the wanted episode's title but not equal to it, so no free pass claims
# it and only the date pass (which needs a probe) can
NEAR = "Socialist States of America? (full episode)"
KEY = cache_key("youtube", "vid1")


def _entry(**kw):
    return {"id": "vid1", "title": NEAR, "url": "https://y/watch?v=vid1", **kw}


def _premiere(**kw):
    return _entry(live_status="is_upcoming", **kw)


# ── pass 2 ───────────────────────────────────────────────────────────────────


def test_a_premiere_is_not_probed_and_leaves_no_failure_in_the_cache(tmp_path, ydl):
    runner = make_runner(tmp_path)
    queue_listing(ydl, [_premiere()])

    plan = runner._plan(youtube_spec(), [episode(air="2026-08-17")])

    assert ydl.calls == [("https://example.invalid/playlist", False)]  # listing only, no probe
    assert runner.probes_used == 0
    assert runner.cache.lookup(KEY, retry_days=7) is None
    assert plan.assignments == {}


def test_the_same_video_once_it_has_aired_is_probed_and_matched(tmp_path, ydl):
    """The other side of the same cache, a run later: the flat entry no longer
    says is_upcoming, and nothing is written down that would keep it away."""
    runner = make_runner(tmp_path)
    queue_listing(ydl, [_premiere()])
    runner._plan(youtube_spec(), [episode(air="2026-08-17")])

    runner2 = make_runner(tmp_path)
    ep = episode(air="2026-08-17")
    queue_listing(ydl, [_entry(live_status="was_live")])
    ydl.queue.append({"upload_date": "20260817", "duration": 1800})
    plan = runner2._plan(youtube_spec(), [ep])

    assert runner2.probes_used == 1
    assert ep.id in plan.assignments


def test_a_failure_cached_while_it_was_a_premiere_does_not_hide_it(tmp_path, ydl):
    """What a runner that probed premieres leaves behind in probe-cache.json for
    a premiere that is still upcoming. It is never a verdict on the video, so it does not keep
    the video out of the passes that would report it as waiting."""
    runner = make_runner(tmp_path)
    runner.cache.record_failure(KEY)
    ep = episode(title="Socialist States of America?", air="2026-08-17")
    queue_listing(ydl, [_premiere(title="Socialist States of America?")])

    plan = runner._plan(youtube_spec(), [ep])

    assert ep.id in plan.assignments  # matched (its title is exact), so _fulfil can say why it waits


def test_a_failure_cached_for_a_premiere_is_forgotten_so_it_cannot_outlive_it(tmp_path, ydl):
    """The half the test above cannot see. Ignoring the entry only works while
    the listing still says is_upcoming: the morning after it airs, the same
    entry is a dead video for what is left of probe_retry_days, counted from
    the day it was written. So a scan that finds the video upcoming
    takes the entry out, and the next scan finds a video nobody ruled on."""
    runner = make_runner(tmp_path)
    runner.cache.record_failure(KEY)
    queue_listing(ydl, [_premiere()])
    runner._plan(youtube_spec(), [episode(air="2026-08-17")])

    assert runner.cache.lookup(KEY, retry_days=7) is None
    runner.cache.save()

    # a later run, from the file, after the premiere has aired
    runner2 = make_runner(tmp_path)
    ep = episode(air="2026-08-17")
    queue_listing(ydl, [_entry(live_status="was_live")])
    ydl.queue.append({"upload_date": "20260817", "duration": 1800})
    plan = runner2._plan(youtube_spec(), [ep])

    assert runner2.probes_used == 1
    assert ep.id in plan.assignments


def test_forgetting_a_failure_never_takes_a_success_with_it(tmp_path):
    from reefarr.probecache import ProbeCache

    cache = ProbeCache(tmp_path / "probe-cache.json")
    cache.record_success(KEY, candidate(air="2026-08-17"))
    cache.forget_failure(KEY)
    cache.forget_failure("youtube:never-seen")  # and nothing to forget is not an error

    assert cache.lookup(KEY, retry_days=7)["air_date"] == "2026-08-17"


def test_a_failure_cached_for_a_video_that_is_not_a_premiere_is_kept(tmp_path, ydl):
    """Forgetting is for a video the listing calls upcoming and for nothing
    else: a private video's failure stands for its week, and the video stays
    out of every pass."""
    runner = make_runner(tmp_path)
    key = cache_key("youtube", "vid1")
    runner.cache.record_failure(key)
    queue_listing(ydl, [_entry()])

    plan = runner._plan(youtube_spec(), [episode(air="2026-08-17")])

    assert runner.cache.lookup(key, retry_days=7)["failed"] is True
    assert runner.probes_used == 0 and plan.assignments == {}


def test_a_failure_cached_for_a_resolved_video_the_flag_does_not_spare_is_kept(tmp_path, monkeypatch):
    """The flag spares a video from a probe, so it only means something on one
    that would be probed. A candidate the listing already resolved is not a
    premiere (Runner._is_premiere), and its failure is not one an older version
    wrote for a premiere: forgetting it would put a dead video back in play."""
    import reefarr.runner as runner_mod

    class _Source:
        name = "fake"
        ytdl_opts = None

        @staticmethod
        def enumerate(limit):
            return [candidate(source="youtube", ident="vid1", title=NEAR, air="2026-08-17",
                              resolved=True, upcoming=True)]

    monkeypatch.setattr(runner_mod, "build", lambda *a, **k: _Source())
    runner = make_runner(tmp_path)
    runner.cache.record_failure(KEY)

    plan = runner._plan(youtube_spec(), [episode(air="2026-08-17")])

    assert runner.cache.lookup(KEY, retry_days=7)["failed"] is True
    assert plan.assignments == {}  # known dead, as any failed video is


def test_a_failure_that_is_not_a_premiere_is_still_recorded_and_skipped(tmp_path, ydl, monkeypatch):
    """Nothing here weakens the cache: a private video still fails once and is
    then left alone for probe_retry_days, and sits beside the premiere that was
    not probed in the same listing."""
    import reefarr.sources.base as base

    monkeypatch.setattr(base, "probe_or_reason", lambda url, opts=None: (None, None))
    runner = make_runner(tmp_path)
    ep = episode(air="2026-08-17")
    queue_listing(ydl, [_premiere(), {"id": "vid2", "title": "Something private",
                                      "url": "https://y/watch?v=vid2"}])

    runner._plan(youtube_spec(), [ep])

    assert runner.probes_used == 1  # the private one, not the premiere
    assert runner.cache.lookup(cache_key("youtube", "vid2"), retry_days=7)["failed"] is True
    assert runner.cache.lookup(KEY, retry_days=7) is None


# ── a premiere is a fallback, never the end of the search ────────────────────

TITLE = "Socialist States of America?"


def _two_sources():
    from reefarr.config import SeriesSpec, SourceSpec

    return SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="youtube", options={"url": "https://example.invalid/a"}),
        SourceSpec(type="youtube", options={"url": "https://example.invalid/b"}),
    ])


def test_a_later_source_with_a_playable_copy_beats_a_premiere_an_earlier_one_listed(tmp_path, ydl):
    """Source A lists the episode as a premiere, source B has it aired. The
    premiere is what A can offer someday; B's is what can be grabbed today, and
    the wait must not be the answer while a playable copy sits one source down."""
    runner = make_runner(tmp_path)
    ep = episode(title=TITLE, air="2026-08-17")
    queue_listing(ydl, [{"id": "p1", "title": TITLE, "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])
    queue_listing(ydl, [{"id": "r1", "title": TITLE, "url": "https://y/watch?v=r1"}])

    plan = runner._plan(_two_sources(), [ep])

    assert plan.assignments[ep.id][0].id == "r1"
    assert runner.cache.lookup(cache_key("youtube", "p1"), retry_days=7) is None


def test_the_premiere_still_reads_as_the_wait_when_no_other_source_has_it(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode(title=TITLE, air="2026-08-17")
    queue_listing(ydl, [{"id": "p1", "title": TITLE, "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])
    queue_listing(ydl, [{"id": "x", "title": "Nothing like it at all", "url": "https://y/watch?v=x"}])

    plan = runner._plan(_two_sources(), [ep])

    cand, _ = plan.assignments[ep.id]
    assert cand.id == "p1" and cand.upcoming


def test_a_later_premiere_does_not_replace_an_earlier_one(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode(title=TITLE, air="2026-08-17")
    queue_listing(ydl, [{"id": "p1", "title": TITLE, "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])
    queue_listing(ydl, [{"id": "p2", "title": TITLE, "url": "https://y/watch?v=p2",
                         "live_status": "is_upcoming"}])

    plan = runner._plan(_two_sources(), [ep])

    assert plan.assignments[ep.id][0].id == "p1"


def test_a_premiere_does_not_take_the_slot_from_an_aired_copy_in_the_same_listing(tmp_path, ydl):
    """One channel lists a teaser or a re-premiere and, next to it, the upload
    that can be played. Both are titled for the episode. The premiere may be
    what the row says when nothing else exists, and it may not be why the aired
    copy is never tried."""
    runner = make_runner(tmp_path)
    ep = episode(title=TITLE, air="2026-08-17")
    queue_listing(ydl, [
        {"id": "p1", "title": TITLE, "url": "https://y/watch?v=p1", "live_status": "is_upcoming"},
        {"id": "r1", "title": TITLE, "url": "https://y/watch?v=r1"},
    ])

    plan = runner._plan(youtube_spec(), [ep])

    assert plan.assignments[ep.id][0].id == "r1"
    assert runner.cache.lookup(cache_key("youtube", "p1"), retry_days=7) is None


def test_a_premiere_with_the_exact_title_holds_its_episode_against_the_date_pass(tmp_path, ydl):
    """The premiere named the episode exactly, for nothing but a title, and that
    is the strongest key a listing has. An aired neighbour ('Part 4', uploaded
    the day before) is what the date pass would pick for 'Part 5', and it
    would be the wrong episode. The exact title takes the slot in pass 1 and
    the date pass never runs. Nothing is probed for it either."""
    runner = make_runner(tmp_path)
    ep = episode(title="Foo Show Part 5", air="2026-08-17")
    queue_listing(ydl, [
        {"id": "p1", "title": "Foo Show Part 5", "url": "https://y/watch?v=p1", "live_status": "is_upcoming"},
        {"id": "r4", "title": "Foo Show Part 4", "url": "https://y/watch?v=r4"},
    ])
    ydl.queue.append({"upload_date": "20260816", "duration": 1800})

    plan = runner._plan(youtube_spec(), [ep])

    assert plan.assignments[ep.id][0].id == "p1"
    assert plan.assignments[ep.id][1] == "title-exact"
    assert runner.probes_used == 0


def test_a_premiere_with_the_exact_title_holds_its_episode_against_the_fuzzy_pass(tmp_path, ydl):
    """The same neighbour, uploaded long before, so the date pass would have
    turned it down and the fuzzy pass takes it: 'Part 4' is 0.93 of 'Part 5'."""
    runner = make_runner(tmp_path)
    ep = episode(title="Foo Show Part 5", air="2026-08-17")
    queue_listing(ydl, [
        {"id": "p1", "title": "Foo Show Part 5", "url": "https://y/watch?v=p1", "live_status": "is_upcoming"},
        {"id": "r4", "title": "Foo Show Part 4", "url": "https://y/watch?v=r4"},
    ])
    ydl.queue.append({"upload_date": "20260701", "duration": 1800})

    plan = runner._plan(youtube_spec(), [ep])

    assert plan.assignments[ep.id][0].id == "p1"


def test_a_neighbour_in_a_later_source_does_not_take_a_held_episode_by_date_or_title(tmp_path, ydl):
    """The hold is on the episode, not only on the listing: the parent stopped
    at the first source's exact title, and a later source's 'Part 4' has no more
    claim on 'Part 5' for being a source further down."""
    runner = make_runner(tmp_path)
    ep = episode(title="Foo Show Part 5", air="2026-08-17")
    queue_listing(ydl, [{"id": "p1", "title": "Foo Show Part 5", "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])
    queue_listing(ydl, [{"id": "r4", "title": "Foo Show Part 4", "url": "https://y/watch?v=r4"}])
    ydl.queue.append({"upload_date": "20260816", "duration": 1800})

    plan = runner._plan(_two_sources(), [ep])

    assert plan.assignments[ep.id][0].id == "p1"
    assert runner.probes_used == 0


def test_a_premiere_that_only_fuzzy_matches_does_not_hold_against_a_later_sources_date_match(tmp_path, ydl):
    """Only a free pass (an exact title, an id, a number) holds: a fuzzy
    premiere is a guess, and a later source's dated copy is not turned away for
    one."""
    runner = make_runner(tmp_path)
    ep = episode(title=TITLE, air="2026-08-17")
    queue_listing(ydl, [{"id": "p1", "title": "Socialist States of Amerika?", "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])
    queue_listing(ydl, [{"id": "r1", "title": NEAR, "url": "https://y/watch?v=r1"}])
    ydl.queue.append({"upload_date": "20260817", "duration": 1800})

    plan = runner._plan(_two_sources(), [ep])

    assert plan.assignments[ep.id][0].id == "r1"
    assert plan.assignments[ep.id][1] == "air-date"


def test_a_premiere_alone_in_its_listing_is_still_matched_so_the_row_can_say_why(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode(title=TITLE, air="2026-08-17")
    other = episode(number=24, title="Something else", air="2026-08-24")
    queue_listing(ydl, [
        {"id": "p1", "title": TITLE, "url": "https://y/watch?v=p1", "live_status": "is_upcoming"},
        {"id": "x", "title": "Nothing like it at all", "url": "https://y/watch?v=x"},
    ])
    ydl.queue.append({"upload_date": "20260101", "duration": 1800})

    plan = runner._plan(youtube_spec(), [ep, other])

    assert plan.assignments[ep.id][0].id == "p1"
    assert plan.assignments[ep.id][1] == "title-exact"
    assert other.id not in plan.assignments


def test_a_premiere_the_download_queue_holds_is_not_the_wait_either(tmp_path, ydl):
    """Left out of every pass, and the last one is a pass: a video the queue
    has in hand or gave up on is not something an episode is waiting on."""
    class _Queue:
        @staticmethod
        def excluded_videos():
            return frozenset({"youtube:p1"})

    runner = make_runner(tmp_path)
    runner.queue = _Queue()
    ep = episode(title=TITLE, air="2026-08-17")
    queue_listing(ydl, [{"id": "p1", "title": TITLE, "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])

    plan = runner._plan(youtube_spec(), [ep])

    assert plan.assignments == {}


def test_one_premiere_is_not_the_wait_for_two_episodes(tmp_path, ydl):
    runner = make_runner(tmp_path)
    a = episode(title=TITLE, air="2026-08-17")
    b = episode(number=24, title=TITLE, air="2026-08-24")
    queue_listing(ydl, [{"id": "p1", "title": TITLE, "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])

    plan = runner._plan(youtube_spec(), [a, b])

    assert [c.id for c, _ in plan.assignments.values()] == ["p1"]


def test_a_premiere_is_still_the_wait_when_only_its_number_names_it(tmp_path, ydl):
    ep = episode(season=1, number=5, title="Something Else Entirely")
    runner = make_runner(tmp_path)
    queue_listing(ydl, [{"id": "p1", "title": "Test Show S1E5", "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])

    plan = runner._plan(youtube_spec(), [ep], "Test Show")

    assert plan.assignments[ep.id][0].id == "p1"
    assert plan.assignments[ep.id][1] == "numbering"


def test_a_premiere_is_still_the_wait_when_only_a_fuzzy_title_names_it(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode(title=TITLE, air="2026-08-17")
    queue_listing(ydl, [{"id": "p1", "title": "Socialist States of Amerika?", "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])

    plan = runner._plan(youtube_spec(), [ep])

    assert plan.assignments[ep.id][0].id == "p1"
    assert plan.assignments[ep.id][1].startswith("title-fuzzy")


def test_a_later_source_replaces_a_premiere_by_number_too(tmp_path, ydl):
    ep = episode(season=1, number=5, title="Something Else Entirely")
    runner = make_runner(tmp_path)
    queue_listing(ydl, [{"id": "p1", "title": "Test Show S1E5", "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])
    queue_listing(ydl, [{"id": "r1", "title": "Test Show S1E5 (full)", "url": "https://y/watch?v=r1"}])

    plan = runner._plan(_two_sources(), [ep], "Test Show")

    assert plan.assignments[ep.id][0].id == "r1"
    assert plan.assignments[ep.id][1] == "numbering"


def test_a_later_source_replaces_a_premiere_by_fuzzy_title_too(tmp_path, ydl):
    """max_probes_per_run=0 keeps the date pass from finding it first, so it is
    the last pass that has to look past a premiere that only fuzzy matched."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    ep = episode(title=TITLE, air="2026-08-17")
    queue_listing(ydl, [{"id": "p1", "title": "Socialist States of Amerika?", "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])
    queue_listing(ydl, [{"id": "r1", "title": "Socialist States of Americaa?", "url": "https://y/watch?v=r1"}])

    plan = runner._plan(_two_sources(), [ep])

    assert plan.assignments[ep.id][0].id == "r1"
    assert plan.assignments[ep.id][1].startswith("title-fuzzy")


def test_a_playable_match_is_not_replaced_by_a_later_premiere(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode(title=TITLE, air="2026-08-17")
    queue_listing(ydl, [{"id": "r1", "title": TITLE, "url": "https://y/watch?v=r1"}])
    queue_listing(ydl, [{"id": "p1", "title": TITLE, "url": "https://y/watch?v=p1",
                         "live_status": "is_upcoming"}])

    plan = runner._plan(_two_sources(), [ep])

    assert plan.assignments[ep.id][0].id == "r1"


# ── _fulfil ──────────────────────────────────────────────────────────────────


def test_fulfil_waits_for_a_premiere_without_probing_it(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode(air="2026-08-17")
    cand = candidate(source="youtube", ident="vid1", title="Show S1E1", resolved=False, upcoming=True)
    plan = Plan(assignments={ep.id: (cand, "title-exact")}, listed=1)

    result = runner._fulfil(youtube_spec(), "Test Show", ep, plan)

    assert ydl.calls == []
    assert runner.cache.lookup(KEY, retry_days=7) is None
    assert result.status == "no-match"  # a wait, not a problem: see web._WAITING_STATUSES
    assert "premiere" in result.detail and "hasn't aired" in result.detail
    assert "probe failed" not in result.detail
    assert result.strategy == "title-exact"


def test_the_wait_row_names_title_strip_as_the_way_out_of_a_premiere_that_never_airs(tmp_path, ydl):
    """The row is all the operator sees of a stuck hold, so it carries the way out
    the README gives, and says nothing about a scan after it airs (one that never
    airs has no such scan)."""
    runner = make_runner(tmp_path)
    ep = episode(air="2026-08-17")
    cand = candidate(source="youtube", ident="vid1", title="Show S1E1", resolved=False, upcoming=True)

    result = runner._fulfil(youtube_spec(), "Test Show", ep,
                            Plan(assignments={ep.id: (cand, "title-exact")}, listed=1))

    assert "'Show S1E1' (youtube vid1)" in result.detail
    assert "If it never airs, set title_strip on the source" in result.detail
    assert "next scan" not in result.detail
    assert "\n" not in result.detail


def test_fulfil_ignores_a_failure_cached_for_a_premiere(tmp_path, ydl):
    runner = make_runner(tmp_path)
    runner.cache.record_failure(KEY)
    ep = episode(air="2026-08-17")
    cand = candidate(source="youtube", ident="vid1", resolved=False, upcoming=True)

    result = runner._fulfil(youtube_spec(), "Test Show", ep,
                            Plan(assignments={ep.id: (cand, "title-exact")}, listed=1))

    assert "premiere" in result.detail
    assert "cached" not in result.detail


def test_fulfil_does_not_wait_for_a_candidate_the_listing_already_resolved(tmp_path, ydl):
    """Nothing to ask means nothing to spare: a listing that carried everything a
    probe would learn is not held back by the flag on top of it."""
    runner = make_runner(tmp_path)
    ep = episode(air="2026-08-17")
    cand = candidate(source="youtube", ident="vid1", air="2026-08-17", resolved=True, upcoming=True)

    result = runner._fulfil(youtube_spec(), "Test Show", ep,
                            Plan(assignments={ep.id: (cand, "title-exact")}, listed=1))

    assert "premiere" not in result.detail


def test_fulfil_still_probes_the_same_candidate_once_it_is_not_upcoming(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode(air="2026-08-17")
    cand = candidate(source="youtube", ident="vid1", air=None, resolved=False, upcoming=False)
    ydl.queue.append({"upload_date": "20260817", "duration": 1800, "height": 1080})

    result = runner._fulfil(youtube_spec(), "Test Show", ep,
                            Plan(assignments={ep.id: (cand, "title-exact")}, listed=1))

    assert len(ydl.calls) == 1
    assert result.status == "dry-run"


def test_fulfil_still_records_a_failed_probe_that_was_not_a_premiere(tmp_path, monkeypatch):
    import reefarr.runner as runner_mod

    runner = make_runner(tmp_path)
    ep = episode(air="2026-08-17")
    cand = candidate(source="youtube", ident="vid1", air=None, resolved=False, upcoming=False)
    monkeypatch.setattr(runner_mod, "probe_or_reason", lambda url, opts=None: (None, None))

    result = runner._fulfil(youtube_spec(), "Test Show", ep,
                            Plan(assignments={ep.id: (cand, "title-exact")}, listed=1))

    assert result.status == "failed" and result.detail == "probe failed: asked the default client"
    assert runner.cache.lookup(KEY, retry_days=7)["failed"] is True


def test_a_whole_run_reports_the_wait_and_writes_no_failure(tmp_path, ydl):
    """Through run(), so the words are the ones somebody reads in the log."""
    runner = make_runner(tmp_path)
    runner.cfg.series = [youtube_spec()]
    ep = episode(title="Socialist States of America?", air="2026-08-17")

    class _Sonarr:
        @staticmethod
        def series_by_tvdb(tvdb_id):
            return {"id": 1, "title": "Test Show"}

        @staticmethod
        def wanted(series_id, seasons, seasons_from=None, ignore_air_date=False, ended=False):
            return [ep]

    runner.sonarr = _Sonarr()
    queue_listing(ydl, [_premiere(title="Socialist States of America?")])

    results = runner.run()

    assert [r.status for r in results] == ["no-match"]
    assert "premiere" in results[0].detail
    assert runner.probes_used == 0
    assert runner.cache.lookup(KEY, retry_days=7) is None


# ── the flag through the catalogue cache ─────────────────────────────────────


def test_the_flag_survives_a_catalogue_cache_round_trip(tmp_path):
    cache = CatalogueCache(tmp_path / "catalogue.json")
    cache.store("1:x", [candidate(source="youtube", ident="a", upcoming=True),
                        candidate(source="youtube", ident="b")])
    cache.save()

    listing = CatalogueCache(tmp_path / "catalogue.json").lookup("1:x", ttl_hours=1)

    assert [c.upcoming for c in listing] == [True, False]


def test_only_a_real_true_counts_when_the_cache_file_is_read(tmp_path):
    """The file is state under config/, hand-editable and possibly from another
    version. The flag can only ever make the runner wait, but a "yes" or a 1
    is not a premiere, and a file with no such field is a listing that says
    nothing about one."""
    path = tmp_path / "catalogue.json"
    fields = dict(source="youtube", url="u", title="t", duration=1, episode_hint=None,
                  numbering=None, date_authoritative=False)
    path.write_text(json.dumps({"1:x": {"listed_at": time.time(), "candidates": [
        {**fields, "id": "a", "upcoming": True},
        {**fields, "id": "b", "upcoming": "yes"},
        {**fields, "id": "c", "upcoming": 1},
        {**fields, "id": "d", "upcoming": [True]},
        {**fields, "id": "e"},
    ]}}), encoding="utf-8")

    listing = CatalogueCache(path).lookup("1:x", ttl_hours=1)

    assert [c.upcoming for c in listing] == [True, False, False, False, False]


def test_a_premiere_out_of_the_catalogue_cache_is_not_probed_either(tmp_path, ydl):
    runner = make_runner(tmp_path, catalogue_ttl_hours=6)
    queue_listing(ydl, [_premiere()])
    runner._plan(youtube_spec(), [episode(air="2026-08-17")])
    runner.catalogue.save()

    runner2 = make_runner(tmp_path, catalogue_ttl_hours=6)
    ydl.calls = []
    runner2._plan(youtube_spec(), [episode(air=dt.date(2026, 8, 17).isoformat())])

    assert ydl.calls == []  # served from the catalogue, and still not probed
    assert runner2.probes_used == 0
    assert runner2.cache.lookup(KEY, retry_days=7) is None
