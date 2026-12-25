"""The quality fallback's file in the hostile-state-file matrix (hostile.py).

.fallback.json is written by the fallback process and read by the Quality fallback page, and by
the fallback process itself when it starts (Store), so what a hand edit puts in it reaches both.
"""

from __future__ import annotations

import datetime as dt
import types

from hostile import Family, assert_holds, run_matrix
from reefarr import fallback, leftovers
from reefarr import web as web_module
from reefarr.config import LeftoverSpec
from test_hostile_caches import _get_ok
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401

NOW = dt.datetime(2026, 10, 20, 2, 0, tzinfo=dt.timezone.utc)


def _missing(episode_id, days_ago, title="All Creatures"):
    return {"id": episode_id, "seasonNumber": 7, "episodeNumber": episode_id, "title": "Ep",
            "airDateUtc": (NOW - dt.timedelta(days=days_ago)).isoformat(),
            "series": {"title": title, "qualityProfileId": 8}}


def _release(episode_id, title):
    return {"guid": f"g{episode_id}", "indexerId": 1, "title": title, "qualityWeight": 3,
            "customFormatScore": 0, "seeders": 5, "size": 2_000_000_000, "fullSeason": False,
            "rejected": True, "rejections": [fallback.GATE + ": /x265/"],
            "mappedEpisodeInfo": [{"id": episode_id}], "indexer": "Indexer A",
            "quality": {"quality": {"name": "WEBDL-1080p"}}}


class _Sonarr:
    def quality_profiles(self):
        return [{"id": 10, "name": "Streaming Rip"}]

    def missing(self):
        return [_missing(1, 1), _missing(2, 5), _missing(3, 6)]

    def queued_episode_ids(self):
        return set()

    def releases(self, episode_id):
        if episode_id == 4:
            # what replaces the stalled download of episode 4: Sonarr would take it but for the queue
            return [{**_release(4, "Show.S07E04.x265"), "rejections": ["Release in queue already meets cutoff"]}]
        return [_release(episode_id, f"Show.S07E0{episode_id}.h264")] if episode_id == 2 else []

    def grab(self, release, episode_id):
        pass

    def episode(self, episode_id):
        return {"hasFile": True, "episodeFileId": 9}

    def episode_file(self, file_id):
        return {"customFormatScore": 100, "dateAdded": "2026-10-19T00:00:00Z"}

    def queue(self):
        # one magnet stuck at "downloading metadata" for an hour, as the v5 beta lists it
        return [{"id": 7, "downloadId": "AB12", "episodeId": 3, "status": "queued",
                 "errorMessage": fallback.METADATA[0], "protocol": "torrent",
                 "added": (NOW - dt.timedelta(hours=1)).isoformat(), "title": "Show.S07E03.x265",
                 "indexer": "Indexer A", "series": {"title": "All Creatures"},
                 "episode": {"seasonNumber": 7, "episodeNumber": 3}}] + [
            # two stalled downloads: episode 4's has something to replace it, episode 5's hasn't
            {"id": 7 + n, "downloadId": f"CD{n}", "episodeId": n, "status": "warning",
             "errorMessage": fallback.STALLED[0], "protocol": "torrent", "size": 1000,
             "sizeleft": 400, "added": (NOW - dt.timedelta(days=9)).isoformat(),
             "title": f"Show.S07E0{n}.x265.stalled", "indexer": "Indexer B",
             "series": {"title": "All Creatures"}, "episode": {"seasonNumber": 7, "episodeNumber": n}}
            for n in (4, 5)]

    def remove_queued(self, queue_id):
        pass

    def blocklist(self):
        return [{"episodeIds": [5], "sourceTitle": "Show.S07E05.x265.dead", "indexer": "Indexer B"}]

    def imports(self, episode_id):
        return []

    def search_episodes(self, episode_ids):
        pass


def _left(url, category):
    """qBittorrent's answer: one torrent finished long ago, one never finished, one unreadable."""
    old = int((NOW - dt.timedelta(days=4)).timestamp())
    one = {"category": category, "added_on": old, "completion_on": old, "progress": 1,
           "state": "stalledUP", "size": 1000, "hash": "aa", "name": "A Book"}
    return [one, {**one, "hash": "bb", "name": "Another", "completion_on": -1, "progress": 0.5,
                  "state": "stalledDL"},
            "junk"]


_LEFTOVERS = LeftoverSpec(True, "http://qbittorrent:8080", "readmeabook", 24.0)


def _no_answer(url, category):
    raise leftovers.Refused(403)


def _write(path):
    """The file as a run writes it: a run, a grab, a grace row, a nothing row and a log, and a
    download each queue check cleared, and a stalled download still being timed, and two
    left-behind torrents with a later look that failed."""
    from types import SimpleNamespace

    from reefarr.config import FallbackSpec
    store = fallback.Store(path, clock=lambda: NOW)
    fallback.run(SimpleNamespace(fallback=FallbackSpec(), dry_run=False), _Sonarr(), store,
                 "schedule", pause=0)
    fallback.clear_stalls(_Sonarr(), store, NOW - dt.timedelta(minutes=30), 30, dry_run=False, said=set())
    fallback.clear_stalls(_Sonarr(), store, NOW, 30, dry_run=False, said=set())
    # first sight starts both clocks; two days on, episode 4's is replaced and episode 5's stays
    fallback.clear_stalled(_Sonarr(), store, NOW - dt.timedelta(hours=49), 48, dry_run=False, said=set())
    fallback.clear_stalled(_Sonarr(), store, NOW, 48, dry_run=False, said=set())
    fallback.check_leftovers(_LEFTOVERS, _left, store, NOW)
    fallback.check_leftovers(_LEFTOVERS, _no_answer, store, NOW)
    store.idle(NOW + dt.timedelta(hours=20))


