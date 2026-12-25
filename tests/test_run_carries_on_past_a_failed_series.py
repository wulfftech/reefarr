"""A series that raises is that series' failure, and the cycle goes on.

A source option its source can't use (a title_regex that isn't a pattern, which
only a hand edit can write), or a bug in one source, raises out of _run_series.
Left to reach cmd_run it ends the cycle, and the loop repeats the cycle at that
same series until config.yml is hand-edited: every series after it starves.

Runner.run catches it (Exception only: ctrl-c and a deliberate exit end the
run), logs it with the series' tvdb id, records it as that series' row on the
tracked-series page, and carries on with the series behind it. After the last
series it raises the first of those exceptions, the object itself, so what sits
on run() is unchanged: cmd_run backs off, a one-shot run exits non-zero, and a
Run now logs "requested run ... failed". The one difference is that the series
behind the bad one have run by then.

The exception is Sonarr not answering: every series puts its requests to the same
Sonarr, so a failure of any of them ends the cycle where it always did and leaves
the last good cycle's rows alone, instead of being asked again, and failing
again, for each series behind. test_run_sonarr_failure_ends_the_cycle has the
requests one by one; this file keeps the lookup, and the ordering with a series
that failed before it.

The tests are in five groups: the containment, what the row and the log say,
what passes straight through, Sonarr not answering, and the callers of run(),
which are run against the real Runner and not a stand-in, since a stand-in
can't say whether the real one still fails the cycle. What a row says of a
network error is in test_run_failed_row_names_no_address.
"""

from __future__ import annotations

import json
import logging
import re
import types
from pathlib import Path

import pytest
from helpers import candidate, episode, real_pyyaml

import reefarr.__main__ as cli
import reefarr.config as config_mod
import reefarr.runner as runner_mod
from reefarr import runrequest, statuscache
from reefarr import web as web_module
from reefarr.config import Config, ManageSpec, NotifySpec, SeriesSpec, SourceSpec
from reefarr.runner import Result, Runner
from reefarr.schedule import Schedule
from reefarr.sonarr import Episode
from reefarr.sources import youtube

HOOK = "https://hooks.invalid/api/webhook/not-a-real-id"


def _cfg(tmp_path, ids, **overrides) -> Config:
    kwargs = dict(
        sonarr_url="http://sonarr.invalid",
        sonarr_api_key="key",
        staging_dir=tmp_path / "staging",
        sonarr_staging_dir="/downloads/reefarr",
        series=[SeriesSpec(tvdb_id=t, sources=[SourceSpec(type="youtube", options={
            "url": f"https://www.youtube.com/@show{t}"})]) for t in ids],
        probe_cache=tmp_path / "probe-cache.json",
        catalogue_cache=tmp_path / "catalogue-cache.json",
        status_cache=tmp_path / "status.json",
        progress_file=tmp_path / "progress.json",
        schedule_file=tmp_path / "schedule.json",
        request_file=tmp_path / "requests.json",
        manual_file=tmp_path / "manual.json",
        cutoff_cache=tmp_path / "cutoff.json",
        credentials_file=tmp_path / "credentials.json",
        manage=ManageSpec(enabled=False, state_file=tmp_path / "manage.json"),
    )
    kwargs.update(overrides)
    return Config(**kwargs)


class _Sonarr:
    """Every id it is given is a monitored series with one episode missing, unless
    its lookup is told to raise: Sonarr not answering."""

    def __init__(self, ids, lookup_raises=None):
        self.ids = list(ids)
        # a series whose lookup in the library raises: Sonarr not answering
        self.lookup_raises = lookup_raises or {}
        self.asked: list[int] = []
        self.looked_up: list[int] = []

    def series_by_tvdb(self, tvdb_id):
        self.looked_up.append(tvdb_id)
        if tvdb_id in self.lookup_raises:
            raise self.lookup_raises[tvdb_id]
        if tvdb_id not in self.ids:
            return None
        return {"id": tvdb_id, "tvdbId": tvdb_id, "title": f"Show {tvdb_id}", "monitored": True}

    def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
        self.asked.append(series_id)
        return [episode(season=1, number=1, title="Pilot", air="2026-08-17", ident=series_id * 10)]

    def episodes(self, series_id):
        return []


