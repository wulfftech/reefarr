"""Fetch this now: one episode of a tracked series, matched and grabbed now.

The tracked-series page had a Run now per series and a paste-a-URL page, and nothing
for "match and grab this one episode", which was the Search button a Torznab shim
would have bought (declined as a shim). It is the same note
to the loop as Run now (runrequest), naming the episode: the loop fetches that episode
alone (what it plans it from is test_fetch_now_leaves_a_siblings_video's), and writes
over that episode's row of the status cache only (StatusStore.merge).
"""

from __future__ import annotations

import json
import types

import pytest

from helpers import episode

from reefarr import runrequest
from reefarr.statuscache import StatusStore

from test_web import _FakeSonarr, _result, web_client  # noqa: F401
from test_cli import clock  # noqa: F401


# ── the note ───────────────────────────────────────────────────────────────


def test_an_episode_request_names_it(tmp_path):
    path = tmp_path / "requests.json"
    runrequest.request(path, 5, "Mr Men", episode=(2, 6))
    runrequest.request(path, 5, "Mr Men", episode=(1, 3))
    runrequest.request(path, 5, "Mr Men", episode=(2, 6))

    [req] = runrequest.take(path)

    assert req["episodes"] == [(1, 3), (2, 6)]


@pytest.mark.parametrize("first, then", [(None, (2, 6)), ((2, 6), None)])
def test_a_run_of_the_series_covers_every_episode_and_stands(tmp_path, first, then):
    path = tmp_path / "requests.json"
    runrequest.request(path, 5, "Mr Men", episode=first)
    runrequest.request(path, 5, "Mr Men", episode=then)

    [req] = runrequest.take(path)

    assert req["episodes"] is None


@pytest.mark.parametrize("hostile", [[[1, "2"]], [[True, 1]], "S01E02", [[1, 2, 3]], [[-1, 2]]])
def test_episodes_that_arent_pairs_of_whole_numbers_are_a_run_of_the_series(tmp_path, hostile):
    path = tmp_path / "requests.json"
    path.write_text(json.dumps({"5": {"title": "x", "requested": "2026-11-03T00:00:00+00:00",
                                      "episodes": hostile}}), encoding="utf-8")

    [req] = runrequest.take(path)

    assert req["episodes"] is None


def test_past_the_cap_it_is_a_run_of_the_series(tmp_path):
    path = tmp_path / "requests.json"
    path.write_text(json.dumps({"5": {"title": "x", "requested": "2026-11-03T00:00:00+00:00",
                                      "episodes": [[1, n] for n in range(runrequest.MAX_EPISODES + 1)]}}),
                    encoding="utf-8")

    assert runrequest.take(path)[0]["episodes"] is None


# ── the status rows ─────────────────────────────────────────────────────────


def test_merge_writes_over_that_episodes_row_and_keeps_the_rest(tmp_path):
    store = StatusStore(tmp_path / "status.json")
    store.record(5, [_result(season=1, number=1, status="no-match", detail="no source has it"),
                     _result(season=1, number=2, status="no-match", detail="no source has it")])

    store.merge(5, [_result(season=1, number=2, status="grabbed")], [(1, 2)])

    rows = {(r["season"], r["number"]): r["status"] for r in store.get(5)["results"]}
    assert rows == {(1, 1): "no-match", (1, 2): "grabbed"}


def test_merge_drops_a_row_sonarr_no_longer_wants(tmp_path):
    store = StatusStore(tmp_path / "status.json")
    store.record(5, [_result(season=1, number=2, status="no-match")])

    store.merge(5, [], [(1, 2)])

    assert store.get(5)["results"] == []


def test_merge_with_no_earlier_record_is_a_record(tmp_path):
    store = StatusStore(tmp_path / "status.json")
    store.merge(5, [_result(season=1, number=2, status="grabbed")], [(1, 2)])
    assert [r["status"] for r in store.get(5)["results"]] == ["grabbed"]


# ── the runner ──────────────────────────────────────────────────────────────


def _runner_for(tmp_path, wanted):
    from reefarr.config import SeriesSpec, SourceSpec
    from test_cataloguecache import make_runner
    runner = make_runner(tmp_path, max_probes_per_run=0)
    spec = SeriesSpec(tvdb_id=5, sources=[SourceSpec(type="youtube", options={"url": "x"})])
    runner.cfg.series = [spec]
    runner.sonarr = types.SimpleNamespace(
        series_by_tvdb=lambda t: {"id": 9, "tvdbId": 5, "title": "Mr Men", "monitored": True},
        wanted=lambda *a, **k: list(wanted))
    planned = []

    def plan(spec, wanted, title=None, episodes=None, runtime=None):
        planned.append([(e.season, e.number) for e in wanted])
        from reefarr.runner import Plan
        return Plan(listed=1)
    runner._plan = plan
    return runner, planned


def test_the_runner_fetches_only_the_episodes_asked_for(tmp_path):
    wanted = [episode(season=1, number=n, title=f"e{n}") for n in (1, 2, 3)]
    runner, planned = _runner_for(tmp_path, wanted)
    runner.status.record(5, [_result(season=1, number=1, status="no-match")])

    runner.run(only_tvdb=5, only_episodes=[(1, 2)])

    assert planned == [[(1, 1), (1, 2), (1, 3)]]
    rows = {(r["season"], r["number"]) for r in runner.status.get(5)["results"]}
    assert rows == {(1, 1), (1, 2)}, "the episode's row is written, the others kept"


def test_without_episodes_the_series_is_planned_whole(tmp_path):
    wanted = [episode(season=1, number=n, title=f"e{n}") for n in (1, 2, 3)]
    runner, planned = _runner_for(tmp_path, wanted)

    runner.run(only_tvdb=5)

    assert planned == [[(1, 1), (1, 2), (1, 3)]]


# ── the page ────────────────────────────────────────────────────────────────


def test_an_episode_row_has_fetch_now_and_it_leaves_the_note(web_client, tmp_path):  # noqa: F811
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    store = StatusStore(status_path)
    store.record(1, [_result(season=2, number=6, status="no-match", detail="no source has it")])
    store.save()

    body = client.get("/").get_data(as_text=True)
    assert 'action="/run/1/2/6"' in body

    resp = client.post("/run/1/2/6")
    assert resp.status_code == 302 and "S02E06" in resp.headers["Location"]
    [req] = runrequest.pending(tmp_path / "requests.json")
    assert req["tvdb_id"] == 1 and req["episodes"] == [(2, 6)]


def test_fetch_now_for_a_series_not_in_config_yml_is_a_404(web_client):  # noqa: F811
    client, _, _ = web_client
    assert client.post("/run/999/1/1").status_code == 404


# ── the loop ────────────────────────────────────────────────────────────────


def test_the_loop_hands_the_episodes_asked_for_to_the_run(clock, monkeypatch, tmp_path):
    from reefarr import __main__ as cli
    from test_cli import _wait_deps

    class _Asked:
        runs: list = []

        def __init__(self, *a, **kw):
            pass

        def run(self, only_tvdb=None, pending=None, only_episodes=None):
            type(self).runs.append((only_tvdb, only_episodes))
            return []

    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _Asked)
    runrequest.request(cfg.request_file, 256949, "Planet America", episode=(2021, 3))

    cli._wait(cfg, object(), args, schedule, 30)

    assert _Asked.runs == [(256949, [(2021, 3)])]
