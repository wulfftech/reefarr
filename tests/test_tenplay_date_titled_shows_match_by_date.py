"""10's date-titled shows, as the real Runner matches them.

Neighbours and Have You Been Paying Attention?, as recorded on 2026-10-08. A
date-titled card states 10's number and its broadcast day, and is given to an
episode only where both agree and Sonarr has no other episode that day
(matcher._dated_otherwise): either key alone, or both on a day of two episodes
where an offset can't be seen, has put a card on the wrong episode. So against
a Sonarr that numbers the show as 10 does, each card on a day of its own takes
its own episode; a day of two isn't matched; and against one that numbers it
its own way, nothing is.
"""

from __future__ import annotations

import json
from pathlib import Path

from helpers import episode
from test_tenplay_segments_match_sonarr import _Listing, _Sonarr

import reefarr.runner as runner_mod
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Runner
from reefarr.sources.tenplay import TenplaySource

FIXTURE = Path(__file__).parent / "fixtures" / "tenplay_neighbours_2026_10_08.json"


def _listing():
    fx = json.loads(FIXTURE.read_text(encoding="utf-8"))
    src = TenplaySource(fx["show"])
    src._get = lambda path, params=None, text=False: next(
        r["body"] for r in fx["responses"] if (r["path"], r["params"], r["text"]) == (path, params, text))
    return src.enumerate(10_000)


def _plan(tmp_path, monkeypatch, episodes):
    cfg = Config(
        sonarr_url="http://sonarr.invalid", sonarr_api_key="key",
        staging_dir=tmp_path / "staging", sonarr_staging_dir="/downloads/reefarr",
        series=[SeriesSpec(tvdb_id=309726, sources=[
            SourceSpec(type="tenplay", options={"show": "neighbours", "catalogue_limit": 1000})])],
        probe_cache=tmp_path / "probe-cache.json", catalogue_cache=tmp_path / "catalogue-cache.json",
        max_per_run=10_000,
    )
    cands = _listing()
    monkeypatch.setattr(runner_mod, "build", lambda *a, **kw: _Listing(cands))
    runner = Runner(cfg, _Sonarr("Neighbours", episodes), dry_run=True, verify_parse=False)
    plans, real = [], runner._plan
    runner._plan = lambda *a, **kw: plans.append(real(*a, **kw)) or plans[-1]
    runner.run()
    by_id = {e.id: e for e in episodes}
    return {(by_id[eid].season, by_id[eid].number): cand for eid, (cand, _s) in plans[0].assignments.items()}


def test_numbered_as_10_does_a_day_of_its_own_takes_its_card(tmp_path, monkeypatch):
    """9361 alone on the 9th lands; the 11th has two episodes, and isn't
    guessed at even with numbers and dates that agree."""
    landed = _plan(tmp_path, monkeypatch, [
        episode(season=42, number=9361, title="Episode 9361", air="2025-12-09", ident=1),
        episode(season=42, number=9362, title="Episode 9362", air="2025-12-11", ident=2),
        episode(season=42, number=9363, title="Episode 9363", air="2025-12-11", ident=3),
    ])
    assert {k: c.id for k, c in landed.items()} == {(42, 9361): "tpv251204kvisa"}


def test_numbered_its_own_way_nothing_matches_rather_than_the_wrong_thing(tmp_path, monkeypatch):
    landed = _plan(tmp_path, monkeypatch, [
        episode(season=41, number=229, title="Episode 229", air="2025-12-09", ident=1),
        episode(season=41, number=230, title="Episode 230", air="2025-12-11", ident=2),
        episode(season=41, number=231, title="Episode 231", air="2025-12-11", ident=3),
        episode(season=41, number=232, title="Episode 232", air="2025-12-12", ident=4),
    ])
    assert landed == {}


def test_numbered_one_more_than_10_nothing_lands_on_its_neighbour(tmp_path, monkeypatch):
    """Sonarr counts one more than 10: its 9362 aired on the 9th, 9363 and
    9364 on the 11th. 10's "episode-9363" card is dated the 11th and its
    number is one Sonarr has that day, but it is Sonarr's 9364, and the day
    has two episodes, so nothing can say so. Nothing lands."""
    landed = _plan(tmp_path, monkeypatch, [
        episode(season=42, number=9362, title="Episode 9362", air="2025-12-09", ident=1),
        episode(season=42, number=9363, title="Episode 9363", air="2025-12-11", ident=2),
        episode(season=42, number=9364, title="Episode 9364", air="2025-12-11", ident=3),
    ])
    assert landed == {}


def _hybpa():
    fx = json.loads((Path(__file__).parent / "fixtures" / "tenplay_hybpa_2026_10_08.json").read_text(encoding="utf-8"))
    src = TenplaySource(fx["show"])
    src._get = lambda path, params=None, text=False: next(
        r["body"] for r in fx["responses"] if (r["path"], r["params"], r["text"]) == (path, params, text))
    return src.enumerate(10_000)


def test_numbered_one_off_from_10_on_days_of_their_own_nothing_lands(tmp_path, monkeypatch):
    """Sonarr counts one more episode than 10 from 19 on, a week apart as 10's
    are: 10's "episode-19" is dated the 15th and Sonarr's E19 the 8th. By
    number alone each card from there would land a week from its own date.
    E17 and E18 agree with 10 and take their own cards."""
    cands = _hybpa()
    monkeypatch.setattr(__import__(__name__), "_listing", lambda: cands)
    landed = _plan(tmp_path, monkeypatch, [
        episode(season=2025, number=17, title="Episode 17", air="2025-09-01", ident=1),
        episode(season=2025, number=18, title="Episode 18", air="2025-09-08", ident=2),
        episode(season=2025, number=19, title="Episode 19", air="2025-09-08", ident=3),
        episode(season=2025, number=20, title="Episode 20", air="2025-09-15", ident=4),
    ])
    assert {k: c.id for k, c in landed.items()} == {(2025, 17): "tpv250901rabjn"}


def test_one_episode_put_up_twice_is_matched(tmp_path, monkeypatch):
    """Have You Been Paying Attention?'s "episode-18" is listed twice on
    "Mon 08 Sep"; as one card it takes Sonarr's S2025E18."""
    cands = _hybpa()
    monkeypatch.setattr(__import__(__name__), "_listing", lambda: cands)
    landed = _plan(tmp_path, monkeypatch, [
        episode(season=2025, number=18, title="Episode 18", air="2025-09-08", ident=1),
    ])
    assert landed[(2025, 18)].id == "tpv250908uhtbo"
