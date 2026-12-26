"""max_runtime_ratio: a matched video many times longer than Sonarr's runtime is refused (off).

A compilation can carry an episode's title or number, and the clip floor only refuses what is
short. The ratio is a setting with no default, because it changes what is grabbed; 3 is the one
the docs name, and the recorded listings are why: their matches run to 2.1 times the longer of
the two runtimes, and the channel with compilations has none under 3.1.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from helpers import candidate, episode
from test_probecache import make_runner

import reefarr.config as config_mod
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Plan, Runner
from reefarr.sonarr import Sonarr
from reefarr.sources.tenplay import TenplaySource

FIXTURES = Path(__file__).parent / "fixtures"


def _why(seconds, *, own=None, series=None, ratio=3):
    ep = dataclasses.replace(episode(), runtime=own)
    return Runner._too_long(ep, candidate(duration=seconds), series, ratio)


def test_over_the_ratio_is_refused_and_at_it_is_not():
    assert _why(1801, series=10) is not None
    assert _why(1800, series=10) is None


def test_the_longer_of_the_two_runtimes_counts():
    """A double episode in a show of halves, and an episode TVDB has down as two minutes."""
    assert _why(23 * 60, own=22, series=7) is None
    assert _why(23 * 60, own=2, series=22) is None
    assert _why(23 * 60, own=2, series=7) is not None


@pytest.mark.parametrize("own, series", [(None, None), (None, 0), (0, "22"), (None, True), (None, -5)])
def test_with_no_runtime_nothing_is_refused(own, series):
    assert _why(10 ** 6, own=own, series=series) is None


def test_a_video_with_no_length_is_not_refused():
    assert _why(None, series=10) is None


def test_off_is_the_default_and_refuses_nothing():
    assert Config.__dataclass_fields__["max_runtime_ratio"].default is None
    assert _why(10 ** 6, series=10, ratio=None) is None


def test_a_ratio_that_would_refuse_real_episodes_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: {"max_runtime_ratio": 1})
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    with pytest.raises(SystemExit, match="max_runtime_ratio"):
        config_mod.Config.load(path)


@pytest.mark.parametrize("ratio, status", [(None, "dry-run"), (3, "rejected")])
def test_a_run_rejects_it_and_the_row_names_the_setting(tmp_path, ydl, ratio, status):
    runner = make_runner(tmp_path)
    runner.cfg.max_runtime_ratio = ratio
    ep = episode()
    cand = candidate(source="youtube", ident="marathon", duration=7200, resolved=True,
                     title=ep.title, air="2026-08-17")
    spec = SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="youtube", options={"url": "https://example.test/a"})])

    result = runner._fulfil(spec, "Planet America", ep,
                            Plan(assignments={ep.id: (cand, "title-exact")}, listed=1, runtime=30))

    assert result.status == status
    assert ("max_runtime_ratio" in (result.detail or "")) is (status == "rejected")


@pytest.mark.parametrize("sent, read", [(22, 22), (0, None), (None, None), ("x", None)])
def test_sonarrs_runtime_for_an_episode_is_read(monkeypatch, sent, read):
    sonarr = Sonarr("http://sonarr.invalid", "key")
    monkeypatch.setattr(sonarr, "_get", lambda *a, **k: [
        {"id": 1, "seriesId": 1, "seasonNumber": 1, "episodeNumber": 1, "runtime": sent}])
    assert sonarr.episodes(1)[0].runtime == read


# ── why 3 ──────────────────────────────────────────────────────────────────


def _recorded(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_at_3_a_half_hour_of_two_stories_is_kept():
    """10's Loud House cards run the whole half-hour, and TVDB has each story at 10 or 11 minutes."""
    recorded = _recorded("tenplay_the_loud_house_2026_10_08.json")
    src = TenplaySource(recorded["show"])
    src._get = lambda path, params=None, text=False: next(
        r["body"] for r in recorded["responses"] if (r["path"], r["params"], r["text"]) == (path, params, text))
    lengths = [c.duration for c in src.enumerate(10_000) if c.duration]

    assert lengths
    assert not any(_why(seconds, own=10, series=11) for seconds in lengths)


@pytest.mark.parametrize("runtime", [7, 10], ids=["the classic series", "the reboot"])
def test_at_3_the_recorded_compilations_are_refused_and_the_episodes_kept(runtime):
    videos = _recorded("mrmen_classic_channel_2026_09_28.json")["videos"]
    compilations = [v for v in videos if "Compilation" in v["title"]]
    episodes = [v for v in videos if '(S' in v["title"] or v["title"].startswith("Mr Men, Mr ")]

    assert len(compilations) == 7 and len(episodes) > 100
    assert all(_why(v["duration"], series=runtime) for v in compilations)
    assert not any(_why(v["duration"], series=runtime) for v in episodes)
