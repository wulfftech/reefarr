"""An episode whose only matching video is known-dead says so on its row.

_plan leaves every video with a cached probe failure out of every pass, and _fulfil
then said "no source has it" for as long as the failure was cached, though the video
was listed and its title exact. The row now names the video,
the day it is retried, and what yt-dlp said, the way a cached failure reads on a
matched row.
"""

from __future__ import annotations

import datetime as dt

from helpers import episode

from reefarr.config import SeriesSpec, SourceSpec
from reefarr.probecache import cache_key

from test_cataloguecache import make_runner


def _planned(tmp_path, ydl, title, reason="This video is DRM protected"):
    spec = SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="youtube", options={
        "url": "https://www.youtube.com/playlist?list=PLa"})])
    ydl.queue.append({"entries": [{"id": "dead1", "title": title, "duration": 1500,
                                   "url": "https://www.youtube.com/watch?v=dead1"}]})
    runner = make_runner(tmp_path, max_probes_per_run=0, probe_retry_days=7)
    opts = runner.cfg.provider("youtube").ytdl
    for key in {cache_key("youtube", "dead1", o) for o in (opts, {}, None)}:
        runner.cache.record_failure(key, reason)
    ep = episode(title="Mr Happy", air=None, ident=5)
    plan = runner._plan(spec, [ep], "Mr Men")
    return runner, spec, plan, ep


def test_the_row_names_the_dead_video_the_day_and_why(tmp_path, ydl):
    runner, spec, plan, ep = _planned(tmp_path, ydl, "Mr Happy")
    assert ep.id not in plan.assignments, "a known-dead video is still never matched"

    row = runner._fulfil(spec, "Mr Men", ep, plan)

    until = (dt.date.today() + dt.timedelta(days=7)).isoformat()
    assert row.detail.startswith(f"its video dead1 is known-dead until {until}")
    assert row.detail.endswith(": This video is DRM protected")
    assert "no source has it" not in row.detail


def test_a_dead_video_that_isnt_this_episode_leaves_the_row_as_it_was(tmp_path, ydl):
    runner, spec, plan, ep = _planned(tmp_path, ydl, "Mr Tickle")

    row = runner._fulfil(spec, "Mr Men", ep, plan)

    assert row.detail.startswith("no source has it")


def test_a_reason_the_cache_didnt_keep_leaves_just_the_video_and_the_day(tmp_path, ydl):
    """The probe cache keeps only a DRM or a "nothing usable" reason; any other text can
    quote a token and is never written (ProbeCache.record_failure)."""
    runner, spec, plan, ep = _planned(tmp_path, ydl, "Mr Happy", reason="Private video")

    row = runner._fulfil(spec, "Mr Men", ep, plan)

    until = (dt.date.today() + dt.timedelta(days=7)).isoformat()
    assert row.detail == f"its video dead1 is known-dead until {until}"
