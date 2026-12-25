"""Downloads stalled with no progress, replaced only when Sonarr has a release it would take instead.

A torrent with its metadata and no seeds sits at "stalled" in qBittorrent, and while it sits in
Sonarr's queue it blocks the episode: every other release comes back from Sonarr's search turned
down with "Release in queue already meets cutoff", so Sonarr's RSS, its searches and the fallback
all leave the episode alone. Most have a release Sonarr would
have taken but for that.

With `fallback.clear_stalled_downloads` on, a stalled download whose size left hasn't gone down
for `stalled_hours` is looked at: Sonarr's interactive search for its episode, and if a release of
that episode alone is turned down for nothing but the queue, the stalled one is removed and
blocklisted and Sonarr searches again. With no such release it stays, and is looked at again a day
later. Single-episode downloads only: a stalled pack is left alone.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import reefarr.config as config_mod
from reefarr import fallback
from reefarr.config import FallbackSpec

FIXTURE = Path(__file__).parent / "fixtures" / "sonarr_queue_synthetic.json"
NOW = dt.datetime(2026, 10, 23, 12, 0, tzinfo=dt.timezone.utc)
QUEUE_CUTOFF = "Release in queue already meets cutoff"


def iso(when):
    return when.isoformat(timespec="seconds")


def queue() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["records"]


def row(queue_id=1, download_id="AB", episode_id=11, sizeleft=500, size=1000, status="warning",
        message="The download is stalled with no connections", protocol="torrent",
        title="Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO", series="Salt & Pepper: Quiz Night",
        season=9, number=5, days_ago=40):
    return {"id": queue_id, "downloadId": download_id, "episodeId": episode_id, "seriesId": 2,
            "status": status, "errorMessage": message, "protocol": protocol, "title": title,
            "indexer": "Indexer B (Prowlarr)", "size": size, "sizeleft": sizeleft,
            "added": iso(NOW - dt.timedelta(days=days_ago)),
            "series": {"id": 2, "title": series},
            "episode": {"id": episode_id, "seasonNumber": season, "episodeNumber": number}}


def watched(sizeleft=500, hours_ago=49.0, looked_hours_ago=None):
    return {"sizeleft": sizeleft, "since": iso(NOW - dt.timedelta(hours=hours_ago)),
            "looked": None if looked_hours_ago is None else iso(NOW - dt.timedelta(hours=looked_hours_ago))}


def release(title="Salt.and.Pepper.Quiz.Night.S09E05.1080p.HEVC.x265-GRPONE", episode_id=11,
            rejections=(QUEUE_CUTOFF,), seeders=74, info_hash="CD", full_season=False, mapped=None):
    return {"guid": f"g-{title}", "indexerId": 3, "title": title, "seeders": seeders,
            "infoHash": info_hash, "fullSeason": full_season, "rejected": bool(rejections),
            "rejections": list(rejections),
            "mappedEpisodeInfo": mapped if mapped is not None else [{"id": episode_id}]}


# ── the config ───────────────────────────────────────────────────────────────


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


BASE = {"sonarr": {"url": "http://sonarr:8989"}, "series": []}


def test_it_ships_off_and_waits_two_days(tmp_path, monkeypatch):
    spec = _load(dict(BASE), tmp_path, monkeypatch).fallback
    assert spec.clear_stalled_downloads is False and spec.stalled_hours == 48


@pytest.mark.parametrize("raw", ["true", "yes", 1, [True]])
def test_only_a_real_true_turns_it_on(tmp_path, monkeypatch, raw):
    assert not _load({**BASE, "fallback": {"clear_stalled_downloads": raw}}, tmp_path,
                     monkeypatch).fallback.clear_stalled_downloads
    spec = _load({**BASE, "fallback": {"clear_stalled_downloads": True, "stalled_hours": 72}},
                 tmp_path, monkeypatch).fallback
    assert spec.clear_stalled_downloads and spec.stalled_hours == 72
    assert spec.clear_metadata_stalls is False and spec.enabled is False


@pytest.mark.parametrize("value", [5, 721, "48", True, float("nan")])
def test_hours_it_cannot_use_are_refused_by_name(tmp_path, monkeypatch, value):
    with pytest.raises(SystemExit, match=r"fallback\.stalled_hours has to be"):
        _load({**BASE, "fallback": {"stalled_hours": value}}, tmp_path, monkeypatch)


# ── no progress ──────────────────────────────────────────────────────────────


def test_first_sight_starts_the_clock_and_acts_on_nothing():
    """The queue has two stalled single-episode downloads. Seen for the first time, each is
    timed from now: nothing is known about how long it has really had no progress."""
    found, watch = fallback.stalled_downloads(queue(), NOW, 48, {})
    assert found == []
    assert sorted(watch) == ["A4C123B1612DD272D1371C17149D439536B3216F",
                             "DAEEB975729FAE923D5A4FD12AABFE228F219E9C"]
    assert watch["A4C123B1612DD272D1371C17149D439536B3216F"] == {
        "sizeleft": 20000000, "since": iso(NOW), "looked": None}


def test_two_days_without_progress_makes_a_candidate():
    watch = {"A4C123B1612DD272D1371C17149D439536B3216F": watched(20000000, hours_ago=49),
             "DAEEB975729FAE923D5A4FD12AABFE228F219E9C": watched(5000000, hours_ago=47)}
    found, _ = fallback.stalled_downloads(queue(), NOW, 48, watch)
    assert [(f["series"], f["codes"], f["episode_ids"]) for f in found] == [
        ("Saint-Example", "S02E08", [1528])]
    item = found[0]
    assert item["queue_id"] == 5001 and item["percent"] == 98
    assert item["since"] == NOW - dt.timedelta(hours=49)


def test_progress_restarts_the_clock():
    found, watch = fallback.stalled_downloads([row(sizeleft=400)], NOW, 48, {"AB": watched(500, 100)})
    assert found == [] and watch["AB"] == {"sizeleft": 400, "since": iso(NOW), "looked": None}


def test_more_left_than_before_restarts_it_too():
    """A recheck or a re-add in qBittorrent: whatever it was, it isn't the download that sat."""
    found, watch = fallback.stalled_downloads([row(sizeleft=900)], NOW, 48, {"AB": watched(500, 100)})
    assert found == [] and watch["AB"]["since"] == iso(NOW)


