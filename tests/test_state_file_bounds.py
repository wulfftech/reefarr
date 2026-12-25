"""The bounds the state-file readers hold a value to, at the bound and one past it.

The matrix (test_hostile_*.py) puts wrong-typed and impossible values at every
field, but its values are far from any bound: 10**30 is past all of them. Each
reader has a few numbers of its own (how long a season may be, how big a count,
how old a listing may claim to be) and each is a claim about what the writer
writes. What is pinned here is that the claim is the number in the code: the
last value that is still a value, and the first that is not.

The numbers are written out in the tests and not read off the module's constants,
on purpose: a test that says `SLOT_MAX + 1` follows the constant wherever it is
moved to, and pins nothing.
"""

from __future__ import annotations

import datetime as dt
import json
import time

import pytest

from helpers import queued_grabs
from reefarr import credentials, cutoffcache, manualgrab, notify, progress, runrequest, schedule, staging
from reefarr.cataloguecache import CatalogueCache
from reefarr.probecache import ProbeCache
from reefarr.statuscache import StatusStore

VIDEO = "https://www.youtube.com/watch?v=x14GvmeM1hk"
INT32 = 2 ** 31 - 1  # Sonarr's tvdbId and its own series id


def _put(path, document) -> None:
    path.write_text(json.dumps(document), encoding="utf-8")


# ── the manual-grab note ─────────────────────────────────────────────────────


def _grabs(tmp_path, **over):
    path = tmp_path / "manual.json"
    grab = {"url": VIDEO, "tvdb_id": 81339, "season": 2, "episode": 6, **over}
    _put(path, {"queue": {"81339:2:6": grab}, "outcomes": []})
    return queued_grabs(path)


@pytest.mark.parametrize("field", ["season", "episode"])
def test_a_grabs_season_and_episode_are_at_most_five_digits(tmp_path, field):
    assert _grabs(tmp_path, **{field: 99999})[0][field] == 99999
    assert _grabs(tmp_path, **{field: 0})[0][field] == 0
    assert _grabs(tmp_path, **{field: 100000}) == []
    assert _grabs(tmp_path, **{field: -1}) == []


def test_a_grabs_tvdb_id_is_one_sonarr_could_have(tmp_path):
    assert _grabs(tmp_path, tvdb_id=INT32)[0]["tvdb_id"] == INT32
    assert _grabs(tmp_path, tvdb_id=INT32 + 1) == []
    assert _grabs(tmp_path, tvdb_id=1)[0]["tvdb_id"] == 1
    assert _grabs(tmp_path, tvdb_id=0) == []


def test_a_queue_key_is_at_most_a_hundred_characters(tmp_path):
    path = tmp_path / "manual.json"
    grab = {"url": VIDEO, "tvdb_id": 1, "season": 1, "episode": 1}
    _put(path, {"queue": {"k" * 100: grab, "k" * 101: grab}, "outcomes": []})

    assert [key for key, _ in manualgrab.pending_keyed(path)] == ["k" * 100]


def test_a_yt_dlp_block_is_held_to_two_hundred_characters_a_value(tmp_path):
    assert _grabs(tmp_path, ytdl={"player_client": "a" * 200})[0]["ytdl"] == {"player_client": "a" * 200}
    assert _grabs(tmp_path, ytdl={"player_client": "a" * 201})[0]["ytdl"] == {}


def test_only_the_last_ten_outcomes_are_read(tmp_path):
    path = tmp_path / "manual.json"
    _put(path, {"queue": {}, "outcomes": [{"state": "grabbed", "detail": f"n{n}"} for n in range(25)]})

    assert [o["detail"] for o in manualgrab.outcomes(path)] == [f"n{n}" for n in range(24, 14, -1)]


def test_an_outcomes_detail_is_cut_at_a_thousand_and_its_numbers_are_five_digits_at_most(tmp_path):
    path = tmp_path / "manual.json"
    _put(path, {"queue": {}, "outcomes": [
        {"state": "grabbed", "detail": "d" * 5000, "season": 99999, "episode": 100000}]})

    outcome = manualgrab.outcomes(path)[0]

    assert outcome["detail"] == "d" * 1000
    assert outcome["season"] == 99999 and "episode" not in outcome


