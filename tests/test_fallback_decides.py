"""The quality fallback's decisions: which release, if any, one episode gets.

The rule is narrow on purpose. A release Sonarr would take is taken. Failing that, one is taken
only when the x265 term is the *only* thing Sonarr held against it, and only when it is this
episode alone: a season pack would be imported over episodes that may already be x265, and the
import doesn't look at the release profile. Everything here is pinned against the shapes Sonarr's
interactive search really returns (the v5 beta, October 2026).
"""

from __future__ import annotations

import datetime as dt
from types import SimpleNamespace

import pytest

from reefarr import fallback
from reefarr.config import FallbackSpec

GATE = ("Does not contain one of the required terms: "
        r"/\b([xh].?265|hevc)\b/i")
NOW = dt.datetime(2026, 10, 20, 2, 0, tzinfo=dt.timezone.utc)


def release(title="Show.S07E01.1080p.WEB.h264-GRP", episode_id=11, rejections=(), quality=3,
            score=0, seeders=10, size=2_000_000_000, full_season=False, mapped=None):
    return {"guid": f"guid-{title}", "indexerId": 4, "title": title, "indexer": "Indexer A",
            "qualityWeight": quality, "customFormatScore": score, "seeders": seeders, "size": size,
            "fullSeason": full_season, "rejected": bool(rejections), "rejections": list(rejections),
            "mappedEpisodeInfo": mapped if mapped is not None else [{"id": episode_id}],
            "quality": {"quality": {"name": "WEBDL-1080p"}}}


def missing(episode_id=11, days_ago=10.0, profile=8, title="All Creatures", season=7, number=1):
    aired = NOW - dt.timedelta(days=days_ago)
    return {"id": episode_id, "seasonNumber": season, "episodeNumber": number, "title": "Ep",
            "airDateUtc": aired.isoformat().replace("+00:00", "Z"),
            "series": {"title": title, "qualityProfileId": profile}}


# ── which release ────────────────────────────────────────────────────────────


def test_a_release_turned_down_only_for_x265_is_the_fallback():
    chosen, _ = fallback.choose([release(rejections=[GATE])], 11)
    assert chosen is not None and chosen["title"].endswith("h264-GRP")


def test_a_release_turned_down_for_anything_else_as_well_is_not():
    """Size, language, seeders and the blocklist still apply: Sonarr said so in the same answer."""
    too_big = release(rejections=[GATE, "3.1 GB is larger than maximum allowed 2.9 GB"])
    assert fallback.choose([too_big], 11) == (None, [too_big])


def test_another_required_term_is_not_the_x265_one():
    """A second release profile's must-contain miss reads the same up to the term itself."""
    other = release(rejections=["Does not contain one of the required terms: /french/i"])
    assert fallback.choose([other], 11)[0] is None


def test_one_sonarr_would_take_beats_a_better_looking_fallback():
    taken = release(title="Show.S07E01.720p.x265-A", quality=2)
    better = release(title="Show.S07E01.2160p.h264-B", quality=9, rejections=[GATE])
    assert fallback.choose([better, taken], 11)[0] is taken


def test_a_season_pack_is_never_taken():
    pack = release(title="Show.S07.1080p.h264", rejections=[GATE], full_season=True)
    assert fallback.choose([pack], 11)[0] is None


def test_a_two_episode_release_is_never_taken():
    double = release(rejections=[GATE], mapped=[{"id": 11}, {"id": 12}])
    assert fallback.choose([double], 11)[0] is None


def test_a_release_of_another_episode_is_never_taken():
    other = release(rejections=[GATE], mapped=[{"id": 99}])
    assert fallback.choose([other], 11)[0] is None


def test_quality_then_score_then_seeders_decide_between_fallbacks():
    low = release(title="a", quality=2, score=50, seeders=900, rejections=[GATE])
    high = release(title="b", quality=3, score=0, seeders=1, rejections=[GATE])
    assert fallback.choose([low, high], 11)[0] is high
    scored = release(title="c", quality=3, score=10, seeders=1, rejections=[GATE])
    assert fallback.choose([high, scored], 11)[0] is scored
    seeded = release(title="d", quality=3, score=10, seeders=50, rejections=[GATE])
    assert fallback.choose([scored, seeded], 11)[0] is seeded


def test_no_rejections_at_all_is_not_a_gate_only_rejection():
    assert fallback.gate_only([]) is False
    assert fallback.gate_only(None) is False


# ── saying why not ───────────────────────────────────────────────────────────


def test_why_not_counts_one_reason_whatever_its_numbers():
    own = [release(rejections=[GATE, "3.1 GB is larger than maximum allowed 2.9 GB"]),
           release(rejections=[GATE, "3.4 GB is larger than maximum allowed 2.9 GB"]),
           release(rejections=[GATE, "Not enough seeders: 0. Minimum seeders: 1"])]
    said = fallback.why_not(own, 7)
    assert said.startswith("3 releases, none usable: 2× # GB is larger")
    assert "1× Not enough seeders" in said
    assert "required terms" not in said


