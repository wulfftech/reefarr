"""progress.json, schedule.json, requests.json and manual.json when they can't be decoded.

All four are written by one container and read by another, and all three are
plain JSON files somebody can edit or truncate. The readers already treated a
missing, half-written or not-a-dict file as absent. What they didn't cover is a
file nested too deep for json.loads: "[[[[..." makes it raise RecursionError,
which is neither OSError nor ValueError, so it went straight through the
except clause. progress and schedule are read by GET / and by every open tab's
/progress.json poll, and runrequest.take() runs in the fetch loop's wait, well
outside the cycle's try: that one would have ended the process, at every start,
until somebody deleted the file by hand. manualgrab.take() is called in the same
wait, straight after it, and has the same exposure: the manual-grab pages read that
file too.

Each of the four is checked against the same three bad files: nested too deep,
plain garbage, and bytes that aren't UTF-8 at all. Only the first
raises; the other two pin what is already right so it stays right.
"""

from __future__ import annotations

import json
import logging
import types

import pytest

from helpers import queued_grabs
from test_web import _FakeSonarr, web_client  # noqa: F401  (a fixture, used by name)
from reefarr import __main__ as cli
from reefarr import manualgrab
from reefarr import progress as progress_mod
from reefarr import runrequest
from reefarr import schedule as schedule_mod
from reefarr.progress import Progress
from reefarr.schedule import Schedule

BAD_FILES = {
    # what json.loads recurses on: no error of its own, a RecursionError
    "too-deep": ("[" * 100000).encode("ascii"),
    "garbage": b"{this is not json at all",
    # Windows-1252 smart quotes and a NUL, not valid UTF-8 anywhere
    "binary": b"\xff\xfe\x00\x80\x93\x94\x00\xc3\x28",
}


@pytest.fixture(params=sorted(BAD_FILES))
def bad(request, tmp_path):
    path = tmp_path / "state.json"
    path.write_bytes(BAD_FILES[request.param])
    return path


# ── progress ─────────────────────────────────────────────────────────────────


def test_a_progress_file_that_cant_be_decoded_reads_as_no_snapshot(bad):
    assert progress_mod.read(bad) is None


def test_the_next_run_writes_over_a_progress_file_that_cant_be_decoded(bad):
    Progress(bad, min_interval=0).start_run(budget=5)

    snap = progress_mod.read(bad)
    assert snap is not None and snap["state"] == "idle" and snap["budget_remaining"] == 5


def test_the_index_and_the_progress_poll_survive_a_progress_file_that_cant_be_decoded(
        web_client, tmp_path, bad):  # noqa: F811
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    (tmp_path / "progress.json").write_bytes(bad.read_bytes())

    assert client.get("/").status_code == 200
    resp = client.get("/progress.json")
    assert resp.status_code == 200
    assert resp.get_json()["state"] == "idle"


# ── schedule ─────────────────────────────────────────────────────────────────


def test_a_schedule_file_that_cant_be_decoded_reads_as_nothing_written(bad):
    assert schedule_mod.read(bad) is None


def test_the_loop_starts_and_writes_over_a_schedule_file_that_cant_be_decoded(bad):
    # Schedule() reads the file in its constructor, which is the first thing
    # cmd_run does: this is the start-up that would have died
    schedule = Schedule(bad, interval=3600)
    schedule.starting()

    assert schedule_mod.read(bad)["state"] == "running"


def test_the_pages_survive_a_schedule_file_that_cant_be_decoded(web_client, tmp_path, bad):  # noqa: F811
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    (tmp_path / "schedule.json").write_bytes(bad.read_bytes())

    assert client.get("/").status_code == 200
    assert client.get("/progress.json").status_code == 200


# ── run requests ─────────────────────────────────────────────────────────────


def test_a_requests_file_that_cant_be_decoded_holds_no_requests(bad):
    assert runrequest.pending(bad) == []
    assert runrequest.take(bad) == []