def _contract(got):
    assert got["state"] in fallback.STATES + (None,)
    assert isinstance(got["progress"], str)
    for key in ("grabs", "episodes", "log", "cleared", "leftovers"):
        assert isinstance(got[key], list)
    for key in ("leftovers_total", "leftovers_finished", "leftovers_unread"):
        assert type(got[key]) is int
    assert isinstance(got["leftovers_category"], str)
    for torrent in got["leftovers"]:
        assert torrent["name"] and torrent["kind"] in leftovers.KINDS
        assert isinstance(torrent["added"], str)
        assert torrent["percent"] is None or 0 <= torrent["percent"] <= 100
        assert torrent["size"] is None or isinstance(torrent["size"], int)
    for cleared in got["cleared"]:
        assert isinstance(cleared["release"], str) and isinstance(cleared["searched"], bool)
        assert cleared["added"] is None or isinstance(cleared["added"], str)
        assert cleared["kind"] in fallback.CLEARED_KINDS and isinstance(cleared["why"], str)
    assert isinstance(got["stall_watch"], dict)
    for key, entry in got["stall_episodes"].items():
        assert key.isdigit() and isinstance(entry["replaced"], int) and isinstance(entry["first"], str)
    for key, entry in got["metadata_episodes"].items():
        assert key.isdigit() and isinstance(entry["replaced"], int) and isinstance(entry["first"], str)
    for key, since in got["metadata_watch"].items():
        assert isinstance(key, str) and isinstance(since, str)
    for key, entry in got["stall_watch"].items():
        assert isinstance(key, str) and isinstance(entry["sizeleft"], int)
        assert isinstance(entry["since"], str)
        assert entry["looked"] is None or isinstance(entry["looked"], str)
    for grab in got["grabs"]:
        assert grab["kind"] in fallback.KINDS and isinstance(grab["episode_id"], int)
        assert grab["size"] is None or isinstance(grab["size"], int)
    for episode in got["episodes"]:
        assert episode["outcome"] in fallback.OUTCOMES
    if got["run"] is not None:
        for key in fallback.COUNTERS:
            assert isinstance(got["run"][key], int)


def _use(got, tmp_path, path):
    """What the process does with a file it reads at start: follow every grab, log, run. And
    the rail's count of what the page lists past the grace period, which every page draws
    (web._past_grace): a count, and the page's own."""
    counted = web_module._past_grace(types.SimpleNamespace(fallback_file=path))
    assert type(counted) is int and counted == sum(
        1 for e in got["episodes"] if e["outcome"] in web_module._FALLBACK_OUTCOMES)
    store = fallback.Store.__new__(fallback.Store)
    store.path, store.clock, store.data = tmp_path / "use.json", (lambda: NOW), got
    for grab in got["grabs"]:
        web_module._grab_status(grab, NOW)
    for cleared in got["cleared"]:
        web_module._cleared_why(cleared)
    fallback.stalled_downloads(_Sonarr().queue(), NOW, 48, got["stall_watch"])
    fallback.clear_stalled(_Sonarr(), store, NOW + dt.timedelta(days=3), 48, dry_run=True, said=set())
    fallback.clear_stalls(_Sonarr(), store, NOW + dt.timedelta(days=3), 30, dry_run=False, said=set())
    fallback.follow(_Sonarr(), store, NOW)
    shown = web_module._leftovers(types.SimpleNamespace(leftovers=_LEFTOVERS), got, NOW)
    assert shown["more"] >= 0 and shown["finished_n"] >= len(shown["finished"])
    assert shown["unfinished_n"] >= len(shown["unfinished"])
    fallback.check_leftovers(_LEFTOVERS, _left, store, NOW)
    fallback.check_leftovers(_LEFTOVERS, _no_answer, store, NOW)
    store.say("a line")
    store.begin("asked", False)
    store.finish("")


def test_the_fallback_file_survives_the_matrix(settings_client, tmp_path):  # noqa: F811
    client, config_path = settings_client
    path = tmp_path / "state" / "fallback.json"
    config_path.write_text(config_path.read_text(encoding="utf-8")
                           + f"\nfallback_file: {path.as_posix()}\nfallback:\n  enabled: true\n"
                           + "leftover_torrents:\n  enabled: true\n  category: readmeabook\n",
                           encoding="utf-8")
    fam = Family(
        name="fallback", path=path,
        write=lambda: _write(path),
        read=fallback.read,
        check=_contract,
        use=lambda got: _use(got, tmp_path, path),
        pages=lambda: _get_ok(client, "/", "/fallback", "/fallback?asked=1", "/settings"),
        parts=lambda got: dict(got),
    )
    result = run_matrix(fam)
    assert_holds(result)
    written = fallback.read(path)
    assert [c["kind"] for c in written["cleared"]] == ["stalled", "metadata"], written["cleared"]
    assert list(written["stall_watch"]) == ["CD5"], "the file the matrix edits has a watch entry"
    assert list(written["stall_episodes"]) == ["4"], "and an episode's count"
    assert written["metadata_watch"] and written["metadata_episodes"], "and a magnet's"
    assert [t["kind"] for t in written["leftovers"]] == ["finished", "unfinished"]
    assert written["leftovers_failed"] and written["leftovers_unread"] == 1
    # the matrix really ran: every field of a grab, an episode row and the run was edited,
    # and the page drawn for each distinct reading
    assert result.variants > 500 and result.pages_rendered > 50, result
