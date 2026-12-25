"""The stalled check grabs the replacement it found, and only then removes the stalled download.

It once removed the stalled download and asked Sonarr for an EpisodeSearch, leaving the
choice to Sonarr. Sonarr's search then grabbed the very release that had
just been removed, listed by another indexer: its
blocklist matches a name on one indexer. The check had already found a release that differs from
the stalled one and from everything on the blocklist, so now it grabs that one itself, by its guid,
the way the quality fallback grabs an x264. The best of them in Sonarr's own order: quality, then
custom-format score, then seeders.

Grab first: if Sonarr won't take the grab, the stalled download is still the only chance at the
episode and stays where it is. A removal that fails after a good grab leaves two downloads of the
episode in the queue; the next look at the stalled one sees the other and removes it, without a
second grab.
"""

from __future__ import annotations

import pytest

from test_fallback_stalled_safeguards import BLOCKLIST, EP, NOW, SEARCH, iso, release, row, watched

from reefarr import fallback

GRPTHREE = "Salt and Pepper Quiz Night S09E05 720p x265 GRPTHREE"
GRPTWO_DOTTED = "Salt.and.Pepper.Quiz.Night.S09E05.1080p.x265-GRPTWO"
LABEL = "Salt & Pepper: Quiz Night S09E05"


def live(queue_id=2, download_id="NEW", episode_id=EP, status="downloading", **fields):
    entry = {"id": queue_id, "downloadId": download_id, "episodeId": episode_id, "status": status,
             "trackedDownloadStatus": "ok", "protocol": "torrent", "title": GRPTHREE, "size": 780,
             "sizeleft": 700, "added": iso(NOW)}
    entry.update(fields)
    return entry


class FakeSonarr:
    def __init__(self, rows, releases=SEARCH, blocklist=BLOCKLIST, fail_grab=False, fail_remove=False):
        self.rows, self.release_list, self.block = rows, list(releases), list(blocklist)
        self.fail_grab, self.fail_remove = fail_grab, fail_remove
        self.calls = []

    def queue(self):
        return self.rows

    def blocklist(self):
        return self.block

    def imports(self, episode_id):
        return []

    def releases(self, episode_id):
        self.calls.append(("releases", episode_id))
        return self.release_list

    def grab(self, chosen, episode_id):
        self.calls.append(("grab", chosen["guid"], episode_id))
        if self.fail_grab:
            raise ConnectionError()

    def remove_queued(self, queue_id):
        self.calls.append(("remove", queue_id))
        if self.fail_remove:
            raise KeyError(queue_id)

    def search_episodes(self, episode_ids):
        self.calls.append(("search", list(episode_ids)))


def _store(tmp_path, watch=None):
    store = fallback.Store(tmp_path / ".fallback.json", clock=lambda: NOW)
    store.data["stall_watch"] = watch if watch is not None else {"8B7A597F9F": watched()}
    return store


def _lines(store):
    return [line["line"] for line in fallback.read(store.path)["log"]]


def _run(sonarr, store, *, dry_run=False, said=None):
    fallback.clear_stalled(sonarr, store, NOW, 48, dry_run=dry_run, said=set() if said is None else said)


def test_it_grabs_the_best_alternative_then_removes_the_stalled_one_and_searches_for_nothing(tmp_path):
    sonarr, store = FakeSonarr([row()]), _store(tmp_path)
    _run(sonarr, store)
    assert sonarr.calls == [("releases", EP), ("grab", f"g-Indexer C (Prowlarr)-{GRPTHREE}", EP),
                            ("remove", 1)]
    state = fallback.read(store.path)
    assert state["stall_watch"] == {}
    assert state["stall_episodes"][str(EP)]["replaced"] == 1
    cleared = state["cleared"][0]
    assert (cleared["kind"], cleared["searched"], cleared["detail"]) == (
        "stalled", True, f"blocklisted, grabbed {GRPTHREE} (17 seeders)")
    assert _lines(store) == [
        f"{LABEL}: removed {GRPTWO_DOTTED}, stalled 2 days with no progress at 0%; 1 other release, best "
        f"17 seeders; blocklisted, grabbed {GRPTHREE} (17 seeders)"]


def test_quality_comes_before_the_custom_format_score_and_that_before_seeders(tmp_path):
    def rel(title, seeders, weight, score):
        return {**release(title, "Indexer B (Prowlarr)", seeders), "qualityWeight": weight,
                "customFormatScore": score}

    choices = [rel("Show.S09E05.720p.x265-A", 90, 100, 50), rel("Show.S09E05.1080p.x265-B", 8, 200, 0),
               rel("Show.S09E05.1080p.x265-C", 5, 200, 100)]
    sonarr = FakeSonarr([row()], choices, [])
    _run(sonarr, _store(tmp_path))
    assert ("grab", "g-Indexer B (Prowlarr)-Show.S09E05.1080p.x265-C", EP) in sonarr.calls


