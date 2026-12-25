"""cmd_run: the daemon loop, and the two flags whose whole job is to get out of
the way of what config.yml already said. And, at the end, where the download
queue's pump fits into that loop.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import types

import pytest

from reefarr import __main__ as cli
from reefarr import runrequest
from reefarr import schedule as schedule_module
from reefarr.config import Config
from reefarr.runner import Runner
from reefarr.schedule import Schedule
from reefarr.sonarr import Sonarr


# ── Defect 1: --dry-run / --no-parse-check wiring ─────────────────────────────
#
# Two angles on the same bug: the CLI has to hand Runner a real None when the
# flag is absent (argparse's job), and Runner's None-sentinel has to actually
# fall through to the config value once it gets one (runner.py's job, verified
# here against the real class without touching it).


def _real_cfg(tmp_path, **overrides):
    kwargs = dict(
        sonarr_url="http://sonarr.invalid",
        sonarr_api_key="key",
        staging_dir=tmp_path / "staging",
        sonarr_staging_dir="/downloads/reefarr",
        series=[],
        probe_cache=tmp_path / "probe-cache.json",  # never the real /config default in a test
    )
    kwargs.update(overrides)
    return Config(**kwargs)


def test_runner_sentinel_honours_config_dry_run_when_cli_flag_is_none(tmp_path):
    cfg = _real_cfg(tmp_path, dry_run=True)
    runner = Runner(cfg, Sonarr("http://sonarr.invalid", "key"), dry_run=None, verify_parse=True)
    assert runner.dry_run is True


def test_runner_sentinel_cli_flag_overrides_config_dry_run(tmp_path):
    cfg = _real_cfg(tmp_path, dry_run=False)
    runner = Runner(cfg, Sonarr("http://sonarr.invalid", "key"), dry_run=True, verify_parse=True)
    assert runner.dry_run is True


class _RecordingRunner:
    """Stands in for Runner so a test can see what cmd_run actually handed it,
    without dragging in Sonarr, sources, or the probe cache."""

    instances: list = []

    def __init__(self, cfg, sonarr, dry_run=None, verify_parse=True):
        type(self).instances.append({"dry_run": dry_run, "verify_parse": verify_parse})

    def run(self, only_tvdb=None, pending=None):
        return []


def _patch_run_deps(monkeypatch, runner_cls, tmp_path):
    fake_cfg = types.SimpleNamespace(
        dns_fallback=[], sonarr_url="http://sonarr.invalid", sonarr_api_key="key", max_per_run=5,
        # never the real /config defaults — a test must not write there
        schedule_file=tmp_path / "schedule.json",
        request_file=tmp_path / "requests.json",
        # a pasted URL waiting to be fetched, and the last few results —
        # claimed in the same wait as request_file above. See manualgrab.py.
        manual_file=tmp_path / "manual.json",
        # the loop fills this for Manage shows' Cutoff Unmet column at the end
        # of every cycle — see cutoffcache.py
        cutoff_cache=tmp_path / "cutoff.json",
        # the weekly catalogue scan rides this same loop; off, because these
        # tests are about the loop's arithmetic and not about the scan
        manage=types.SimpleNamespace(enabled=False, interval_days=7,
                                     state_file=tmp_path / "manage.json"),
    )
    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=lambda path: fake_cfg))
    monkeypatch.setattr(cli, "Sonarr", lambda *a, **kw: object())
    monkeypatch.setattr(cli, "Runner", runner_cls)
    return fake_cfg


def test_dry_run_flag_defaults_to_none_when_omitted(monkeypatch, tmp_path):
    _RecordingRunner.instances = []
    _patch_run_deps(monkeypatch, _RecordingRunner, tmp_path)

    cli.main(["run"])

    assert _RecordingRunner.instances[-1]["dry_run"] is None


def test_dry_run_flag_forces_true_when_passed(monkeypatch, tmp_path):
    _RecordingRunner.instances = []
    _patch_run_deps(monkeypatch, _RecordingRunner, tmp_path)

    cli.main(["run", "--dry-run"])

    assert _RecordingRunner.instances[-1]["dry_run"] is True


def test_no_parse_check_flag_disables_verify_parse(monkeypatch, tmp_path):
    _RecordingRunner.instances = []
    _patch_run_deps(monkeypatch, _RecordingRunner, tmp_path)

    cli.main(["run", "--no-parse-check"])

    assert _RecordingRunner.instances[-1]["verify_parse"] is False


# ── Defect 2: the --interval loop must survive a raise and still sleep ───────


class _StopLoop(Exception):
    """Our own way of ending an intentionally-infinite while True in a test."""


class _FlakyRunner:
    """Blows up on its first run, then behaves — like Sonarr coming back up
    after a restart."""

    calls: list = []

    def __init__(self, cfg, sonarr, dry_run=None, verify_parse=True):
        pass

    def run(self, only_tvdb=None, pending=None):
        type(self).calls.append(1)
        if len(type(self).calls) == 1:
            raise RuntimeError("sonarr is down")
        return []


class _BoomRunner:
    """Always blows up — for proving a one-shot run doesn't catch anything."""

    def __init__(self, cfg, sonarr, dry_run=None, verify_parse=True):
        pass

    def run(self, only_tvdb=None, pending=None):
        raise RuntimeError("boom")


def _capture_waits(monkeypatch, stop_after: int) -> list:
    """Stand in for the wait between cycles and record how long each one was
    asked for. The wait itself polls for "run now" requests in short chunks
    (see cli._wait, tested separately below) — the arithmetic these tests care
    about is the number it's handed, not how it spends it."""
    waits = []

    def fake_wait(cfg, sonarr, args, schedule, seconds):
        waits.append(seconds)
        if len(waits) >= stop_after:
            raise _StopLoop

    monkeypatch.setattr(cli, "_wait", fake_wait)
    return waits


def test_interval_mode_survives_a_raise_and_backs_off_before_sleeping(monkeypatch, tmp_path):
    _FlakyRunner.calls = []
    _patch_run_deps(monkeypatch, _FlakyRunner, tmp_path)
    waits = _capture_waits(monkeypatch, stop_after=2)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    # first run raised, second run (this same process, no restart) succeeded —
    # the exception did not kill the loop or skip the sleep in between
    assert len(_FlakyRunner.calls) == 2
    # backed off to 2x after the failure, then straight back to normal once clean
    assert waits == [120, 60]


def test_interval_mode_backoff_is_capped(monkeypatch, tmp_path):
    class _AlwaysFailingRunner:
        def __init__(self, cfg, sonarr, dry_run=None, verify_parse=True):
            pass

        def run(self, only_tvdb=None, pending=None):
            raise RuntimeError("still down")

    _patch_run_deps(monkeypatch, _AlwaysFailingRunner, tmp_path)
    waits = _capture_waits(monkeypatch, stop_after=5)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "10", "--no-refresh-ytdlp"])

    # 10, 20, 40, 80 would be the uncapped doubling — the 5th failure must not
    # keep growing past the multiplier cap
    assert waits == [20, 40, 80, 80, 80]


def test_one_shot_run_still_propagates_and_exits_nonzero(monkeypatch, tmp_path):
    _patch_run_deps(monkeypatch, _BoomRunner, tmp_path)

    with pytest.raises(RuntimeError):
        cli.main(["run"])


# ── the wait between cycles: "run now", and the clock it must not move ───────


class _Clock:
    """Stands in for time.monotonic/time.sleep, so a wait that would take an
    hour takes none and a test can say exactly how long it thought it took."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps: list = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    c = _Clock()
    monkeypatch.setattr(cli.time, "monotonic", c.monotonic)
    monkeypatch.setattr(cli.time, "sleep", c.sleep)
    return c


class _TvdbRunner:
    """Records which series each run was narrowed to, and can be told to take
    time doing it."""

    ran: list = []
    clock = None
    takes = 0.0

    def __init__(self, cfg, sonarr, dry_run=None, verify_parse=True):
        pass

    def run(self, only_tvdb=None, pending=None):
        type(self).ran.append(only_tvdb)
        if type(self).clock is not None:
            type(self).clock.now += type(self).takes
        return []


def _wait_deps(monkeypatch, tmp_path, runner_cls=None, takes=0.0, clock=None):
    if runner_cls is not None:
        monkeypatch.setattr(cli, "Runner", runner_cls)
    _TvdbRunner.ran, _TvdbRunner.clock, _TvdbRunner.takes = [], clock, takes
    cfg = types.SimpleNamespace(
        request_file=tmp_path / "requests.json",
        manual_file=tmp_path / "manual.json",
        schedule_file=tmp_path / "schedule.json",
    )
    # config/limit are what _reload needs: the loop re-reads config.yml each
    # cycle now, because the web container is editing it while this runs
    args = types.SimpleNamespace(dry_run=None, no_parse_check=False,
                                 config=tmp_path / "config.yml", limit=None)
    return cfg, args, Schedule(cfg.schedule_file)


def test_the_wait_polls_in_short_chunks_rather_than_one_long_sleep(clock, monkeypatch, tmp_path):
    """A single hour-long sleep would mean an hour-long "Run now" button."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path)
    started = clock.now

    cli._wait(cfg, object(), args, schedule, 60)

    assert clock.now - started == 60  # still waits exactly as long as it was asked to
    assert max(clock.sleeps) <= cli._REQUEST_POLL_SECONDS