def test_one_no_longer_stalled_is_forgotten():
    """Moving again, or gone from the queue: if it stalls later, its clock starts then."""
    _, watch = fallback.stalled_downloads([row(status="downloading", message=None)], NOW, 48,
                                          {"AB": watched(), "GONE": watched()})
    assert watch == {}


def test_one_looked_at_in_the_last_day_waits():
    found, _ = fallback.stalled_downloads([row()], NOW, 48, {"AB": watched(looked_hours_ago=23)})
    assert found == []
    found, watch = fallback.stalled_downloads([row()], NOW, 48, {"AB": watched(looked_hours_ago=25)})
    assert len(found) == 1 and watch["AB"]["looked"] == iso(NOW - dt.timedelta(hours=25))


def test_longest_without_progress_first():
    rows = [row(queue_id=1, download_id="A", episode_id=1), row(queue_id=2, download_id="B", episode_id=2)]
    watch = {"A": watched(hours_ago=50), "B": watched(hours_ago=90)}
    assert [f["download_id"] for f in fallback.stalled_downloads(rows, NOW, 48, watch)[0]] == ["B", "A"]


def test_a_stalled_pack_is_left_alone():
    rows = [row(queue_id=1, episode_id=1, number=1), row(queue_id=2, episode_id=2, number=2)]
    found, watch = fallback.stalled_downloads(rows, NOW, 48, {"AB": watched()})
    assert found == [] and watch == {}


@pytest.mark.parametrize("change", [
    {"status": "queued"}, {"message": "qBittorrent is downloading metadata"},
    {"message": "qBittorrent is reporting missing files"}, {"protocol": "usenet"},
])
def test_anything_else_in_the_queue_is_not_watched(change):
    assert fallback.stalled_downloads([row(**change)], NOW, 48, {"AB": watched()}) == ([], {})


@pytest.mark.parametrize("field, value", [
    ("sizeleft", None), ("sizeleft", -1), ("sizeleft", "500"), ("sizeleft", True),
    ("downloadId", None), ("downloadId", ""), ("episodeId", None), ("id", None), ("added", None),
])
def test_a_row_it_cannot_be_sure_of_is_left_alone(field, value):
    bad = row()
    bad[field] = value
    assert fallback.stalled_downloads([bad, "junk"], NOW, 48, {"AB": watched()}) == ([], {})


# ── another release ──────────────────────────────────────────────────────────


