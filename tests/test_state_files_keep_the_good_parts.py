"""One value of the wrong kind in a state file costs that value and no more.

The matrix (test_hostile_*.py) puts every hostile value at every field of every
state file, and says which (file, field, value) breaks. What is here is the same
rule read as sentences, with the cases that broke a page or the loop: a bare Infinity in the
cutoff counts that a page read with nothing around it, a word where the
schedule's interval goes (the strip is on every page), a run request stamped
with a number beside one stamped with a word, a grab with a word for a season
that the fetch loop's wait formats outside every try. Each one has a neighbour
that is fine, and the neighbour is what has to come through.

Not here, and not the matrix's either: what these readers do about a file that
is not a file (empty, not JSON, nested too deep). That is test_deep_state_files
and test_deep_cache_files, and hostile.py's SHAPES run it again over every file.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import time
import types

import pytest

from helpers import queued_grabs
from test_web import _FakeSonarr, _alternate, _in_sonarr, _manage_state, web_client  # noqa: F401
from reefarr import __main__ as cli
from reefarr import credentials, cutoffcache, manualgrab, notify, progress, runrequest, schedule, staging
from reefarr.cataloguecache import CatalogueCache
from reefarr.probecache import ProbeCache
from reefarr.statuscache import StatusStore

# what a reader must survive and no python writer writes: json.dumps would emit
# these tokens itself, but only from a float, and nothing here has one to emit
INF = "Infinity"


def _write(path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


# ── the cutoff cache, which /manage reads with nothing around it ─────────────


def test_an_infinite_cutoff_count_is_one_missing_count_and_the_page_still_draws(web_client, tmp_path):  # noqa: F811
    """int(float('inf')) is an OverflowError, and /manage calls cutoffcache.read
    with nothing around it, so one bare Infinity would be a 500 on the whole page."""
    client, _, _ = web_client
    _in_sonarr(1, 331757)
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview", tvdb_id=331757)])
    _write(tmp_path / "cutoff.json",
           '{"at": "2026-09-29T04:00:00+00:00", "counts": {"331857": Infinity, "7": 4, "8": NaN}}')

    assert cutoffcache.read(tmp_path / "cutoff.json")["counts"] == {7: 4}
    assert client.get("/manage").status_code == 200


# ── the schedule and the progress snapshot, which are on every page ──────────


@pytest.mark.parametrize("interval", ['"1h"', "[3600]", "{}", "true", "1.5", "-5", "0", "1e999"])
def test_an_interval_that_is_not_a_number_of_seconds_is_no_interval_and_every_page_draws(
        web_client, tmp_path, interval):  # noqa: F811
    """The strip does `interval // 60`, and it is in base.html."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write(tmp_path / "schedule.json",
           '{"state": "sleeping", "next_run": "2999-01-01T00:00:00+00:00", "interval": %s}' % interval)

    assert "interval" not in schedule.read(tmp_path / "schedule.json")
    assert schedule.read(tmp_path / "schedule.json")["state"] == "sleeping"
    for url in ("/", "/grab", "/settings"):
        assert client.get(url).status_code == 200, url


def test_one_nan_in_the_progress_snapshot_does_not_stop_every_tabs_poll(web_client, tmp_path):  # noqa: F811
    """A browser's JSON.parse refuses NaN, so a poll answered with one stopped
    painting, silently, on every open tab."""
    client, _, _ = web_client
    _write(tmp_path / "progress.json", json.dumps({
        "updated": progress._now(), "state": "downloading", "series": "S", "stage": "", "budget_remaining": 3,
        "current": {"series": "S", "ident": "S01E01", "percent": 12.5}, "completed": []}).replace("12.5", "NaN"))

    body = client.get("/progress.json").get_data(as_text=True)

    assert "NaN" not in body and "Infinity" not in body
    assert json.loads(body)["state"] == "downloading"
    assert json.loads(body)["budget_remaining"] == 3