def test_the_wait_runs_what_the_web_ui_asked_for(clock, monkeypatch, tmp_path):
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _TvdbRunner)
    runrequest.request(cfg.request_file, 256949, "Planet America")

    cli._wait(cfg, object(), args, schedule, 30)

    assert _TvdbRunner.ran == [256949]  # that series only, not the whole config
    # claimed, so the next poll two seconds later doesn't run it all over again
    assert runrequest.pending(cfg.request_file) == []


def test_a_requested_run_eats_into_the_wait_rather_than_extending_it(clock, monkeypatch, tmp_path):
    """Pressing the button must not quietly reschedule the daemon."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _TvdbRunner, takes=20.0, clock=clock)
    runrequest.request(cfg.request_file, 1, "Something")
    started = clock.now

    cli._wait(cfg, object(), args, schedule, 60)

    assert _TvdbRunner.ran == [1]
    assert clock.now - started == 60  # the 20s run came out of the 60, not on top of it


def test_a_requested_run_that_blows_up_does_not_end_the_wait(clock, monkeypatch, tmp_path):
    class _BoomOnRequest:
        def __init__(self, *a, **kw):
            pass

        def run(self, only_tvdb=None, pending=None):
            raise RuntimeError("that series is cursed")

    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _BoomOnRequest)
    runrequest.request(cfg.request_file, 1, "Cursed Show")
    started = clock.now

    cli._wait(cfg, object(), args, schedule, 30)  # no exception

    assert clock.now - started == 30
    # and it isn't left in the queue to fail again on every poll for half an hour
    assert runrequest.pending(cfg.request_file) == []


def test_a_request_the_wait_cant_clear_isnt_run_at_every_poll(clock, monkeypatch, tmp_path):
    """/config full or read-only: take() handed the request over without
    clearing it, so every five-second poll ran the series again, and every
    run sent its stuck message again, with no way to record it had."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _TvdbRunner)
    runrequest.request(cfg.request_file, 1, "Something")

    def full(src, dst):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "replace", full)

    cli._wait(cfg, object(), args, schedule, 60)

    assert _TvdbRunner.ran == []
    assert [r["tvdb_id"] for r in runrequest.pending(cfg.request_file)] == [1]


# ── every cycle on the newest read of config.yml ────────────────────────────
#
# The web container writes config.yml while the loop runs, and everything it
# offers — a series added, notify switched on, manage.read_seasons,
# manage.auto_source — is promised from the next cycle. _patch_run_deps hands
# back one config from every load, so a loop that read the file once before
# it started passed everything above.


def _fresh_reads(monkeypatch, tmp_path, manage_enabled=False) -> list:
    """A Config.load that hands back a new config on every call, numbered by
    which read it was: main()'s own is 1."""
    reads = []

    def load(path):
        reads.append(types.SimpleNamespace(
            read=len(reads) + 1, dns_fallback=[], sonarr_url="http://sonarr.invalid", sonarr_api_key="key",
            max_per_run=5, schedule_file=tmp_path / "schedule.json",
            request_file=tmp_path / "requests.json",
            manual_file=tmp_path / "manual.json",
            cutoff_cache=tmp_path / "cutoff.json",
            manage=types.SimpleNamespace(enabled=manage_enabled, interval_days=7,
                                         state_file=tmp_path / "manage.json")))
        return reads[-1]

    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=load))
    monkeypatch.setattr(cli, "Sonarr", lambda *a, **kw: object())
    return reads


class _SeeingRunner:
    """Records which read of config.yml each cycle's Runner was built from."""

    saw: list = []

    def __init__(self, cfg, sonarr, dry_run=None, verify_parse=True):
        type(self).saw.append(cfg.read)

    def run(self, only_tvdb=None, pending=None):
        return []


def test_every_cycle_runs_on_the_newest_read_of_config_yml(monkeypatch, tmp_path):
    _fresh_reads(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "Runner", _SeeingRunner)
    _SeeingRunner.saw = []
    waited_on = []

    def wait(cfg, sonarr, args, schedule, seconds):
        waited_on.append(cfg.read)
        if len(waited_on) == 3:
            raise _StopLoop

    monkeypatch.setattr(cli, "_wait", wait)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert _SeeingRunner.saw == [2, 3, 4]
    assert waited_on == [2, 3, 4], "and the wait's Run now answered on that read too"


def test_the_weekly_scan_and_auto_source_get_that_cycles_read(monkeypatch, tmp_path):
    """auto_source is the one thing that writes config.yml with nobody
    watching, and whether it may is manage.auto_source in that same file."""
    _fresh_reads(monkeypatch, tmp_path, manage_enabled=True)
    monkeypatch.setattr(cli, "Runner", _SeeingRunner)
    monkeypatch.setattr(cli.manage_module, "read_state", lambda path: {})
    monkeypatch.setattr(cli.manage_module, "due", lambda state, days, attempted=None: True)
    monkeypatch.setattr(cli.manage_module, "attempting", lambda path, state: "now")
    scanned, sourced = [], []
    monkeypatch.setattr(cli.manage_module, "scan",
                        lambda cfg, sonarr: scanned.append(cfg.read) or {"from": cfg.read})
    monkeypatch.setattr(cli.manage_module, "auto_source",
                        lambda cfg, sonarr, report, config_path:
                        sourced.append((cfg.read, report["from"], config_path)) or [])
    _capture_waits(monkeypatch, stop_after=2)
    config = str(tmp_path / "config.yml")

    with pytest.raises(_StopLoop):
        cli.main(["-c", config, "run", "--interval", "60", "--no-refresh-ytdlp"])

    assert scanned == [2, 3]
    assert sourced == [(2, 2, config), (3, 3, config)]


# ── a config.yml still saying recon:, at both ends of the process's life ────
#
# Both halves go through the real Config.load with PyYAML stubbed, because
# "the refusal is a SystemExit" is the entire mechanism: raised as anything
# else it would be fatal in the loop too, and nothing else would notice.


def _still_says_recon(monkeypatch, tmp_path):
    import reefarr.config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load",
                        lambda *a, **k: {"recon": {"platforms": ["iview", "curiositystream"]}})
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return path


def test_a_config_still_saying_recon_stops_a_start_up(monkeypatch, tmp_path, capsys):
    """Nothing is running yet, so stopping is right: a config whose scan
    settings are about to be ignored should not reach a first scan."""
    path = _still_says_recon(monkeypatch, tmp_path)

    with pytest.raises(SystemExit) as raised:
        cli.main(["-c", str(path), "check"])

    assert "recon:" in str(raised.value) and "manage:" in str(raised.value)


def test_a_config_still_saying_recon_does_not_kill_a_running_loop(monkeypatch, tmp_path,
                                                                  caplog):
    """...and fifteen cycles in, the same file stops nothing. The web container
    writes config.yml while this loop runs, so the rename can land under a
    daemon that was working perfectly; it keeps the last good config, says so
    every cycle, and goes on fetching until somebody fixes the file.

    Same object back, not an equal one: the Sonarr client in hand is kept too,
    because there is nothing new to build one from.
    """
    import logging

    path = _still_says_recon(monkeypatch, tmp_path)
    args = types.SimpleNamespace(config=str(path), limit=None)
    cfg, sonarr = object(), object()

    with caplog.at_level(logging.ERROR):
        fresh_cfg, fresh_sonarr = cli._reload(args, cfg, sonarr)

    assert fresh_cfg is cfg and fresh_sonarr is sonarr
    assert "carrying on with the last good one" in caplog.text
    assert "recon:" in caplog.text, "and the log says which file edit is owed"


# ── the weekly scan, when it keeps failing ──────────────────────────────────


def _failing_scans(monkeypatch, tmp_path):
    cfg = _patch_run_deps(monkeypatch, _RecordingRunner, tmp_path)
    cfg.manage.enabled = True
    scans = []

    def scan(cfg, sonarr):
        scans.append(1)
        raise AttributeError("'str' object has no attribute 'get'")

    monkeypatch.setattr(cli.manage_module, "scan", scan)
    return scans


def test_a_scan_that_fails_every_time_is_not_tried_every_cycle(monkeypatch, tmp_path):
    """A deterministic failure left last_scan where it was, so every cycle found
    the scan due and walked the whole catalogue again before falling over."""
    scans = _failing_scans(monkeypatch, tmp_path)
    _capture_waits(monkeypatch, stop_after=3)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "3600", "--no-refresh-ytdlp"])

    assert scans == [1]


def test_nor_after_a_restart(monkeypatch, tmp_path):
    scans = _failing_scans(monkeypatch, tmp_path)
    for _ in range(2):
        _capture_waits(monkeypatch, stop_after=1)
        with pytest.raises(_StopLoop):
            cli.main(["run", "--interval", "3600", "--no-refresh-ytdlp"])

    assert scans == [1]


def test_nor_with_a_state_file_that_cannot_be_written(monkeypatch, tmp_path):
    """Where the attempt can't be written down either, the loop remembers it."""
    scans = _failing_scans(monkeypatch, tmp_path)
    monkeypatch.setattr(cli.manage_module, "write_state", lambda path, state: None)
    _capture_waits(monkeypatch, stop_after=3)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "3600", "--no-refresh-ytdlp"])

    assert scans == [1]