def _sources_raising(monkeypatch, raises):
    """Every series lists one video that is nothing like its episode, and the
    source of a tvdb id in `raises` raises what it maps to when it is listed: a
    series that raises from where a bug in a source would, under a real Runner
    and with a Sonarr in front of it that answers everything. `raises` is read
    at each listing, so a test can mend it half way."""

    class Source:
        name = "youtube"
        ytdl_opts: dict = {}

        def __init__(self, tvdb):
            self.tvdb = tvdb

        def enumerate(self, limit):
            if self.tvdb in raises:
                raise raises[self.tvdb]
            return [candidate(source="youtube", ident="v1", title="Nothing Alike", air="2026-08-17",
                              resolved=True)]

        def resolve(self, cand):
            return cand

    monkeypatch.setattr(runner_mod, "build",
                        lambda kind, options, *a, **kw: Source(int(options["url"].rsplit("@show", 1)[1])))


def _spied(runner, behaviour):
    """Runner._run_series replaced by a stand-in: a series in `behaviour` raises
    what it maps to, and every other one is a series that grabbed its episode.
    Returns the list of tvdb ids in the order they ran."""
    ran: list[int] = []

    def run_series(spec):
        ran.append(spec.tvdb_id)
        what = behaviour.get(spec.tvdb_id)
        if what is not None:
            raise what
        return [Result(series=f"Show {spec.tvdb_id}", season=1, number=1, episode_title="Pilot",
                       status="grabbed")], None

    runner._run_series = run_series
    return ran


def _runner(tmp_path, ids, behaviour, **cfg_overrides):
    runner = Runner(_cfg(tmp_path, ids, **cfg_overrides), _Sonarr(ids))
    return runner, _spied(runner, behaviour)


# ── the containment ──────────────────────────────────────────────────────────


def test_a_series_that_raises_does_not_stop_the_ones_after_it(tmp_path):
    runner, ran = _runner(tmp_path, [1, 2, 3], {1: TypeError("one")})

    with pytest.raises(TypeError):
        runner.run()

    assert ran == [1, 2, 3]
    # and what they found is recorded, not thrown away with the cycle
    for tvdb in (2, 3):
        state = runner.status.get(tvdb)
        assert [r["status"] for r in state["results"]] == ["grabbed"]
        assert state["skip_reason"] is None


def test_a_series_in_the_middle_or_at_the_end_is_contained_the_same_way(tmp_path):
    runner, ran = _runner(tmp_path, [1, 2, 3], {2: KeyError("two"), 3: ValueError("three")})

    with pytest.raises(KeyError):
        runner.run()

    assert ran == [1, 2, 3]
    assert runner.status.get(1)["results"][0]["status"] == "grabbed"


def test_the_series_run_in_the_order_they_always_did(tmp_path):
    runner, ran = _runner(tmp_path, [5, 3, 9, 1], {3: RuntimeError("x")})

    with pytest.raises(RuntimeError):
        runner.run()

    assert ran == [5, 3, 9, 1]


def test_a_request_made_while_a_series_fails_is_still_taken(tmp_path):
    # the pending hook is asked after every series, this one included: a Run
    # now pressed during a failing series is honoured in this cycle, as one
    # pressed during a good one is
    runner, ran = _runner(tmp_path, [1, 2, 3], {1: TypeError("one")})
    asked = [[3], [], [], [], []]

    with pytest.raises(TypeError):
        runner.run(pending=lambda: asked.pop(0) if asked else [])

    assert ran == [1, 3, 2, 3]


def test_a_run_narrowed_to_the_one_series_that_raises_still_raises(tmp_path):
    runner, ran = _runner(tmp_path, [1, 2, 3], {2: TypeError("two")})

    with pytest.raises(TypeError, match="two"):
        runner.run(only_tvdb=2)

    assert ran == [2]
    assert runner.status.get(2)["skip_reason"].startswith("failed: TypeError: two")


def test_a_cycle_where_nothing_raises_is_what_it_was(tmp_path):
    runner, ran = _runner(tmp_path, [1, 2, 3], {})

    results = runner.run()

    assert ran == [1, 2, 3]
    assert [r.series for r in results] == ["Show 1", "Show 2", "Show 3"]
    for tvdb in (1, 2, 3):
        assert runner.status.get(tvdb)["skip_reason"] is None


