"""Progress: the live "what's downloading" snapshot the web UI reads.

The fetch loop and the web UI are separate containers sharing only /config, so
this file is the entire channel between them. It is not durable state — it
describes a moment — and the interesting cases are all about not lying: not
lying about being busy after a crash, and not writing so often that a yt-dlp
progress hook turns into a write storm.
"""

from __future__ import annotations

import datetime as dt
import json

from reefarr import progress as progress_mod
from reefarr.progress import Progress


def _snapshot(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _started(tmp_path, **kw):
    p = Progress(tmp_path / "progress.json", **kw)
    p.start_run(budget=5)
    p.start_download("Planet America", 256949, "S2026E23", "Socialist States of America?", "rel")
    return p


# ── what it writes ───────────────────────────────────────────────────────────


def test_a_fresh_run_is_idle_with_nothing_completed(tmp_path):
    path = tmp_path / "progress.json"
    Progress(path).start_run(budget=5)

    snap = _snapshot(path)
    assert snap["state"] == "idle"
    assert snap["current"] is None
    assert snap["completed"] == []
    assert snap["budget_remaining"] == 5


def test_a_run_between_downloads_is_running_not_idle(tmp_path):
    """The state a whole cycle spends most of its time in. Reporting it as idle
    makes a working loop indistinguishable from a stopped one."""
    path = tmp_path / "progress.json"
    p = Progress(path)
    p.start_run(budget=5)
    p.start_series("The Inbestigators")

    snap = _snapshot(path)
    assert snap["state"] == "running"
    assert snap["series"] == "The Inbestigators"
    assert snap["current"] is None


def test_the_stage_says_what_the_series_is_up_to(tmp_path):
    path = tmp_path / "progress.json"
    p = Progress(path, min_interval=0)
    p.start_run()
    p.start_series("Tom Scott")
    p.stage("probing 12/25")

    assert _snapshot(path)["stage"] == "probing 12/25"


def test_a_download_outranks_the_running_state(tmp_path):
    path = tmp_path / "progress.json"
    p = Progress(path)
    p.start_run(budget=5)
    p.start_series("Planet America")
    p.start_download("Planet America", 256949, "S2026E23", "t", "rel")

    assert _snapshot(path)["state"] == "downloading"


def test_the_end_of_a_run_clears_the_series_too(tmp_path):
    """Or the page goes on claiming a cycle is in progress until the staleness
    window expires."""
    path = tmp_path / "progress.json"
    p = Progress(path)
    p.start_run()
    p.start_series("Superwog")
    p.idle()

    snap = _snapshot(path)
    assert snap["state"] == "idle"
    assert snap["series"] is None


def test_a_new_run_does_not_inherit_the_last_ones_series(tmp_path):
    path = tmp_path / "progress.json"
    p = Progress(path)
    p.start_series("Old Show")
    p.start_run(budget=5)

    assert _snapshot(path)["state"] == "idle"


def test_starting_a_download_says_what_it_is(tmp_path):
    path = tmp_path / "progress.json"
    _started(tmp_path)

    snap = _snapshot(path)
    assert snap["state"] == "downloading"
    assert snap["current"]["series"] == "Planet America"
    assert snap["current"]["ident"] == "S2026E23"
    assert snap["current"]["percent"] is None  # no bytes have moved yet


def test_the_hook_turns_bytes_into_a_percentage(tmp_path):
    path = tmp_path / "progress.json"
    p = _started(tmp_path, min_interval=0)
    p.hook({"status": "downloading", "downloaded_bytes": 512, "total_bytes": 2048,
            "speed": 1000.0, "eta": 3})

    cur = _snapshot(path)["current"]
    assert cur["percent"] == 25.0
    assert cur["downloaded_bytes"] == 512
    assert cur["speed"] == 1000.0


def test_a_download_of_unknown_size_has_no_percentage_rather_than_a_wrong_one(tmp_path):
    path = tmp_path / "progress.json"
    p = _started(tmp_path, min_interval=0)
    p.hook({"status": "downloading", "downloaded_bytes": 512, "total_bytes": None})

    assert _snapshot(path)["current"]["percent"] is None


def test_an_estimated_total_is_good_enough_to_use(tmp_path):
    path = tmp_path / "progress.json"
    p = _started(tmp_path, min_interval=0)
    p.hook({"status": "downloading", "downloaded_bytes": 100, "total_bytes_estimate": 400})

    assert _snapshot(path)["current"]["percent"] == 25.0


def test_finishing_moves_it_into_completed_and_clears_current(tmp_path):
    path = tmp_path / "progress.json"
    p = _started(tmp_path)
    p.finish_download(ok=True)

    snap = _snapshot(path)
    assert snap["state"] == "idle"
    assert snap["current"] is None
    assert len(snap["completed"]) == 1
    assert snap["completed"][0]["ident"] == "S2026E23"
    assert snap["completed"][0]["ok"] is True


def test_a_failed_download_is_still_recorded_as_completed_but_not_ok(tmp_path):
    path = tmp_path / "progress.json"
    p = _started(tmp_path)
    p.finish_download(ok=False)

    assert _snapshot(path)["completed"][0]["ok"] is False


def test_the_completed_list_cannot_grow_without_bound(tmp_path):
    path = tmp_path / "progress.json"
    p = Progress(path)
    p.start_run(budget=100)
    for i in range(60):
        p.start_download("S", 1, f"S01E{i:02d}", "t", "rel")
        p.finish_download(ok=True)

    completed = _snapshot(path)["completed"]
    assert len(completed) == progress_mod._MAX_COMPLETED
    assert completed[-1]["ident"] == "S01E59"  # the newest survive, not the oldest


def test_hook_before_any_download_is_ignored_rather_than_crashing(tmp_path):
    p = Progress(tmp_path / "progress.json")
    p.start_run()
    p.hook({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 2})  # no exception

    assert _snapshot(tmp_path / "progress.json")["current"] is None


# ── writing rarely enough ────────────────────────────────────────────────────


def test_the_hook_does_not_write_on_every_call(tmp_path):
    """yt-dlp calls this many times a second, and it lands on the same volume as
    config.yml."""
    path = tmp_path / "progress.json"
    p = _started(tmp_path, min_interval=60)
    p.hook({"status": "downloading", "downloaded_bytes": 1, "total_bytes": 100})
    first = _snapshot(path)["current"]["percent"]
    for n in range(2, 50):
        p.hook({"status": "downloading", "downloaded_bytes": n, "total_bytes": 100})

    assert _snapshot(path)["current"]["percent"] == first  # throttled, not repainted


def test_state_changes_are_never_throttled(tmp_path):
    """Throttling percentages is fine. Throttling "it finished" is not."""
    path = tmp_path / "progress.json"
    p = _started(tmp_path, min_interval=3600)
    p.finish_download(ok=True)

    assert _snapshot(path)["state"] == "idle"


def test_a_finished_stream_is_reported_immediately_at_100(tmp_path):
    path = tmp_path / "progress.json"
    p = _started(tmp_path, min_interval=3600)
    p.hook({"status": "finished"})

    assert _snapshot(path)["current"]["percent"] == 100.0


def test_an_unwritable_path_does_not_take_the_download_down_with_it(tmp_path):
    p = Progress(tmp_path / "nope" / "deeper" / "progress.json")
    p.path = tmp_path  # a directory: every write will fail
    p.start_run(budget=1)
    p.start_download("S", 1, "S01E01", "t", "rel")
    p.finish_download(ok=True)  # no exception


# ── staleness: the reader's defence against a killed container ───────────────


def test_a_recent_snapshot_is_not_stale():
    assert progress_mod.is_stale({"updated": progress_mod._now()}) is False


def test_an_old_snapshot_is_stale():
    old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=progress_mod.STALE_AFTER_SECONDS + 5)
    assert progress_mod.is_stale({"updated": old.isoformat()}) is True


def test_nothing_at_all_counts_as_stale():
    assert progress_mod.is_stale(None) is True
    assert progress_mod.is_stale({}) is True


def test_an_unreadable_timestamp_counts_as_stale_rather_than_live():
    """A corrupt timestamp is not evidence that a download is alive."""
    assert progress_mod.is_stale({"updated": "not a date"}) is True
    assert progress_mod.is_stale({"updated": None}) is True


def test_read_degrades_to_none(tmp_path):
    assert progress_mod.read(tmp_path / "missing.json") is None
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert progress_mod.read(bad) is None
    notdict = tmp_path / "list.json"
    notdict.write_text("[1,2,3]", encoding="utf-8")
    assert progress_mod.read(notdict) is None


def test_read_round_trips_what_progress_wrote(tmp_path):
    path = tmp_path / "progress.json"
    _started(tmp_path)

    snap = progress_mod.read(path)
    assert snap["state"] == "downloading"
    assert progress_mod.is_stale(snap) is False
