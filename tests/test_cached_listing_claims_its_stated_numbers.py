"""A listing served from the catalogue cache claims the numbers its source stated.

CuriosityStream states an episode's number ("Episode 9") and the entry's `season:`
says which season, so a candidate it lists carries the pair (1, 9). The catalogue
cache keeps a listing as JSON, which has no tuples, so the pair is [1, 9] in the
file. The matcher compares a claim with an episode's (season, number), which a
list never equals, and Runner._plan looks a claim up in a set of the pairs the
wanted episodes are waiting on, which a list can't be in. So the reader hands the
pair back as a pair, and a cycle served from the cache claims what a fresh cycle
claims, through the same checks: among them the title check, which refuses a
number whose video is named for another episode.

The cycles below list through the real CuriositystreamSource with only its API call
replaced, so the pair is the one its enumerate() makes of a `season:` and the API's
"Episode 9", and the slot and the digest are the ones the Runner gives that entry.
"""

from __future__ import annotations

import json
import logging
import time

import pytest
from helpers import candidate
from test_numbering_names_another_episode import SHOW, _e, _Sonarr

from reefarr import matcher
from reefarr.cataloguecache import CatalogueCache
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Runner
from reefarr.sources.curiositystream import CuriositystreamSource

# the slot Runner._plan gives the one curiositystream entry of tvdb 85545, which is
# the series _Sonarr answers with
SLOT = "85545:curiositystream"


def _stated(title, number, ident="cs9"):
    """A candidate as CuriosityStream lists one: the number off the API, the season
    off the entry, and a real title."""
    return candidate(source="curiositystream", ident=ident, title=title, numbering=number, duration=600)


# ── the reader ───────────────────────────────────────────────────────────────


def test_a_stated_number_comes_back_as_the_pair_it_was_stated_as(tmp_path):
    """Season first and episode second, as the source stated them, whichever of
    the two is the larger. (1, 9) has the smaller number first and (2026, 23),
    from a show whose seasons are calendar years, the larger: put in order of
    size, that one is S23E2026."""
    path = tmp_path / "catalogue-cache.json"
    cache = CatalogueCache(path)
    cache.store(SLOT, [_stated("The Deep", (1, 9)), _stated("Storm Season", (2026, 23), ident="cs23"),
                       _stated("No Number", None, ident="cs0")])
    cache.save()
    written = json.loads(path.read_text(encoding="utf-8"))[SLOT]["candidates"]
    assert [c["numbering"] for c in written] == [[1, 9], [2026, 23], None], \
        "precondition: json writes each pair as a list, in the order it was stated"

    # read back off the file, as every cycle inside the TTL after the one that
    # listed it reads it, and as it was stored
    for reader in (CatalogueCache(path), cache):
        s01e09, s2026e23, unstated = reader.lookup(SLOT, ttl_hours=24)

        assert s01e09.numbering == (1, 9)
        assert s01e09.numbering in {(1, 9)}
        assert s2026e23.numbering == (2026, 23)
        assert s2026e23.numbering in {(2026, 23)}
        assert unstated.numbering is None


@pytest.mark.parametrize("numbering", [[True, 9], [1, True], [False, 9], [1, False]])
def test_a_bool_is_not_a_season_or_an_episode(tmp_path, numbering):
    """Python counts true as 1 and false as 0, and (True, 9) is equal to (1, 9) and
    hashes alike, so a true the reader let through would be season 1 and claim
    S01E09. Nothing this program writes puts a bool there: a listing that holds
    one was edited by hand or written by something else, and like any listing the
    reader can't vouch for it is a miss, and the source is listed again."""
    path = tmp_path / "catalogue-cache.json"

    def served(number):
        path.write_text(json.dumps({SLOT: {"listed_at": time.time() - 60, "candidates": [
            {"source": "curiositystream", "id": "cs9", "url": "https://c/9", "numbering": number}]}}),
            encoding="utf-8")
        return CatalogueCache(path).lookup(SLOT, ttl_hours=24)

    assert served([1, 9]) is not None, "precondition: the same listing with numbers is served"
    assert served(numbering) is None


# ── a cycle served from the cache ────────────────────────────────────────────


