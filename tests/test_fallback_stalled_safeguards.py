"""The stalled check's three safeguards.

Without them, some replacements came back as the identical torrent, and downloads nearly done
were thrown away for releases that never downloaded.
The cause was that "another release" was often the same one: Sonarr's search results seldom carry
a torrent hash, its blocklist never does, and the
same torrent is listed by each indexer under its own spelling of the name. And the public indexers'
seeder counts are fiction.

So now:
- a release is the same release when its name is, case, punctuation and tracker tags aside; an
  alternative must differ from the stalled download and from everything on Sonarr's blocklist for
  the episode, from any indexer;
- a download 90% done or more is left to finish;
- after two replacements of an episode with nothing imported since the first, it is left alone.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

from reefarr import fallback
from reefarr.sonarr import Sonarr

NOW = dt.datetime(2026, 10, 27, 12, 0, tzinfo=dt.timezone.utc)
QUEUE_CUTOFF = "Release in queue already meets cutoff"
EP = 1905  # Salt & Pepper: Quiz Night S09E05


def iso(when):
    return when.isoformat(timespec="seconds")


def row(queue_id=1, download_id="8B7A597F9F", episode_id=EP, sizeleft=780, size=780,
        title="Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO"):
    return {"id": queue_id, "downloadId": download_id, "episodeId": episode_id, "seriesId": 2,
            "status": "warning", "errorMessage": "The download is stalled with no connections",
            "protocol": "torrent", "title": title, "indexer": "Indexer C (Prowlarr)",
            "size": size, "sizeleft": sizeleft, "added": iso(NOW - dt.timedelta(days=2)),
            "series": {"title": "Salt & Pepper: Quiz Night"},
            "episode": {"seasonNumber": 9, "episodeNumber": 5}}


def watched(sizeleft=780, hours_ago=49.0):
    return {"sizeleft": sizeleft, "since": iso(NOW - dt.timedelta(hours=hours_ago)), "looked": None}


def release(title, indexer, seeders, episode_id=EP):
    return {"guid": f"g-{indexer}-{title}", "indexerId": 1, "title": title, "indexer": indexer,
            "seeders": seeders, "fullSeason": False, "rejected": True,
            "rejections": [QUEUE_CUTOFF], "mappedEpisodeInfo": [{"id": episode_id}]}


# What Sonarr's search for S09E05 returned on 2026-10-26 with every rejection but the queue's set aside,
# and the two entries its blocklist held for that episode.
SEARCH = [
    release("Salt and Pepper Quiz Night S09E05 1080p x265 GRPTWO", "Indexer C (Prowlarr)", 11),
    release("Salt and Pepper Quiz Night S09E05 1080p x265 GRPTWO", "Indexer D (Prowlarr)", 5),
    release("Salt and Pepper Quiz Night S09E05 1080p HEVC x265 GRPONE", "Indexer D (Prowlarr)", 17),
    release("Salt.and.Pepper.Quiz.Night.S09E05.720p.x265-GRPTHREE", "Indexer B (Prowlarr)", 11),
    release("Salt and Pepper Quiz Night S09E05 720p x265 GRPTHREE", "Indexer C (Prowlarr)", 17),
    release("Salt and Pepper Quiz Night S09E05 720p x265 GRPTHREE", "Indexer D (Prowlarr)", 6),
]
BLOCKLIST = [
    {"episodeIds": [EP], "indexer": "Indexer C (Prowlarr)",
     "sourceTitle": "Salt and Pepper Quiz Night S09E05 1080p HEVC x265 GRPONE"},
    {"episodeIds": [EP], "indexer": "Indexer B (Prowlarr)",
     "sourceTitle": "Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO"},
    {"episodeIds": [99], "indexer": "Indexer B (Prowlarr)",
     "sourceTitle": "Salt.and.Pepper.Quiz.Night.S09E05.720p.x265-GRPTHREE"},  # another episode's
]


# ── one release, however each indexer spells it ─────────────────────────────


@pytest.mark.parametrize("a, b", [
    ("Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO", "Salt and Pepper Quiz Night S09E05 1080p x265 GRPTWO"),
    ("Harbour.S07E06.1080p.HEVC.x265-GRPONE[tracker.example]", "Harbour S07E06 1080p HEVC x265 GRPONE"),
    ("Harbour.S07E06.1080p.HEVC.x265-GRPONE[TRACKER.example].mkv[tracker]", "harbour s07e06 1080p hevc x265 grpone mkv"),
    ("The_Loud_House_S08E12 ", "the loud house s08e12"),
])
def test_the_same_release_under_another_spelling_is_one_name(a, b):
    assert fallback.release_name(a) == fallback.release_name(b)


@pytest.mark.parametrize("a, b", [
    ("Salt and Pepper Quiz Night S09E05 1080p x265 GRPTWO", "Salt and Pepper Quiz Night S09E05 1080p x265 GRPONE"),
    ("Salt and Pepper Quiz Night S09E05 1080p x265 GRPTWO", "Salt and Pepper Quiz Night S09E05 720p x265 GRPTWO"),
    ("Salt and Pepper Quiz Night S09E05 1080p x265 GRPTWO", "Salt and Pepper Quiz Night S09E06 1080p x265 GRPTWO"),
])
def test_another_group_quality_or_episode_is_another_release(a, b):
    assert fallback.release_name(a) != fallback.release_name(b)


def test_s09e05s_only_alternative_is_the_one_release_nobody_removed_yet():
    """Once, the stalled GRPTWO counted its own two other listings, and the GRPONE that had
    already died once, as alternatives."""
    item = fallback.stalled_downloads([row()], NOW, 48, {"8B7A597F9F": watched()})[0][0]
    dead = fallback.dead_names(BLOCKLIST)
    found = fallback.alternatives(SEARCH, item, dead.get(EP, set()))
    assert {r["title"] for r in found} == {"Salt.and.Pepper.Quiz.Night.S09E05.720p.x265-GRPTHREE",
                                           "Salt and Pepper Quiz Night S09E05 720p x265 GRPTHREE"}


def test_the_blocklist_is_read_by_episode():
    dead = fallback.dead_names(BLOCKLIST + [
        {"episodeIds": "junk"}, "junk", {"sourceTitle": 5},
        {"episodeIds": ["7", True, None, 7.0], "sourceTitle": "Show.S01E01.x265"},
        {"episodeIds": [77], "sourceTitle": "[tracker.example]"},  # nothing left of it once spelt out
    ])
    assert set(dead) == {EP, 99}
    assert dead[EP] == {"salt and pepper quiz night s09e05 1080p hevc x265 grpone",
                        "salt and pepper quiz night s09e05 1080p x265 grptwo"}
    assert dead[99] == {"salt and pepper quiz night s09e05 720p x265 grpthree"}


def test_its_own_release_under_another_indexers_spelling_is_never_an_alternative():
    """Even with nothing on the blocklist: the stalled torrent listed elsewhere is still it."""
    item = fallback.stalled_downloads([row()], NOW, 48, {"8B7A597F9F": watched()})[0][0]
    assert fallback.alternatives(SEARCH[:2], item) == []
    assert len(fallback.alternatives(SEARCH[2:3], item)) == 1


# ── clearing ─────────────────────────────────────────────────────────────────


class FakeSonarr:
    def __init__(self, rows, releases=(), blocklist=(), imports=(), fail_blocklist=False):
        self.rows, self.release_list, self.block = rows, list(releases), list(blocklist)
        self.import_list, self.fail_blocklist = list(imports), fail_blocklist
        self.calls = []

    def queue(self):
        return self.rows

    def blocklist(self):
        self.calls.append(("blocklist",))
        if self.fail_blocklist:
            raise ConnectionError()
        return self.block

    def imports(self, episode_id):
        self.calls.append(("imports", episode_id))
        return self.import_list

    def releases(self, episode_id):
        self.calls.append(("releases", episode_id))
        return self.release_list

    def grab(self, chosen, episode_id):
        self.calls.append(("grab", chosen["title"], episode_id))

    def remove_queued(self, queue_id):
        self.calls.append(("remove", queue_id))


def _store(tmp_path, watch=None, episodes=None):
    store = fallback.Store(tmp_path / ".fallback.json", clock=lambda: NOW)
    store.data["stall_watch"] = watch or {}
    store.data["stall_episodes"] = episodes or {}
    return store


def _lines(store):
    return [line["line"] for line in fallback.read(store.path)["log"]]


def _run(sonarr, store):
    fallback.clear_stalled(sonarr, store, NOW, 48, dry_run=False, said=set())


def test_the_why_counts_releases_not_listings(tmp_path):
    sonarr = FakeSonarr([row()], SEARCH, BLOCKLIST)
    store = _store(tmp_path, {"8B7A597F9F": watched()})
    _run(sonarr, store)
    assert ("remove", 1) in sonarr.calls
    assert fallback.read(store.path)["cleared"][0]["why"] == (
        "stalled 2 days with no progress at 0%; 1 other release, best 17 seeders")


def test_with_only_its_own_listings_and_the_dead_left_it_stays(tmp_path):
    sonarr = FakeSonarr([row()], SEARCH[:3], BLOCKLIST)
    store = _store(tmp_path, {"8B7A597F9F": watched()})
    _run(sonarr, store)
    assert ("remove", 1) not in sonarr.calls
    assert _lines(store) == ["Salt & Pepper: Quiz Night S09E05: left alone, stalled 2 days with no "
                             "progress at 0%: Sonarr has no other release of it that it would take"]


def test_the_blocklist_is_read_once_a_check_and_only_when_something_is_due(tmp_path):
    rows = [row(queue_id=n, download_id=f"D{n}", episode_id=n) for n in (1, 2, 3)]
    sonarr = FakeSonarr(rows)
    _run(sonarr, _store(tmp_path, {f"D{n}": watched() for n in (1, 2, 3)}))
    assert sonarr.calls.count(("blocklist",)) == 1
    sonarr = FakeSonarr([row()])
    _run(sonarr, _store(tmp_path / "b", {}))
    assert ("blocklist",) not in sonarr.calls


def test_a_blocklist_that_cannot_be_read_ends_the_check(tmp_path):
    """Without it there is no telling a dead release from a live one, so nothing is replaced."""
    sonarr = FakeSonarr([row()], SEARCH, fail_blocklist=True)
    with pytest.raises(ConnectionError):
        _run(sonarr, _store(tmp_path, {"8B7A597F9F": watched()}))
    assert ("remove", 1) not in sonarr.calls


@pytest.mark.parametrize("sizeleft, acted", [(78, False), (79, True)])
def test_ninety_percent_done_or_more_is_left_to_finish(tmp_path, sizeleft, acted):
    sonarr = FakeSonarr([row(sizeleft=sizeleft)], SEARCH, BLOCKLIST)
    store = _store(tmp_path, {"8B7A597F9F": watched(sizeleft)})
    _run(sonarr, store)
    assert (("remove", 1) in sonarr.calls) is acted
    if not acted:
        assert ("releases", EP) not in sonarr.calls
        assert _lines(store) == ["Salt & Pepper: Quiz Night S09E05: left alone, stalled 2 days with no "
                                 "progress at 90%: close enough to finishing to wait for"]
        assert fallback.read(store.path)["stall_watch"]["8B7A597F9F"]["looked"] == iso(NOW)


def test_one_named_by_its_hash_alone_is_left_alone(tmp_path):
    title = "c967a64cb14028d512c9791e558e08baa7196b50"
    sonarr = FakeSonarr([row(title=title)], SEARCH, BLOCKLIST)
    store = _store(tmp_path, {"8B7A597F9F": watched()})
    _run(sonarr, store)
    assert ("releases", EP) not in sonarr.calls
    assert _lines(store) == [f"Salt & Pepper: Quiz Night S09E05: left alone, stalled 2 days with no "
                             f"progress at 0%: it has no release name to tell it from another "
                             f"listing of the same torrent"]


def test_a_replacement_is_counted_against_its_episode(tmp_path):
    store = _store(tmp_path, {"8B7A597F9F": watched()})
    _run(FakeSonarr([row()], SEARCH, BLOCKLIST), store)
    assert fallback.read(store.path)["stall_episodes"] == {str(EP): {"replaced": 1, "first": iso(NOW)}}
    first = iso(NOW - dt.timedelta(days=2))
    store = _store(tmp_path / "b", {"8B7A597F9F": watched()}, {str(EP): {"replaced": 1, "first": first}})
    _run(FakeSonarr([row()], SEARCH, BLOCKLIST), store)
    assert fallback.read(store.path)["stall_episodes"][str(EP)] == {"replaced": 2, "first": first}


def test_after_two_with_nothing_imported_it_stays(tmp_path):
    first = iso(NOW - dt.timedelta(days=4))
    sonarr = FakeSonarr([row()], SEARCH, BLOCKLIST,
                        imports=[{"date": "2026-09-13T01:13:00Z"}])  # imported before, not since
    store = _store(tmp_path, {"8B7A597F9F": watched()}, {str(EP): {"replaced": 2, "first": first}})
    _run(sonarr, store)
    assert ("releases", EP) not in sonarr.calls and ("remove", 1) not in sonarr.calls
    assert _lines(store) == ["Salt & Pepper: Quiz Night S09E05: left alone, stalled 2 days with no "
                             "progress at 0%: replaced twice since 2026-10-23 and nothing imported"]
    assert fallback.read(store.path)["stall_watch"]["8B7A597F9F"]["looked"] == iso(NOW)


def test_an_import_since_the_first_starts_the_count_again(tmp_path):
    first = iso(NOW - dt.timedelta(days=4))
    sonarr = FakeSonarr([row()], SEARCH, BLOCKLIST, imports=[{"date": iso(NOW - dt.timedelta(days=1))}])
    store = _store(tmp_path, {"8B7A597F9F": watched()}, {str(EP): {"replaced": 2, "first": first}})
    _run(sonarr, store)
    assert ("remove", 1) in sonarr.calls
    assert fallback.read(store.path)["stall_episodes"][str(EP)] == {"replaced": 1, "first": iso(NOW)}


def test_a_history_that_cannot_be_read_leaves_that_one_and_the_rest_go_on(tmp_path):
    class Broken(FakeSonarr):
        def imports(self, episode_id):
            raise TimeoutError()

    rows = [row(), row(queue_id=2, download_id="OTHER", episode_id=12)]
    sonarr = Broken(rows, SEARCH + [release("Show.S01E02.x265-GRP", "Indexer B (Prowlarr)", 9, episode_id=12)],
                    BLOCKLIST)
    store = _store(tmp_path, {"8B7A597F9F": watched(hours_ago=60), "OTHER": watched()},
                   {str(EP): {"replaced": 2, "first": iso(NOW - dt.timedelta(days=4))}})
    _run(sonarr, store)
    assert ("remove", 1) not in sonarr.calls and ("remove", 2) in sonarr.calls
    assert _lines(store)[0] == ("Salt & Pepper: Quiz Night S09E05: left alone, stalled 2 days with no "
                                "progress at 0%: Sonarr's history could not be read: TimeoutError")


def test_below_the_cap_sonarrs_history_is_not_asked(tmp_path):
    sonarr = FakeSonarr([row()], SEARCH, BLOCKLIST)
    _run(sonarr, _store(tmp_path, {"8B7A597F9F": watched()},
                        {str(EP): {"replaced": 1, "first": iso(NOW - dt.timedelta(days=4))}}))
    assert ("imports", EP) not in sonarr.calls


def test_the_count_keeps_the_newest_episodes(tmp_path):
    episodes = {str(n): {"replaced": 1, "first": iso(NOW - dt.timedelta(minutes=n))}
                for n in range(1, fallback.STALL_EPISODES_KEPT + 6)}
    store = _store(tmp_path, {"8B7A597F9F": watched()}, episodes)
    _run(FakeSonarr([row()], SEARCH, BLOCKLIST), store)
    kept = fallback.read(store.path)["stall_episodes"]
    assert len(kept) == fallback.STALL_EPISODES_KEPT and str(EP) in kept and "1" in kept
    assert str(fallback.STALL_EPISODES_KEPT + 5) not in kept


def test_the_count_reads_back_a_field_at_a_time(tmp_path):
    path = tmp_path / ".fallback.json"
    path.write_text(json.dumps({"stall_episodes": {
        "11": {"replaced": 2, "first": "2026-10-23T00:00:00+00:00"},
        "12": {"replaced": "2", "first": "2026-10-23T00:00:00+00:00"},
        "13": {"replaced": 2},
        "x": {"replaced": 2, "first": "2026-10-23T00:00:00+00:00"},
        "14": "junk"}}), encoding="utf-8")
    assert fallback.read(path)["stall_episodes"] == {
        "11": {"replaced": 2, "first": "2026-10-23T00:00:00+00:00"}}


# ── the Sonarr calls ─────────────────────────────────────────────────────────


class _Answer:
    def __init__(self, body):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return self.body


class _Recorder:
    def __init__(self, bodies):
        self.headers, self.calls, self.bodies = {}, [], list(bodies)

    def get(self, url, **kw):
        self.calls.append((url, kw.get("params")))
        return _Answer(self.bodies.pop(0))


def test_the_blocklist_is_read_to_the_last_page():
    sonarr = Sonarr("http://sonarr:8989", "k")
    page = [{"id": n} for n in range(500)]
    sonarr._sessions.session = _Recorder([{"records": page, "totalRecords": 501},
                                          {"records": [{"id": 500}], "totalRecords": 501}])
    assert len(sonarr.blocklist()) == 501


def test_imports_ask_for_that_episodes_imports_alone():
    sonarr = Sonarr("http://sonarr:8989", "k")
    recorder = _Recorder([{"records": [{"date": "2026-10-25T00:00:00Z"}], "totalRecords": 1}])
    sonarr._sessions.session = recorder
    assert sonarr.imports(EP) == [{"date": "2026-10-25T00:00:00Z"}]
    url, params = recorder.calls[0]
    assert url == "http://sonarr:8989/api/v3/history"
    assert (params["episodeId"], params["eventType"]) == (EP, 3)