# ── the run-request note ─────────────────────────────────────────────────────


def test_a_run_requests_series_is_one_sonarr_could_have(tmp_path):
    path = tmp_path / "requests.json"
    _put(path, {str(INT32): {"title": "A"}, str(INT32 + 1): {"title": "B"}, "0": {"title": "C"}, "1": {"title": "D"}})

    assert sorted(r["tvdb_id"] for r in runrequest.pending(path)) == [1, INT32]


def test_a_run_requests_title_is_cut_at_five_hundred(tmp_path):
    path = tmp_path / "requests.json"
    _put(path, {"1": {"title": "t" * 5000}})

    assert runrequest.pending(path)[0]["title"] == "t" * 500


# ── the status cache ─────────────────────────────────────────────────────────


def _rows(tmp_path, **over):
    path = tmp_path / "status.json"
    _put(path, {"1": {"results": [{"season": 1, "number": 1, "status": "failed", **over}]}})
    return StatusStore(path).get(1)["results"]


@pytest.mark.parametrize("field", ["season", "number"])
def test_a_results_season_and_number_are_at_most_five_digits(tmp_path, field):
    assert len(_rows(tmp_path, **{field: 99999})) == 1
    assert len(_rows(tmp_path, **{field: 0})) == 1
    assert _rows(tmp_path, **{field: 100000}) == []
    assert _rows(tmp_path, **{field: -1}) == []


def test_a_results_status_is_cut_at_forty_and_its_detail_at_a_thousand(tmp_path):
    assert _rows(tmp_path, status="s" * 41)[0]["status"] == "s" * 40
    assert _rows(tmp_path, detail="d" * 5000)[0]["detail"] == "d" * 1000


# ── the cutoff cache ─────────────────────────────────────────────────────────


def test_a_cutoff_count_is_at_most_a_million(tmp_path):
    path = tmp_path / "cutoff.json"
    _put(path, {"counts": {"1": 1_000_000, "2": 1_000_001, "3": 0, "4": -1}})

    assert cutoffcache.read(path)["counts"] == {1: 1_000_000, 3: 0}


def test_a_cutoff_series_id_is_one_sonarr_could_have(tmp_path):
    path = tmp_path / "cutoff.json"
    _put(path, {"counts": {str(INT32): 1, str(INT32 + 1): 1, "0": 1, "1": 1}})

    assert cutoffcache.read(path)["counts"] == {INT32: 1, 1: 1}


# ── the probe cache ──────────────────────────────────────────────────────────


def _probe(tmp_path, key="youtube:a", **over):
    path = tmp_path / "probe.json"
    _put(path, {key: {"air_date": "2026-08-17", "duration": 1800, "height": 720, "vcodec": "avc1",
                      "acodec": "mp4a", "has_drm": False, "probed": "2026-08-17", **over}})
    return ProbeCache(path).lookup(key, 7)


@pytest.mark.parametrize("field", ["duration", "height"])
def test_a_probed_duration_and_height_are_at_most_ten_million(tmp_path, field):
    """A hundred and fifteen days, or ten million pixels."""
    assert _probe(tmp_path, **{field: 10_000_000})[field] == 10_000_000
    assert _probe(tmp_path, **{field: 10_000_001}) is None
    assert _probe(tmp_path, **{field: 0})[field] == 0
    assert _probe(tmp_path, **{field: -1}) is None


def test_a_codec_is_at_most_sixty_characters_and_is_cut_past_it(tmp_path):
    assert _probe(tmp_path, vcodec="v" * 60)["vcodec"] == "v" * 60
    assert _probe(tmp_path, vcodec="v" * 61)["vcodec"] == "v" * 60


def test_a_probe_key_is_at_most_three_hundred_characters(tmp_path):
    assert _probe(tmp_path, key="k" * 300) is not None
    assert _probe(tmp_path, key="k" * 301) is None