@pytest.mark.parametrize("stamp", ["2026-09-29T10:00:00", "2026-09-29", "20260929T100000",
                                   "0001-01-01T00:00:00", "9999-12-31T23:59:59"])
def test_a_snapshot_stamped_with_no_zone_is_a_stale_one_and_the_page_and_the_poll_still_answer(
        web_client, tmp_path, stamp):  # noqa: F811
    """is_stale subtracts the stamp from an aware now. A stamp that parses and says
    no zone is a TypeError there, in GET / and in the poll every open tab makes
    every three seconds. Every stamp this program writes says UTC; one that does
    not is not evidence that a download is alive, which is what stale means."""
    client, _, _ = web_client
    _write(tmp_path / "progress.json", json.dumps({
        "updated": stamp, "state": "downloading", "series": "S", "stage": "", "budget_remaining": 3,
        "current": {"series": "S", "ident": "S01E01", "percent": 12.5}, "completed": []}))

    assert progress.is_stale(progress.read(tmp_path / "progress.json"))
    assert client.get("/").status_code == 200
    resp = client.get("/progress.json")
    assert resp.status_code == 200 and json.loads(resp.get_data(as_text=True)) == {"state": "idle"}


def test_a_snapshot_that_says_it_is_in_another_zone_is_read_in_that_one(tmp_path):
    """The zone is what makes a stamp a time: +10:00 an hour before now is fresh, whatever hour it says."""
    path = tmp_path / "progress.json"
    now = dt.datetime.now(dt.timezone(dt.timedelta(hours=10)))
    _write(path, json.dumps({"updated": (now - dt.timedelta(seconds=30)).isoformat(), "state": "running"}))

    assert not progress.is_stale(progress.read(path))


def test_a_percent_past_a_hundred_draws_as_a_hundred(tmp_path):
    path = tmp_path / "progress.json"
    _write(path, json.dumps({"updated": progress._now(), "state": "downloading",
                             "current": {"percent": 250}}))
    assert progress.read(path)["current"]["percent"] == 100


# ── the two notes for the fetch loop ─────────────────────────────────────────


def test_a_run_request_stamped_with_a_number_does_not_stop_the_ones_stamped_properly(tmp_path):
    """sorted() over a number and a string is a TypeError, in pending() for the
    page and in take() for the loop's wait, which is outside every try."""
    path = tmp_path / "requests.json"
    _write(path, json.dumps({"1": {"title": "One", "requested": 5},
                             "2": {"title": "Two", "requested": "2026-09-05T02:00:00+00:00"}}))

    assert [r["tvdb_id"] for r in runrequest.pending(path)] == [1, 2]
    assert [r["tvdb_id"] for r in runrequest.take(path)] == [1, 2]
    assert runrequest.pending(path) == []


def test_two_keys_that_are_one_series_are_not_two_runs(tmp_path):
    path = tmp_path / "requests.json"
    _write(path, json.dumps({"7": {"title": "Seven"}, "007": {"title": "Also seven"},
                             " 7": {"title": "And again"}, "1_0": {"title": "Ten?"}}))

    assert [(r["tvdb_id"], r["title"]) for r in runrequest.pending(path)] == [(7, "Seven")]


def _grab(**over):
    return {"url": "https://www.youtube.com/watch?v=x14GvmeM1hk", "tvdb_id": 81339, "season": 2,
            "episode": 6, "series_title": "Mr Men", "episode_title": "Mr Dizzy", **over}


def test_a_grab_with_a_word_for_its_season_is_not_claimed_and_the_next_one_is(tmp_path):
    """The fetch loop's wait formats the season as a number, outside every try,
    after take() has already cleared the file: a word there would end the process
    and lose the grab."""
    path = tmp_path / "manual.json"
    _write(path, json.dumps({"queue": {"81339:x:6": _grab(season="two"),
                                       "81339:2:7": _grab(episode=7)}, "outcomes": []}))

    claimed = manualgrab.take(path)

    assert [g["episode"] for g in claimed] == [7]
    for grab in claimed:
        f"{grab.get('series_title')} S{grab.get('season', 0):02d}E{grab.get('episode', 0):02d}"