def test_a_state_file_nested_too_deep_to_read_is_scanned_over(monkeypatch, tmp_path, caplog):
    """json.loads raises RecursionError on "[[[[...", which is neither of the
    two errors read_state caught. It's the first line of the loop's scan
    block, so attempting() and scan() never ran, nothing replaced the file,
    and every cycle logged the same traceback for good."""
    cfg = _patch_run_deps(monkeypatch, _RecordingRunner, tmp_path)
    cfg.manage.enabled = True
    cfg.manage.state_file.write_text("[" * 100_000, encoding="utf-8")
    scans = []
    monkeypatch.setattr(cli.manage_module, "scan", lambda cfg, sonarr: scans.append(1) or {})
    monkeypatch.setattr(cli.manage_module, "auto_source", lambda *a, **kw: [])
    _capture_waits(monkeypatch, stop_after=1)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "3600", "--no-refresh-ytdlp"])

    assert scans == [1]
    assert "the catalogue scan failed" not in caplog.text
    # written down as tried, over the file nothing could read
    assert "last_attempt" in cli.manage_module.read_state(cfg.manage.state_file)


# ── the schedule the web UI reads ───────────────────────────────────────────


def test_the_daemon_records_when_the_next_run_is_due(monkeypatch, tmp_path):
    _RecordingRunner.instances = []
    cfg = _patch_run_deps(monkeypatch, _RecordingRunner, tmp_path)
    _capture_waits(monkeypatch, stop_after=1)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "3600", "--no-refresh-ytdlp"])

    snapshot = schedule_module.read(cfg.schedule_file)
    assert snapshot["state"] == "sleeping"
    assert snapshot["interval"] == 3600
    gap = dt.datetime.fromisoformat(snapshot["next_run"]) - dt.datetime.fromisoformat(snapshot["last_run"])
    assert gap == dt.timedelta(seconds=3600)


def test_a_one_shot_run_records_itself_without_erasing_the_daemons_next_run(monkeypatch, tmp_path):
    """`reefarr run` typed by hand knows nothing about the container's
    --interval, so it must not claim there's no next run."""
    _RecordingRunner.instances = []
    cfg = _patch_run_deps(monkeypatch, _RecordingRunner, tmp_path)
    Schedule(cfg.schedule_file, interval=3600).sleeping(3600)
    before = schedule_module.read(cfg.schedule_file)["next_run"]

    cli.main(["run"])

    after = schedule_module.read(cfg.schedule_file)
    assert after["next_run"] == before
    assert after["last_run"] is not None


# ── the loop re-reads config.yml, because the web UI writes it ───────────
#
# This is the bug that made "Run now" look broken. Two series were added
# through the web UI, "Run now" was pressed on both, and the loop answered
# "run requested for tvdb 415611, which is not in config.yml" — because its
# Config had been read once at process start, six minutes before either of
# them existed. The button worked perfectly; the loop was reading a stale
# world, and every run it did on request found nothing to do.


class _StubSonarr:
    def __init__(self, url, api_key):
        self.url = url
        self.api_key = api_key


def _reload_args(tmp_path, limit=None):
    return types.SimpleNamespace(config=tmp_path / "config.yml", limit=limit,
                                 dry_run=None, no_parse_check=False)


def test_reload_picks_up_a_series_added_since_the_loop_started(tmp_path, monkeypatch):
    stale = types.SimpleNamespace(dns_fallback=[], sonarr_url="http://old", sonarr_api_key="k", series=[])
    fresh = types.SimpleNamespace(dns_fallback=[], sonarr_url="http://new", sonarr_api_key="k",
                                  series=["one"], max_per_run=5)
    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=lambda path: fresh))
    monkeypatch.setattr(cli, "Sonarr", _StubSonarr)

    cfg, _sonarr = cli._reload(_reload_args(tmp_path), stale, object())

    assert cfg is fresh


def test_reload_reapplies_the_command_line_limit(tmp_path, monkeypatch):
    """--limit overrides config.yml, and would otherwise be thrown away by the
    first re-read."""
    fresh = types.SimpleNamespace(dns_fallback=[], sonarr_url="http://new", sonarr_api_key="k",
                                  series=[], max_per_run=5)
    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=lambda path: fresh))
    monkeypatch.setattr(cli, "Sonarr", _StubSonarr)

    cfg, _sonarr = cli._reload(_reload_args(tmp_path, limit=2), object(), object())

    assert cfg.max_per_run == 2


@pytest.mark.parametrize("boom", [
    SystemExit("no sonarr api key"),
    ValueError("could not parse"),
    OSError("gone"),
])
def test_a_broken_config_keeps_the_last_good_one_rather_than_killing_the_loop(
    tmp_path, monkeypatch, boom
):
    """On first load a SystemExit is right — nothing is running yet and a typo
    should stop the process before it does anything. Fifteen cycles in, the same
    typo killing a daemon that was working perfectly is not an improvement."""
    def explode(path):
        raise boom

    good = types.SimpleNamespace(dns_fallback=[], sonarr_url="http://old", sonarr_api_key="k", series=["one"])
    sonarr = object()
    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=explode))
    monkeypatch.setattr(cli, "Sonarr", _StubSonarr)

    cfg, kept = cli._reload(_reload_args(tmp_path), good, sonarr)

    assert cfg is good
    assert kept is sonarr, "the working Sonarr client is kept, not rebuilt from a config we lack"


def test_a_requested_run_re_reads_before_running(clock, monkeypatch, tmp_path):
    """Adding a series and then pressing Run now is the normal way this gets
    used, and those two things happen a minute apart inside one wait — so a
    re-read once per cycle would still have been too coarse."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _TvdbRunner)
    runrequest.request(cfg.request_file, 415611, "Space Kids")

    reloaded = []
    monkeypatch.setattr(cli, "_reload",
                        lambda a, c, s: (reloaded.append(1), (c, s))[1])

    cli._wait(cfg, object(), args, schedule, 30)

    assert reloaded, "ran a requested series against a config it never re-read"
    assert _TvdbRunner.ran == [415611]


def test_a_requested_run_of_something_unconfigured_says_so(tmp_path, caplog):
    """An empty result list reads downstream as "nothing missing. suspicious,
    but fine." — which is what the loop actually printed while the real problem
    was that it had never heard of the series."""
    import logging

    from reefarr.runner import Runner

    cfg = types.SimpleNamespace(
        series=[], max_per_run=5, dry_run=False,
        probe_cache=tmp_path / "p.json", catalogue_cache=tmp_path / "c.json",
        status_cache=tmp_path / "s.json", progress_file=tmp_path / "g.json",
        providers={},
    )
    runner = Runner(cfg, sonarr=None, dry_run=True, verify_parse=False)

    with caplog.at_level(logging.WARNING):
        assert runner.run(only_tvdb=415611) == []

    assert any("no config.yml entry" in r.message for r in caplog.records)


# ── cmd_scan: a scan that could not happen must not print as one ─────────────


def _scan_args(tmp_path, **kw):
    return types.SimpleNamespace(config=str(tmp_path / "config.yml"), platforms=None,
                                 all=False, resolve_all=False, **kw)


def test_a_scan_sonarr_refused_does_not_reprint_last_weeks_report(tmp_path, monkeypatch,
                                                                  capsys):
    """manage.scan hands back the stored report untouched when it can't ask
    Sonarr what it has, which printed as an ordinary scan — same counts, same
    arrivals, same "nothing new since the last scan" — of a library nobody
    looked at. Only the timestamp gives it away."""
    import json

    state = tmp_path / "manage.json"
    stored = {"last_scan": "2026-09-01T00:00:00+00:00", "counts": {"iview": 1599},
              "absent": [], "arrivals": [], "sonarr_series": 430}
    state.write_text(json.dumps(stored), encoding="utf-8")
    cfg = types.SimpleNamespace(manage=types.SimpleNamespace(state_file=state))

    monkeypatch.setattr(cli.manage_module, "scan", lambda *a, **k: stored)

    rc = cli.cmd_scan(cfg, sonarr=None, args=_scan_args(tmp_path))
    out = capsys.readouterr().out

    assert rc == 1
    assert "nothing was scanned" in out
    assert "1599" not in out, "last week's catalogue count is not this scan's"
    assert "2026-09-01" in out, "and it says which report it is declining to show"


# ── `scan`, and `recon` as the name it used to have ─────────────────────────


def _dispatched(monkeypatch, argv):
    """The args namespace main() handed the scan, for one spelling of it.

    Nothing short of main() will do: the parser is built inside it, so the
    alias and the flags can only be asked about through the dispatch they
    actually feed.
    """
    seen = []
    fake_cfg = types.SimpleNamespace(dns_fallback=[], sonarr_url="http://sonarr.invalid", sonarr_api_key="key")
    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=lambda path: fake_cfg))
    monkeypatch.setattr(cli, "Sonarr", lambda *a, **kw: object())
    monkeypatch.setattr(cli, "cmd_scan", lambda cfg, sonarr, args: seen.append(args) or 0)

    assert cli.main(["-c", "config.yml", *argv]) == 0
    return seen[-1]


def test_recon_still_runs_the_scan_under_its_new_name(monkeypatch):
    """`recon` was this command's name for its whole life, so it is still
    accepted and any habit or script on the box keeps working.

    It is the same parser object under a second name rather than a second
    parser, so the three flags cannot drift apart from `scan`'s — which is what
    a second add_parser would have left open. Both spellings reaching cmd_scan
    is what the recorder landing at all proves; the flags are compared because
    that is the half a duplicate parser would get wrong.
    """
    aliased = _dispatched(monkeypatch, ["recon", "--all", "--platform", "iview"])
    named = _dispatched(monkeypatch, ["scan", "--all", "--platform", "iview"])

    assert (aliased.all, aliased.platforms, aliased.resolve_all) == (True, ["iview"], False)
    assert (aliased.all, aliased.platforms, aliased.resolve_all) == \
           (named.all, named.platforms, named.resolve_all)
    # the one thing that does differ, and nothing reads it
    assert (aliased.cmd, named.cmd) == ("recon", "scan")


def test_the_old_name_is_accepted_and_not_advertised(capsys):
    """Unlisted is the other half of keeping it. `aliases=["recon"]` renders as
    "scan (recon)", which reads as a name still on offer rather than one being
    retired, and the {check,discover,...} choices string prints it in the usage
    line as well — hence `command` as the metavar. This is what would catch a
    later switch back to either.
    """
    with pytest.raises(SystemExit) as raised:
        cli.main(["--help"])
    text = capsys.readouterr().out

    assert raised.value.code == 0
    assert "scan" in text
    assert "recon" not in text
    assert "command ..." in text


# ── check, with Sonarr down ─────────────────────────────────────────────────


def test_check_with_sonarr_down_still_reports_the_rest(tmp_path, capsys):
    """check is the first thing anybody runs, and Sonarr not answering is one
    of the things it exists to find. It used to raise on the first request,
    before the staging and notify lines, so the answer to "is anything else
    wrong" was a traceback."""
    class _Down:
        def quality_profiles(self):
            raise ConnectionError("[Errno 111] Connection refused")

        def series_by_tvdb(self, tvdb_id):
            raise AssertionError("nothing else is asked of a Sonarr that didn't answer")

    cfg = _real_cfg(tmp_path, series=[types.SimpleNamespace(tvdb_id=1)])

    assert cli.cmd_check(cfg, _Down(), None) == 1

    out = capsys.readouterr().out
    assert ("sonarr    : http://sonarr.invalid — Sonarr didn't answer (ConnectionError). "
            "Check that Sonarr is running") in out
    assert "staging   :" in out
    assert "notify    :" in out
    assert "series    : 1 configured, not checked against Sonarr" in out


