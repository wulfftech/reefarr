"""ProbeCache: the thing that stops a hopeless episode from being re-probed hourly
forever, plus the Runner wiring that actually calls it.
"""

from __future__ import annotations

import datetime as dt
import json

from helpers import candidate, episode

from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.probecache import ProbeCache, cache_key
from reefarr.runner import Plan, Runner


def make_cfg(tmp_path, **overrides) -> Config:
    kwargs = dict(
        sonarr_url="http://sonarr.invalid",
        sonarr_api_key="key",
        staging_dir=tmp_path / "staging",
        sonarr_staging_dir="/downloads/reefarr",
        series=[],
        probe_cache=tmp_path / "probe-cache.json",
    )
    kwargs.update(overrides)
    return Config(**kwargs)


def make_runner(tmp_path, **cfg_overrides) -> Runner:
    cfg = make_cfg(tmp_path, **cfg_overrides)
    # _plan never touches self.sonarr, and dry_run + verify_parse=False keep
    # _fulfil off it too, so a fake Sonarr isn't needed for any of this
    return Runner(cfg, sonarr=None, dry_run=True, verify_parse=False)


def youtube_spec(url="https://example.invalid/playlist") -> SeriesSpec:
    return SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="youtube", options={"url": url})])


def queue_listing(ydl, entries: list[dict]) -> None:
    """Queue the flat-listing response that source.enumerate() consumes first."""
    ydl.queue.append({"entries": entries})


# ── ProbeCache on its own ────────────────────────────────────────────────────


def test_missing_file_degrades_to_empty_cache(tmp_path):
    cache = ProbeCache(tmp_path / "nope.json")
    assert cache.lookup("youtube:abc", retry_days=7) is None


def test_corrupt_file_degrades_to_empty_cache(tmp_path):
    path = tmp_path / "probe-cache.json"
    path.write_text("{not json at all", encoding="utf-8")
    cache = ProbeCache(path)
    assert cache.lookup("youtube:abc", retry_days=7) is None
    # a degraded cache still has to be usable, not just non-crashing
    cache.record_success("youtube:abc", candidate(air="2026-08-17"))
    cache.save()
    assert json.loads(path.read_text(encoding="utf-8"))


def test_non_dict_json_degrades_to_empty_cache(tmp_path):
    path = tmp_path / "probe-cache.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    cache = ProbeCache(path)
    assert cache.lookup("youtube:abc", retry_days=7) is None


def test_save_then_load_round_trips_a_success(tmp_path):
    path = tmp_path / "probe-cache.json"
    cache = ProbeCache(path)
    cand = candidate(air="2026-08-17", duration=1800, height=1080, vcodec="avc1", acodec="mp4a", has_drm=False)
    cache.record_success("youtube:abc", cand)
    cache.save()

    reloaded = ProbeCache(path)
    entry = reloaded.lookup("youtube:abc", retry_days=7)
    assert entry is not None
    assert entry["air_date"] == "2026-08-17"
    assert entry["duration"] == 1800
    assert entry["height"] == 1080
    assert entry["vcodec"] == "avc1"
    assert entry["acodec"] == "mp4a"
    assert entry["has_drm"] is False
    assert "probed" in entry


def test_save_writes_exactly_one_file(tmp_path):
    path = tmp_path / "probe-cache.json"
    cache = ProbeCache(path)
    cache.record_success("youtube:abc", candidate())
    cache.save()

    assert list(tmp_path.iterdir()) == [path]  # no leftover .tmp file after a clean save


def test_hydrate_sets_resolved_and_fields_from_cache(tmp_path):
    cache = ProbeCache(tmp_path / "probe-cache.json")
    cand = candidate(resolved=False)
    entry = {
        "air_date": "2026-08-17",
        "duration": 1800,
        "height": 720,
        "vcodec": "vp9",
        "acodec": "opus",
        "has_drm": False,
        "probed": "2026-08-01",
    }
    cache.hydrate(cand, entry)
    assert cand.resolved is True
    assert cand.air_date == dt.date(2026, 8, 17)
    assert cand.duration == 1800
    assert cand.height == 720
    assert cand.vcodec == "vp9"
    assert cand.acodec == "opus"
    assert cand.has_drm is False