def test_the_fetch_loops_claim_and_wait_go_on_past_a_requests_file_that_cant_be_decoded(bad):
    cfg = types.SimpleNamespace(request_file=bad)

    assert cli._claim(cfg) == []
    assert cli._claim(cfg) == []  # and again: it isn't a one-off


def test_the_wait_polls_past_note_files_that_cant_be_decoded(monkeypatch, tmp_path, bad):
    """The wait, not just take(): this is the call that sits outside every try,
    so an escape here is the process ending at start-up."""
    now = [1000.0]
    monkeypatch.setattr(cli.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(cli.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    # both note files are the bad one: the wait reads run requests, then manual
    # grabs, and either escaping ends the process
    cfg = types.SimpleNamespace(request_file=bad, manual_file=bad,
                                schedule_file=tmp_path / "schedule.json")
    args = types.SimpleNamespace(dry_run=None, no_parse_check=False,
                                 config=tmp_path / "config.yml", limit=None)

    cli._wait(cfg, object(), args, Schedule(cfg.schedule_file), 30)  # no exception

    assert now[0] - 1000.0 == 30


def test_a_press_of_the_button_replaces_a_requests_file_that_cant_be_decoded(bad, caplog):
    """It doesn't stay poisoned: the web container's next request() reads it as
    empty and writes its own note over the top, and the loop claims that. Until
    then take() leaves the file where it is — re-reading it costs a fraction of
    a millisecond a poll, and deleting a file the operator may want to look at
    isn't take()'s call."""
    before = bad.read_bytes()
    with caplog.at_level(logging.DEBUG):  # DEBUG: a poll-rate line at any level is the scary one
        assert runrequest.take(bad) == []
        assert runrequest.take(bad) == []  # the next poll, and the next
        assert runrequest.pending(bad) == []
    assert bad.read_bytes() == before  # not rewritten, not cleared
    assert not caplog.records  # and not logged at: the loop polls this every few seconds

    runrequest.request(bad, 256949, "Planet America")

    assert json.loads(bad.read_text(encoding="utf-8")).keys() == {"256949"}
    assert [r["tvdb_id"] for r in runrequest.take(bad)] == [256949]
    assert runrequest.pending(bad) == []


# ── manual grabs ─────────────────────────────────────────────────────────────


def test_a_manual_grab_file_that_cant_be_decoded_holds_no_grabs(bad):
    assert queued_grabs(bad) == []
    assert manualgrab.outcomes(bad) == []
    assert manualgrab.take(bad) == []
    assert manualgrab.take(bad) == []  # and again: it isn't a one-off


def test_the_manual_grab_pages_survive_a_file_that_cant_be_decoded(web_client, tmp_path, bad):  # noqa: F811
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    (tmp_path / "manual.json").write_bytes(bad.read_bytes())

    assert client.get("/").status_code == 200
    assert client.get("/grab").status_code == 200


def test_a_queued_grab_replaces_a_manual_grab_file_that_cant_be_decoded(bad, caplog):
    """Not left poisoned: take() leaves it alone (nothing to claim, nothing
    logged), and the next queue() reads it as empty and writes over the top."""
    before = bad.read_bytes()
    with caplog.at_level(logging.DEBUG):
        assert manualgrab.take(bad) == []
        assert manualgrab.take(bad) == []
        assert queued_grabs(bad) == []
        assert manualgrab.outcomes(bad) == []
    assert bad.read_bytes() == before
    assert not caplog.records  # nothing logged, so no scary line every poll

    manualgrab.queue(bad, {"url": "https://example.com/v", "tvdb_id": 1, "season": 1, "episode": 2})
    manualgrab.record(bad, {"ok": True})

    assert [g["episode"] for g in manualgrab.take(bad)] == [2]
    assert [o["ok"] for o in manualgrab.outcomes(bad)] == [True]