# ...and how it failed, what to check, and never sonarr.url's login. It said
# "answered HTTP N" or "didn't answer" and stopped, called a proxy's login page
# answering 200 "didn't answer", and printed sonarr.url whole, user:password for
# a proxy in front of Sonarr included. check's output is what gets pasted into
# an issue.

_PROXIED = "http://admin:hunter2@proxy.lan/sonarr"


class _Refused(Exception):
    """requests' HTTPError, near enough: its text quotes the URL it asked, and
    response.url keeps the login in it."""

    def __init__(self, status):
        super().__init__(f"{status} Server Error: Nope for url: {_PROXIED}/api/v3/qualityprofile")
        self.response = types.SimpleNamespace(status_code=status)


@pytest.mark.parametrize("exc, said, check", [
    (_Refused(503), "Sonarr answered HTTP 503.", "Check Sonarr's own log"),
    (_Refused(401), "Sonarr answered HTTP 401.",
     "Check that SONARR_API_KEY in the .env is its API key"),
    # a proxy's login page answering 200. requests raises this with no status
    # on it, and it isn't "didn't answer", because something did
    (json.JSONDecodeError("Expecting value", "<html>hunter2</html>", 0),
     "Something answered at sonarr.url, and it wasn't Sonarr's API.",
     "not a proxy's login page"),
    (ConnectionError(f"Max retries exceeded with url: {_PROXIED}/api/v3/qualityprofile"),
     "Sonarr didn't answer (ConnectionError).", "Check that Sonarr is running"),
], ids=["503", "401", "not-sonarr", "no-answer"])
def test_check_says_how_sonarr_failed_and_what_to_check_and_never_the_login(
        tmp_path, capsys, exc, said, check):
    class _Failing:
        def quality_profiles(self):
            raise exc

    assert cli.cmd_check(_real_cfg(tmp_path, sonarr_url=_PROXIED), _Failing(), None) == 1

    out = capsys.readouterr().out
    line = next(line for line in out.splitlines() if line.startswith("sonarr    :"))
    assert line.startswith(f"sonarr    : http://proxy.lan/sonarr (with a login) — {said} ")
    assert check in line and line.endswith(", then try again.")
    assert "hunter2" not in out and "admin" not in out
    assert "Server Error" not in out and "Max retries" not in out


@pytest.mark.parametrize("url, shown", [
    (_PROXIED, "http://proxy.lan/sonarr (with a login)"),
    ("http://admin:hunter2@proxy.lan:8989", "http://proxy.lan:8989 (with a login)"),
    # an @ in the password, typed as it is: the host is after the last one
    ("http://admin:hun@ter2@proxy.lan", "http://proxy.lan (with a login)"),
    # a / in the password, typed as it is, which ends the host early. There's
    # no telling the login from the address, so neither is printed
    ("http://admin:hun/ter2@proxy.lan", "sonarr.url, not shown (it has an @ that isn't a login's)"),
    ("http://admin:hunter2@[proxy.lan", "sonarr.url, not shown (it has an @ that isn't a login's)"),
    ("http://sonarr:8989", "http://sonarr:8989"),
])
def test_check_never_prints_the_login_when_sonarr_answers_either(tmp_path, capsys, url, shown):
    sonarr = types.SimpleNamespace(quality_profiles=lambda: [{"id": 1}])

    assert cli.cmd_check(_real_cfg(tmp_path, sonarr_url=url), sonarr, None) == 0

    out = capsys.readouterr().out
    assert f"sonarr    : {shown} — ok, 1 quality profile(s)" in out.splitlines()
    assert "hunter2" not in out and "ter2" not in out and "admin" not in out


@pytest.mark.parametrize("failing", ["series_by_tvdb", "wanted"])
def test_check_says_how_sonarr_failed_past_the_first_request_and_never_the_login(
        tmp_path, capsys, failing):
    """Sonarr answering /qualityprofile is no promise about /series or /wanted:
    a proxy that lets one path through, or a Sonarr whose database is locked.
    Only the first request was guarded, so the rest raised out of main() as a
    traceback of requests' message, which quotes the URL it asked, login and
    all. check's output is what gets pasted into an issue."""
    class _FailsLater:
        def quality_profiles(self):
            return [{"id": 1}]

        def series_by_tvdb(self, tvdb_id):
            if failing == "series_by_tvdb":
                raise _Refused(500)
            return {"id": 7, "title": "Planet America"}

        def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
            raise _Refused(500)

    series = [types.SimpleNamespace(tvdb_id=n, seasons=None, seasons_from=None,
                                    ignore_air_date=False, sources=[])
              for n in (1, 2, 3)]
    cfg = _real_cfg(tmp_path, sonarr_url=_PROXIED, series=series)

    assert cli.cmd_check(cfg, _FailsLater(), None) == 1

    out = capsys.readouterr().out
    assert ("  tvdb 1, and the 2 after it: not checked — Sonarr answered HTTP 500. "
            "Check Sonarr's own log") in out
    assert "hunter2" not in out and "admin" not in out and "Server Error" not in out


# ── cmd_scan, with Sonarr failing after the scan ──────────────────────────


def test_scan_says_how_sonarr_failed_after_the_scan_and_never_requests_message(
        tmp_path, monkeypatch, capsys):
    """The scan got its answer, and the library asked for after it didn't. That
    printed requests' own message, which quotes the URL it asked, login and all."""
    cfg = types.SimpleNamespace(
        manage=types.SimpleNamespace(state_file=tmp_path / "manage.json", auto_source=False),
        series=[])
    monkeypatch.setattr(cli.manage_module, "scan", lambda *a, **k: {
        "last_scan": "2026-09-22T00:00:00+00:00", "counts": {"iview": 1},
        "absent": [], "arrivals": [], "candidates": []})

    class _Failing:
        def all_series(self):
            raise _Refused(503)

    assert cli.cmd_scan(cfg, _Failing(), _scan_args(tmp_path)) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert ("couldn't ask Sonarr what it has, so this scan can't say where to fetch any of "
            "it from. Sonarr answered HTTP 503. Check Sonarr's own log") in out
    assert "hunter2" not in out and "Server Error" not in out


# ── cmd_web, over a config.yml it can't use ─────────────────────────────────


class _App:
    """Stands in for the Flask app: records that it was started, and returns."""

    started: list = []

    def run(self, host, port, debug):
        type(self).started.append((host, port, debug))


@pytest.mark.parametrize("problem", ["missing", "not-yaml", "refused"])
def test_the_web_ui_starts_over_a_config_it_cant_use_so_it_can_say_why(
        tmp_path, monkeypatch, capsys, problem):
    """main() loaded config.yml for every command, `web` included, and the web
    UI never uses that load: it reads the file on every request, and says on
    the page what's wrong with it (web._read_config). Loaded in main(), a
    config.yml it couldn't use stopped the process before it served anything.
    Its container restarts forever, the browser gets connection refused, and
    the page that says what to fix only ever showed for a web process already
    running when the file broke — never after a reboot or an up -d --build."""
    import reefarr.config as config_mod
    import reefarr.web as web_module

    path = tmp_path / "config.yml"
    if problem != "missing":
        path.write_text("safe_load is stubbed", encoding="utf-8")
    if problem == "not-yaml":
        def safe_load(*a, **k):
            # halfway through a hand edit: Config.load raises NotYaml
            raise config_mod.yaml.YAMLError()
    else:
        def safe_load(*a, **k):
            return {"manage": False}  # an older build loaded it; now refused
    monkeypatch.setattr(config_mod.yaml, "safe_load", safe_load)
    monkeypatch.setenv("SONARR_API_KEY", "key")
    given = []
    monkeypatch.setattr(web_module, "create_app", lambda config: given.append(config) or _App())
    _App.started = []

    assert cli.main(["-c", str(path), "web", "--port", "8699"]) == 0

    assert given == [str(path)]
    assert _App.started == [("0.0.0.0", 8699, False)]