def test_why_not_says_when_nothing_was_this_episode_alone():
    assert "12 results" in fallback.why_not([], 12)
    assert fallback.why_not([], 0) == "no release of this episode at all"


# ── which episodes ───────────────────────────────────────────────────────────


def test_grace_window_and_the_rest_are_told_apart_by_age():
    rows = [missing(1, days_ago=1), missing(2, days_ago=3.5), missing(3, days_ago=59),
            missing(4, days_ago=61), missing(5, days_ago=-2)]
    grace, window = fallback.split(rows, NOW, 3, 60, set())
    assert [e["id"] for e in grace] == [1]
    assert [e["id"] for e in window] == [2, 3]  # newest first; 61 days is too old, -2 hasn't aired


def test_a_skipped_profile_is_never_searched():
    grace, window = fallback.split([missing(1, profile=10), missing(2, profile=8)], NOW, 3, 60, {10})
    assert grace == [] and [e["id"] for e in window] == [2]


def test_an_episode_with_no_air_date_is_left_alone():
    row = missing(1)
    row["airDateUtc"] = None
    assert fallback.split([row], NOW, 3, 60, set()) == ([], [])


# ── a run, against a stand-in Sonarr ─────────────────────────────────────────


class FakeSonarr:
    def __init__(self, missing=(), queued=(), releases=None, profiles=None, fail_on=()):
        self._missing = list(missing)
        self._queued = set(queued)
        self._releases = releases or {}
        self.grabbed = []
        self.searched = []
        self.profiles = profiles if profiles is not None else [{"id": 10, "name": "Streaming Rip"}]
        self.fail_on = set(fail_on)

    def quality_profiles(self):
        return self.profiles

    def missing(self):
        if "missing" in self.fail_on:
            raise ConnectionError("sonarr is down")
        return self._missing

    def queued_episode_ids(self):
        return self._queued

    def releases(self, episode_id):
        self.searched.append(episode_id)
        if episode_id in self.fail_on:
            raise TimeoutError("an indexer never answered")
        return self._releases.get(episode_id, [])

    def grab(self, rel, episode_id):
        self.grabbed.append((rel["guid"], episode_id))

    def episode(self, episode_id):
        return {"hasFile": False}


def _cfg(**spec):
    return SimpleNamespace(fallback=FallbackSpec(**spec), dry_run=False)


def _store(tmp_path):
    return fallback.Store(tmp_path / "fallback.json", clock=lambda: NOW)


def test_a_run_grabs_the_fallback_and_says_so(tmp_path):
    sonarr = FakeSonarr(missing=[missing(11)], releases={11: [release(rejections=[GATE])]})
    store = _store(tmp_path)
    fallback.run(_cfg(), sonarr, store, "schedule", pause=0)

    assert sonarr.grabbed == [("guid-Show.S07E01.1080p.WEB.h264-GRP", 11)]
    got = fallback.read(tmp_path / "fallback.json")
    assert got["run"]["grabbed_x264"] == 1 and got["run"]["finished"]
    assert got["grabs"][0]["kind"] == "x264" and got["grabs"][0]["code"] == "S07E01"
    assert got["episodes"][0]["outcome"] == "grabbed"
    assert got["state"] == "idle"


def test_a_dry_run_grabs_nothing_and_says_what_it_would(tmp_path):
    sonarr = FakeSonarr(missing=[missing(11)], releases={11: [release(rejections=[GATE])]})
    fallback.run(_cfg(), sonarr, _store(tmp_path), "by hand", dry_run=True, pause=0)

    assert sonarr.grabbed == []
    got = fallback.read(tmp_path / "fallback.json")
    assert got["grabs"][0]["dry_run"] is True
    assert got["episodes"][0]["outcome"] == "would-grab"


def test_an_episode_already_downloading_is_not_searched(tmp_path):
    sonarr = FakeSonarr(missing=[missing(11)], queued={11}, releases={11: [release(rejections=[GATE])]})
    fallback.run(_cfg(), sonarr, _store(tmp_path), "schedule", pause=0)
    assert sonarr.searched == [] and sonarr.grabbed == []


def test_the_cap_holds_the_rest_for_the_next_run(tmp_path):
    rows = [missing(i, days_ago=5 + i) for i in (1, 2, 3)]
    sonarr = FakeSonarr(missing=rows, releases={i: [release(episode_id=i, rejections=[GATE])]
                                                for i in (1, 2, 3)})
    fallback.run(_cfg(max_grabs=2), sonarr, _store(tmp_path), "schedule", pause=0)

    assert [e for _, e in sonarr.grabbed] == [1, 2]
    outcomes = {e["episode_id"]: e["outcome"] for e in fallback.read(tmp_path / "fallback.json")["episodes"]}
    assert outcomes[3] == "deferred"


def test_one_failed_search_is_that_episodes_and_the_run_goes_on(tmp_path):
    rows = [missing(1, days_ago=5), missing(2, days_ago=6)]
    sonarr = FakeSonarr(missing=rows, releases={2: [release(episode_id=2, rejections=[GATE])]},
                        fail_on={1})
    fallback.run(_cfg(), sonarr, _store(tmp_path), "schedule", pause=0)

    got = fallback.read(tmp_path / "fallback.json")
    assert [e for _, e in sonarr.grabbed] == [2]
    assert got["run"]["errors"] == 1
    error = next(e for e in got["episodes"] if e["episode_id"] == 1)
    assert error["outcome"] == "error" and error["detail"] == "the search failed: TimeoutError"


