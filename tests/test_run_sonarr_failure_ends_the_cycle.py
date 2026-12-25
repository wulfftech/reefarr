"""A failure of the Sonarr client ends the cycle. Anything else that raises is one series'.

Sonarr is one service for every series in the cycle. When a request to it fails,
the next series' request meets the same Sonarr: a refused connection is answered
at once, but a hung one costs the client's 30 s timeout each time, so 22 series
are 11 minutes of waiting where one wait was 30 seconds, and every series gets a
`failed: ConnectionError` row over the last good one it had. So whatever the
runner's calls to Sonarr raise (the lookup of the series, what is wanted, the
whole episode list, the scan that hands a file back) leaves run() at once, as
itself, with the rows of the last good cycle untouched. cmd_run backs off on it as
it always did.

A source is not Sonarr. YouTube, iview and CuriosityStream raise network errors of
their own, and those are one series failing. The runner tells the two apart by
where the exception was raised and not by what it is: both are requests
exceptions, and nothing in either says whose it is. It is marked at the request,
not around a helper that makes one: staging.import_file also asks the disk about
the file, and a staging mount that goes stale is one series failing.
"""

from __future__ import annotations

import contextlib
import logging
import traceback
import types
from pathlib import Path

import pytest
from helpers import candidate, episode
from test_run_carries_on_past_a_failed_series import _cfg, _loop, _StopLoop
from test_run_failed_row_names_no_address import RQ, _shaped

import reefarr.__main__ as cli
import reefarr.runner as runner_mod
from reefarr.runner import Result, Runner, _AskedOfSonarr
from reefarr.sonarr import Sonarr


def _network_error(kind: str = "ConnectionError", message: str = "Max retries exceeded",
                   status: int | None = None) -> Exception:
    """The requests exception of that name where requests is installed, and one
    shaped like it where it isn't (conftest stubs `requests` out of the suite)."""
    if RQ is None:
        return _shaped(kind, message, status)
    if status is not None:
        return getattr(RQ, kind)(message, response=types.SimpleNamespace(status_code=status))
    return getattr(RQ, kind)(message)


class _Sonarr:
    """A Sonarr that answers everything and remembers which series it was asked
    about, so "the next series was never touched" is a list. `fails` maps
    (method, tvdb id) to what that request raises."""

    def __init__(self, fails=None):
        self.fails = dict(fails or {})
        self.calls: list[tuple[str, int]] = []
        self._current = 0

    def _hit(self, method: str) -> None:
        self.calls.append((method, self._current))
        what = self.fails.get((method, self._current))
        if what is not None:
            raise what

    def series_by_tvdb(self, tvdb_id):
        self._current = tvdb_id
        self._hit("series_by_tvdb")
        return {"id": tvdb_id, "tvdbId": tvdb_id, "title": f"Show {tvdb_id}", "monitored": True}

    def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
        self._hit("wanted")
        return [episode(season=1, number=1, title="Pilot", air="2026-08-17", ident=series_id * 10)]

    def episodes(self, series_id):
        self._hit("episodes")
        return []

    def scan(self, path, import_mode="Move"):
        self._hit("scan")
        return {"id": 7}

    def wait_for_command(self, command_id, timeout, **kw):
        self._hit("wait_for_command")
        return {"status": "completed"}

    def import_rejections(self, remote):
        self._hit("import_rejections")
        return []

    def touched(self) -> set[int]:
        return {tvdb for _, tvdb in self.calls}


class _Source:
    name = "youtube"
    ytdl_opts: dict = {}

    def __init__(self, cands, raises=None):
        self._cands = cands
        self._raises = raises

    def enumerate(self, limit):
        if self._raises is not None:
            raise self._raises
        return self._cands

    def resolve(self, cand):
        return cand