def test_a_failure_reason_is_cut_where_record_failure_cuts_it(tmp_path):
    path = tmp_path / "probe.json"
    _put(path, {"youtube:a": {"failed": True, "probed": dt.date.today().isoformat(),
                              "reason": "This video is DRM protected " * 50}})

    assert len(ProbeCache(path).lookup("youtube:a", 7)["reason"]) == 300  # the ellipsis is one of them


# ── the catalogue cache ──────────────────────────────────────────────────────


def _listing(tmp_path, listed_at=None, key="1:youtube", neighbours=True, **over):
    """A listing whose one candidate carries `over`. With `neighbours` it has a good
    candidate on each side, so a refusal that comes back None is the listing's and
    not a filter's: a filter leaves the neighbours, and the listing is served."""
    path = tmp_path / "catalogue.json"
    candidate = {"source": "youtube", "id": "v1", "url": "https://y/v1", **over}
    around = [{"source": "youtube", "id": n, "url": f"https://y/{n}"} for n in ("before", "after")]
    candidates = [around[0], candidate, around[1]] if neighbours else [candidate]
    _put(path, {key: {"listed_at": time.time() - 60 if listed_at is None else listed_at, "candidates": candidates}})
    return CatalogueCache(path).lookup(key, ttl_hours=10 ** 9)


def test_a_listed_address_is_at_most_the_longest_a_paste_may_be(tmp_path):
    assert _listing(tmp_path, url="u" * 2048) is not None
    assert _listing(tmp_path, url="u" * 2049) is None
    assert _listing(tmp_path, url="") is None


def test_a_listed_duration_is_at_most_ten_million_seconds(tmp_path):
    assert _listing(tmp_path, duration=10_000_000) is not None
    assert _listing(tmp_path, duration=10_000_001) is None
    assert _listing(tmp_path, duration=-1) is None


def test_a_listed_episode_hint_is_at_most_a_million(tmp_path):
    assert _listing(tmp_path, episode_hint=1_000_000) is not None
    assert _listing(tmp_path, episode_hint=1_000_001) is None
    assert _listing(tmp_path, episode_hint=-1) is None


def test_a_listed_numbering_is_two_numbers_of_five_digits_at_most(tmp_path):
    assert _listing(tmp_path, numbering=[99999, 1]) is not None
    assert _listing(tmp_path, numbering=[1, 99999]) is not None
    assert _listing(tmp_path, numbering=[100000, 1]) is None
    assert _listing(tmp_path, numbering=[1, 100000]) is None
    assert _listing(tmp_path, numbering=[1, 2, 3]) is None
    assert _listing(tmp_path, numbering=[1]) is None


def test_a_listing_may_be_dated_up_to_a_day_ahead_and_no_further(tmp_path):
    now = time.time()
    assert _listing(tmp_path, listed_at=now + 23 * 3600) is not None
    assert _listing(tmp_path, listed_at=now + 25 * 3600) is None
    assert _listing(tmp_path, listed_at=-1) is None


def test_a_catalogue_key_is_at_most_three_hundred_characters(tmp_path):
    assert _listing(tmp_path, key="k" * 300) is not None
    assert _listing(tmp_path, key="k" * 301) is None


def test_a_listed_title_is_cut_at_five_hundred_and_a_source_at_forty(tmp_path):
    listing = _listing(tmp_path, title="t" * 5000, source="s" * 100, neighbours=False)

    assert listing[0].title == "t" * 500 and listing[0].source == "s" * 40


# ── the ledger and .notified.json ────────────────────────────────────────────


def test_a_ledger_name_is_at_most_a_file_names_length_and_its_key_a_source_and_an_address(tmp_path):
    """128 for the source, a colon, and 2,048 for the address a manual grab falls
    back to for an id: what Runner.grab_manual writes at most."""
    path = tmp_path / "ledger.json"
    _put(path, {"n" * 255: "youtube:a", "n" * 256: "youtube:b",
                "ok.mkv": "k" * 2177, "long.mkv": "k" * 2178})

    assert sorted(len(name) for name in staging.Ledger(path)._data) == [6, 255]