# ── it still fails the run, with the first exception ─────────────────────────


def test_the_first_exception_is_raised_after_the_last_series_has_run(tmp_path):
    first, second = TypeError("first"), ValueError("second")
    runner, ran = _runner(tmp_path, [1, 2, 3], {1: first, 3: second})
    at_the_raise: list = []
    original = runner.status.record

    def record(tvdb, results, skip_reason=None):
        original(tvdb, results, skip_reason)
        at_the_raise.append(tvdb)

    runner.status.record = record

    with pytest.raises(TypeError) as raised:
        runner.run()

    # the object itself, not a wrapper: the type is what cmd_run's `except
    # Exception` and any caller that looks at it are written against
    assert raised.value is first
    # raised at the end of the loop, not at the first failure
    assert ran == [1, 2, 3] and at_the_raise == [1, 2, 3]
    # and the traceback still reaches the series' own frames
    assert "run_series" in [t.name for t in raised.traceback]


def test_a_save_that_fails_still_does_not_replace_the_series_error(tmp_path):
    # run()'s own rule for its saves: one that fails fails a run that was
    # otherwise fine, and never takes the place of the error that ended it
    runner, _ = _runner(tmp_path, [1, 2], {1: TypeError("the series")})

    def full():
        raise OSError(28, "No space left on device")

    runner.cache.save = full

    with pytest.raises(TypeError, match="the series"):
        runner.run()


def test_a_save_that_fails_after_a_clean_cycle_still_fails_the_run(tmp_path):
    runner, _ = _runner(tmp_path, [1, 2], {})

    def full():
        raise OSError(28, "No space left on device")

    runner.cache.save = full

    with pytest.raises(OSError):
        runner.run()


def test_the_run_saves_everything_it_did_before_it_raises(tmp_path):
    runner, _ = _runner(tmp_path, [1, 2, 3], {1: TypeError("one")})

    with pytest.raises(TypeError):
        runner.run()

    reloaded = statuscache.StatusStore(tmp_path / "status.json")
    assert [reloaded.get(t) is not None for t in (1, 2, 3)] == [True, True, True]
    assert (tmp_path / "progress.json").exists()


# ── what the page and the log say ────────────────────────────────────────────


def test_the_failed_series_has_a_row_on_the_page(tmp_path):
    runner, _ = _runner(tmp_path, [1, 2], {1: TypeError("replace() argument 1 must be str, not bool")})

    with pytest.raises(TypeError):
        runner.run()

    # read back the way the web reads it, from the file
    state = statuscache.StatusStore(tmp_path / "status.json").get(1)
    assert state["skip_reason"] == "failed: TypeError: replace() argument 1 must be str, not bool"
    assert state["results"] == []
    assert state["last_run"]
    # the page's own view of that row is the reason, in place of the counts
    assert web_module._summarize(state)["skip_reason"] == state["skip_reason"]


def test_no_status_word_is_made_up_for_it(tmp_path):
    runner, _ = _runner(tmp_path, [1], {1: TypeError("x")})

    with pytest.raises(TypeError):
        runner.run()

    assert runner.status.get(1)["results"] == []


def test_every_failure_is_logged_by_series_and_type(tmp_path, caplog):
    runner, _ = _runner(tmp_path, [1, 2, 3], {1: TypeError("one"), 3: ValueError("three")})
    caplog.set_level(logging.INFO, logger="reefarr.runner")

    with pytest.raises(TypeError):
        runner.run()

    lines = [r.getMessage() for r in caplog.records if r.levelno >= logging.ERROR]
    assert any("tvdb 1" in m and "TypeError: one" in m for m in lines)
    assert any("tvdb 3" in m and "ValueError: three" in m for m in lines)
    assert not any("tvdb 2" in m for m in lines)
    # and one line that says the run is about to fail, with how many
    assert any("2 series raised" in m and "tvdb 1" in m for m in lines)