def _sources(monkeypatch, tmp_path, *, video="exact", broken=None):
    """Every series' source lists one video. "exact" is the wanted episode by its
    title; "numbered" names nothing but states which episode it is, so the
    matcher has to ask Sonarr for the whole episode list before it takes it.
    A tvdb id in `broken` has a source that raises what it maps to; the dict is
    read at each listing, so a test can add to it between two runs."""
    broken = {} if broken is None else broken

    def build(kind, options, *a, **kw):
        tvdb = int(options["url"].rsplit("@show", 1)[1])
        title, numbering = ("Pilot", None) if video == "exact" else ("Something Else", (1, 1))
        cand = candidate(source="youtube", ident=f"v{tvdb}", title=title, air="2026-08-17",
                         resolved=True, numbering=numbering)
        return _Source([cand], broken.get(tvdb))

    def download(cand, staging_dir, stem, cfg, progress_hook=None, **kw):
        path = staging_dir / f"{stem}.mkv"
        path.write_bytes(cand.id.encode())
        return path

    monkeypatch.setattr(runner_mod, "build", build)
    monkeypatch.setattr(runner_mod, "download", download)
    (tmp_path / "staging").mkdir(parents=True, exist_ok=True)


def _runner(tmp_path, monkeypatch, ids, sonarr, *, dry_run=True, **kw) -> Runner:
    _sources(monkeypatch, tmp_path, **kw)
    return Runner(_cfg(tmp_path, ids), sonarr, dry_run=dry_run, verify_parse=False)


def _last_good_row(runner, tvdb=1):
    runner.status.record(tvdb, [Result(series=f"Show {tvdb}", season=1, number=1,
                                       episode_title="Pilot", status="grabbed")], None)


def _row_is_untouched(runner, tvdb=1) -> bool:
    state = runner.status.get(tvdb)
    return state["skip_reason"] is None and [r["status"] for r in state["results"]] == ["grabbed"]


# ── Sonarr failing ends the cycle ────────────────────────────────────────────


@pytest.mark.parametrize("method, video, dry_run", [
    ("series_by_tvdb", "exact", True),
    ("wanted", "exact", True),
    ("episodes", "numbered", True),
    ("scan", "exact", False),
], ids=["the-lookup", "what-is-wanted", "the-whole-episode-list", "the-scan-that-hands-it-back"])
def test_a_request_sonarr_fails_ends_the_cycle_before_the_next_series_is_touched(
        tmp_path, monkeypatch, caplog, method, video, dry_run):
    down = _network_error("ConnectionError")
    sonarr = _Sonarr({(method, 1): down})
    runner = _runner(tmp_path, monkeypatch, [1, 2, 3, 4], sonarr, video=video, dry_run=dry_run)
    _last_good_row(runner)
    caplog.set_level(logging.INFO, logger="reefarr.runner")

    with pytest.raises(type(down)) as raised:
        runner.run()

    # the object itself, out of the call that raised it: what cmd_run logs and backs off on
    assert raised.value is down
    # series 1 was asked, and nothing else was: no request for 2, 3 or 4
    assert sonarr.touched() == {1}
    assert sonarr.calls[-1] == (method, 1)
    # what the last good cycle drew is still there, and nothing was drawn over it
    assert _row_is_untouched(runner)
    assert all(runner.status.get(t) is None for t in (2, 3, 4))
    # run() says nothing of its own: it isn't a series that raised
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("what", [
    _network_error("ReadTimeout", "Read timed out. (read timeout=30)"),
    _network_error("HTTPError", "500 Server Error: Internal Server Error for url: x", status=500),
    # an answer of a shape the client can't read is Sonarr's too, and not a requests error
    ValueError("Expecting value: line 1 column 1 (char 0)"),
    KeyError("seasonNumber"),
    OSError("timed out"),
], ids=["timeout", "http-500", "not-json", "unknown-shape", "os-error"])
def test_what_it_is_does_not_matter_only_that_it_came_out_of_a_call_to_sonarr(
        tmp_path, monkeypatch, what):
    sonarr = _Sonarr({("wanted", 1): what})
    runner = _runner(tmp_path, monkeypatch, [1, 2, 3], sonarr)

    with pytest.raises(type(what)) as raised:
        runner.run()

    assert raised.value is what
    assert sonarr.touched() == {1}


