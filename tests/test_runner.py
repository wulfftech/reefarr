"""Runner: the series-level monitored gate, and what a second source means.

wanted() already filters on per-episode monitored, but Sonarr doesn't reliably
cascade a series-level unmonitor down to every episode row. _run_series has to
check the series flag itself, or an unmonitored show can keep getting searched.

The second half is about a series with more than one source, which the scan now
offers to set up for redundancy — see manage.wire_alternate. The whole claim
being made to somebody pressing that button is that sources are a fallback
chain and not a set of parallel downloads.
"""

from __future__ import annotations

from helpers import candidate, episode
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Runner


def _cfg(tmp_path, spec) -> Config:
    return Config(
        sonarr_url="http://sonarr.invalid",
        sonarr_api_key="key",
        staging_dir=tmp_path / "staging",
        sonarr_staging_dir="/downloads/reefarr",
        series=[spec],
        probe_cache=tmp_path / "probe-cache.json",
        catalogue_cache=tmp_path / "catalogue-cache.json",
        status_cache=tmp_path / "status.json",
    )


class _FakeSonarr:
    """Enough of Sonarr's surface for _run_series, nothing that touches a network."""

    def __init__(self, series: dict):
        self.series = series
        self.wanted_calls: list = []

    def series_by_tvdb(self, tvdb_id):
        return self.series if self.series.get("tvdbId") == tvdb_id else None

    def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
        self.wanted_calls.append((series_id, seasons))
        return []  # never reached when the gate works — see the assertions below


def _spec() -> SeriesSpec:
    return SeriesSpec(tvdb_id=443317, sources=[SourceSpec(type="youtube", options={"url": "https://example.invalid"})])


def test_unmonitored_series_is_skipped_without_calling_wanted(tmp_path):
    sonarr = _FakeSonarr({"id": 1, "tvdbId": 443317, "title": "What If", "monitored": False})
    runner = Runner(_cfg(tmp_path, _spec()), sonarr)

    results = runner.run()

    assert results == []
    assert sonarr.wanted_calls == []  # the gate short-circuits before the episode fetch


def test_monitored_series_still_reaches_wanted(tmp_path):
    sonarr = _FakeSonarr({"id": 1, "tvdbId": 443317, "title": "What If", "monitored": True})
    runner = Runner(_cfg(tmp_path, _spec()), sonarr)

    runner.run()

    assert sonarr.wanted_calls == [(1, None)]


def test_series_missing_monitored_key_defaults_to_on(tmp_path):
    # older Sonarr payloads or a hand-built fixture might omit the field entirely —
    # absence shouldn't silently gate a series off
    sonarr = _FakeSonarr({"id": 1, "tvdbId": 443317, "title": "What If"})
    runner = Runner(_cfg(tmp_path, _spec()), sonarr)

    runner.run()

    assert sonarr.wanted_calls == [(1, None)]


# ── status recording: the web UI's tracked-series list reads this back ──────


def test_run_records_skip_reason_for_an_unmonitored_series(tmp_path):
    sonarr = _FakeSonarr({"id": 1, "tvdbId": 443317, "title": "What If", "monitored": False})
    runner = Runner(_cfg(tmp_path, _spec()), sonarr)

    runner.run()

    state = runner.status.get(443317)
    assert state["skip_reason"] == "unmonitored in sonarr"
    assert state["results"] == []


def test_run_records_skip_reason_for_a_series_not_in_sonarr(tmp_path):
    sonarr = _FakeSonarr({"id": 1, "tvdbId": 999999, "title": "Someone Else"})
    runner = Runner(_cfg(tmp_path, _spec()), sonarr)

    runner.run()

    state = runner.status.get(443317)
    assert state["skip_reason"] == "not in sonarr"


def test_run_records_no_skip_reason_when_nothing_is_missing(tmp_path):
    sonarr = _FakeSonarr({"id": 1, "tvdbId": 443317, "title": "What If", "monitored": True})
    runner = Runner(_cfg(tmp_path, _spec()), sonarr)

    runner.run()

    state = runner.status.get(443317)
    assert state["skip_reason"] is None
    assert state["results"] == []


