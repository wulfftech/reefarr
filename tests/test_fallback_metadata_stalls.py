"""Torrents stuck at "downloading metadata": found in Sonarr's queue, removed, searched again.

A magnet that finds no peer never gets its metadata, and qBittorrent sits on it in `metaDL` for
good: one can sit there for weeks. Sonarr doesn't time it out, so
the fallback container does, when `fallback.clear_metadata_stalls` is on: once a download has sat
in that state for `metadata_minutes`, it is removed from qBittorrent and blocklisted in one call,
and Sonarr is asked to search for its episodes again.

Everything about how Sonarr shows one is pinned against a synthetic queue in
the shape of the v5 beta's answer (tests/fixtures/sonarr_queue_synthetic.json): status `queued`, Sonarr's own words
in errorMessage, one row per episode, so a six-episode pack is six rows of one download.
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
from reefarr.sonarr import Sonarr

FIXTURE = Path(__file__).parent / "fixtures" / "sonarr_queue_synthetic.json"
# 41 minutes 59 seconds after the newest stuck download (the Harbour pack) was grabbed at 09:48:01
NOW = dt.datetime(2026, 10, 22, 10, 30, tzinfo=dt.timezone.utc)


def queue() -> list[dict]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["records"]


def row(queue_id=1, download_id="AB", episode_id=11, minutes_ago=60.0, status="queued",
        message="qBittorrent is downloading metadata", protocol="torrent", season=2, number=1,
        series="Harbour", title="Harbour.S02E01.720p.x265"):
    return {"id": queue_id, "downloadId": download_id, "episodeId": episode_id, "seriesId": 5,
            "status": status, "errorMessage": message, "protocol": protocol, "title": title,
            "indexer": "Indexer A (Prowlarr)", "size": 0,
            "added": (NOW - dt.timedelta(minutes=minutes_ago)).isoformat().replace("+00:00", "Z"),
            "series": {"id": 5, "title": series},
            "episode": {"id": episode_id, "seasonNumber": season, "episodeNumber": number}}


# ── the config ───────────────────────────────────────────────────────────────


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


BASE = {"sonarr": {"url": "http://sonarr:8989"}, "series": []}


def test_it_ships_off_and_waits_half_an_hour(tmp_path, monkeypatch):
    spec = _load(dict(BASE), tmp_path, monkeypatch).fallback
    assert spec.clear_metadata_stalls is False
    assert spec.metadata_minutes == 30


@pytest.mark.parametrize("raw", ["true", "yes", 1, [True]])
def test_only_a_real_true_turns_it_on(tmp_path, monkeypatch, raw):
    assert not _load({**BASE, "fallback": {"clear_metadata_stalls": raw}}, tmp_path,
                     monkeypatch).fallback.clear_metadata_stalls
    assert _load({**BASE, "fallback": {"clear_metadata_stalls": True}}, tmp_path,
                 monkeypatch).fallback.clear_metadata_stalls


def test_it_is_its_own_switch_and_not_the_fallbacks(tmp_path, monkeypatch):
    spec = _load({**BASE, "fallback": {"clear_metadata_stalls": True, "metadata_minutes": 45}},
                 tmp_path, monkeypatch).fallback
    assert spec.enabled is False and spec.clear_metadata_stalls and spec.metadata_minutes == 45


@pytest.mark.parametrize("value", [9, 10081, "30", True, float("nan"), -1])
def test_minutes_it_cannot_use_are_refused_by_name(tmp_path, monkeypatch, value):
    """Under ten minutes a healthy magnet still asking the swarm would be thrown away."""
    with pytest.raises(SystemExit, match=r"fallback\.metadata_minutes has to be"):
        _load({**BASE, "fallback": {"metadata_minutes": value}}, tmp_path, monkeypatch)


# ── finding them ─────────────────────────────────────────────────────────────


def test_the_queue_has_seven_stuck_downloads():
    """Seven downloads in twelve rows: six single episodes and the Harbour S02 pack. Not the
    stalled ones (they have their metadata, they just have no seeds) and not the ones qBittorrent
    says lost their files."""
    found = fallback.stalled(queue(), NOW, 30)
    assert [(f["series"], f["codes"]) for f in found] == [
        ("Dr Sample's Science Hour", "S02E06"),
        ("Salt & Pepper: Quiz Night", "S09E06"),
        ("Salt & Pepper: Quiz Night", "S09E08"),
        ("Salt & Pepper: Quiz Night", "S11E13"),
        ("The Cartoon Show", "S03E02"),
        ("Harbour", "S07E02"),
        ("Harbour", "S02E01–S02E06"),
    ]


def test_a_pack_is_one_download_removed_once_and_every_episode_searched():
    pack = fallback.stalled(queue(), NOW, 30)[-1]
    assert pack["download_id"] == "C967A64CB14028D512C9791E558E08BAA7196B50"
    assert pack["queue_id"] == 5011
    assert pack["episode_ids"] == [1121, 1122, 1123, 1124, 1125, 1126]
    assert pack["indexer"] == "Indexer E (Prowlarr)"
    assert pack["added"] == dt.datetime(2026, 10, 22, 9, 48, 1, tzinfo=dt.timezone.utc)


def test_a_packs_episodes_are_searched_in_order_whatever_order_the_queue_lists_them():
    rows = [row(queue_id=9 - n, episode_id=20 + n, number=n) for n in (3, 1, 2)]
    found = fallback.stalled(rows, NOW, 30)
    assert found[0]["episode_ids"] == [21, 22, 23] and found[0]["codes"] == "S02E01–S02E03"
    assert found[0]["queue_id"] == 6


def test_one_younger_than_the_threshold_is_left_to_find_its_peers():
    """The pack was grabbed at 09:48: at 10:10 it has had 22 minutes, not 30."""
    found = fallback.stalled(queue(), dt.datetime(2026, 10, 22, 10, 10, tzinfo=dt.timezone.utc), 30)
    assert "Harbour" not in [f["series"] for f in found if f["codes"].startswith("S02")]
    assert len(found) == 6


def test_sonarrs_other_metadata_message_counts_too():
    """With DHT off qBittorrent can't resolve a magnet at all, and Sonarr says that instead,
    as a warning."""
    found = fallback.stalled([row(status="warning",
                                  message="qBittorrent cannot resolve magnet link with DHT disabled")],
                             NOW, 30)
    assert len(found) == 1


@pytest.mark.parametrize("change", [
    {"status": "downloading"},
    {"message": "The download is stalled with no connections"},
    {"message": None},
    {"protocol": "usenet"},
    {"minutes_ago": 29},
])
def test_anything_else_in_the_queue_is_left_alone(change):
    assert fallback.stalled([row(**change)], NOW, 30) == []


@pytest.mark.parametrize("field, value", [
    ("added", None), ("added", "yesterday"), ("added", 5),
    ("episodeId", None), ("episodeId", "11"), ("episodeId", True), ("id", None),
])
def test_a_row_it_cannot_be_sure_of_is_left_alone(field, value):
    """No grab time is no age, and no episode is nothing to search for again."""
    bad = row()
    bad[field] = value
    assert fallback.stalled([bad, "junk", None], NOW, 30) == []


def test_without_the_series_and_episode_attached_it_still_acts():
    bare = row()
    del bare["series"], bare["episode"]
    found = fallback.stalled([bare], NOW, 30)
    assert found[0]["series"] == "" and found[0]["codes"] == "S??E??"
    assert found[0]["episode_ids"] == [11]


# ── clearing them ────────────────────────────────────────────────────────────


class FakeSonarr:
    def __init__(self, rows, fail_remove=(), fail_search=False, fail_queue=False):
        self.rows = rows
        self.fail_remove, self.fail_search, self.fail_queue = fail_remove, fail_search, fail_queue
        self.calls = []

    def queue(self):
        self.calls.append(("queue",))
        if self.fail_queue:
            raise ConnectionError("down")
        return self.rows

    def remove_queued(self, queue_id):
        self.calls.append(("remove", queue_id))
        if queue_id in self.fail_remove:
            raise KeyError(queue_id)

    def search_episodes(self, episode_ids):
        self.calls.append(("search", list(episode_ids)))
        if self.fail_search:
            raise TimeoutError()


def _store(tmp_path):
    """Every download these tests have was first seen stuck half an hour ago (what counts as first
    seen is test_fallback_metadata_first_sight's)."""
    store = fallback.Store(tmp_path / ".fallback.json", clock=lambda: NOW)
    since = (NOW - dt.timedelta(minutes=30)).isoformat()
    store.data["metadata_watch"] = {r["downloadId"]: since for r in queue()} | dict.fromkeys(
        ("AB", "A", "B"), since)
    return store


def test_each_stuck_download_is_removed_blocklisted_and_searched_for_again(tmp_path):
    sonarr, store = FakeSonarr(queue()), _store(tmp_path)
    fallback.clear_stalls(sonarr, store, NOW, 30, dry_run=False, said=set())

    removes = [c[1] for c in sonarr.calls if c[0] == "remove"]
    searches = [c[1] for c in sonarr.calls if c[0] == "search"]
    assert len(removes) == 7 and len(set(removes)) == 7
    assert searches[-1] == [1121, 1122, 1123, 1124, 1125, 1126]
    # the search for a download comes after its removal, never before
    assert sonarr.calls.index(("remove", 5011)) < sonarr.calls.index(("search", searches[-1]))

    state = fallback.read(store.path)
    assert len(state["cleared"]) == 7
    newest = state["cleared"][0]
    assert (newest["series"], newest["codes"], newest["searched"]) == ("Harbour", "S02E01–S02E06", True)
    assert newest["release"] == "c967a64cb14028d512c9791e558e08baa7196b50"
    assert newest["added"] == "2026-10-22T09:48:01+00:00"
    assert state["stalls_checked"] == "2026-10-22T10:30:00+00:00"
    lines = [line["line"] for line in state["log"]]
    assert ("Salt & Pepper: Quiz Night S09E06: removed Salt.and.Pepper.Quiz.Night.S09E06.1080p.x265-GRPTWO, "
            "stuck downloading metadata for 39 days; blocklisted, searching again") in lines
    assert any(line.startswith("Harbour S02E01–S02E06: removed ") and "for 41 minutes;" in line
               for line in lines)


def test_a_dry_run_removes_nothing_and_says_so_once(tmp_path):
    sonarr, store, said = FakeSonarr([row()]), _store(tmp_path), set()
    fallback.clear_stalls(sonarr, store, NOW, 30, dry_run=True, said=said)
    fallback.clear_stalls(sonarr, store, NOW, 30, dry_run=True, said=said)

    assert [c for c in sonarr.calls if c[0] != "queue"] == []
    state = fallback.read(store.path)
    assert state["cleared"] == []
    assert [line["line"] for line in state["log"]] == [
        "Harbour S02E01: would remove Harbour.S02E01.720p.x265, stuck downloading metadata for "
        "60 minutes (dry run)"]


def test_a_removal_that_fails_is_not_searched_and_is_said_once(tmp_path):
    sonarr, store, said = FakeSonarr([row(queue_id=7)], fail_remove={7}), _store(tmp_path), set()
    fallback.clear_stalls(sonarr, store, NOW, 30, dry_run=False, said=said)
    fallback.clear_stalls(sonarr, store, NOW, 30, dry_run=False, said=said)

    assert [c for c in sonarr.calls if c[0] == "search"] == []
    state = fallback.read(store.path)
    assert state["cleared"] == []
    assert [line["line"] for line in state["log"]] == [
        "Harbour S02E01: could not remove Harbour.S02E01.720p.x265 from Sonarr's queue: KeyError"]


@pytest.mark.parametrize("raw", ["true", "yes", 1, [True]])
def test_only_a_real_true_in_the_file_reads_as_searched(tmp_path, raw):
    """The page says "searching again" for it, so a hand edit that isn't a yes isn't one."""
    path = tmp_path / ".fallback.json"
    path.write_text(json.dumps({"cleared": [{"at": "2026-10-22T10:30:00+00:00", "release": "r",
                                             "searched": raw}]}), encoding="utf-8")
    assert fallback.read(path)["cleared"][0]["searched"] is False


def test_a_search_that_fails_after_the_removal_says_so(tmp_path):
    sonarr, store = FakeSonarr([row()], fail_search=True), _store(tmp_path)
    fallback.clear_stalls(sonarr, store, NOW, 30, dry_run=False, said=set())

    cleared = fallback.read(store.path)["cleared"][0]
    assert cleared["searched"] is False
    assert cleared["detail"] == "blocklisted, but the search failed: TimeoutError"


def test_one_bad_download_does_not_stop_the_rest(tmp_path):
    rows = [row(queue_id=1, download_id="A"), row(queue_id=2, download_id="B", episode_id=12)]
    sonarr, store = FakeSonarr(rows, fail_remove={1}), _store(tmp_path)
    fallback.clear_stalls(sonarr, store, NOW, 30, dry_run=False, said=set())
    assert ("remove", 2) in sonarr.calls and ("search", [12]) in sonarr.calls


@pytest.mark.parametrize("minutes, said", [(45, "45 minutes"), (119, "119 minutes"),
                                           (150, "2 hours"), (47 * 60, "47 hours"),
                                           (49 * 60, "2 days")])
def test_how_long_it_sat_is_said_in_a_unit_a_person_reads(minutes, said):
    assert fallback.how_long(dt.timedelta(minutes=minutes)) == said


# ── the Sonarr calls ─────────────────────────────────────────────────────────


class _Answer:
    def raise_for_status(self):
        pass

    def json(self):
        return {"id": 1}


class _Recorder:
    def __init__(self):
        self.headers = {}
        self.calls = []

    def delete(self, url, **kw):
        self.calls.append(("DELETE", url, kw))
        return _Answer()

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        return _Answer()


def _client():
    sonarr = Sonarr("http://sonarr:8989", "k")
    recorder = _Recorder()
    sonarr._sessions.session = recorder
    return sonarr, recorder


def test_removal_takes_it_out_of_qbittorrent_and_blocklists_it_without_sonarrs_own_search():
    """skipRedownload because the search is ours to make: Sonarr's own one waits on a setting
    (autoRedownloadFailed) this can't see, and the page couldn't say whether it happened."""
    sonarr, recorder = _client()
    sonarr.remove_queued(5011)
    method, url, kw = recorder.calls[0]
    assert (method, url) == ("DELETE", "http://sonarr:8989/api/v3/queue/5011")
    assert kw["params"] == {"removeFromClient": "true", "blocklist": "true",
                            "skipRedownload": "true"}


def test_the_search_again_is_one_episode_search_for_all_of_them():
    sonarr, recorder = _client()
    sonarr.search_episodes([1121, 1122])
    method, url, kw = recorder.calls[0]
    assert (method, url) == ("POST", "http://sonarr:8989/api/v3/command")
    assert kw["json"] == {"name": "EpisodeSearch", "episodeIds": [1121, 1122]}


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
    checks = []
    monkeypatch.setattr(fallback, "clear_stalls",
                        lambda sonarr, store, now, minutes, *, dry_run, said:
                        checks.append((now, minutes, dry_run)))
    daemon = fallback.Daemon("config.yml", cfg, clock=clock, sleep=clock.sleep,
                             sonarr_for=lambda c: object())
    return daemon, cfg, checks


START = dt.datetime(2026, 10, 22, 12, 0, tzinfo=dt.timezone.utc)


def test_off_it_never_looks_at_the_queue(tmp_path, monkeypatch):
    clock = Clock(START)
    daemon, _, checks = _daemon(tmp_path, monkeypatch, clock, enabled=True)
    for _ in range(10):
        daemon.step()
    assert checks == []


def test_on_it_looks_every_five_minutes_while_the_fallback_waits(tmp_path, monkeypatch):
    clock = Clock(START)
    daemon, _, checks = _daemon(tmp_path, monkeypatch, clock, enabled=True,
                                clear_metadata_stalls=True, metadata_minutes=45)
    while clock.now < START + dt.timedelta(minutes=11):
        assert daemon.step() == "waiting"
    assert [(now - START, minutes) for now, minutes, _ in checks] == [
        (dt.timedelta(0), 45), (dt.timedelta(minutes=5), 45), (dt.timedelta(minutes=10), 45)]


def test_it_looks_with_the_fallback_itself_switched_off(tmp_path, monkeypatch):
    clock = Clock(START)
    daemon, _, checks = _daemon(tmp_path, monkeypatch, clock, enabled=False,
                                clear_metadata_stalls=True)
    while clock.now < START + dt.timedelta(minutes=6):
        assert daemon.step() == "off"
    assert len(checks) == 2


def test_a_dry_run_reaches_the_check(tmp_path, monkeypatch):
    clock = Clock(START)
    daemon, cfg, checks = _daemon(tmp_path, monkeypatch, clock, clear_metadata_stalls=True)
    cfg.dry_run = True
    daemon.step()
    assert checks[0][2] is True


def test_sonarr_not_answering_is_said_once_and_the_process_goes_on(tmp_path, monkeypatch):
    real = fallback.clear_stalls
    clock = Clock(START)
    daemon, cfg, _ = _daemon(tmp_path, monkeypatch, clock, clear_metadata_stalls=True)
    monkeypatch.setattr(fallback, "clear_stalls", real)
    daemon.sonarr_for = lambda c: FakeSonarr([], fail_queue=True)
    while clock.now < START + dt.timedelta(minutes=11):
        daemon.step()
    lines = [line["line"] for line in fallback.read(cfg.fallback_file)["log"]]
    assert lines.count("the check for stuck downloads failed: ConnectionError") == 1