def test_failed_entry_is_a_hit_before_retry_days_elapses(tmp_path):
    cache = ProbeCache(tmp_path / "probe-cache.json")
    today = dt.date.today().isoformat()
    cache.record_failure("youtube:private")
    entry = cache.lookup("youtube:private", retry_days=7)
    assert entry is not None
    assert entry["failed"] is True
    assert entry["probed"] == today


def test_failed_entry_is_retried_after_retry_days(tmp_path):
    cache = ProbeCache(tmp_path / "probe-cache.json")
    stale = (dt.date.today() - dt.timedelta(days=8)).isoformat()
    cache._data["youtube:private"] = {"failed": True, "probed": stale}
    assert cache.lookup("youtube:private", retry_days=7) is None


def test_failed_entry_exactly_at_retry_days_boundary_is_retried(tmp_path):
    cache = ProbeCache(tmp_path / "probe-cache.json")
    boundary = (dt.date.today() - dt.timedelta(days=7)).isoformat()
    cache._data["youtube:private"] = {"failed": True, "probed": boundary}
    assert cache.lookup("youtube:private", retry_days=7) is None


# ── Runner wiring: pass 2 in _plan ───────────────────────────────────────────


def test_plan_cache_hit_avoids_the_network(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode(air="2026-08-17")

    # seed the cache as if a previous run already probed this exact video
    key = cache_key("youtube", "vid1")
    runner.cache.record_success(key, candidate(ident="vid1", air="2026-08-17"))

    # near the episode's title but not equal to it: pass 1 must not claim this
    # on an exact match, and date_match now refuses a candidate whose title
    # flatly contradicts the episode's (see matcher._titles_contradict), so an
    # unrelated placeholder here would test nothing but the veto
    queue_listing(ydl, [{"id": "vid1", "title": "Socialist States of America? (full episode)",
                         "url": "https://y/watch?v=vid1"}])

    plan = runner._plan(youtube_spec(), [ep])

    assert ydl.calls == [("https://example.invalid/playlist", False)]  # listing only, no probe
    assert ep.id in plan.assignments
    cand, strategy = plan.assignments[ep.id]
    assert strategy == "air-date"
    assert cand.resolved is True
    assert runner.probes_used == 0


def test_plan_cached_failure_is_skipped_then_retried(tmp_path, ydl):
    key = cache_key("youtube", "vid1")

    # a failure recorded moments ago is still inside the retry window
    runner = make_runner(tmp_path)
    queue_listing(ydl, [{"id": "vid1", "title": "Socialist States of America? (full episode)",
                         "url": "https://y/watch?v=vid1"}])
    runner.cache.record_failure(key)
    plan = runner._plan(youtube_spec(), [episode(air="2026-08-17")])
    assert ydl.calls == [("https://example.invalid/playlist", False)]  # no probe attempted
    assert runner.probes_used == 0
    assert plan.assignments == {}

    # backdate that failure past probe_retry_days and it earns a real retry
    runner2 = make_runner(tmp_path, probe_retry_days=7)
    runner2.cache._data[key] = {
        "failed": True,
        "probed": (dt.date.today() - dt.timedelta(days=8)).isoformat(),
    }
    ydl.calls = []
    queue_listing(ydl, [{"id": "vid1", "title": "Socialist States of America? (full episode)",
                         "url": "https://y/watch?v=vid1"}])
    ydl.queue.append({"upload_date": "20260817", "duration": 1800})  # this run's probe succeeds
    ep2 = episode(air="2026-08-17")
    plan2 = runner2._plan(youtube_spec(), [ep2])
    assert runner2.probes_used == 1
    assert ep2.id in plan2.assignments


def test_plan_max_probes_per_run_truncates_and_logs(tmp_path, ydl, caplog):
    entries = [
        {"id": "vid1", "title": "AAA", "url": "https://y/watch?v=vid1"},
        {"id": "vid2", "title": "BBB", "url": "https://y/watch?v=vid2"},
        {"id": "vid3", "title": "CCC", "url": "https://y/watch?v=vid3"},
    ]
    eps = [
        episode(number=1, air="2026-01-01"),
        episode(number=2, air="2026-01-02"),
        episode(number=3, air="2026-01-03"),
    ]

    runner = make_runner(tmp_path, max_probes_per_run=1)
    runner.cfg.series = [youtube_spec()]

    class _FakeSonarr:
        @staticmethod
        def series_by_tvdb(tvdb_id):
            return {"id": 1, "title": "Test Show"}

        @staticmethod
        def wanted(series_id, seasons, seasons_from=None, ignore_air_date=False, ended=False):
            return eps

    runner.sonarr = _FakeSonarr()

    queue_listing(ydl, entries)
    ydl.queue.append({"upload_date": "20260101", "duration": 1800})  # only one probe should ever fire

    with caplog.at_level("INFO"):
        results = runner.run()

    assert runner.probes_used == 1
    assert runner.probes_skipped == 2
    assert any("max_probes_per_run=1 reached" in r.message for r in caplog.records)
    assert any("2 candidate(s) went unprobed" in r.message for r in caplog.records)
    assert any(r.status == "no-match" for r in results)  # eps 2 and 3 never got probed at all


# ── Runner wiring: _fulfil ───────────────────────────────────────────────────


def test_fulfil_cache_hit_avoids_the_network(tmp_path, ydl):
    runner = make_runner(tmp_path)
    spec = youtube_spec()
    ep = episode(air="2026-08-17")
    cand = candidate(source="youtube", ident="vid1", air=None, resolved=False)
    key = cache_key("youtube", "vid1")
    runner.cache.record_success(key, candidate(ident="vid1", air="2026-08-17", duration=1800))

    plan = Plan(assignments={ep.id: (cand, "title-exact")})
    result = runner._fulfil(spec, "Test Show", ep, plan)

    assert ydl.calls == []  # cache hit, never touched yt-dlp
    assert result.status == "dry-run"
    assert cand.resolved is True


def test_fulfil_cached_failure_is_reported_without_a_probe(tmp_path, ydl):
    runner = make_runner(tmp_path)
    spec = youtube_spec()
    ep = episode(air="2026-08-17")
    cand = candidate(source="youtube", ident="vid1", resolved=False)
    key = cache_key("youtube", "vid1")
    runner.cache.record_failure(key)

    plan = Plan(assignments={ep.id: (cand, "title-exact")})
    result = runner._fulfil(spec, "Test Show", ep, plan)

    assert ydl.calls == []
    assert result.status == "failed"
    assert "cached" in result.detail


def test_fulfil_miss_probes_and_records(tmp_path, ydl):
    runner = make_runner(tmp_path)
    spec = youtube_spec()
    ep = episode(air="2026-08-17")
    cand = candidate(source="youtube", ident="vid1", air=None, resolved=False)
    ydl.queue.append({"upload_date": "20260817", "duration": 1800, "height": 1080})

    plan = Plan(assignments={ep.id: (cand, "title-exact")})
    result = runner._fulfil(spec, "Test Show", ep, plan)

    assert len(ydl.calls) == 1
    assert result.status == "dry-run"
    key = cache_key("youtube", "vid1")
    cached = runner.cache.lookup(key, retry_days=7)
    assert cached is not None
    assert cached["duration"] == 1800


def test_fulfil_probe_failure_is_recorded_as_a_cache_failure(tmp_path, monkeypatch):
    import reefarr.runner as runner_mod

    runner = make_runner(tmp_path)
    spec = youtube_spec()
    ep = episode(air="2026-08-17")
    cand = candidate(source="youtube", ident="vid1", air=None, resolved=False)

    monkeypatch.setattr(runner_mod, "probe_or_reason", lambda url, opts=None: (None, None))

    plan = Plan(assignments={ep.id: (cand, "title-exact")})
    result = runner._fulfil(spec, "Test Show", ep, plan)

    assert result.status == "failed"
    key = cache_key("youtube", "vid1")
    entry = runner.cache.lookup(key, retry_days=7)
    assert entry is not None and entry.get("failed") is True