def test_status_is_persisted_to_disk_after_run(tmp_path):
    sonarr = _FakeSonarr({"id": 1, "tvdbId": 443317, "title": "What If", "monitored": False})
    cfg = _cfg(tmp_path, _spec())
    Runner(cfg, sonarr).run()

    from reefarr.statuscache import StatusStore
    reloaded = StatusStore(cfg.status_cache)
    assert reloaded.get(443317)["skip_reason"] == "unmonitored in sonarr"


# ── "Run now" mid-cycle: a request jumps the queue ──────────────────────────
#
# Requests were only ever picked up between cycles, so pressing the button
# during a sweep meant waiting for every other series first — five minutes on
# a seven-series library. Now run() asks after each series.


class _MultiSonarr:
    """Several series, all present, all with nothing missing — enough for run()
    to walk its queue without any of the matching machinery waking up."""

    def __init__(self, tvdb_ids):
        self.by_tvdb = {
            t: {"id": i, "tvdbId": t, "title": f"Show {t}", "monitored": True}
            for i, t in enumerate(tvdb_ids, start=1)
        }

    def series_by_tvdb(self, tvdb_id):
        return self.by_tvdb.get(tvdb_id)

    def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
        return []


def _multi_cfg(tmp_path, tvdb_ids):
    cfg = _cfg(tmp_path, _spec())
    cfg.series = [SeriesSpec(tvdb_id=t, sources=[SourceSpec(type="iview", options={"show": "x"})])
                  for t in tvdb_ids]
    return cfg


def _order(runner, sonarr, pending):
    ran = []
    original = runner._run_series

    def spy(spec):
        ran.append(spec.tvdb_id)
        return original(spec)

    runner._run_series = spy
    runner.run(pending=pending)
    return ran


def test_a_request_runs_next_rather_than_last(tmp_path):
    cfg = _multi_cfg(tmp_path, [1, 2, 3, 4])
    sonarr = _MultiSonarr([1, 2, 3, 4])
    asked = [[4], [], [], [], []]  # requested while series 1 was being processed

    ran = _order(Runner(cfg, sonarr), sonarr, lambda: asked.pop(0) if asked else [])

    # 4 came second, not fourth — and still gets its scheduled turn afterwards
    assert ran[:2] == [1, 4]
    assert ran.count(4) == 2


def test_a_request_for_something_not_in_config_is_dropped_not_crashed_on(tmp_path):
    cfg = _multi_cfg(tmp_path, [1, 2])
    sonarr = _MultiSonarr([1, 2])
    asked = [[9999], [], []]

    ran = _order(Runner(cfg, sonarr), sonarr, lambda: asked.pop(0) if asked else [])

    assert ran == [1, 2]


def test_no_pending_hook_is_the_plain_sweep(tmp_path):
    cfg = _multi_cfg(tmp_path, [1, 2, 3])
    sonarr = _MultiSonarr([1, 2, 3])

    ran = _order(Runner(cfg, sonarr), sonarr, None)

    assert ran == [1, 2, 3]


def test_only_tvdb_still_narrows_to_one_series(tmp_path):
    cfg = _multi_cfg(tmp_path, [1, 2, 3])
    runner = Runner(cfg, _MultiSonarr([1, 2, 3]))
    ran = []
    original = runner._run_series
    runner._run_series = lambda spec: (ran.append(spec.tvdb_id), original(spec))[1]

    runner.run(only_tvdb=2)

    assert ran == [2]


# ── the page can tell a working loop from a dead one ────────────────────────


def test_the_progress_file_names_the_series_being_worked_on(tmp_path):
    """Most of a run downloads nothing. Without this the snapshot goes stale
    mid-cycle and the UI reports nobody home."""
    import json

    cfg = _multi_cfg(tmp_path, [1])
    cfg.progress_file = tmp_path / "progress.json"
    runner = Runner(cfg, _MultiSonarr([1]))

    seen = []
    original = runner._run_series

    def spy(spec):
        out = original(spec)
        seen.append(json.loads(cfg.progress_file.read_text(encoding="utf-8")))
        return out

    runner._run_series = spy
    runner.run()

    assert seen[0]["state"] == "running"
    assert seen[0]["series"] == "Show 1"
    # and the run clears it on the way out, rather than leaving the page
    # claiming to be busy until the staleness window catches up
    final = json.loads(cfg.progress_file.read_text(encoding="utf-8"))
    assert final["state"] == "idle"
    assert final["series"] is None