# ── the cutoff counts the loop leaves for Manage shows ───────────────────────


def _cycle_with_state(monkeypatch, tmp_path, state):
    """One cycle of the loop, over a stored scan of `state`. Returns the list
    of paths cutoffcache.refresh was asked to write."""
    _fresh_reads(monkeypatch, tmp_path)
    monkeypatch.setattr(cli, "Runner", _SeeingRunner)
    _SeeingRunner.saw = []
    monkeypatch.setattr(cli.manage_module, "read_state", lambda path: state)
    refreshed = []
    monkeypatch.setattr(cli.cutoffcache, "refresh",
                        lambda path, sonarr: refreshed.append(path) or True)
    _capture_waits(monkeypatch, stop_after=1)
    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])
    return refreshed


def test_the_cycle_leaves_the_cutoff_counts_for_the_page(monkeypatch, tmp_path):
    """Last thing in the cycle, after the downloads and the scan, because it is
    half a minute of Sonarr that no web request may wait on."""
    refreshed = _cycle_with_state(monkeypatch, tmp_path,
                                  {"last_scan": "2026-09-26T04:00:00+00:00"})

    assert refreshed == [tmp_path / "cutoff.json"]


def test_a_box_with_no_stored_scan_is_not_asked_for_cutoff_counts(monkeypatch, tmp_path):
    """The column those counts fill is inside the Sonarr-side section, and that
    section is drawn from the stored scan — with none, /manage draws its empty
    state and there is no cell to fill. A fresh install with scanning off (one
    click on the Settings page) was paying half a minute of Sonarr an hour, for
    ever, for a column nobody could see."""
    assert _cycle_with_state(monkeypatch, tmp_path, {}) == []


# ── the download queue in the loop ──────────────────────────────────────────
#
# The pump (pump.py) is the one thing that changes the queue while the loop
# runs, and the loop is what decides when it gets to: never while a Runner
# exists, because a Runner holds the ledger and the other whole-file stores
# the pump writes when it reaps. These drive the real cmd_run and the real
# _wait with _QueueRunner in Runner's place and _FakePump in Pump's. Neither
# does anything but write down what happened, into one shared list, in the
# order it happened.


class _Runaway(BaseException):
    """A loop that went round more times than a test allows. BaseException, so
    the loop's own `except Exception` can't swallow it: a broken loop fails the
    test rather than hanging it."""


class _QueueRunner:
    """Runner, with the whole of its signature, queue= and origin= included.

    It counts as alive from the moment it's built to the moment run() or
    run_manual() returns, because the real one loads the ledger and the other
    stores in __init__ and saves them at the end of run(). run() calls
    pending(), the way the real Runner asks it between series, so a tick
    slipped into the loop's pending callback happens while this is alive.
    """

    alive = False
    built: list = []
    events: list = []
    clock = None
    takes = 0.0
    manual: dict = {}
    max_built = 10

    def __init__(self, cfg, sonarr, dry_run=None, verify_parse=True, *, queue=None, origin="cycle"):
        type(self).built.append({"queue": queue, "origin": origin})
        if len(type(self).built) > type(self).max_built:
            raise _Runaway
        type(self).alive = True
        type(self).events.append("built")

    def run(self, only_tvdb=None, pending=None):
        try:
            if pending is not None:
                type(self).events.append("pending")
                pending()
            if type(self).clock is not None:
                type(self).clock.now += type(self).takes
            return []
        finally:
            type(self).events.append("ran")
            type(self).alive = False

    def run_manual(self, grab):
        type(self).events.append("grab")
        type(self).alive = False
        return dict(type(self).manual)


class _FakePump:
    """Pump, as the loop sees it. Each tick is written down with whether a
    Runner was alive at the time (which must never be true), and everything
    else into the shared event list. `finish_after` is the tick at which the
    running children finish; `mono_step` is how far the pump's own monotonic
    clock moves each tick, which is a different clock from the loop's."""

    REFRESH_DRAIN_SECONDS = 1800

    def __init__(self, *, live=0, empty=(False,), finish_after=None, mono_step=0.0,
                 stop_clears=True, end_drain_stops=False):
        self.ticks: list = []
        self.events = _QueueRunner.events
        self._live = live
        self._empty = list(empty)
        self.finish_after = finish_after
        self.mono = 50_000.0
        self.mono_step = mono_step
        self.stop_clears = stop_clears
        self.end_drain_stops = end_drain_stops
        self.draining = False
        self.deadline = None
        self.stops: list = []
        self.closed = False
        self.ticked_with: list = []

    def tick(self, cfg):
        self.ticks.append(_QueueRunner.alive)
        self.ticked_with.append(cfg)
        self.events.append("tick")
        self.mono += self.mono_step
        if self.finish_after is not None and len(self.ticks) >= self.finish_after:
            self._live = 0

    def _mono(self):
        return self.mono

    def live(self):
        return self._live

    def empty(self):
        return self._empty.pop(0) if len(self._empty) > 1 else self._empty[0]

    def begin_drain(self, deadline):
        self.events.append("begin_drain")
        self.draining, self.deadline = True, deadline

    def drain_done(self):
        return self._live == 0 or self.mono >= self.deadline

    def end_drain(self):
        self.events.append("end_drain")
        self.draining, self.deadline = False, None
        if self.end_drain_stops:
            raise _StopLoop

    def stop_all(self, cause):
        self.events.append(f"stop_all:{cause}")
        self.stops.append(cause)
        if self.stop_clears:
            self._live = 0

    def close(self):
        self.events.append("close")
        self.closed = True


def _queue_loop(monkeypatch, tmp_path, pump, *, enabled=True, reads=None):
    """cmd_run's world with a download queue: _patch_run_deps's config with a
    queue: block and a queue file path, _QueueRunner for Runner, and Pump.open
    handing back `pump`. `reads`, if given, is the queue switch for each
    Config.load in turn (main()'s own is the first), the last one repeating.
    Returns the config and the list of Pump.open calls."""
    cfg = _patch_run_deps(monkeypatch, _QueueRunner, tmp_path)
    cfg.queue = types.SimpleNamespace(enabled=enabled, limit=5, max_hours=24)
    cfg.downloads_file = tmp_path / "config" / ".downloads.json"
    if reads is not None:
        switches = list(reads)

        def load(path):
            cfg.queue = types.SimpleNamespace(
                enabled=switches.pop(0) if len(switches) > 1 else switches[0], limit=5,
                max_hours=24)
            return cfg

        monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=load))
    _QueueRunner.alive, _QueueRunner.built, _QueueRunner.events = False, [], []
    _QueueRunner.clock, _QueueRunner.takes, _QueueRunner.manual = None, 0.0, {}
    _QueueRunner.max_built = 10
    if pump is not None:
        pump.events = _QueueRunner.events
    opened = []

    def open_(cfg, **kw):
        opened.append(kw)
        _QueueRunner.events.append("open")
        return pump

    monkeypatch.setattr(cli, "Pump", types.SimpleNamespace(open=open_))
    return cfg, opened


def _queue_waits(monkeypatch, stop_after: int) -> list:
    """The wait between cycles, standing in for _wait, taking the pump when
    it's given one. Records what it was given as the pump, or as the view in
    a pump's place (the loop never passes both), "none" when neither keyword
    was passed at all."""
    waits = []

    def fake_wait(cfg, sonarr, args, schedule, seconds, **kw):
        waits.append(kw.get("pump", kw.get("view", "none")))
        _QueueRunner.events.append("wait")
        if len(waits) >= stop_after:
            raise _StopLoop

    monkeypatch.setattr(cli, "_wait", fake_wait)
    return waits


# C1: queue off is the loop from before the queue


class _NoPump:
    """cli.Pump with the queue off: building one at all is the bug."""

    @staticmethod
    def open(*a, **kw):
        raise AssertionError("a pump was built with the queue off")


@pytest.mark.parametrize("kind", ["namespace", "config"])
def test_with_the_queue_off_the_loop_builds_nothing_and_passes_nothing_new(
        monkeypatch, tmp_path, kind):
    """No queue: block (every stand-in config before the queue) or a real
    Config with the queue off and no queue file. Either way no pump and no
    View are built, and the fixed-signature Runner and wait, which take only
    the old arguments, are called as they always were."""

    class _NoView(cli.downloads.View):
        def __init__(self, *a, **kw):
            raise AssertionError("a View was built with no queue file")

    _RecordingRunner.instances = []
    fake = _patch_run_deps(monkeypatch, _RecordingRunner, tmp_path)
    if kind == "config":
        real = _real_cfg(tmp_path)
        real.manage.enabled = False
        assert real.queue.enabled is False and not real.downloads_file.exists()
        monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=lambda path: real))
    else:
        assert not hasattr(fake, "queue") and not hasattr(fake, "downloads_file")
    monkeypatch.setattr(cli, "Pump", _NoPump)
    monkeypatch.setattr(cli.downloads, "View", _NoView)
    waits = _capture_waits(monkeypatch, stop_after=2)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])
    assert cli.main(["run"]) == 0

    assert waits == [60, 60]
    assert len(_RecordingRunner.instances) == 3