def test_a_grab_sonarr_refuses_leaves_the_stalled_one_where_it_is(tmp_path):
    sonarr, store = FakeSonarr([row()], fail_grab=True), _store(tmp_path)
    _run(sonarr, store)
    assert ("remove", 1) not in sonarr.calls and ("search", [EP]) not in sonarr.calls
    state = fallback.read(store.path)
    assert state["cleared"] == [] and state["stall_episodes"] == {}
    assert state["stall_watch"]["8B7A597F9F"]["looked"] == iso(NOW)
    assert _lines(store) == [f"{LABEL}: left alone, stalled 2 days with no progress at 0%: Sonarr "
                             f"would not grab {GRPTHREE}: ConnectionError"]


def test_a_removal_that_fails_after_the_grab_is_said_once_and_the_grab_counts(tmp_path):
    sonarr, store, said = FakeSonarr([row()], fail_remove=True), _store(tmp_path), set()
    _run(sonarr, store, said=said)
    store.data["stall_watch"]["8B7A597F9F"]["looked"] = None
    sonarr.rows = [row(), live()]  # the grab is in the queue now
    sonarr.calls.clear()
    _run(sonarr, store, said=said)

    assert sonarr.calls == [("remove", 1)]  # no second search, no second grab
    state = fallback.read(store.path)
    assert state["cleared"] == [] and state["stall_episodes"][str(EP)]["replaced"] == 1
    assert _lines(store) == [f"{LABEL}: grabbed {GRPTHREE}, but could not remove {GRPTWO_DOTTED} from "
                             f"Sonarr's queue: KeyError"]


def test_with_another_download_of_it_in_the_queue_it_is_removed_without_a_grab(tmp_path):
    sonarr, store = FakeSonarr([row(), live()]), _store(tmp_path)
    _run(sonarr, store)
    assert sonarr.calls == [("remove", 1)]
    state = fallback.read(store.path)
    assert state["stall_watch"] == {} and state["stall_episodes"] == {}
    assert state["cleared"][0]["detail"] == "blocklisted, another download of it is in Sonarr's queue"
    assert _lines(store) == [f"{LABEL}: removed {GRPTWO_DOTTED}, stalled 2 days with no progress at 0%; "
                             f"blocklisted, another download of it is in Sonarr's queue"]


def test_with_it_only_in_a_dry_run_nothing_is_removed(tmp_path):
    sonarr, store = FakeSonarr([row(), live()]), _store(tmp_path)
    _run(sonarr, store, dry_run=True)
    assert sonarr.calls == []
    assert _lines(store) == [f"{LABEL}: would remove {GRPTWO_DOTTED}, stalled 2 days with no progress at 0%: "
                             f"another download of it is in Sonarr's queue (dry run)"]


@pytest.mark.parametrize("other", [
    live(status="warning", errorMessage=fallback.STALLED[0]),  # stalled too: no better
    live(status="queued", errorMessage=fallback.METADATA[0]),  # a magnet with no metadata
    live(status="warning", errorMessage="qBittorrent is reporting missing files"),
    live(status="completed", trackedDownloadStatus="warning"),  # import blocked
    live(status="failed"),
    live(episode_id=EP + 1),  # another episode's
    live(download_id="8B7A597F9F"),  # itself, a second row of it
    live(download_id=""),
    "junk",
])
def test_anything_less_than_a_healthy_download_of_it_is_not_another(tmp_path, other):
    sonarr = FakeSonarr([row(), other])
    _run(sonarr, _store(tmp_path))
    assert sonarr.calls[0] == ("releases", EP)
    assert ("grab", f"g-Indexer C (Prowlarr)-{GRPTHREE}", EP) in sonarr.calls


@pytest.mark.parametrize("other", [live(), live(status="queued"), live(status="paused"),
                                   live(status="completed"), live(trackedDownloadStatus=None)])
def test_a_healthy_download_of_it_is_another(tmp_path, other):
    sonarr = FakeSonarr([row(), other])
    _run(sonarr, _store(tmp_path))
    assert sonarr.calls == [("remove", 1)]


def test_ninety_percent_done_waits_even_with_another_download_of_it(tmp_path):
    sonarr = FakeSonarr([row(sizeleft=50), live()])
    _run(sonarr, _store(tmp_path, {"8B7A597F9F": watched(50)}))
    assert sonarr.calls == []


def test_a_dry_run_says_what_it_would_grab_and_grabs_nothing(tmp_path):
    sonarr, store = FakeSonarr([row()]), _store(tmp_path)
    _run(sonarr, store, dry_run=True)
    assert sonarr.calls == [("releases", EP)]
    assert fallback.read(store.path)["stall_episodes"] == {}
    assert _lines(store) == [
        f"{LABEL}: would grab {GRPTHREE} (17 seeders) and remove {GRPTWO_DOTTED}, stalled 2 days with no "
        f"progress at 0%; 1 other release, best 17 seeders (dry run)"]