# ── seasons_from ────────────────────────────────────────────────────────────


def test_seasons_from_is_a_floor_that_lets_new_seasons_in():
    """The point of the floor over a list: it doesn't need editing in January.

    Planet America numbers its seasons by year and its sources reach back to
    2019. `seasons: [2019..2026]` says that today and silently stops fetching
    2027 in four months' time; `seasons_from: 2019` keeps being true.
    """
    import datetime as dt

    from reefarr.sonarr import Episode, Sonarr

    today = dt.date(2026, 9, 13)

    def ep(season):
        return Episode(
            id=season, series_id=1, season=season, number=1, title="t",
            air_date=dt.date(max(season, 2000), 1, 1), monitored=True, has_file=False,
            scene_season=None, scene_number=None, scene_unverified=False,
        )

    assert not Sonarr._in_scope(ep(2018), None, today, 2019)
    assert Sonarr._in_scope(ep(2019), None, today, 2019)
    assert Sonarr._in_scope(ep(2026), None, today, 2019)
    # a season that doesn't exist yet is still in scope by the rule, which is
    # the whole point — it just has no episodes to find
    assert Sonarr._in_scope(ep(2027), None, dt.date(2027, 6, 1), 2019)
    # specials stay out regardless
    assert not Sonarr._in_scope(ep(0), None, today, 0)


# ── a series with two sources: a fallback chain, not two downloads ──────────


class _Listing:
    """A source that lists exactly what it was handed."""

    def __init__(self, name, cands):
        self.name = name
        self._cands = cands
        self.ytdl_opts = {}
        self.listed = 0

    def enumerate(self, limit):
        self.listed += 1
        return self._cands

    def resolve(self, cand):
        return cand


def _two_source_spec():
    return SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="iview", options={"show": "a", "label": "first"}),
        SourceSpec(type="curiositystream", options={"series": "2", "label": "second"}),
    ])


def _plan_with(tmp_path, monkeypatch, first, second, wanted):
    import reefarr.runner as runner_mod
    from test_probecache import make_runner

    built = iter([first, second])
    monkeypatch.setattr(runner_mod, "build",
                        lambda kind, opts, creds=None, defaults=None: next(built))
    return make_runner(tmp_path)._plan(_two_source_spec(), wanted)


def test_the_second_source_only_covers_what_the_first_missed(tmp_path, monkeypatch):
    """The claim Manage shows makes when it offers a second source. If both
    sources could match the same episode, "redundancy" would mean downloading
    it twice."""
    one = episode(number=1, ident=1, title="The First One")
    two = episode(number=2, ident=2, title="The Second One")
    # the second source carries both episodes; the first carries only one of them
    first = _Listing("iview", [candidate(ident="a1", title="The First One")])
    second = _Listing("curiositystream", [candidate(ident="b1", title="The First One"),
                                          candidate(ident="b2", title="The Second One")])

    plan = _plan_with(tmp_path, monkeypatch, first, second, [one, two])

    assert plan.assignments[one.id][0].id == "a1", "the first source keeps first refusal"
    assert plan.assignments[two.id][0].id == "b2", "and the second fills the gap"
    assert len(plan.assignments) == 2, "one grab each, not two for the episode both had"


def test_a_second_source_is_not_listed_at_all_once_nothing_is_outstanding(tmp_path, monkeypatch):
    """Free, and it has to be: a paid source with a rate limit should not be
    walked every hour to answer a question the first source already answered."""
    one = episode(number=1, ident=1, title="The Only One")
    first = _Listing("iview", [candidate(ident="a1", title="The Only One")])
    second = _Listing("curiositystream", [candidate(ident="b1", title="The Only One")])

    _plan_with(tmp_path, monkeypatch, first, second, [one])

    assert first.listed == 1
    assert second.listed == 0


def test_one_candidate_is_never_assigned_to_two_episodes(tmp_path, monkeypatch):
    one, two = episode(number=1, ident=1, title="Same Name"), episode(number=2, ident=2, title="Same Name")
    first = _Listing("iview", [candidate(ident="a1", title="Same Name")])
    second = _Listing("curiositystream", [candidate(ident="b1", title="Same Name")])

    plan = _plan_with(tmp_path, monkeypatch, first, second, [one, two])

    assert {c.id for c, _ in plan.assignments.values()} == {"a1", "b1"}