# C2: never a tick while a Runner exists, and one at every other stop


def test_a_cycle_ticks_the_pump_between_its_steps_and_never_inside_the_runner(
        monkeypatch, tmp_path):
    """Before the Runner is built, after it's finished, after the scan, after
    the cutoff refresh, and never from `pending`, which the Runner calls from
    inside its run."""
    pump = _FakePump()
    cfg, _ = _queue_loop(monkeypatch, tmp_path, pump)
    waits = _queue_waits(monkeypatch, stop_after=2)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    cycle = ["tick", "built", "pending", "ran", "tick", "tick", "tick", "wait"]
    assert _QueueRunner.events == ["open"] + cycle + cycle + ["stop_all:exit"]
    assert pump.ticks == [False] * 8, "a tick while a Runner was alive"
    assert all(c is cfg for c in pump.ticked_with)
    # the cycle's Runner offers to the pump as a scan, and the wait gets it
    assert _QueueRunner.built == [{"queue": pump, "origin": "cycle"}] * 2
    assert waits == [pump, pump]


def _grab(monkeypatch, *grabs):
    """manualgrab.take handing out `grabs` once, and record writing down."""
    left = [list(grabs)]
    recorded = []
    monkeypatch.setattr(cli.manualgrab, "take", lambda path: left.pop() if left else [])
    monkeypatch.setattr(cli.manualgrab, "record", lambda path, outcome: recorded.append(outcome))
    return recorded


_A_GRAB = {"series_title": "Mr Men", "season": 2, "episode": 5,
           "url": "https://www.youtube.com/watch?v=jMC66Cq9Hd4"}


def test_the_wait_ticks_every_poll_and_never_inside_a_run_now_or_a_grab(
        clock, monkeypatch, tmp_path):
    """A Run now and a grab each build a Runner inside the wait. The tick is
    at the top of the poll, before them, never inside. The Run now's Runner
    offers as run-now, ahead of a scan's; the grab's is told nothing about
    its origin, since grab_manual offers every grab as manual."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _QueueRunner)
    pump = _FakePump()
    _QueueRunner.alive, _QueueRunner.built, _QueueRunner.events = False, [], []
    _QueueRunner.clock, _QueueRunner.takes, _QueueRunner.max_built = None, 0.0, 10
    pump.events = _QueueRunner.events
    _QueueRunner.manual = {"state": "grabbed", "detail": "fine"}
    _grab(monkeypatch, _A_GRAB)
    runrequest.request(cfg.request_file, 81189, "Mr Men")

    cli._wait(cfg, object(), args, schedule, 30, pump=pump)

    assert clock.now == 1030.0, "a pump with nothing draining doesn't end the wait early"
    assert pump.ticks == [False] * 6, "one tick for each of the six polls in 30 seconds"
    assert _QueueRunner.events[:6] == ["tick", "built", "ran", "built", "grab", "tick"]
    assert _QueueRunner.built == [{"queue": pump, "origin": "run-now"},
                                  {"queue": pump, "origin": "cycle"}]


def _editable_config(monkeypatch, tmp_path, cfg, max_hours):
    """config.yml as a file holding one number, the queue's cap, and a
    Config.load that reads it into a cfg the wait can go on using. Returns
    the list of caps each load read."""
    path = tmp_path / "config.yml"
    path.write_text(f"{max_hours}\n", encoding="utf-8")
    loads = []

    def load(p):
        text = open(p, encoding="utf-8").read()
        if not text.strip().isdigit():
            raise SystemExit("config.yml: not a number")
        loads.append(int(text))
        return types.SimpleNamespace(dns_fallback=[], request_file=cfg.request_file, manual_file=cfg.manual_file,
                                     schedule_file=cfg.schedule_file, sonarr_url="http://s",
                                     sonarr_api_key="k", max_hours=int(text))

    monkeypatch.setattr(cli, "Config", types.SimpleNamespace(load=load))
    monkeypatch.setattr(cli, "Sonarr", _StubSonarr)
    cfg.max_hours = max_hours
    return path, loads


class _EditingPump(_FakePump):
    """Writes `edits` to config.yml, one at the end of each tick in turn (None
    for none), as the Settings page would while the loop waits. Each edit is
    a different length from what it replaces: two writes inside one tick of
    the filesystem's clock can share a modification time."""

    def __init__(self, path, edits):
        super().__init__()
        self.path, self.edits = path, list(edits)

    def tick(self, cfg):
        super().tick(cfg)
        edit = self.edits.pop(0) if self.edits else None
        if edit is not None:
            self.path.write_text(edit, encoding="utf-8")


def test_a_cap_changed_during_the_wait_reaches_the_pumps_next_tick(clock, monkeypatch, tmp_path):
    """The Settings page says the numbers apply from the pump's next look.
    Ticked with the cycle's snapshot until a Run now or a grab re-read it,
    a cap raised from 24h to 48h still killed a download at 24h."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path)
    path, loads = _editable_config(monkeypatch, tmp_path, cfg, 24)
    pump = _EditingPump(path, ["048\n"])

    cli._wait(cfg, object(), args, schedule, 30, pump=pump)

    assert [c.max_hours for c in pump.ticked_with] == [24, 48, 48, 48, 48, 48]
    assert loads == [48], "read once, for the one edit"


def test_the_wait_re_reads_config_yml_only_when_it_has_changed(clock, monkeypatch, tmp_path, caplog):
    """Not every five seconds: a hand edit that broke the file is said once,
    and the pump goes on with the last good numbers."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path)
    path, loads = _editable_config(monkeypatch, tmp_path, cfg, 24)
    pump = _EditingPump(path, [None, None, "not a number!\n"])

    cli._wait(cfg, object(), args, schedule, 30, pump=pump)

    assert loads == [], "nothing re-read while the file stayed as it was, and the broken one is refused"
    assert [c.max_hours for c in pump.ticked_with] == [24] * 6
    assert sum("could not be re-read" in r.getMessage() for r in caplog.records) == 1


def test_an_edit_during_the_cycle_is_read_at_the_waits_first_tick(clock, monkeypatch, tmp_path):
    """`loaded` is config.yml's stamp from the top of the cycle, before the
    Run: an edit made while the Run went is in the file by the wait, and
    stamping it only then would take it as already read."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path)
    path, loads = _editable_config(monkeypatch, tmp_path, cfg, 24)
    before = cli._config_stamp(path)
    path.write_text("048\n", encoding="utf-8")
    pump = _FakePump()

    cli._wait(cfg, object(), args, schedule, 10, pump=pump, loaded=before)

    assert [c.max_hours for c in pump.ticked_with] == [48, 48]


def test_the_loop_hands_the_wait_the_stamp_it_read_config_yml_at(monkeypatch, tmp_path):
    pump = _FakePump()
    cfg, _ = _queue_loop(monkeypatch, tmp_path, pump)
    (tmp_path / "config.yml").write_text("sonarr: {}\n", encoding="utf-8")
    stamp = cli._config_stamp(tmp_path / "config.yml")
    given = []

    def fake_wait(cfg, sonarr, args, schedule, seconds, **kw):
        given.append(kw.get("loaded"))
        raise _StopLoop

    monkeypatch.setattr(cli, "_wait", fake_wait)
    with pytest.raises(_StopLoop):
        cli.main(["-c", str(tmp_path / "config.yml"), "run", "--interval", "60", "--no-refresh-ytdlp"])
    assert given == [stamp]


def test_a_pump_that_raises_costs_its_tick_and_not_the_loop(monkeypatch, tmp_path, caplog):
    pump = _FakePump()

    def boom(cfg):
        raise RuntimeError("a bug in the pump nobody foresaw")

    pump.tick = boom
    _queue_loop(monkeypatch, tmp_path, pump)
    _queue_waits(monkeypatch, stop_after=2)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert len(_QueueRunner.built) == 2, "both cycles ran"
    assert "the download queue's tick failed" in caplog.text


# C8: when the loop builds a pump, keeps it and drops it


def _active_file(path):
    """A queue file holding one waiting entry, written the pump's way."""
    from test_queue_runner import entry

    e = entry(2, 5)
    assert cli.downloads.store(path, cli.downloads.Snapshot(entries={e.key: e}))
    return e


def test_off_with_entries_left_at_startup_builds_a_pump_to_drain_them(monkeypatch, tmp_path):
    """Switched off, then restarted, with downloads still in the file: they're
    somebody's, so a pump is built at startup, before the first cycle, and it
    runs them out. Nothing else would ever start them, or resume one a
    restart interrupted."""
    pump = _FakePump(empty=(False,))
    cfg, opened = _queue_loop(monkeypatch, tmp_path, pump, enabled=False)
    _active_file(cfg.downloads_file)
    waits = _queue_waits(monkeypatch, stop_after=2)

    with pytest.raises(_StopLoop):
        cli.main(["-c", "the.yml", "-v", "run", "--interval", "60", "--no-refresh-ytdlp",
                  "--dry-run"])

    assert _QueueRunner.events[:2] == ["open", "tick"], "built once, at startup"
    # what the pump hands each child: the same config.yml, the same -v, and
    # the command line's --dry-run, which beats config.yml's as the Runner's does
    assert opened == [{"config_path": "the.yml", "verbose": True, "dry_run_arg": True}]
    assert _QueueRunner.built == [{"queue": pump, "origin": "cycle"}] * 2, "kept while it drains"
    assert waits == [pump, pump]
    assert not pump.closed