def test_sonarr_not_answering_ends_the_run_with_a_note(tmp_path):
    sonarr = FakeSonarr(fail_on={"missing"})
    fallback.run(_cfg(), sonarr, _store(tmp_path), "schedule", pause=0)

    run = fallback.read(tmp_path / "fallback.json")["run"]
    assert run["note"] == "the run stopped: ConnectionError" and run["finished"]


def test_an_episode_in_its_grace_period_is_listed_with_when_it_may_fall_back(tmp_path):
    sonarr = FakeSonarr(missing=[missing(11, days_ago=1)])
    fallback.run(_cfg(grace_days=3), sonarr, _store(tmp_path), "schedule", pause=0)

    episode = fallback.read(tmp_path / "fallback.json")["episodes"][0]
    assert episode["outcome"] == "grace"
    assert dt.datetime.fromisoformat(episode["allowed"]) == NOW + dt.timedelta(days=2)
    assert sonarr.searched == []


def test_the_skipped_profile_is_found_by_name(tmp_path):
    sonarr = FakeSonarr(missing=[missing(11, profile=10)], releases={11: [release(rejections=[GATE])]})
    fallback.run(_cfg(), sonarr, _store(tmp_path), "schedule", pause=0)
    assert sonarr.searched == []


def test_a_skip_profile_sonarr_has_never_heard_of_is_said(tmp_path):
    sonarr = FakeSonarr(profiles=[])
    fallback.run(_cfg(skip_profiles=["Streaming Rip"]), sonarr, _store(tmp_path), "schedule", pause=0)
    lines = [line["line"] for line in fallback.read(tmp_path / "fallback.json")["log"]]
    assert any("Streaming Rip, which Sonarr has no quality profile called" in line for line in lines)


def test_an_x265_grab_is_called_x265(tmp_path):
    rows = [missing(11)]
    sonarr = FakeSonarr(missing=rows, releases={11: [release(title="Show.S07E01.1080p.x265-GRPONE")]})
    fallback.run(_cfg(), sonarr, _store(tmp_path), "schedule", pause=0)
    assert fallback.read(tmp_path / "fallback.json")["grabs"][0]["kind"] == "x265"


# ── following a grab ─────────────────────────────────────────────────────────


class FollowSonarr(FakeSonarr):
    def __init__(self, held):
        super().__init__()
        self.held = held

    def episode(self, episode_id):
        return {"hasFile": True, "episodeFileId": 5}

    def episode_file(self, file_id):
        return self.held


def _seed_grab(store, kind="x264", imported=None):
    store.grabbed(missing(11), release(), kind, dry_run=False)
    store.data["grabs"][0]["imported"] = imported


@pytest.mark.parametrize("held", [
    {"customFormatScore": 100, "relativePath": "Season 07/x.mkv", "dateAdded": "2026-10-19T00:00:00Z"},
    {"customFormatScore": 0, "relativePath": "Season 07/Show.S07E01.x265.mkv", "dateAdded": "2026-10-19T00:00:00Z"},
    {"customFormatScore": 0, "relativePath": "x.mkv", "mediaInfo": {"videoCodec": "x265"},
     "dateAdded": "2026-10-19T00:00:00Z"},
])
def test_an_x265_that_replaced_the_x264_is_noticed_whichever_way_it_shows(tmp_path, held):
    store = _store(tmp_path)
    _seed_grab(store, imported="2026-10-18T00:00:00+00:00")
    fallback.follow(FollowSonarr(held), store, NOW)
    assert store.data["grabs"][0]["x265"] == "2026-10-19T00:00:00Z"


def test_an_x264_file_is_imported_and_still_waiting(tmp_path):
    store = _store(tmp_path)
    _seed_grab(store)
    fallback.follow(FollowSonarr({"customFormatScore": 0, "relativePath": "x.h264.mkv",
                                  "dateAdded": "2026-10-19T00:00:00Z"}), store, NOW)
    grab = store.data["grabs"][0]
    assert grab["imported"] == "2026-10-19T00:00:00Z" and grab["x265"] is None


def test_a_dry_run_grab_is_never_followed(tmp_path):
    store = _store(tmp_path)
    store.grabbed(missing(11), release(), "x264", dry_run=True)
    sonarr = FollowSonarr({"customFormatScore": 100, "dateAdded": "2026-10-19T00:00:00Z"})
    fallback.follow(sonarr, store, NOW)
    assert store.data["grabs"][0]["imported"] is None


# ── what a page may show of a failure ────────────────────────────────────────


def test_a_failure_is_its_type_and_status_and_never_the_address():
    response = SimpleNamespace(status_code=503)
    exc = ConnectionError("http://user:secret@sonarr:8989/api/v3/release?episodeId=1")
    exc.response = response
    assert fallback.failed(exc) == "ConnectionError 503"