ITEM = {"download_id": "AB", "release": "Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO",
        "episode_ids": [11]}


def test_one_turned_down_only_for_the_queue_is_an_alternative():
    alts = fallback.alternatives([release(), release(title="Other", rejections=[
        QUEUE_CUTOFF, "Release in queue is of equal or higher preference"], seeders=9)], ITEM)
    assert [a["title"] for a in alts] == [
        "Salt.and.Pepper.Quiz.Night.S09E05.1080p.HEVC.x265-GRPONE", "Other"]


@pytest.mark.parametrize("rel", [
    release(rejections=[QUEUE_CUTOFF, "Not enough seeders: 1. Minimum seeders: 4"]),
    release(rejections=[QUEUE_CUTOFF, "Does not contain one of the required terms: /x265/"]),
    release(rejections=["Release in queue already meets cutoff", "Blocklisted"]),
    release(title="Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO"),  # the stalled one itself
    release(info_hash="ab"),  # the stalled one, from another indexer
    release(mapped=[{"id": 12}]),  # another episode
    release(full_season=True),  # a pack
    release(mapped=[{"id": 11}, {"id": 12}]),  # a two-parter
])
def test_anything_sonarr_holds_more_against_is_not(rel):
    assert fallback.alternatives([rel, "junk"], ITEM) == []


def test_one_sonarr_would_take_outright_is_one_too():
    assert len(fallback.alternatives([release(rejections=())], ITEM)) == 1


# ── clearing them ────────────────────────────────────────────────────────────


class FakeSonarr:
    def __init__(self, rows, releases=None, fail_search=(), fail_remove=(), fail_queue=False):
        self.rows, self.release_map = rows, releases or {}
        self.fail_search, self.fail_remove, self.fail_queue = fail_search, fail_remove, fail_queue
        self.calls = []

    def queue(self):
        if self.fail_queue:
            raise ConnectionError()
        return self.rows

    def blocklist(self):
        return []

    def imports(self, episode_id):
        return []

    def releases(self, episode_id):
        self.calls.append(("releases", episode_id))
        if episode_id in self.fail_search:
            raise TimeoutError()
        return self.release_map.get(episode_id, [])

    def grab(self, chosen, episode_id):
        self.calls.append(("grab", chosen["guid"], episode_id))

    def remove_queued(self, queue_id):
        self.calls.append(("remove", queue_id))
        if queue_id in self.fail_remove:
            raise KeyError(queue_id)


def _store(tmp_path, watch=None):
    store = fallback.Store(tmp_path / ".fallback.json", clock=lambda: NOW)
    store.data["stall_watch"] = watch or {}
    return store


def _lines(store):
    return [line["line"] for line in fallback.read(store.path)["log"]]


def test_one_with_an_alternative_has_it_grabbed_and_is_removed_and_blocklisted(tmp_path):
    sonarr = FakeSonarr([row(sizeleft=840, size=1000)], {11: [release(), release(title="B", seeders=12)]})
    store = _store(tmp_path, {"AB": watched(840, hours_ago=75)})
    fallback.clear_stalled(sonarr, store, NOW, 48, dry_run=False, said=set())

    assert sonarr.calls == [("releases", 11),
                            ("grab", "g-Salt.and.Pepper.Quiz.Night.S09E05.1080p.HEVC.x265-GRPONE", 11),
                            ("remove", 1)]
    state = fallback.read(store.path)
    assert state["stall_watch"] == {}
    cleared = state["cleared"][0]
    assert (cleared["kind"], cleared["series"], cleared["codes"], cleared["searched"]) == (
        "stalled", "Salt & Pepper: Quiz Night", "S09E05", True)
    assert cleared["why"] == "stalled 3 days with no progress at 16%; 2 other releases, best 74 seeders"
    assert state["stalls_checked"] == iso(NOW)
    assert _lines(store) == [
        "Salt & Pepper: Quiz Night S09E05: removed Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO, "
        "stalled 3 days with no progress at 16%; 2 other releases, best 74 seeders; "
        "blocklisted, grabbed Salt.and.Pepper.Quiz.Night.S09E05.1080p.HEVC.x265-GRPONE (74 seeders)"]


