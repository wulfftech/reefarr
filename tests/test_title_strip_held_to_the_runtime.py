"""A title_strip is not suggested when the videos it would make exact are far shorter than
the series runs.

A channel read to its end that carries only a spin-off would still have suggested the
spin-off's literal: @mrmenofficial's first 40, as a listing that wasn't cut, suggest
" - Mr. Men Little Miss Mini Adventures" for five classic Mr Men episodes, and those are
two-and-a-half-minute shorts of another show. The duration
floor wouldn't stop the grab either: that channel derives its floor from the shorts. So
the median length of the videos a literal would make exact is held against Sonarr's
runtime for the series (nearmiss.RUNTIME_SHARE of it). Words only: nothing matched
depends on it.
"""

from __future__ import annotations

import json
import logging

import pytest

from helpers import candidate

from reefarr import nearmiss
from reefarr.config import SeriesSpec, SourceSpec

from test_no_source_has_it_near_miss import FIXTURES, _classics, _recorded, _strip_lines, make_runner


def _planned(tmp_path, ydl, caplog, runtime):
    recorded = json.loads((FIXTURES / "mrmenofficial_videos_2026_09_28.json").read_text(encoding="utf-8"))
    ydl.queue.append({"entries": [dict(video) for video in recorded["first_40"]]})
    # read to its end: a limit past what it holds, so nothing is cut
    spec = SeriesSpec(tvdb_id=81339, sources=[SourceSpec(
        type="youtube", options={"url": recorded["channel"], "catalogue_limit": 100})])
    runner = make_runner(tmp_path, max_probes_per_run=0)
    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        runner._plan(spec, _classics(_recorded()), "Mr Men", runtime=runtime)
    return _strip_lines(caplog)


def test_unheld_the_spin_offs_literal_is_suggested(tmp_path, ydl, caplog):
    said = _planned(tmp_path, ydl, caplog, runtime=None)
    assert said and "Mini Adventures" in said[0].getMessage()


def test_held_to_mr_mens_five_minutes_it_is_not(tmp_path, ydl, caplog):
    assert _planned(tmp_path, ydl, caplog, runtime=5) == []


def _videos(*seconds):
    return [candidate(source="youtube", ident=f"v{i}", duration=s) for i, s in enumerate(seconds)]


@pytest.mark.parametrize("runtime", [None, 0, -5, "5", True])
def test_a_runtime_sonarr_doesnt_know_says_nothing(runtime):
    assert not nearmiss._too_short(_videos(10, 10, 10), runtime)


def test_videos_with_no_length_say_nothing():
    assert not nearmiss._too_short(_videos(None, None), 22)


def test_the_median_is_what_is_held():
    # 22 minutes is 1320 s; 0.6 of it is 792
    assert nearmiss._too_short(_videos(300, 700, 1400), 22)
    assert not nearmiss._too_short(_videos(300, 1300, 1400), 22)


# ── where the runtime comes from ───────────────────────────────────────────


class _Sonarr:
    def __init__(self, runtime):
        self.series = {"id": 9, "tvdbId": 81339, "title": "Mr Men", "monitored": True,
                       "runtime": runtime, "status": "ended"}

    def series_by_tvdb(self, tvdb_id):
        return self.series

    def wanted(self, *a, **k):
        from helpers import episode
        return [episode(title="Mr Happy")]


@pytest.mark.parametrize("queued", [False, True])
def test_a_run_hands_plan_sonarrs_runtime_for_the_series(tmp_path, monkeypatch, queued):
    from reefarr.runner import Plan, Runner
    runner = make_runner(tmp_path, max_probes_per_run=0)
    runner.sonarr = _Sonarr(runtime=5)
    if queued:
        runner.queue = type("Q", (), {"partition": lambda self, tvdb, wanted: ([], wanted)})()
    asked = []

    def plan(spec, wanted, title=None, episodes=None, runtime=None):
        asked.append(runtime)
        raise RuntimeError("stop here")
    monkeypatch.setattr(runner, "_plan", plan)

    with pytest.raises(RuntimeError, match="stop here"):
        runner._run_series(SeriesSpec(tvdb_id=81339, sources=[SourceSpec(type="youtube", options={"url": "x"})]))

    assert asked == [5]