def test_both_failed_series_have_rows_and_the_good_one_does_not_say_failed(tmp_path):
    runner, _ = _runner(tmp_path, [1, 2, 3], {1: TypeError("one"), 3: ValueError("three")})

    with pytest.raises(TypeError):
        runner.run()

    assert runner.status.get(1)["skip_reason"] == "failed: TypeError: one"
    assert runner.status.get(3)["skip_reason"] == "failed: ValueError: three"
    assert runner.status.get(2)["skip_reason"] is None


def test_a_long_message_is_cut(tmp_path):
    runner, _ = _runner(tmp_path, [1], {1: RuntimeError("x" * 5000)})

    with pytest.raises(RuntimeError):
        runner.run()

    reason = runner.status.get(1)["skip_reason"]
    assert reason.startswith("failed: RuntimeError: xxx")
    # exactly 300, so a cap that quietly shrinks is seen as well as one that grows
    assert len(reason) == len("failed: ") + 300


def test_a_message_of_several_lines_is_one_line(tmp_path):
    runner, _ = _runner(tmp_path, [1], {1: RuntimeError("first line\n  second line\r\n\tthird" + " x" * 500)})

    with pytest.raises(RuntimeError):
        runner.run()

    reason = runner.status.get(1)["skip_reason"]
    assert reason.startswith("failed: RuntimeError: first line second line third x x")
    assert not any(ch in reason for ch in "\n\r\t")


def test_a_message_that_cannot_be_made_into_text_is_survived(tmp_path):
    class Broken(Exception):
        def __str__(self):
            raise RuntimeError("str() of this raises")

    runner, ran = _runner(tmp_path, [1, 2, 3], {1: Broken(), 2: TypeError("two")})

    with pytest.raises(Broken):
        runner.run()

    assert ran == [1, 2, 3]
    assert runner.status.get(1)["skip_reason"] == "failed: Broken"


@pytest.mark.parametrize("password, message", [
    ("hunter2-not-real", "login failed for me / hunter2-not-real"),
    # the cut goes through the middle of it: checked whole, before the cut
    ("hunter2-not-real", "y" * 279 + "hunter2-not-real"),
    # a run of spaces the tidying would collapse: checked before that too
    ("hunter2  not  real", "login failed: hunter2  not  real"),
], ids=["plain", "at-the-cut", "spaces"])
def test_the_stored_login_is_not_shown_in_the_log_or_on_the_page(
        tmp_path, caplog, monkeypatch, password, message):
    monkeypatch.delenv("CURIOSITYSTREAM_USERNAME", raising=False)
    monkeypatch.delenv("CURIOSITYSTREAM_PASSWORD", raising=False)
    creds = tmp_path / "credentials.json"
    creds.write_text(json.dumps({"curiositystream": {"username": "me", "password": password}}),
                     encoding="utf-8")
    cfg = _cfg(tmp_path, [1, 2])
    cfg.series[0] = SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="youtube", options={"url": "https://www.youtube.com/@a"}),
        SourceSpec(type="curiositystream", options={"series": "12345"})])
    runner = Runner(cfg, _Sonarr([1, 2]))
    _spied(runner, {1: RuntimeError(message)})
    caplog.set_level(logging.DEBUG, logger="reefarr.runner")

    with pytest.raises(RuntimeError):
        runner.run()

    reason = runner.status.get(1)["skip_reason"]
    assert reason.startswith("failed: RuntimeError: ")
    assert "hunter2" not in reason
    assert "hunter2" not in caplog.text
    # the type stays, so the row still says what kind of thing went wrong
    assert any("tvdb 1" in r.getMessage() and "RuntimeError" in r.getMessage() for r in caplog.records)


def test_a_series_whose_sources_cannot_be_resolved_is_still_contained(tmp_path):
    # the fault that ends a series can be in the very options a login would be
    # looked up from: an unknown type is refused with a SystemExit by the
    # registry, and that is not allowed to end the run from inside the handler
    cfg = _cfg(tmp_path, [1, 2])
    cfg.series[0] = SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="nonesuch", options={})])
    runner = Runner(cfg, _Sonarr([1, 2]))
    ran = _spied(runner, {1: TypeError("one")})

    with pytest.raises(TypeError):
        runner.run()

    assert ran == [1, 2]
    assert runner.status.get(1)["skip_reason"] == "failed: TypeError: one"