class _Api:
    """CuriosityStream's series endpoint for one collection, counting the calls: a
    cycle served from the cache makes none."""

    def __init__(self, monkeypatch, *rows):
        self.calls = 0
        self.media = [{"id": media_id, "title": title, "duration": 600,
                       "episode_number_display": f"Episode {number}"} for media_id, title, number in rows]
        monkeypatch.setattr(CuriositystreamSource, "_get", lambda source: self.answer())

    def answer(self):
        self.calls += 1
        return {"id": 2, "title": SHOW, "media": self.media}


def _cycle(tmp_path, sonarr):
    """One cycle of the fetch loop over the series, whose one source is a
    CuriosityStream collection with `season: 1`, its listing kept for a day. A
    Runner of its own, as the loop makes one a cycle, so a listing it is served
    was read back off the file the cycle before it saved. Returns (rows, plan)."""
    cfg = Config(
        sonarr_url="http://sonarr.invalid", sonarr_api_key="key",
        staging_dir=tmp_path / "staging", sonarr_staging_dir="/downloads/reefarr",
        series=[SeriesSpec(tvdb_id=85545, sources=[SourceSpec(type="curiositystream", options={
            "series": "https://curiositystream.com/series/2", "season": 1, "catalogue_ttl_hours": 24})])],
        probe_cache=tmp_path / "probe-cache.json", catalogue_cache=tmp_path / "catalogue-cache.json",
    )
    runner = Runner(cfg, sonarr, dry_run=True, verify_parse=False)
    plans, real = [], runner._plan
    runner._plan = lambda *a, **kw: plans.append(real(*a, **kw)) or plans[-1]
    return runner.run(), plans[0]


def _claims(plan):
    """What a plan claims, by episode: the video, and the key it was matched on."""
    return {ep_id: (cand.id, how) for ep_id, (cand, how) in plan.assignments.items()}


@pytest.mark.usefixtures("ydl")
def test_a_cycle_served_from_the_cache_claims_the_numbered_episode_as_a_fresh_one_does(
        tmp_path, monkeypatch):
    """S01E09 is wanted, and the collection's "Episode 9" is called "The Deep",
    which names no episode of the series, so its number is all there is to go on.
    The cycle that lists the collection claims S01E09 by that number, and so does
    the next one, served from the cache: the same video, the same row."""
    farm = _e(9, "Farm")
    sonarr = _Sonarr([_e(4, "Sleep", has_file=True), farm], SHOW)
    api = _Api(monkeypatch, (9001, "The Deep", 9))

    fresh_rows, fresh = _cycle(tmp_path, sonarr)
    cached_rows, cached = _cycle(tmp_path, sonarr)

    assert api.calls == 1, "precondition: the second cycle was served from the cache"
    assert _claims(fresh) == {farm.id: ("9001", "numbering")}, "precondition: the fresh cycle claims it"
    assert _claims(cached) == _claims(fresh)
    assert [(r.status, r.strategy) for r in cached_rows] == [("dry-run", "numbering")]
    # the number went through the same checks: each cycle asked Sonarr for the whole
    # series, which is what the title check reads
    assert sonarr.episodes_calls == 2


@pytest.mark.usefixtures("ydl")
def test_the_title_check_refuses_on_a_cached_cycle_what_it_refuses_on_a_fresh_one(
        tmp_path, monkeypatch, caplog):
    """The collection's "Episode 9" is called "Sleep", which is S01E04's title, and
    S01E04 has a file: what a wrong `season:` looks like, or a collection numbered
    some other way than TVDB. The cycle that lists the collection refuses the
    number for naming another episode, and the cycle served from the cache asks
    Sonarr for the series and refuses it in the same words."""
    farm = _e(9, "Farm")
    sonarr = _Sonarr([_e(4, "Sleep", has_file=True), farm], SHOW)
    api = _Api(monkeypatch, (9001, "Sleep", 9))
    caplog.set_level(logging.DEBUG, logger=matcher.log.name)

    def refusals():
        said = [r.getMessage() for r in caplog.records if "is named for" in r.getMessage()]
        caplog.clear()
        return said

    fresh_rows, fresh = _cycle(tmp_path, sonarr)
    fresh_said = refusals()
    cached_rows, cached = _cycle(tmp_path, sonarr)

    assert api.calls == 1, "precondition: the second cycle was served from the cache"
    assert len(fresh_said) == 1 and "S01E04" in fresh_said[0], "precondition: refused for S01E04"
    assert refusals() == fresh_said
    assert _claims(cached) == _claims(fresh) == {}
    assert [r.status for r in cached_rows] == [r.status for r in fresh_rows] == ["no-match"]
    assert sonarr.episodes_calls == 2