def test_a_series_that_ran_before_sonarr_failed_keeps_what_it_recorded(tmp_path, monkeypatch):
    down = _network_error("ConnectionError")
    sonarr = _Sonarr({("wanted", 2): down})
    runner = _runner(tmp_path, monkeypatch, [1, 2, 3, 4], sonarr)

    with pytest.raises(type(down)) as raised:
        runner.run()

    assert raised.value is down
    assert sonarr.touched() == {1, 2}
    assert [r["status"] for r in runner.status.get(1)["results"]] == ["dry-run"]
    assert runner.status.get(2) is None and runner.status.get(3) is None


def test_the_run_still_saves_what_it_had_when_sonarr_failed(tmp_path, monkeypatch):
    sonarr = _Sonarr({("wanted", 2): _network_error("ConnectionError")})
    runner = _runner(tmp_path, monkeypatch, [1, 2, 3], sonarr)

    with pytest.raises(type(sonarr.fails[("wanted", 2)])):
        runner.run()

    assert (tmp_path / "status.json").exists()
    assert (tmp_path / "progress.json").exists()


# ── a source's network error is one series failing ───────────────────────────


@pytest.mark.parametrize("what", [
    _network_error("ConnectionError", "Max retries exceeded with url: /videos"),
    _network_error("ReadTimeout", "Read timed out."),
    _network_error("HTTPError", "403 Client Error: Forbidden for url: x", status=403),
], ids=["refused", "timeout", "http-403"])
def test_a_source_raising_a_network_error_is_one_series_failing(tmp_path, monkeypatch, what):
    sonarr = _Sonarr()
    runner = _runner(tmp_path, monkeypatch, [1, 2, 3], sonarr, broken={1: what})

    with pytest.raises(type(what)) as raised:
        runner.run()

    # the run still fails, with the first exception itself, once every series has run
    assert raised.value is what
    assert sonarr.touched() == {1, 2, 3}
    assert runner.status.get(1)["skip_reason"].startswith(f"failed: {type(what).__name__}")
    for tvdb in (2, 3):
        state = runner.status.get(tvdb)
        assert state["skip_reason"] is None
        assert [r["status"] for r in state["results"]] == ["dry-run"]


def test_a_source_failing_the_way_sonarr_did_is_still_not_sonarr(tmp_path, monkeypatch):
    # the same type and the same words, so nothing but where it was raised can
    # tell them apart: the first is a source's and the second Sonarr's
    from_the_source = _network_error("ConnectionError", "Max retries exceeded")
    from_sonarr = _network_error("ConnectionError", "Max retries exceeded")
    sonarr = _Sonarr({("wanted", 2): from_sonarr})
    runner = _runner(tmp_path, monkeypatch, [1, 2, 3], sonarr, broken={1: from_the_source})

    with pytest.raises(type(from_sonarr)) as raised:
        runner.run()

    # Sonarr's is what comes out, the source's has its row and its log line,
    # and the series behind Sonarr's were not touched
    assert raised.value is from_sonarr
    assert sonarr.touched() == {1, 2}
    assert runner.status.get(1)["skip_reason"] == "failed: ConnectionError"
    assert runner.status.get(2) is None and runner.status.get(3) is None


def test_what_sonarr_raised_in_an_earlier_run_does_not_make_a_later_source_error_sonarrs(
        tmp_path, monkeypatch):
    # the same Runner runs again (a Run now on it, say), and the same kind of
    # error comes from a source this time
    from_sonarr = _network_error("ConnectionError", "Max retries exceeded")
    from_the_source = _network_error("ConnectionError", "Max retries exceeded")
    sonarr = _Sonarr({("wanted", 1): from_sonarr})
    broken: dict = {}
    runner = _runner(tmp_path, monkeypatch, [1, 2, 3], sonarr, broken=broken)

    with pytest.raises(type(from_sonarr)) as first:
        runner.run()
    assert first.value is from_sonarr

    sonarr.fails.clear()
    sonarr.calls.clear()
    broken[1] = from_the_source
    with pytest.raises(type(from_the_source)) as second:
        runner.run()

    assert second.value is from_the_source
    assert sonarr.touched() == {1, 2, 3}