@pytest.mark.parametrize("field, value", [("url", "file:///etc/passwd"), ("url", "javascript:alert(1)"),
                                          ("url", 5), ("tvdb_id", "81339"), ("tvdb_id", True), ("episode", 6.0)])
def test_a_grab_the_page_could_not_have_written_is_not_a_grab(tmp_path, field, value):
    path = tmp_path / "manual.json"
    _write(path, json.dumps({"queue": {"81339:2:6": _grab(**{field: value})}, "outcomes": []}))

    assert queued_grabs(path) == [] and manualgrab.take(path) == []


@pytest.mark.parametrize("flag", ["no", "false", 1, [0], None, 0, "", [], {}, 0.0, True],
                         ids=repr)
def test_a_grab_flag_that_is_not_plainly_false_still_refuses_drm(tmp_path, flag):
    """has_drm is the one field where an unclear value is read the careful way:
    a false that is not a JSON false is not a grab that is known to be clear.
    The page only ever writes a real bool."""
    path = tmp_path / "manual.json"
    _write(path, json.dumps({"queue": {"81339:2:6": _grab(has_drm=flag)}, "outcomes": []}))

    assert queued_grabs(path)[0]["has_drm"] is True


def test_a_grab_flag_that_is_plainly_false_is_not_a_refusal_and_no_flag_is_none(tmp_path):
    path = tmp_path / "manual.json"
    _write(path, json.dumps({"queue": {"81339:2:6": _grab(has_drm=False), "81339:2:7": _grab(episode=7)},
                             "outcomes": []}))

    by_episode = {g["episode"]: g for g in queued_grabs(path)}

    assert by_episode[6]["has_drm"] is False
    assert "has_drm" not in by_episode[7]


