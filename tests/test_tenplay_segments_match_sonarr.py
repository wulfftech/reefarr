"""10's Loud House, matched end to end against Sonarr's, as both were on 2026-10-08.

10 numbers The Loud House by the half-hour and names both eleven-minute
segments in each title; Sonarr numbers the segments. The source lists one
candidate per segment and states no numbers for a show in segments (see
sources/tenplay.py). This runs the real Runner, dry, with that listing against
every one of the series' 462 episodes as Sonarr's metadata service had them, all
wanted, and pins what comes out: 119 of 10's 120 segments land, each on the
episode it is named for, and nothing else lands at all.

The one that doesn't is "Relative Chaos", a single-segment card for what
Sonarr calls "The Loudest Mission: Relative Chaos" (S02E25), which scores 0.58.
"""

from __future__ import annotations

import json
from pathlib import Path

from helpers import episode

import reefarr.runner as runner_mod
from reefarr import matcher
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Runner
from reefarr.sources.tenplay import TenplaySource

FIXTURES = Path(__file__).parent / "fixtures"


def _listing():
    fx = json.loads((FIXTURES / "tenplay_the_loud_house_2026_10_08.json").read_text(encoding="utf-8"))
    src = TenplaySource(fx["show"])
    src._get = lambda path, params=None, text=False: next(
        r["body"] for r in fx["responses"] if (r["path"], r["params"], r["text"]) == (path, params, text))
    return src.enumerate(10_000)


def _episodes():
    data = json.loads((FIXTURES / "sonarr_the_loud_house_2026_10_08.json").read_text(encoding="utf-8"))
    return data["title"], [
        episode(season=e["season"], number=e["number"], title=e["title"], air=e["air_date"],
                ident=n, monitored=True, has_file=False)
        for n, e in enumerate(data["episodes"], 1)]


class _Listing:
    """The source as the runner sees it: the recorded listing, and a probe that
    finds what the listing said (a dry run never downloads)."""

    name = "tenplay"
    ytdl_opts: dict = {}

    def __init__(self, cands):
        self._cands = cands

    def enumerate(self, limit):
        return self._cands[:limit]

    def resolve(self, cand):
        return cand


class _Sonarr:
    def __init__(self, title, episodes):
        self.series = {"id": 7, "tvdbId": 309726, "title": title, "monitored": True}
        self.all = episodes

    def series_by_tvdb(self, tvdb_id):
        return self.series

    def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
        return [e for e in self.all if e.season]

    def episodes(self, series_id):
        return list(self.all)


def _plan(tmp_path, monkeypatch, cands):
    title, episodes = _episodes()
    cfg = Config(
        sonarr_url="http://sonarr.invalid", sonarr_api_key="key",
        staging_dir=tmp_path / "staging", sonarr_staging_dir="/downloads/reefarr",
        series=[SeriesSpec(tvdb_id=309726, sources=[
            SourceSpec(type="tenplay", options={"show": "the-loud-house", "catalogue_limit": 1000})])],
        probe_cache=tmp_path / "probe-cache.json", catalogue_cache=tmp_path / "catalogue-cache.json",
        max_per_run=10_000,
    )
    monkeypatch.setattr(runner_mod, "build", lambda *a, **kw: _Listing(cands))
    runner = Runner(cfg, _Sonarr(title, episodes), dry_run=True, verify_parse=False)
    plans, real = [], runner._plan
    runner._plan = lambda *a, **kw: plans.append(real(*a, **kw)) or plans[-1]
    runner.run()
    by_id = {e.id: e for e in episodes}
    return [(by_id[eid], cand) for eid, (cand, _strategy) in plans[0].assignments.items()]


def test_every_segment_10_carries_lands_on_the_episode_it_is_named_for(tmp_path, monkeypatch):
    landed = _plan(tmp_path, monkeypatch, _listing())

    assert len(landed) == 119
    for ep, cand in landed:
        assert matcher.title_ratio(ep.title, cand.title) >= 0.9, (
            f"S{ep.season:02d}E{ep.number:02d} {ep.title!r} took {cand.title!r}")
    assert len({cand.id for _ep, cand in landed}) == 119, "a video claimed twice"


def test_both_halves_of_one_half_hour_are_downloaded_for_their_own_episodes(tmp_path, monkeypatch):
    """S01E01 and S01E02 are the same 22 minutes on 10, at one address. Each
    episode gets it, under its own candidate."""
    landed = {(ep.season, ep.number): cand for ep, cand in _plan(tmp_path, monkeypatch, _listing())}
    first, second = landed[(1, 1)], landed[(1, 2)]
    assert (first.title, second.title) == ("Left In The Dark", "Get The Message")
    assert first.url == second.url and first.id != second.id


def _without_patching_things_up(cands):
    """The listing as it would be with the half-hour holding "Patching Things
    Up" (Sonarr's S02E14) gone: withdrawn by 10, or past a catalogue_limit."""
    gone = next(c.url for c in cands if c.title == "Patching Things Up")
    return [c for c in cands if c.url != gone]


def _numbered_by_10(cands):
    """Every candidate with the number 10 gives its half-hour, from its address."""
    out = []
    for cand in cands:
        season = int(cand.url.split("/season-")[1].split("/")[0])
        number = int(cand.url.rsplit("-ep-", 1)[1].split("/")[0])
        out.append(type(cand)(**{**cand.__dict__, "numbering": (season, number)}))
    return out


def test_10s_numbers_would_put_one_episode_on_another(tmp_path, monkeypatch):
    """Why the source states no numbers for a show in segments. "Relative
    Chaos" is a card with one name, 10's S2 Ep. 14, and Sonarr's is S02E25 "The
    Loudest Mission: Relative Chaos" (0.58, under every bar). With 10's number
    on it and S02E14's own segment gone, it lands on S02E14 "Patching Things
    Up". Nothing else in the matcher says otherwise: its title names no episode
    Sonarr has, so the guard against a misnumbered claimant has nothing to go on."""
    cands = _without_patching_things_up(_listing())

    numbered = {(ep.season, ep.number): c for ep, c in _plan(tmp_path / "a", monkeypatch, _numbered_by_10(cands))}
    assert numbered[(2, 14)].title == "Relative Chaos"

    as_listed = {(ep.season, ep.number): c for ep, c in _plan(tmp_path / "b", monkeypatch, cands)}
    assert (2, 14) not in as_listed
