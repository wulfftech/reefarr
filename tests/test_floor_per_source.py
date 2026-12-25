"""floor_per_source: a video held to the clip floor its own source justified (off).

Plan.duration_floor is the highest floor any of a series' sources justified, and every
video was held to it, so a long-form source raised the floor on a short-form one's
videos. With floor_per_source a video is held to the floor
its own listing justified, where it justified one. Off by default, because it changes
what matches: measured on real listings, it would stop refusing 2 videos, both on
The Mr. Men Show, whose three YouTube sources justify 324, 332 and 204 seconds.
"""

from __future__ import annotations

from helpers import candidate

from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import DEFAULT_MIN_DURATION, Plan, Runner


def _spec(min_duration=None):
    return SeriesSpec(tvdb_id=1, min_duration=min_duration,
                      sources=[SourceSpec(type="youtube", options={"url": "https://example.test/a"})])


def _plan():
    """The episodes' playlist justified 332 s, the channel of shorts 204 s."""
    return Plan(duration_floor=332, source_floors={("youtube", "short"): 204, ("youtube", "long"): 332})


SHORT = candidate(source="youtube", ident="short", duration=250)


def test_off_every_video_is_held_to_the_highest_floor():
    assert Runner._duration_floor(_spec(), _plan(), SHORT, per_source=False) == (
        332, "derived from the source listing")


def test_on_a_video_is_held_to_its_own_sources_floor():
    assert Runner._duration_floor(_spec(), _plan(), SHORT, per_source=True) == (
        204, "derived from its own source's listing")


def test_on_a_video_whose_source_justified_none_is_held_to_the_highest():
    other = candidate(source="iview", ident="nc1", duration=250)
    assert Runner._duration_floor(_spec(), _plan(), other, per_source=True)[0] == 332


def test_min_duration_still_wins():
    assert Runner._duration_floor(_spec(min_duration=600), _plan(), SHORT, per_source=True) == (
        600, "min_duration")


def test_nothing_derived_is_still_the_default():
    assert Runner._duration_floor(_spec(), Plan(), SHORT, per_source=True) == (
        DEFAULT_MIN_DURATION, "default")


def test_the_plan_records_each_listings_floor_against_its_videos(tmp_path, ydl):
    """Through _plan, from two real listings."""
    from reefarr.sources.base import Candidate  # noqa: F401
    from test_listing_cut_at_catalogue_limit import NOBODY, SHOW
    from test_cataloguecache import make_runner

    def listing(prefix, seconds, n=8):
        return {"entries": [{"id": f"{prefix}{i}", "title": f"{prefix} {i}", "duration": seconds,
                             "url": f"https://www.youtube.com/watch?v={prefix}{i}"} for i in range(n)]}
    spec = SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="youtube", options={"url": "https://www.youtube.com/playlist?list=PLa"}),
        SourceSpec(type="youtube", options={"url": "https://www.youtube.com/playlist?list=PLb"})])
    ydl.queue.extend([listing("long", 1500), listing("short", 300)])
    runner = make_runner(tmp_path, max_probes_per_run=0)

    plan = runner._plan(spec, [NOBODY], SHOW)

    assert plan.duration_floor == plan.source_floors[("youtube", "long0")]
    assert plan.source_floors[("youtube", "short0")] < plan.source_floors[("youtube", "long0")]


def test_the_default_is_off():
    assert Config.__dataclass_fields__["floor_per_source"].default is False


def _fulfilled(tmp_path, on: bool):
    from helpers import episode
    from test_probecache import make_runner
    runner = make_runner(tmp_path)
    runner.cfg.floor_per_source = on
    ep = episode()
    cand = candidate(source="youtube", ident="short", duration=250, resolved=True,
                     title="Socialist States of America?", air="2026-08-17")
    plan = Plan(assignments={ep.id: (cand, "title-exact")}, listed=40, duration_floor=332,
                source_floors={("youtube", "short"): 204})
    return runner._fulfil(_spec(), "Planet America", ep, plan)


def test_fulfil_holds_a_video_to_the_highest_floor_with_the_switch_off(tmp_path, ydl):
    result = _fulfilled(tmp_path, on=False)
    assert result.status == "rejected" and "332s floor" in result.detail


def test_fulfil_holds_it_to_its_own_sources_floor_with_the_switch_on(tmp_path, ydl):
    assert _fulfilled(tmp_path, on=True).status == "dry-run"