@pytest.mark.parametrize("hook, secret, message", [
    # requests puts the whole address into an InvalidURL / MissingSchema message
    (HOOK, "not-a-real-id", f"POST {HOOK} timed out"),
    # urllib3's own spelling of a refused connection carries the path alone, and
    # for Home Assistant the path is the secret
    ("http://ha.lan:8123/api/webhook/SECRETIDVALUE123", "SECRETIDVALUE123",
     "HTTPConnectionPool(host='ha.lan', port=8123): Max retries exceeded with url: "
     "/api/webhook/SECRETIDVALUE123 (Caused by ConnectTimeoutError())"),
    # an ntfy token rides in the query
    ("https://ntfy.invalid/tvg-alerts?auth=SECRETTOKEN456", "SECRETTOKEN456",
     "HTTPSConnectionPool(host='ntfy.invalid', port=443): Max retries exceeded with url: "
     "/tvg-alerts?auth=SECRETTOKEN456 (Caused by ConnectTimeoutError())"),
], ids=["whole-address", "path-only", "query-token"])
def test_the_webhook_address_is_not_shown_in_the_log_or_on_the_page(
        tmp_path, caplog, hook, secret, message):
    cfg = _cfg(tmp_path, [1, 2], notify=NotifySpec(enabled=True, url=hook))
    runner = Runner(cfg, _Sonarr([1, 2]))
    _spied(runner, {1: RuntimeError(message)})
    caplog.set_level(logging.DEBUG, logger="reefarr.runner")

    with pytest.raises(RuntimeError):
        runner.run()

    reason = runner.status.get(1)["skip_reason"]
    assert reason.startswith("failed: RuntimeError: ")
    assert secret not in reason
    assert secret not in caplog.text
    # only the address goes: the rest of what urllib3 said is still there to read
    assert "<webhook>" in reason
    assert "Max retries exceeded" in reason or "timed out" in reason
    assert any("tvdb 1" in r.getMessage() and "RuntimeError" in r.getMessage() for r in caplog.records)


# ── what passes straight through ─────────────────────────────────────────────


@pytest.mark.parametrize("what", [KeyboardInterrupt(), SystemExit(3)], ids=["ctrl-c", "exit"])
def test_ctrl_c_and_a_deliberate_exit_are_not_a_series_failing(tmp_path, what):
    runner, ran = _runner(tmp_path, [1, 2, 3], {1: what})

    with pytest.raises(type(what)):
        runner.run()

    assert ran == [1]
    assert runner.status.get(1) is None
    assert runner.status.get(2) is None


@pytest.mark.parametrize("what", [KeyboardInterrupt(), SystemExit(3)], ids=["ctrl-c", "exit"])
def test_it_is_that_and_not_the_earlier_failure_that_comes_out(tmp_path, what):
    runner, ran = _runner(tmp_path, [1, 2, 3], {1: TypeError("one"), 2: what})

    with pytest.raises(type(what)):
        runner.run()

    assert ran == [1, 2]


@pytest.mark.parametrize("what", [KeyboardInterrupt(), SystemExit(3)], ids=["ctrl-c", "exit"])
def test_the_run_still_saves_on_the_way_out(tmp_path, what):
    runner, _ = _runner(tmp_path, [1, 2], {2: what})

    with pytest.raises(type(what)):
        runner.run()

    assert statuscache.StatusStore(tmp_path / "status.json").get(1) is not None


# ── Sonarr not answering is not a series failing ─────────────────────────────
#
# A Sonarr that can't answer a request fails the same way for every series
# behind. Those are not run: the cycle ends where it always did, at the one wait
# for the timeout, and the rows the last good cycle drew are left as they were.
# The lookup of a series is pinned here; the other requests one by one, with
# the row each leaves alone, are in test_run_sonarr_failure_ends_the_cycle.


