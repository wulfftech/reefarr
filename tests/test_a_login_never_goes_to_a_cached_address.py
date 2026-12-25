"""The fetch loop never hands a source's login to an address it can't go to.

A candidate's address can come from the catalogue cache, a file under config/
that anyone can edit, and the loop gives every candidate its source's yt-dlp
options, which for a source that logs in hold the password. So a cached 10
listing with "https://attacker.example/steal" in it was probed with the 10
login. The loop now holds every candidate of a source with a login to the rule
the download child holds a queued entry to (downloads.login_refusal), and
leaves out the ones that fail it before anything probes them.
"""

from __future__ import annotations

from helpers import episode
from test_tenplay_segments_match_sonarr import _Sonarr

import reefarr.runner as runner_mod
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Runner
from reefarr.sources import Candidate

GOOD = "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok"


class _LoggedIn:
    name = "tenplay"
    ytdl_opts = {"username": "viewer@example.com", "password": "hunter2"}

    def __init__(self, cands):
        self._cands = cands

    def enumerate(self, limit):
        return self._cands

    def resolve(self, cand):
        return cand


def _plan(tmp_path, monkeypatch, urls, password=True):
    cands = [Candidate(source="tenplay", id=f"tpv22061{n}upbok", url=u, title=f"Episode Title {n}")
             for n, u in enumerate(urls)]
    listing = _LoggedIn(cands)
    if not password:
        listing.ytdl_opts = {}
    cfg = Config(
        sonarr_url="http://sonarr.invalid", sonarr_api_key="key",
        staging_dir=tmp_path / "staging", sonarr_staging_dir="/downloads/reefarr",
        series=[SeriesSpec(tvdb_id=309726, sources=[SourceSpec(type="tenplay", options={"show": "the-loud-house"})])],
        probe_cache=tmp_path / "probe-cache.json", catalogue_cache=tmp_path / "catalogue-cache.json",
    )
    monkeypatch.setattr(runner_mod, "build", lambda *a, **kw: listing)
    runner = Runner(cfg, _Sonarr("The Loud House", [episode(season=1, number=1, title="Left in the Dark", ident=1)]),
                    dry_run=True, verify_parse=False)
    plans, real = [], runner._plan
    runner._plan = lambda *a, **kw: plans.append(real(*a, **kw)) or plans[-1]
    runner.run()
    return plans[0]


def test_an_address_the_login_cant_go_to_is_left_out(tmp_path, monkeypatch, caplog):
    plan = _plan(tmp_path, monkeypatch, [GOOD, "https://attacker.example/steal",
                                         "https://10.com.au:443/x/episodes/season-1/episode-1/tpv220616upbok"])
    assert plan.listed == 1
    assert "aren't ones its login may go to" in caplog.text
    assert "hunter2" not in caplog.text


def test_a_source_with_no_login_set_is_as_it_was(tmp_path, monkeypatch):
    """Nothing to leak: the address is probed with no login, as any other."""
    plan = _plan(tmp_path, monkeypatch, [GOOD, "https://elsewhere.example/x"], password=False)
    assert plan.listed == 2