def test_one_with_no_alternative_stays_and_waits_a_day(tmp_path):
    sonarr = FakeSonarr([row()], {11: [release(rejections=[QUEUE_CUTOFF, "Not enough seeders"])]})
    store, said = _store(tmp_path, {"AB": watched(hours_ago=60)}), set()
    fallback.clear_stalled(sonarr, store, NOW, 48, dry_run=False, said=said)

    assert ("remove", 1) not in sonarr.calls
    state = fallback.read(store.path)
    assert state["cleared"] == []
    assert state["stall_watch"]["AB"]["looked"] == iso(NOW)
    assert _lines(store) == [
        "Salt & Pepper: Quiz Night S09E05: left alone, stalled 2 days with no progress at 50%: "
        "Sonarr has no other release of it that it would take"]
    # the next check, minutes later, doesn't search again
    sonarr.calls.clear()
    fallback.clear_stalled(sonarr, store, NOW + dt.timedelta(minutes=5), 48, dry_run=False, said=said)
    assert sonarr.calls == []


def test_a_dry_run_searches_but_grabs_and_removes_nothing(tmp_path):
    sonarr = FakeSonarr([row()], {11: [release()]})
    store = _store(tmp_path, {"AB": watched()})
    fallback.clear_stalled(sonarr, store, NOW, 48, dry_run=True, said=set())

    assert sonarr.calls == [("releases", 11)]
    assert fallback.read(store.path)["cleared"] == []
    assert _lines(store) == [
        "Salt & Pepper: Quiz Night S09E05: would grab Salt.and.Pepper.Quiz.Night.S09E05.1080p.HEVC.x265-GRPONE "
        "(74 seeders) and remove Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO, stalled 2 days with no "
        "progress at 50%; 1 other release, best 74 seeders (dry run)"]


def test_a_search_that_fails_leaves_it_and_says_so(tmp_path):
    sonarr = FakeSonarr([row()], fail_search={11})
    store = _store(tmp_path, {"AB": watched()})
    fallback.clear_stalled(sonarr, store, NOW, 48, dry_run=False, said=set())

    assert ("remove", 1) not in sonarr.calls
    assert fallback.read(store.path)["stall_watch"]["AB"]["looked"] == iso(NOW)
    assert _lines(store) == ["Salt & Pepper: Quiz Night S09E05: the search for another release "
                             "failed: TimeoutError"]


def test_a_removal_that_fails_is_said_once(tmp_path):
    sonarr = FakeSonarr([row()], {11: [release()]}, fail_remove={1})
    store, said = _store(tmp_path, {"AB": watched()}), set()
    fallback.clear_stalled(sonarr, store, NOW, 48, dry_run=False, said=said)
    store.data["stall_watch"]["AB"]["looked"] = None
    fallback.clear_stalled(sonarr, store, NOW, 48, dry_run=False, said=said)

    assert sonarr.calls.count(("remove", 1)) == 2
    assert fallback.read(store.path)["cleared"] == []
    assert _lines(store) == ["Salt & Pepper: Quiz Night S09E05: grabbed "
                             "Salt.and.Pepper.Quiz.Night.S09E05.1080p.HEVC.x265-GRPONE, but could not remove "
                             "Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO from Sonarr's queue: KeyError"]


def test_at_most_five_searches_a_check(tmp_path):
    rows = [row(queue_id=n, download_id=f"D{n}", episode_id=n) for n in range(1, 9)]
    sonarr = FakeSonarr(rows)
    store = _store(tmp_path, {f"D{n}": watched(hours_ago=50 + n) for n in range(1, 9)})
    fallback.clear_stalled(sonarr, store, NOW, 48, dry_run=False, said=set())
    # the five longest without progress, and the other three are left for the next check
    assert [c[1] for c in sonarr.calls] == [8, 7, 6, 5, 4]
    watch = fallback.read(store.path)["stall_watch"]
    assert watch["D3"]["looked"] is None and watch["D8"]["looked"] == iso(NOW)


def test_the_watch_is_written_even_when_nothing_is_due(tmp_path):
    store = _store(tmp_path)
    fallback.clear_stalled(FakeSonarr([row()]), store, NOW, 48, dry_run=False, said=set())
    assert fallback.read(store.path)["stall_watch"] == {"AB": {"sizeleft": 500, "since": iso(NOW),
                                                              "looked": None}}


# ── the file ─────────────────────────────────────────────────────────────────