@pytest.mark.parametrize("what", [
    ConnectionError("Max retries exceeded"),
    OSError("timed out"),
    ValueError("Expecting value: line 1 column 1 (char 0)"),
], ids=["refused", "timed-out", "not-json"])
def test_sonarr_not_answering_the_lookup_ends_the_cycle_where_it_always_did(tmp_path, caplog, what):
    ids = [1, 2, 3, 4, 5, 6, 7]
    sonarr = _Sonarr(ids, lookup_raises={t: what for t in ids})
    runner = Runner(_cfg(tmp_path, ids), sonarr)
    # what the last good cycle drew for the first series
    runner.status.record(1, [Result(series="Show 1", season=1, number=1, episode_title="Pilot",
                                    status="grabbed")], None)
    caplog.set_level(logging.INFO, logger="reefarr.runner")

    with pytest.raises(type(what)) as raised:
        runner.run()

    # the object itself, straight out of the lookup: what cmd_run logs and backs off on
    assert raised.value is what
    # one wait for the timeout, not seven
    assert sonarr.looked_up == [1]
    state = runner.status.get(1)
    assert state["skip_reason"] is None
    assert [r["status"] for r in state["results"]] == ["grabbed"]
    assert all(runner.status.get(t) is None for t in ids[1:])
    # run() says nothing of its own: it isn't a series that raised
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_series_that_raised_and_then_sonarr_going_away_ends_the_cycle_with_sonarrs_error(
        tmp_path, monkeypatch):
    down = ConnectionError("connection refused")
    sonarr = _Sonarr([1, 2, 3], lookup_raises={2: down})
    _sources_raising(monkeypatch, {1: TypeError("one")})
    runner = Runner(_cfg(tmp_path, [1, 2, 3]), sonarr)

    with pytest.raises(ConnectionError) as raised:
        runner.run()

    assert raised.value is down
    assert sonarr.looked_up == [1, 2]
    # the first series is already contained: its row says so
    assert runner.status.get(1)["skip_reason"] == "failed: TypeError: one"
    assert runner.status.get(2) is None and runner.status.get(3) is None


# ── every caller of run() sees what it always saw ────────────────────────────
#
# Real Runners all the way down, and for series 1 a source that raises when it
# is listed. The stand-ins test_cli puts in Runner's place can't say whether the
# real one still fails the cycle.


class _StopLoop(Exception):
    """Ends cmd_run's intentionally infinite loop."""


def _loop(monkeypatch, cfg, sonarr):
    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=lambda path: cfg))
    monkeypatch.setattr(cli, "Sonarr", lambda *a, **kw: sonarr)


def test_the_loop_still_backs_off_when_a_series_raises(tmp_path, monkeypatch):
    ids = [1, 2, 3]
    cfg = _cfg(tmp_path, ids)
    sonarr = _Sonarr(ids)
    _sources_raising(monkeypatch, {1: TypeError("one")})
    _loop(monkeypatch, cfg, sonarr)
    waits: list = []

    def wait(cfg, sonarr, args, schedule, seconds):
        waits.append(seconds)
        if len(waits) == 3:
            raise _StopLoop

    monkeypatch.setattr(cli, "_wait", wait)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    # three cycles, each failed at series 1, each backed off one more doubling,
    # and each one ran the two series behind it
    assert waits == [120, 240, 480]
    assert sonarr.asked == [1, 2, 3] * 3


def test_the_loop_backs_off_on_a_sonarr_outage_after_one_lookup_a_cycle(tmp_path, monkeypatch):
    ids = [1, 2, 3]
    cfg = _cfg(tmp_path, ids)
    sonarr = _Sonarr(ids, lookup_raises={t: ConnectionError("refused") for t in ids})
    _loop(monkeypatch, cfg, sonarr)
    waits: list = []

    def wait(cfg, sonarr, args, schedule, seconds):
        waits.append(seconds)
        if len(waits) == 2:
            raise _StopLoop

    monkeypatch.setattr(cli, "_wait", wait)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert waits == [120, 240]
    assert sonarr.looked_up == [1, 1]


def test_the_loop_goes_back_to_normal_once_the_series_stops_raising(tmp_path, monkeypatch):
    ids = [1, 2]
    cfg = _cfg(tmp_path, ids)
    sonarr = _Sonarr(ids)
    raises = {1: TypeError("one")}
    _sources_raising(monkeypatch, raises)
    _loop(monkeypatch, cfg, sonarr)
    waits: list = []

    def wait(cfg, sonarr, args, schedule, seconds):
        waits.append(seconds)
        raises.clear()  # the config was fixed during the wait
        if len(waits) == 2:
            raise _StopLoop

    monkeypatch.setattr(cli, "_wait", wait)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert waits == [120, 60]