# ── what import_file does around its requests is not Sonarr ──────────────────


def test_a_disk_error_in_the_import_is_one_series_failing_and_not_sonarr(tmp_path, monkeypatch):
    # what a staging mount that has gone stale does: import_file asks the disk
    # whether the file has gone, and the disk raises. Nothing Sonarr was asked
    # failed, so the series behind still run.
    real_exists = Path.exists

    def exists(self, *a, **kw):
        if self.suffix == ".mkv":
            raise PermissionError(13, "Permission denied")
        return real_exists(self, *a, **kw)

    monkeypatch.setattr(Path, "exists", exists)
    sonarr = _Sonarr()
    runner = _runner(tmp_path, monkeypatch, [1, 2, 3], sonarr, dry_run=False)

    with pytest.raises(PermissionError) as raised:
        runner.run()

    # it came out of import_file, so this is the place the marking has to be
    # precise about, and not a test that never got there
    assert "import_file" in [f.name for f in traceback.extract_tb(raised.value.__traceback__)]
    assert sonarr.touched() == {1, 2, 3}
    assert [m for m, t in sonarr.calls if t == 1].count("scan") == 1
    for tvdb in (1, 2, 3):
        assert runner.status.get(tvdb)["skip_reason"].startswith("failed: PermissionError")


def test_the_client_handed_to_import_file_marks_its_requests_and_is_otherwise_the_client():
    entered = []
    noted = []

    @contextlib.contextmanager
    def asking():
        entered.append(1)
        try:
            yield
        except Exception as exc:
            noted.append(exc)
            raise

    down = _network_error("ConnectionError")

    def refuse(remote):
        raise down

    client = types.SimpleNamespace(url="http://sonarr.invalid", scan=lambda path: {"id": 7}, refuse=refuse)
    asked = _AskedOfSonarr(client, asking)

    # a request goes through the mark, with its arguments and its answer
    assert asked.scan("/downloads/reefarr/x.mkv") == {"id": 7}
    assert entered == [1]
    # what isn't a request is read as it is
    assert asked.url == "http://sonarr.invalid"
    # what the client lacks stays lacking: import_file asks getattr(..., None)
    # for import_rejections, and a stand-in without it must still answer None
    assert not hasattr(asked, "import_rejections")
    assert getattr(asked, "import_rejections", None) is None
    # what a request raises is noted, and is the same object out the other side
    with pytest.raises(Exception) as raised:
        asked.refuse("/downloads/reefarr/x.mkv")
    assert raised.value is down
    assert noted == [down]


@pytest.mark.parametrize("asked, state", [
    ("wait_for_command", "grabbed"),
    ("import_rejections", "unimported"),
], ids=["following-the-scan", "asking-why-it-was-refused"])
def test_a_request_import_file_absorbs_is_not_the_end_of_the_cycle(
        tmp_path, monkeypatch, asked, state):
    # import_file catches these two itself (a lost command is a slow import, a
    # refusal it can't explain is a refusal). They are asked of Sonarr through
    # the same marked calls, so a series' own failure that comes later must not
    # be taken for Sonarr's because of them.
    from_sonarr = _network_error("ConnectionError", "Max retries exceeded")
    from_the_source = _network_error("ConnectionError", "Max retries exceeded")
    sonarr = _Sonarr({(asked, 1): from_sonarr})
    runner = _runner(tmp_path, monkeypatch, [1, 2, 3], sonarr, dry_run=False,
                     broken={2: from_the_source})

    with pytest.raises(type(from_the_source)) as raised:
        runner.run()

    # the first series' own failure comes out, after all three have run
    assert raised.value is from_the_source
    assert (asked, 1) in sonarr.calls
    assert sonarr.touched() == {1, 2, 3}
    assert [r["status"] for r in runner.status.get(1)["results"]] == [state]
    assert runner.status.get(2)["skip_reason"] == "failed: ConnectionError"
    # the stand-in Sonarr never takes a file: a series it wasn't told to fail
    # is one whose import it refused
    assert [r["status"] for r in runner.status.get(3)["results"]] == ["unimported"]