def test_off_with_an_empty_file_at_startup_builds_nothing(monkeypatch, tmp_path):
    """A file with nothing in it is a queue that was used once and drained."""
    cfg, opened = _queue_loop(monkeypatch, tmp_path, None, enabled=False)
    assert cli.downloads.store(cfg.downloads_file, cli.downloads.Snapshot())
    waits = _queue_waits(monkeypatch, stop_after=1)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert opened == [] and waits == ["none"]


def test_the_file_is_looked_at_only_at_startup(monkeypatch, tmp_path):
    """Once running, only a pump writes the queue file, and one is dropped
    only when it's empty; with the queue off, reading it every cycle would
    be work an hour for a queue nobody uses. (A pump that couldn't be opened
    is the exception, below.)"""
    _queue_loop(monkeypatch, tmp_path, None, enabled=False)
    asked = []
    monkeypatch.setattr(cli.downloads, "has_active", lambda path: asked.append(path) or False)
    _queue_waits(monkeypatch, stop_after=3)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert len(asked) == 1


def test_off_and_empty_the_pump_is_dropped_and_the_loop_is_todays(monkeypatch, tmp_path):
    """Drained: from the next cycle on, no pump, no tick, and every call is
    the one from before the queue."""
    pump = _FakePump(empty=(False, True))
    cfg, opened = _queue_loop(monkeypatch, tmp_path, pump, enabled=False)
    _active_file(cfg.downloads_file)
    waits = _queue_waits(monkeypatch, stop_after=3)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert pump.closed
    assert _QueueRunner.built == [{"queue": pump, "origin": "cycle"},
                                  {"queue": None, "origin": "cycle"},
                                  {"queue": None, "origin": "cycle"}]
    assert waits == [pump, "none", "none"]
    assert len(opened) == 1
    assert pump.stops == [], "a dropped pump isn't the one the loop stops on its way out"


def test_on_and_empty_the_pump_is_kept(monkeypatch, tmp_path):
    pump = _FakePump(empty=(True,))
    _, opened = _queue_loop(monkeypatch, tmp_path, pump)
    _queue_waits(monkeypatch, stop_after=3)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert not pump.closed and len(opened) == 1
    assert [b["queue"] for b in _QueueRunner.built] == [pump] * 3


def test_switched_on_it_is_built_at_the_next_cycle(monkeypatch, tmp_path):
    """Ticked on the Settings page between cycles: the page says it takes
    effect at the next cycle, and that's when the pump is built."""
    pump = _FakePump()
    _, opened = _queue_loop(monkeypatch, tmp_path, pump, reads=[False, False, True])
    waits = _queue_waits(monkeypatch, stop_after=3)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert [b["queue"] for b in _QueueRunner.built] == [None, pump, pump]
    assert waits == ["none", pump, pump]
    assert len(opened) == 1


def test_a_pump_that_cant_be_opened_means_the_old_way_for_that_cycle(monkeypatch, tmp_path,
                                                                    caplog):
    _queue_loop(monkeypatch, tmp_path, None)
    tries = []

    def open_(cfg, **kw):
        tries.append(1)
        raise OSError("/config is not there")

    monkeypatch.setattr(cli, "Pump", types.SimpleNamespace(open=open_))
    waits = _queue_waits(monkeypatch, stop_after=2)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert [b["queue"] for b in _QueueRunner.built] == [None, None]
    assert waits == ["none", "none"]
    assert len(tries) == 3, "at startup, and again at each cycle"
    assert "couldn't be opened" in caplog.text


def _opens_after(monkeypatch, failures: int, pump):
    """Pump.open failing `failures` times, then handing back `pump`."""
    tries = []

    def open_(cfg, **kw):
        tries.append(1)
        _QueueRunner.events.append("open")
        if len(tries) <= failures:
            raise OSError("/config is not there")
        return pump

    monkeypatch.setattr(cli, "Pump", types.SimpleNamespace(open=open_))
    return tries


def test_off_with_entries_a_pump_that_cant_be_opened_is_tried_again_until_it_is(
        monkeypatch, tmp_path):
    """The case the startup pump is for: switched off, restarted, entries in
    the file. If that open fails, nothing but the loop will ever try again,
    so it does, at each cycle, until one opens; then the file is left alone
    again."""
    pump = _FakePump(empty=(False,))
    cfg, _ = _queue_loop(monkeypatch, tmp_path, None, enabled=False)
    held = _active_file(cfg.downloads_file)
    tries = _opens_after(monkeypatch, 2, pump)
    asked = []
    has_active = cli.downloads.has_active
    monkeypatch.setattr(cli.downloads, "has_active",
                        lambda path: asked.append(path) or has_active(path))
    waits = _queue_waits(monkeypatch, stop_after=3)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert len(tries) == 3, "at startup, at the first cycle, and at the second, which opens"
    assert len(asked) == 3, "and the file isn't read again once there's a pump"
    queues = [b["queue"] for b in _QueueRunner.built]
    assert isinstance(queues[0], cli.downloads.View) and queues[1:] == [pump, pump]
    assert queues[0].temp_stems() == frozenset({held.temp_stem})
    assert waits == [queues[0], pump, pump]


def test_a_pump_that_cant_be_opened_leaves_the_files_downloads_alone(monkeypatch, tmp_path):
    """Owed a pump and without one, a cycle downloads inline beside a file
    holding downloads. It does so around them, read-only, as a one-shot run
    does: the cycle's Runner gets the file's View, and so does the wait, so
    no Runner matches the queue's episodes again and no inline download's
    cleanup deletes the .part a waiting entry resumes from."""
    cfg, _ = _queue_loop(monkeypatch, tmp_path, None)
    held = _active_file(cfg.downloads_file)
    tries = _opens_after(monkeypatch, 99, None)
    waits = _queue_waits(monkeypatch, stop_after=1)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert len(tries) == 2
    (built,) = _QueueRunner.built
    view = built["queue"]
    assert isinstance(view, cli.downloads.View)
    assert view.temp_stems() == frozenset({held.temp_stem})
    assert waits == [view]