def test_an_outcome_with_a_word_for_its_season_still_shows_its_result(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _write(tmp_path / "manual.json", json.dumps({"queue": {}, "outcomes": [
        {"state": "grabbed", "series_title": "Mr Men", "season": "two", "episode": 6, "detail": "x -> sonarr"}]}))

    resp = client.get("/grab")

    assert resp.status_code == 200 and "Mr Men" in resp.get_data(as_text=True)


def test_an_outcome_keeps_an_extra_that_is_text_or_a_flag_and_saves_back_no_other(tmp_path):
    """record() writes what it is handed and the page draws the fields it knows, so
    what else is in an outcome has to be plain: a list or a mapping in one would be
    read, written back and read again for as long as the outcome is kept."""
    path = tmp_path / "manual.json"
    manualgrab.record(path, {"state": "grabbed", "series_title": "Mr Men", "season": 2, "episode": 6,
                             "note": "text", "flag": True, "x": [1, {"a": 2}], "y": {"a": 1}, "n": 5})

    read = manualgrab.outcomes(path)[0]

    assert read["note"] == "text" and read["flag"] is True and read["season"] == 2
    assert not {"x", "y", "n"} & set(read)
    manualgrab.record(path, {"state": "failed"})   # reads the file and writes it back whole
    saved = json.loads(path.read_text(encoding="utf-8"))["outcomes"][0]
    assert not {"x", "y", "n"} & set(saved) and saved["note"] == "text"


# ── the tracked-series page's status cache ───────────────────────────────────


def test_a_result_row_with_a_word_for_a_season_costs_that_row_and_no_other(web_client, tmp_path):  # noqa: F811
    client, _, status_path = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    _write(status_path, json.dumps({"1": {"last_run": "2026-09-29T04:00:00+00:00", "skip_reason": None, "results": [
        {"season": "two", "number": 1, "episode_title": "Bad", "status": "failed", "detail": "x"},
        {"season": 2, "number": 2, "episode_title": "Good one", "status": "failed", "detail": "it broke"}]}}))

    resp = client.get("/")

    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "Good one" in body and "it broke" in body and "Bad" not in body


@pytest.mark.parametrize("flag", ['"yes"', "1", "[true]", "{}", "0.5"])
def test_a_requeued_that_is_not_a_real_true_is_not_a_retry(web_client, tmp_path, flag):  # noqa: F811
    """web._summarize reads it as "the queue has this failure again", which changes
    what the row says and what it is shown as once the retry ends."""
    _, _, status_path = web_client
    _write(status_path, '{"1": {"results": [{"season": 1, "number": 1, "status": "failed", "requeued": %s}]}}' % flag)

    assert "requeued" not in StatusStore(status_path).get(1)["results"][0]


def test_the_next_save_writes_only_what_could_be_read(tmp_path):
    path = tmp_path / "status.json"
    _write(path, json.dumps({"1": {"results": [{"season": "x", "number": 1, "status": "failed"},
                                               {"season": 1, "number": 2, "status": "grabbed"}]},
                             "abc": {"results": []}, "2": "nonsense"}))
    store = StatusStore(path)

    store.save()

    assert list(json.loads(path.read_text(encoding="utf-8"))) == ["1"]
    assert len(StatusStore(path).get(1)["results"]) == 1


# ── the caches the loop reads every cycle ────────────────────────────────────


def test_a_probe_entry_with_no_date_is_a_reprobe_and_the_others_are_still_hits(tmp_path):
    """lookup() indexed entry["probed"] and parsed it, inside _plan: a KeyError
    or a ValueError there is a cycle that cannot get past that series."""
    path = tmp_path / "probe.json"
    _write(path, json.dumps({
        "youtube:a": {"failed": True},
        "youtube:b": {"failed": True, "probed": "not a date"},
        "youtube:c": {"failed": "yes", "probed": "2999-01-01"},
        "youtube:d": {"air_date": "2026-08-17", "duration": "long", "height": 720},
        "youtube:e": {"air_date": "2026-08-17", "duration": 1800, "height": 720, "has_drm": False,
                      "probed": "2026-08-17"},
    }))
    cache = ProbeCache(path)

    assert [cache.lookup(f"youtube:{k}", 7) for k in "abcd"] == [None] * 4
    assert cache.lookup("youtube:e", 7)["duration"] == 1800


def test_a_listing_with_a_number_for_a_title_is_a_relisting_and_the_other_is_still_served(tmp_path):
    path = tmp_path / "catalogue.json"
    good = {"listed_at": time.time() - 60, "candidates": [{"source": "youtube", "id": "v1", "url": "https://y/v1",
                                                    "title": "Fine"}]}
    bad = {"listed_at": time.time() - 60, "candidates": [{"source": "youtube", "id": "v2", "url": "https://y/v2",
                                                   "title": 5}]}
    _write(path, json.dumps({"1:youtube": bad, "2:youtube": good}))
    cache = CatalogueCache(path)

    assert cache.lookup("1:youtube", ttl_hours=10 ** 9) is None
    assert [c.title for c in cache.lookup("2:youtube", ttl_hours=10 ** 9)] == ["Fine"]


def test_a_listing_with_nothing_in_it_is_a_relisting_and_not_a_source_with_no_videos(tmp_path):
    """store()'s caller never writes one, because a failed listing looks the same as
    an empty one and would zero the source out for the whole TTL. One that is in
    the file was not written by it."""
    path = tmp_path / "catalogue.json"
    _write(path, json.dumps({"1:youtube": {"listed_at": time.time() - 60, "candidates": []}}))

    assert CatalogueCache(path).lookup("1:youtube", ttl_hours=24) is None


@pytest.mark.parametrize("flag", ['"yes"', "1", "[true]"])
def test_a_listing_with_a_flag_that_is_not_a_bool_is_a_relisting(tmp_path, flag):
    path = tmp_path / "catalogue.json"
    _write(path, '{"1:youtube": {"listed_at": %s, "candidates": [{"source": "youtube", "id": "v1", '
                 '"url": "https://y/v1", "date_authoritative": %s}]}}' % (time.time() - 60, flag))

    assert CatalogueCache(path).lookup("1:youtube", ttl_hours=24) is None


def test_a_listing_dated_in_the_future_would_never_expire_so_it_is_not_served(tmp_path):
    path = tmp_path / "catalogue.json"
    _write(path, json.dumps({"1:youtube": {"listed_at": 1e12, "candidates": [
        {"source": "youtube", "id": "v1", "url": "https://y/v1"}]}}))

    assert CatalogueCache(path).lookup("1:youtube", ttl_hours=24) is None


def test_a_cached_listing_hands_a_stated_number_back_as_the_pair_it_was(tmp_path):
    """The cache is read a candidate at a time, and this is the one field that does
    not come out as json wrote it: [1, 9] in the file is (1, 9) on the candidate,
    the pair the source stated (test_cached_listing_claims_its_stated_numbers says
    why)."""
    path = tmp_path / "catalogue.json"
    _write(path, json.dumps({"1:cs": {"listed_at": time.time() - 60, "candidates": [
        {"source": "curiositystream", "id": "cs9", "url": "https://c/9", "numbering": [1, 9]}]}}))

    assert CatalogueCache(path).lookup("1:cs", ttl_hours=10 ** 9)[0].numbering == (1, 9)


# ── the ledger, .notified.json and the credentials ───────────────────────────


def test_a_ledger_value_that_is_not_text_vouches_for_nothing_and_is_not_saved_back(tmp_path):
    path = tmp_path / "ledger.json"
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    (staging_dir / "a.mkv").write_bytes(b"x")
    (staging_dir / "b.mkv").write_bytes(b"x")
    _write(path, json.dumps({"a.mkv": ["youtube:v1"], "b.mkv": "youtube:v2"}))
    ledger = staging.Ledger(path)

    assert not ledger.came_from("a.mkv", "youtube:v1") and ledger.came_from("b.mkv", "youtube:v2")
    ledger.save(staging_dir)
    assert json.loads(path.read_text(encoding="utf-8")) == {"b.mkv": "youtube:v2"}


def test_a_notified_entry_with_a_nan_still_lets_the_cleared_message_go(tmp_path, monkeypatch):
    """The message is posted as JSON, which requests encodes with allow_nan off:
    a NaN in the entry would be a message that fails to encode, and the ones queued
    behind it with it."""
    from test_hostile_ledger_notified import _Post, _notify_cfg
    monkeypatch.setattr(notify, "_warned_no_url", False)
    monkeypatch.setattr(notify, "_stalled", None)
    post = _Post()
    monkeypatch.setattr(notify.requests, "post", post, raising=False)
    cfg = _notify_cfg(tmp_path)
    _write(cfg.status_cache.with_name(notify.NOTIFIED_FILE), '{"gone.mkv": {"series": "S", "episode": NaN, "tvdb_id": Infinity}}')

    notify.Notifier(cfg).flush()

    assert not post.unsendable
    assert [(b["event"], b["file"], b["series"], b["episode"], b["tvdb_id"]) for b in post.bodies] == \
        [("cleared", "gone.mkv", "S", None, None)]


def test_a_notified_entry_with_no_series_is_saved_back_with_its_null(tmp_path):
    """mark() writes a null for a message body that named no series, and what a save
    writes back is what was read, nulls included: a field that came back missing would
    be a different entry from the one the loop wrote."""
    path = tmp_path / "notified.json"
    told = notify.Notified(path)
    told.mark("a.mkv", {"episode": "S01E01", "tvdb_id": 1}, 5)
    assert told.save({"a.mkv"})
    written = json.loads(path.read_text(encoding="utf-8"))["a.mkv"]
    assert "series" in written and written["series"] is None

    notify.Notified(path).save({"a.mkv"})

    assert json.loads(path.read_text(encoding="utf-8"))["a.mkv"] == written


def test_a_notified_entry_is_saved_back_with_the_fields_it_had_and_no_others(tmp_path):
    """An entry written before a field existed has no null for it either."""
    path = tmp_path / "notified.json"
    _write(path, json.dumps({"b.mkv": {"at": "2026-09-29T04:00:00+00:00", "mtime_ns": 5}}))

    notify.Notified(path).save({"b.mkv"})

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "b.mkv": {"at": "2026-09-29T04:00:00+00:00", "mtime_ns": 5}}


