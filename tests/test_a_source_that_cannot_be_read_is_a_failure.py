"""A source whose listing couldn't be read makes its episodes `failed`, not `no-match`.

`no-match` is a wait: the page puts it with the episodes nobody has uploaded yet, and nothing
asks for a look. When 10 rebuilt its site both its shows sat there. Source.unread is why a listing
came back empty, and an episode nothing matched says it, as a problem.
"""

from __future__ import annotations

import types

import pytest
from helpers import candidate, episode
from test_probecache import make_runner

import reefarr.runner as runner_mod
from reefarr import web as web_module
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.sources.base import Source

EP = episode(season=1, number=2, title="Harbour Lights", air="2020-01-06")


class _Listing(Source):
    def __init__(self, cands=(), unread=""):
        self._cands, self.unread = list(cands), unread

    def enumerate(self, limit):
        return self._cands

    def resolve(self, cand):
        return cand


def _result(tmp_path, monkeypatch, *listings, queue=None):
    runner = make_runner(tmp_path)
    waiting = list(listings)
    monkeypatch.setattr(runner_mod, "build", lambda *a, **k: waiting.pop(0))
    spec = SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="youtube", options={"url": f"https://example.test/{n}"})
                                          for n in range(len(listings))])
    plan = runner._plan(spec, [EP], "A Show")
    runner.queue = queue
    return runner._fulfil(spec, "A Show", EP, plan)


def test_it_is_a_problem_and_says_why(tmp_path, monkeypatch, ydl):
    got = _result(tmp_path, monkeypatch, _Listing(unread="the page has changed"))
    assert got.status == "failed" and "the page has changed" in got.detail
    assert got.status not in web_module._WAITING_STATUSES


def test_a_source_with_nothing_in_it_is_still_a_wait(tmp_path, monkeypatch, ydl):
    assert _result(tmp_path, monkeypatch, _Listing()).status == "no-match"


def test_another_source_that_listed_does_not_hide_it(tmp_path, monkeypatch, ydl):
    other = _Listing([candidate(source="youtube", ident="x", title="Something Else", air="2020-06-01")])
    got = _result(tmp_path, monkeypatch, other, _Listing(unread="the page has changed"))
    assert got.status == "failed" and "the page has changed" in got.detail


def test_an_episode_another_source_has_is_fetched_as_ever(tmp_path, monkeypatch, ydl):
    other = _Listing([candidate(source="youtube", ident="x", title="Harbour Lights", resolved=True)])
    got = _result(tmp_path, monkeypatch, _Listing(unread="the page has changed"), other)
    assert got.status == "dry-run"


@pytest.mark.parametrize("record, status", [(None, "failed"), (types.SimpleNamespace(), "skipped")])
def test_what_the_queue_gave_up_on_is_said_first(tmp_path, monkeypatch, ydl, record, status):
    queue = types.SimpleNamespace(dead_for=lambda key: record, excluded_videos=lambda: frozenset())
    listed = _Listing([candidate(source="youtube", ident="x", title="Something Else", air="2020-06-01")])
    monkeypatch.setattr(runner_mod.Runner, "_skipped",
                        lambda self, base, r: runner_mod.Result(**base, status="skipped"))
    got = _result(tmp_path, monkeypatch, listed, _Listing(unread="the page has changed"), queue=queue)
    assert got.status == status