def test_the_wait_downloads_around_a_view_it_is_given(clock, monkeypatch, tmp_path):
    """The Run now's and the grab's Runners get the view the cycle's did.
    Nothing ticks it, and a grab's outcome is recorded as it would be with
    no queue at all: a view admits nothing, so no pump will record it."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _QueueRunner)
    qfile = tmp_path / "config" / ".downloads.json"
    _active_file(qfile)
    view = cli.downloads.View.load_if_present(qfile, cli.downloads.utcnow())
    _QueueRunner.alive, _QueueRunner.built, _QueueRunner.events = False, [], []
    _QueueRunner.clock, _QueueRunner.takes, _QueueRunner.max_built = None, 0.0, 10
    _QueueRunner.manual = {"state": "refused", "detail": "in the queue"}
    records = _grab(monkeypatch, _A_GRAB)
    runrequest.request(cfg.request_file, 81189, "Mr Men")

    cli._wait(cfg, object(), args, schedule, 5, view=view)

    assert _QueueRunner.built == [{"queue": view, "origin": "run-now"},
                                  {"queue": view, "origin": "cycle"}]
    assert records == [{"state": "refused", "detail": "in the queue"}]


# C3, C4, C5: the daily yt-dlp refresh, with downloads running


def _refresh_rig(monkeypatch, tmp_path, clock, pump, *, update=True, refreshed=True, **kw):
    """A cycle whose Runner takes a day, so the refresh is due at its end.
    _update_available and _refresh_ytdlp write down when they were asked, and
    how many children were live when pip would have run."""
    cfg, _ = _queue_loop(monkeypatch, tmp_path, pump, **kw)
    _QueueRunner.clock, _QueueRunner.takes, _QueueRunner.max_built = clock, 86401.0, 4
    asked = []

    def update_available():
        _QueueRunner.events.append("update?")
        return update

    def refresh():
        _QueueRunner.events.append("refresh")
        asked.append(pump.live() if pump is not None else None)
        return refreshed

    monkeypatch.setattr(cli, "_update_available", update_available)
    monkeypatch.setattr(cli, "_refresh_ytdlp", refresh)
    return cfg, asked


def test_an_update_with_downloads_running_drains_them_before_pip(clock, monkeypatch, tmp_path):
    """pip under a running yt-dlp replaces files it hasn't imported yet. So
    nothing new starts; the wait ends at the poll after the last child
    finishes rather than at the hour; the next cycle stops what's left, then
    updates, then exits for the restart."""
    pump = _FakePump(live=2, finish_after=6)
    _refresh_rig(monkeypatch, tmp_path, clock, pump)
    refreshed_with = []
    monkeypatch.setattr(cli, "_refresh_ytdlp",
                        lambda: _QueueRunner.events.append("refresh")
                        or refreshed_with.append(pump.live()) or True)

    assert cli.main(["run", "--interval", "3600"]) == 0

    assert _QueueRunner.events == [
        "open", "tick", "built", "pending", "ran", "tick", "tick", "tick",
        "update?", "begin_drain",
        "tick", "tick",             # the wait: the children finish at the second poll
        "stop_all:drain", "refresh", "stop_all:exit"]
    assert pump.deadline == 50_000.0 + 1800, "the deadline is on the pump's own clock"
    assert clock.sleeps == [5], "the wait ended one poll in, not an hour later"
    assert refreshed_with == [0]


def test_a_drain_that_runs_out_its_time_stops_the_stragglers_first(clock, monkeypatch,
                                                                     tmp_path):
    """Children that don't finish within the drain are stopped, as
    interrupted (they resume after the restart), and only then does pip run."""
    pump = _FakePump(live=1, mono_step=300.0)
    _, asked = _refresh_rig(monkeypatch, tmp_path, clock, pump)

    assert cli.main(["run", "--interval", "3600"]) == 0

    # four ticks in the cycle; the drain began at 51200, so its 1800 s run
    # out at the sixth of the wait's
    assert _QueueRunner.events.count("tick") == 4 + 6
    assert _QueueRunner.events[-3:] == ["stop_all:drain", "refresh", "stop_all:exit"]
    assert asked == [0], "pip ran only once nothing was live"
    assert len(clock.sleeps) == 5


def test_a_drain_that_leaves_a_child_it_couldnt_stop_doesnt_run_pip(clock, monkeypatch,
                                                                      tmp_path):
    pump = _FakePump(live=1, finish_after=None, mono_step=900.0, stop_clears=False,
                     end_drain_stops=True)
    _, asked = _refresh_rig(monkeypatch, tmp_path, clock, pump)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "3600"])

    assert asked == []
    assert _QueueRunner.events[-3:] == ["stop_all:drain", "end_drain", "stop_all:exit"]


def test_a_drain_whose_update_didnt_happen_carries_on(clock, monkeypatch, tmp_path):
    """pip failed, or yt-dlp didn't move after all: no exit, and the queue
    goes back to starting downloads."""
    pump = _FakePump(live=1, finish_after=6, end_drain_stops=True)
    _refresh_rig(monkeypatch, tmp_path, clock, pump, refreshed=False)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "3600"])

    assert _QueueRunner.events[-4:] == ["stop_all:drain", "refresh", "end_drain", "stop_all:exit"]
    assert not pump.draining


def test_a_drain_that_empties_a_switched_off_queue_still_updates(clock, monkeypatch, tmp_path):
    """The queue off with downloads left in it, an update, and the drain
    finishing the last of them: the pump is empty, and would be dropped at
    the top of the next cycle. The update comes first, or it waits a day."""
    pump = _FakePump(live=1, finish_after=6, empty=(False, True))
    cfg, asked = _refresh_rig(monkeypatch, tmp_path, clock, pump, enabled=False)
    _active_file(cfg.downloads_file)

    assert cli.main(["run", "--interval", "3600"]) == 0

    assert asked == [0]
    assert "close" not in _QueueRunner.events


def test_downloads_running_and_no_update_changes_nothing(clock, monkeypatch, tmp_path):
    """A slow download isn't interrupted, or even held, to learn that nothing
    moved."""
    pump = _FakePump(live=1)
    _, asked = _refresh_rig(monkeypatch, tmp_path, clock, pump, update=False)
    waits = _queue_waits(monkeypatch, stop_after=1)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "3600"])

    assert "update?" in _QueueRunner.events and "begin_drain" not in _QueueRunner.events
    assert asked == [] and not pump.draining
    assert pump.stops == ["exit"]
    assert waits == [pump]


@pytest.mark.parametrize("pump", [None, "idle"])
def test_with_nothing_running_the_refresh_is_todays(clock, monkeypatch, tmp_path, pump):
    """No pump, or a pump with no children: pip straight away, as always, and
    no question asked first."""
    pump = _FakePump(live=0) if pump == "idle" else None
    _, asked = _refresh_rig(monkeypatch, tmp_path, clock, pump, enabled=pump is not None)

    assert cli.main(["run", "--interval", "3600"]) == 0

    assert "update?" not in _QueueRunner.events
    assert asked == [0 if pump is not None else None]


# C6: the loop's way out stops the children


def test_an_exception_out_of_the_loop_stops_the_children_once(monkeypatch, tmp_path):
    pump = _FakePump(live=2)
    _queue_loop(monkeypatch, tmp_path, pump)
    _queue_waits(monkeypatch, stop_after=2)

    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert pump.stops == ["exit"]
    assert _QueueRunner.events[-1] == "stop_all:exit"


# C7: one record per grab


@pytest.mark.parametrize("state, recorded", [("queued", False), ("refused", True),
                                             ("grabbed", True), ("failed", True)])
def test_a_grab_the_queue_took_is_recorded_by_the_pump_not_the_wait(
        clock, monkeypatch, tmp_path, state, recorded):
    """The pump records a queued grab when it ends. A "queued" line from the
    wait as well would be two lines for one grab."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _QueueRunner)
    _QueueRunner.built, _QueueRunner.events, _QueueRunner.max_built = [], [], 10
    _QueueRunner.manual = {"state": state, "detail": "x"}
    records = _grab(monkeypatch, _A_GRAB)

    cli._wait(cfg, object(), args, schedule, 5, pump=_FakePump())

    assert records == ([{"state": state, "detail": "x"}] if recorded else [])


def test_without_a_pump_every_outcome_is_recorded(clock, monkeypatch, tmp_path):
    """Only a pump takes a grab and records it later. Without one, whatever a
    Runner says is the last word there will be."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _QueueRunner)
    _QueueRunner.built, _QueueRunner.events, _QueueRunner.max_built = [], [], 10
    _QueueRunner.manual = {"state": "queued", "detail": "x"}
    records = _grab(monkeypatch, _A_GRAB)

    cli._wait(cfg, object(), args, schedule, 5)

    assert records == [{"state": "queued", "detail": "x"}]
    assert _QueueRunner.built == [{"queue": None, "origin": "cycle"}]


# C9: a one-shot run beside a queue file reads it and never writes it


def test_a_one_shot_run_leaves_the_queues_episodes_alone_and_its_file_untouched(
        monkeypatch, tmp_path, capsys):
    from helpers import episode
    from test_queue_runner import TVDB, cand, entry, rig

    listing = [cand("v5", "Mr Uppity", resolved=False), cand("v6", "Mr Tickle")]
    runner, world = rig(tmp_path, monkeypatch,
                        eps={TVDB: [episode(2, 5, "Mr Uppity"), episode(2, 6, "Mr Tickle")]},
                        listings={TVDB: listing})
    cfg = runner.cfg
    held = entry(2, 5)
    assert cli.downloads.store(cfg.downloads_file, cli.downloads.Snapshot(entries={held.key: held}))
    before = cfg.downloads_file.read_bytes()
    args = types.SimpleNamespace(config=str(tmp_path / "config.yml"), limit=None, interval=None,
                                 dry_run=False, no_parse_check=True, tvdb=None, verbose=False)

    assert cli.cmd_run(cfg, runner.sonarr, args) == 0

    assert cfg.downloads_file.read_bytes() == before
    assert not any("v5" in url for url in world.probed), "the queue's episode wasn't matched"
    assert [d.cand.id for d in world.downloads] == ["v6"]
    # the inline download keeps its cleanup off the queue's temp files
    assert world.downloads[0].kw["keep_stems"] == frozenset({held.temp_stem})
    out = capsys.readouterr().out
    assert "\nqueued (1)\n" in out and "\ngrabbed (1)\n" in out


# _update_available: asking pip without letting it install


def _pip_answers(monkeypatch, stdout=None, raises=None):
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        if raises is not None:
            raise raises
        return types.SimpleNamespace(stdout=stdout, returncode=0)

    monkeypatch.setattr(cli.subprocess, "run", run)
    return calls


def _pip_report(*names):
    return json.dumps({"version": "1", "install": [
        {"metadata": {"name": n, "version": "2026.9.30"}} for n in names]}).encode()


@pytest.mark.parametrize("names, expected", [
    (("yt-dlp",), True),
    (("yt_dlp",), True),                   # the name as the wheel's metadata may spell it
    (("YT-DLP", "certifi"), True),
    ((), False),                           # already current: pip would install nothing
    (("yt-dlp-ejs", "certifi"), False),    # only something beside it moved
])
def test_whether_yt_dlp_has_an_update_is_asked_without_installing_it(monkeypatch, names,
                                                                     expected):
    calls = _pip_answers(monkeypatch, stdout=_pip_report(*names))

    assert cli._update_available() is expected

    (argv, kw), = calls
    assert argv[:4] == [cli.sys.executable, "-m", "pip", "install"]
    assert "--dry-run" in argv, "a question, not an install"
    assert argv[argv.index("--report") + 1] == "-"
    assert argv[-2:] == ["-U", "yt-dlp"]
    assert kw["timeout"] == 120 and kw["capture_output"] is True and kw["check"] is True


@pytest.mark.parametrize("stdout, raises", [
    (b"", None),
    (b"not json", None),
    (b"[]", None),
    (b'{"install": [{"metadata": null}]}', None),
    (None, cli.subprocess.TimeoutExpired(["pip"], 120)),
    (None, cli.subprocess.CalledProcessError(1, ["pip"])),
    (None, FileNotFoundError("no pip")),
])
def test_a_pip_that_cant_say_means_no_update(monkeypatch, caplog, stdout, raises):
    """The real install would most likely fail the same way; tomorrow asks
    again."""
    _pip_answers(monkeypatch, stdout=stdout, raises=raises)

    assert cli._update_available() is False
    assert "could not ask pip whether yt-dlp has an update" in caplog.text