def test_a_login_with_a_lone_surrogate_in_it_is_no_500_and_the_other_service_survives(web_client, tmp_path,
                                                                                      monkeypatch):  # noqa: F811
    client, _, _ = web_client
    for var in ("CURIOSITYSTREAM_USERNAME", "CURIOSITYSTREAM_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / "credentials.json"
    _write(path, '{"curiositystream": {"username": "u\\ud800", "password": "dummy"},'
                 ' "other": {"username": "dummy", "password": "dummy"}, "half": {"username": "dummy"}}')

    assert client.get("/settings").status_code == 200
    assert sorted(credentials._read(path)) == ["curiositystream", "other"]


def test_a_login_with_an_empty_half_is_no_login_and_the_next_save_does_not_carry_it(tmp_path):
    path = tmp_path / "credentials.json"
    _write(path, json.dumps({"no_user": {"username": "", "password": "dummy"},
                             "no_password": {"username": "dummy", "password": ""},
                             "ok": {"username": "dummy", "password": "dummy"}}))

    assert sorted(credentials._read(path)) == ["ok"]
    credentials.save(path, "other", "dummy", "dummy")

    assert sorted(json.loads(path.read_text(encoding="utf-8"))) == ["ok", "other"]


# ── what every reader does about a file it can't use ─────────────────────────


@pytest.fixture
def _bad(tmp_path):
    path = tmp_path / "state.json"
    path.write_text('{"a": NaN, "b": [' + "[" * 3 + '], "c": "\\ud800", "d": ' + "9" * 5000 + "}", encoding="utf-8")
    return path


def test_no_reader_rewrites_deletes_or_logs_about_a_file_it_could_not_use(_bad, tmp_path, caplog):
    """The loop polls some of these every few seconds and the next writer replaces
    the file: what a read may do about junk is nothing."""
    before = _bad.read_bytes()
    with caplog.at_level(logging.DEBUG):
        progress.read(_bad)
        schedule.read(_bad)
        runrequest.pending(_bad)
        runrequest.take(_bad)
        queued_grabs(_bad)
        manualgrab.outcomes(_bad)
        manualgrab.take(_bad)
        cutoffcache.read(_bad)
        StatusStore(_bad)
        ProbeCache(_bad)
        CatalogueCache(_bad)
        staging.Ledger(_bad)
        notify.Notified(_bad)
        credentials._read(_bad)
    assert _bad.read_bytes() == before
    assert not caplog.records


def test_the_loops_wait_polls_past_a_note_that_is_junk_in_every_field(tmp_path, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(cli.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(cli.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    requests, manual = tmp_path / "requests.json", tmp_path / "manual.json"
    _write(requests, json.dumps({"1": {"title": ["x"], "requested": {"a": 1}}, "x": 5}))
    _write(manual, json.dumps({"queue": {"1:1:1": _grab(season=None), "2:2:2": 5}, "outcomes": [5, {"season": "x"}]}))
    cfg = types.SimpleNamespace(request_file=requests, manual_file=manual,
                                schedule_file=tmp_path / "schedule.json")
    args = types.SimpleNamespace(dry_run=None, no_parse_check=False, config=tmp_path / "config.yml", limit=None)
    monkeypatch.setattr(cli, "_reload", lambda a, c, s: (c, s))
    monkeypatch.setattr(cli, "Runner", lambda *a, **k: types.SimpleNamespace(
        run=lambda **kw: [], run_manual=lambda grab: {"state": "grabbed", "detail": ""}))
    monkeypatch.setattr(cli, "_report", lambda results: 0)

    cli._wait(cfg, object(), args, cli.Schedule(cfg.schedule_file), 30)  # no exception

    assert now[0] - 1000.0 == 30