def test_a_notified_name_is_at_most_a_file_names_length_and_its_ids_are_ones_sonarr_could_have(tmp_path):
    path = tmp_path / "notified.json"
    _put(path, {"n" * 255: {"tvdb_id": INT32, "episode": "e" * 100},
                "n" * 256: {}, "a.mkv": {"tvdb_id": INT32 + 1, "mtime_ns": 2 ** 63}})

    told = notify.Notified(path)

    assert told.entry("n" * 255) == {"tvdb_id": INT32, "episode": "e" * 40}
    assert told.entry("n" * 256) == {}
    assert "tvdb_id" not in told.entry("a.mkv") and told.entry("a.mkv").get("mtime_ns") is None
    assert not told.told("a.mkv", 2 ** 62)


# ── the credentials ──────────────────────────────────────────────────────────


def test_a_service_name_is_at_most_64_characters_and_a_login_is_not_cut_at_any_length(tmp_path):
    """Half of a password is a wrong one, and a wrong login is what locks an account:
    the reader has no length past which it refuses a login, or cuts one."""
    path = tmp_path / "credentials.json"
    _put(path, {"a": {"username": "u" * 5000, "password": "p" * 100_000},
                "c" * 64: {"username": "u", "password": "p"}, "d" * 65: {"username": "u", "password": "p"}})

    assert sorted(credentials._read(path)) == ["a", "c" * 64]
    assert credentials.get(path, "a") == {"username": "u" * 5000, "password": "p" * 100_000}


# ── the snapshot and the schedule ────────────────────────────────────────────


def test_a_snapshots_budget_is_a_count_of_downloads_up_to_a_billion(tmp_path):
    path = tmp_path / "progress.json"
    for value, expected in ((10 ** 9, 10 ** 9), (10 ** 9 + 1, None), (-10 ** 9, -10 ** 9), (-10 ** 9 - 1, None)):
        _put(path, {"budget_remaining": value})
        assert progress.read(path)["budget_remaining"] == expected


def test_a_snapshots_percent_is_clamped_to_zero_to_a_hundred_and_text_is_cut(tmp_path):
    path = tmp_path / "progress.json"
    # no bound but 0 and 100: a size's NUMBER_MAX is not a percent's
    for value, expected in ((100, 100), (100.4, 100), (0, 0), (-3, 0), (12.5, 12.5), (2 ** 40, 100), (2 ** 40 + 1, 100),
                            (-2 ** 40 - 1, 0)):
        _put(path, {"current": {"percent": value}})
        assert progress.read(path)["current"]["percent"] == expected
    _put(path, {"series": "s" * 5000, "state": "x" * 50})
    snap = progress.read(path)
    assert snap["series"] == "s" * 500 and snap["state"] == "x" * 20


def test_a_snapshots_sizes_and_rates_are_at_most_a_terabyte_a_second(tmp_path):
    path = tmp_path / "progress.json"
    _put(path, {"current": {"total_bytes": 2 ** 40, "downloaded_bytes": 2 ** 40 + 1, "speed": 1.5, "eta": -1}})

    current = progress.read(path)["current"]

    assert current["total_bytes"] == 2 ** 40 and current["downloaded_bytes"] is None
    assert current["speed"] == 1.5 and current["eta"] is None


def test_only_the_last_twenty_five_finished_downloads_of_a_snapshot_are_read(tmp_path):
    path = tmp_path / "progress.json"
    _put(path, {"completed": [{"series": f"s{n}", "ok": True} for n in range(40)]})

    assert [row["series"] for row in progress.read(path)["completed"]] == [f"s{n}" for n in range(15, 40)]


def test_an_interval_is_a_positive_count_of_seconds_up_to_a_century(tmp_path):
    path = tmp_path / "schedule.json"
    century = 100 * 365 * 24 * 3600
    for value, kept in ((1, True), (century, True), (century + 1, False), (0, False), (-1, False)):
        _put(path, {"interval": value})
        assert ("interval" in schedule.read(path)) is kept, value