# ── a hung Sonarr costs one timeout ──────────────────────────────────────────


class _Hung:
    """The transport under a real Sonarr client: it answers the library listing
    and hangs on whatever `hangs_on` is, and counts what it was asked. A hang is
    a ReadTimeout raised where the 30 s would have run out."""

    def __init__(self, ids, hangs_on):
        self.ids = ids
        self.hangs_on = hangs_on
        self.asked: list[str] = []
        self.timeouts: list[Exception] = []

    def get(self, url, params=None, timeout=None):
        path = url.rsplit("/api/v3/", 1)[1]
        self.asked.append(path)
        if path == self.hangs_on:
            self.timeouts.append(_network_error("ReadTimeout", f"Read timed out. (read timeout={timeout})"))
            raise self.timeouts[-1]
        rows = [{"id": t, "tvdbId": t, "title": f"Show {t}", "monitored": True} for t in self.ids]
        return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: rows)


@pytest.mark.parametrize("hangs_on", ["series", "episode"], ids=["the-listing", "the-episodes"])
def test_a_hung_sonarr_costs_one_timeout_and_not_one_per_series(tmp_path, monkeypatch, hangs_on):
    ids = [1, 2, 3, 4, 5]
    transport = _Hung(ids, hangs_on)
    client = Sonarr("http://sonarr.invalid", "key")
    client._sessions.session = transport
    runner = _runner(tmp_path, monkeypatch, ids, client)
    _last_good_row(runner)

    # not pytest.raises(<the class of a ReadTimeout>): where requests isn't
    # installed each _network_error is a class of its own, and the identity
    # below is what says it was the timeout the transport raised
    with pytest.raises(Exception) as raised:
        runner.run()

    assert len(transport.timeouts) == 1, f"{len(transport.timeouts)} timeouts were waited out"
    assert raised.value is transport.timeouts[0]
    assert transport.asked == (["series"] if hangs_on == "series" else ["series", "episode"])
    assert _row_is_untouched(runner)
    assert all(runner.status.get(t) is None for t in ids[1:])


# ── the callers see what they always saw ─────────────────────────────────────


def test_the_loop_backs_off_the_same_and_asks_sonarr_about_one_series_a_cycle(tmp_path, monkeypatch):
    ids = [1, 2, 3]
    sonarr = _Sonarr({("wanted", 1): _network_error("ConnectionError")})
    _sources(monkeypatch, tmp_path)
    _loop(monkeypatch, _cfg(tmp_path, ids), sonarr)
    waits: list = []

    def wait(cfg, client, args, schedule, seconds):
        waits.append(seconds)
        if len(waits) == 3:
            raise _StopLoop

    monkeypatch.setattr(cli, "_wait", wait)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert waits == [120, 240, 480]
    assert sonarr.calls == [("series_by_tvdb", 1), ("wanted", 1)] * 3


def test_a_one_shot_run_raises_sonarrs_error_and_so_exits_non_zero(tmp_path, monkeypatch):
    down = _network_error("ConnectionError")
    sonarr = _Sonarr({("wanted", 1): down})
    _sources(monkeypatch, tmp_path)
    _loop(monkeypatch, _cfg(tmp_path, [1, 2, 3]), sonarr)

    with pytest.raises(type(down)) as raised:
        cli.main(["run"])

    assert raised.value is down
    assert sonarr.touched() == {1}