def test_the_watch_reads_back_a_field_at_a_time(tmp_path):
    path = tmp_path / ".fallback.json"
    path.write_text(json.dumps({"stall_watch": {
        "AB": {"sizeleft": 5, "since": "2026-10-23T00:00:00+00:00", "looked": "nope"},
        "CD": {"sizeleft": "5", "since": "2026-10-23T00:00:00+00:00"},
        "EF": {"sizeleft": 5},
        "GH": "junk"}}), encoding="utf-8")
    assert fallback.read(path)["stall_watch"] == {
        "AB": {"sizeleft": 5, "since": "2026-10-23T00:00:00+00:00", "looked": None}}


def test_a_cleared_row_from_before_this_reads_as_a_metadata_one(tmp_path):
    path = tmp_path / ".fallback.json"
    path.write_text(json.dumps({"cleared": [{"at": "2026-10-22T13:35:46+00:00", "release": "r",
                                             "searched": True}]}), encoding="utf-8")
    cleared = fallback.read(path)["cleared"][0]
    assert (cleared["kind"], cleared["why"]) == ("metadata", "")


# ── the process ──────────────────────────────────────────────────────────────


class Clock:
    def __init__(self, start):
        self.now = start

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += dt.timedelta(seconds=seconds)


def _daemon(tmp_path, monkeypatch, clock, **spec):
    cfg = SimpleNamespace(fallback=FallbackSpec(**spec), dry_run=False,
                          fallback_file=tmp_path / ".fallback.json",
                          sonarr_url="http://sonarr.invalid", sonarr_api_key="k")
    monkeypatch.setattr(fallback.Config, "load", staticmethod(lambda path: cfg))
    monkeypatch.setattr(fallback, "run", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(fallback, "clear_stalls", lambda *a, **k: calls.append("metadata"))
    monkeypatch.setattr(fallback, "clear_stalled",
                        lambda sonarr, store, now, hours, *, dry_run, said: calls.append(("stalled", hours, dry_run)))
    daemon = fallback.Daemon("config.yml", cfg, clock=clock, sleep=clock.sleep,
                             sonarr_for=lambda c: object())
    return daemon, cfg, calls


def test_its_switch_alone_starts_its_check(tmp_path, monkeypatch):
    clock = Clock(NOW)
    daemon, _, calls = _daemon(tmp_path, monkeypatch, clock, clear_stalled_downloads=True,
                               stalled_hours=72)
    while clock.now < NOW + dt.timedelta(minutes=6):
        daemon.step()
    assert calls == [("stalled", 72, False), ("stalled", 72, False)]


def test_both_switches_run_both_checks(tmp_path, monkeypatch):
    clock = Clock(NOW)
    daemon, _, calls = _daemon(tmp_path, monkeypatch, clock, clear_stalled_downloads=True,
                               clear_metadata_stalls=True)
    daemon.step()
    assert calls == ["metadata", ("stalled", 48, False)]


def test_neither_switch_runs_neither(tmp_path, monkeypatch):
    clock = Clock(NOW)
    daemon, _, calls = _daemon(tmp_path, monkeypatch, clock, enabled=True)
    for _ in range(8):
        daemon.step()
    assert calls == []


def test_sonarr_not_answering_is_said_once(tmp_path, monkeypatch):
    real = fallback.clear_stalled
    clock = Clock(NOW)
    daemon, cfg, _ = _daemon(tmp_path, monkeypatch, clock, clear_stalled_downloads=True)
    monkeypatch.setattr(fallback, "clear_stalled", real)
    daemon.sonarr_for = lambda c: FakeSonarr([], fail_queue=True)
    while clock.now < NOW + dt.timedelta(minutes=11):
        daemon.step()
    lines = [line["line"] for line in fallback.read(cfg.fallback_file)["log"]]
    assert lines.count("the check for stalled downloads failed: ConnectionError") == 1


def test_one_check_failing_does_not_stop_the_other(tmp_path, monkeypatch):
    clock = Clock(NOW)
    daemon, cfg, calls = _daemon(tmp_path, monkeypatch, clock, clear_stalled_downloads=True,
                                 clear_metadata_stalls=True)

    def broken(*a, **k):
        raise ConnectionError()

    monkeypatch.setattr(fallback, "clear_stalls", broken)
    daemon.step()
    assert calls == [("stalled", 48, False)]
    lines = [line["line"] for line in fallback.read(cfg.fallback_file)["log"]]
    assert "the check for stuck downloads failed: ConnectionError" in lines
