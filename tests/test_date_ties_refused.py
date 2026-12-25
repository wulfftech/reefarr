"""refuse_date_ties: two different videos dated an episode's day are not a coin toss taken.

The date pass took the first candidate dated the episode's day, and two or more can be:
Superwog's third season, which TVDB dates all on 2022-05-15, has up to nine videos on that day
in one listing. With refuse_date_ties on (off unless config.yml says true), none is taken,
unless the tie looks like one video listed twice, where any of them is right. Measured on the
box before it was built (tools/measure_matching.py, 2026-10-21): 21 different-video ties, 20
one-video-twice ties.
"""

from __future__ import annotations

import logging
import types

import pytest

import reefarr.config as config_mod
from reefarr import matcher
from reefarr.runner import Runner
from reefarr.sources.iview import IviewSource

from helpers import candidate, episode

DAY = "2022-05-15"


def _on_the_day(ident, title=None, duration=1500, air=DAY, **kw):
    return candidate(ident=ident, title=title, air=air, duration=duration, **kw)


DIFFERENT = [_on_the_day("A", duration=1500), _on_the_day("B", duration=1700)]


# ── the date pass ───────────────────────────────────────────────────────────


def test_off_a_tie_takes_the_first_as_it_always_has():
    assert matcher.date_match(episode(title="Fish", air=DAY), DIFFERENT)[0].id == "A"


def test_on_a_tie_of_different_videos_takes_none_and_says_so(caplog):
    ep = episode(season=3, number=4, title="Fish", air=DAY)

    with caplog.at_level(logging.INFO, logger="reefarr.matcher"):
        assert matcher.date_match(ep, DIFFERENT, refuse_ties=True) is None

    assert "S03E04: 2 different videos are dated its day, so none is taken by date" in caplog.text


@pytest.mark.parametrize("tie", [
    [_on_the_day("A"), _on_the_day("B")],                                   # no titles, one length
    [_on_the_day("A", title="Fish"), _on_the_day("B", title="Fish", duration=1540)],
    [_on_the_day("A", duration=None), _on_the_day("B", duration=None)],
])
def test_on_a_tie_that_looks_like_one_video_twice_takes_the_first(tie):
    assert matcher.date_match(episode(title="Fish", air=DAY), tie, refuse_ties=True)[0].id == "A"


def test_on_one_video_on_the_day_is_taken():
    hit = matcher.date_match(episode(title="Fish", air=DAY), [_on_the_day("A")], refuse_ties=True)

    assert (hit[0].id, hit[1]) == ("A", "air-date")


def test_on_a_refused_tie_is_not_tried_against_the_days_around_it():
    """The episode's own day had videos, and they were the question: a video two days
    off isn't a better answer than the ones on the day."""
    near = _on_the_day("C", air="2022-05-16", date_authoritative=False)

    assert matcher.date_match(episode(title="Fish", air=DAY), DIFFERENT + [near],
                              refuse_ties=True) is None


def test_on_a_video_the_date_pass_couldnt_take_anyway_is_no_part_of_the_tie():
    """The pass's own `usable` first: a title that contradicts the episode's leaves one
    video on the day, and that one is taken."""
    ep = episode(title="The Fish Episode", air=DAY)
    cands = [_on_the_day("A", title="The Fish Episode"),
             _on_the_day("B", title="Knitting For Beginners", duration=2700)]

    assert matcher.date_match(ep, cands, refuse_ties=True)[0].id == "A"


@pytest.mark.parametrize("tie, twice", [
    ([_on_the_day("A", title="Fish"), _on_the_day("B", title="Fish")], True),
    ([_on_the_day("A", title="Fish"), _on_the_day("B", title="Fish", duration=1561)], False),
    ([_on_the_day("A", title="Fish"), _on_the_day("B", title="Fish", duration=1560)], True),
    ([_on_the_day("A", title="Fish"), _on_the_day("B", title="Chips")], False),
    ([_on_the_day("A", title="Fish"), _on_the_day("B")], True),   # one title is nothing to differ
])
def test_one_video_twice_is_one_length_to_a_minute_and_one_title(tie, twice):
    assert matcher.one_video_twice(tie) is twice


# ── the switch ──────────────────────────────────────────────────────────────


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


@pytest.mark.parametrize("raw, on", [
    ({"sonarr": {}}, False),
    ({"refuse_date_ties": False}, False),
    ({"refuse_date_ties": "true"}, False),     # quoted: text, and only a real true turns it on
    ({"refuse_date_ties": 1}, False),
    ({"refuse_date_ties": True}, True),
])
def test_only_a_real_true_turns_it_on(tmp_path, monkeypatch, raw, on):
    assert _load(raw, tmp_path, monkeypatch).refuse_date_ties is on


# ── the runner hands it to the date pass ────────────────────────────────────


class _Sonarr:
    def episodes(self, series_id):
        return []


@pytest.mark.parametrize("switch, taken", [(False, "A"), (True, None)])
def test_the_runner_hands_the_switch_to_the_date_pass(tmp_path, monkeypatch, switch, taken):
    cfg = _load({"refuse_date_ties": switch,
                 "series": [{"tvdb_id": 1, "sources": [{"type": "iview", "show": "superwog"}]}]},
                tmp_path, monkeypatch)
    monkeypatch.setattr(IviewSource, "enumerate", lambda self, limit: [
        _on_the_day("A", duration=1500, date_authoritative=True),
        _on_the_day("B", duration=1700, date_authoritative=True)])
    runner = Runner(cfg, _Sonarr(), dry_run=True)
    runner.progress = types.SimpleNamespace(stage=lambda *a, **k: None)
    ep = episode(season=3, number=4, title="Fish", air=DAY, ident=34)

    plan = runner._plan(cfg.series[0], [ep], "Superwog")

    hit = plan.assignments.get(34)
    assert (hit[0].id if hit else None) == taken