def test_a_one_shot_run_still_raises_and_so_still_exits_non_zero(tmp_path, monkeypatch):
    ids = [1, 2, 3]
    cfg = _cfg(tmp_path, ids)
    sonarr = _Sonarr(ids)
    _sources_raising(monkeypatch, {1: TypeError("one")})
    _loop(monkeypatch, cfg, sonarr)

    with pytest.raises(TypeError, match="one"):
        cli.main(["run"])

    assert sonarr.asked == [1, 2, 3]


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def test_a_run_now_that_raises_is_still_logged_by_the_wait_and_does_not_end_it(
        tmp_path, monkeypatch, caplog):
    ids = [1]
    cfg = _cfg(tmp_path, ids)
    sonarr = _Sonarr(ids)
    _sources_raising(monkeypatch, {1: TypeError("one")})
    clock = _Clock()
    monkeypatch.setattr(cli, "time", types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))
    args = types.SimpleNamespace(dry_run=None, no_parse_check=False, config=tmp_path / "config.yml",
                                 limit=None)
    runrequest.request(cfg.request_file, 1, "Show 1")
    caplog.set_level(logging.ERROR)

    cli._wait(cfg, sonarr, args, Schedule(cfg.schedule_file), 30)  # no exception

    assert clock.now - 1000.0 == 30
    assert sonarr.asked == [1]
    assert any("requested run of Show 1 failed" in r.getMessage() and r.exc_info
               and r.exc_info[0] is TypeError for r in caplog.records)
    # claimed, so the next poll doesn't run it again
    assert runrequest.pending(cfg.request_file) == []


# ── a shape that raises, read by the real parser ─────────────────────────────


# the real PyYAML, past conftest's stub, or None where it isn't installed
_PYYAML = real_pyyaml()


@pytest.mark.skipif(_PYYAML is None, reason="PyYAML isn't installed")
def test_a_pattern_that_wont_compile_in_a_real_config_doesnt_starve_the_series_behind_it(
        tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod, "yaml", _PYYAML)
    path = Path(tmp_path) / "config.yml"
    path.write_text(
        "sonarr:\n"
        "  url: http://sonarr.invalid\n"
        f"staging_dir: {(tmp_path / 'staging').as_posix()}\n"
        "\n"
        "series:\n"
        "  - tvdb_id: 1\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@first\n"
        "  - tvdb_id: 2\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@second\n"
        "        title_regex: '(['\n"
        "  - tvdb_id: 3\n"
        "    sources:\n"
        "      - type: youtube\n"
        "        url: https://www.youtube.com/@third\n",
        encoding="utf-8")
    cfg = Config.load(path)
    # the premise: it is text, so Config.load takes it, and only compiling it
    # (YoutubeSource's constructor) finds it isn't a pattern
    assert cfg.series[1].sources[0].options["title_regex"] == "(["

    listed: list[str] = []

    def flat(url, limit=None, extra=None, **_):
        listed.append(url)
        return [{"id": "abc", "title": "Something Else Entirely", "duration": 1800}]

    monkeypatch.setattr(youtube, "flat_entries", flat)

    class Sonarr(_Sonarr):
        def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
            self.asked.append(series_id)
            return [Episode(id=series_id * 10, series_id=series_id, season=1, number=1, title="Pilot",
                            air_date=None, monitored=True, has_file=False)]

        def episodes(self, series_id):
            return []

    runner = Runner(cfg, Sonarr([1, 2, 3]), dry_run=True, verify_parse=False)

    with pytest.raises(re.error):
        runner.run()

    # the second raised building its source, before it listed anything; the
    # third was listed and matched against after it, which is the point
    assert [u.split("@")[1].split("/")[0] for u in listed] == ["first", "third"]
    for tvdb in (1, 3):
        state = runner.status.get(tvdb)
        assert [(r["status"], r["detail"]) for r in state["results"]] == [("no-match", "no source has it")]
    failed = runner.status.get(2)
    assert failed["results"] == []
    # re.error's own name is PatternError from Python 3.13, so the message is
    # what is checked
    assert failed["skip_reason"].startswith("failed: ")
    assert "unterminated character set" in failed["skip_reason"]
