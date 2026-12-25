"""The quality fallback's `fallback:` block, and the process that runs it.

The block ships off, and only a YAML `true` turns it on: it grabs releases Sonarr's own rules
turned down. Each number is refused by name the way the queue's are, and run_at is a time of day
whichever way YAML handed it over (PyYAML reads an unquoted 23:59 as the number 1439).

The process is one Daemon.step at a time, driven here by a clock that only moves when it sleeps.
"""

from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace

import pytest

import reefarr.config as config_mod
from helpers import real_pyyaml
from reefarr import fallback


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


BASE = {"sonarr": {"url": "http://sonarr:8989"}, "series": []}


# ── the block ────────────────────────────────────────────────────────────────


def test_it_ships_off_with_the_defaults_it_runs_on(tmp_path, monkeypatch):
    cfg = _load(dict(BASE), tmp_path, monkeypatch)
    assert cfg.fallback == config_mod.FallbackSpec()
    assert cfg.fallback.enabled is False
    assert (cfg.fallback.grace_days, cfg.fallback.window_days, cfg.fallback.run_at,
            cfg.fallback.max_grabs, cfg.fallback.skip_profiles) == (3.0, 60.0, "03:30", 25,
                                                                    ["Streaming Rip"])


@pytest.mark.parametrize("raw", ["true", "yes", 1, [True], {"enabled": True}])
def test_only_a_real_true_turns_it_on(tmp_path, monkeypatch, raw):
    cfg = _load({**BASE, "fallback": {"enabled": raw}}, tmp_path, monkeypatch)
    assert cfg.fallback.enabled is False
    assert _load({**BASE, "fallback": {"enabled": True}}, tmp_path, monkeypatch).fallback.enabled


@pytest.mark.parametrize("key, value", [
    ("grace_days", -1), ("grace_days", 366), ("grace_days", "3"), ("grace_days", True),
    ("window_days", 0), ("window_days", 3651), ("window_days", float("nan")),
    ("max_grabs", 0), ("max_grabs", 2.5), ("max_grabs", 201),
])
def test_a_number_it_cannot_use_is_refused_by_name(tmp_path, monkeypatch, key, value):
    with pytest.raises(SystemExit, match=rf"fallback\.{key} has to be"):
        _load({**BASE, "fallback": {key: value}}, tmp_path, monkeypatch)


def test_a_window_no_longer_than_the_wait_is_refused(tmp_path, monkeypatch):
    """Nothing would ever be in it, and the fallback would run every night doing nothing."""
    with pytest.raises(SystemExit, match="window_days has to be more than fallback.grace_days"):
        _load({**BASE, "fallback": {"grace_days": 10, "window_days": 10}}, tmp_path, monkeypatch)


@pytest.mark.parametrize("raw, read", [("03:30", "03:30"), ("3:05", "03:05"), (" 23:59 ", "23:59"),
                                        (210, "03:30"), (0, "00:00"), (1439, "23:59")])
def test_run_at_is_a_time_of_day_however_yaml_gave_it(tmp_path, monkeypatch, raw, read):
    assert _load({**BASE, "fallback": {"run_at": raw}}, tmp_path, monkeypatch).fallback.run_at == read


@pytest.mark.parametrize("raw", ["24:00", "3:5", "0330", "noon", 1440, -1, True, 3.5, ["03:30"]])
def test_run_at_that_is_no_time_is_refused_by_name(tmp_path, monkeypatch, raw):
    with pytest.raises(SystemExit, match=r"fallback\.run_at has to be a time of day as HH:MM"):
        _load({**BASE, "fallback": {"run_at": raw}}, tmp_path, monkeypatch)


def test_pyyaml_really_does_read_an_unquoted_time_as_a_number():
    """Why run_at takes 210: the loader's own YAML says so. Skipped where PyYAML isn't
    installed, since the suite's stub can't say what the real one does."""
    yaml = real_pyyaml()
    if yaml is None:
        pytest.skip("PyYAML isn't installed here")
    assert yaml.safe_load("a: 3:30\nb: 23:59\nc: 03:30") == {"a": 210, "b": 1439, "c": "03:30"}


@pytest.mark.parametrize("raw, read", [("Streaming Rip", ["Streaming Rip"]),
                                        (["Streaming Rip", " Kids "], ["Streaming Rip", "Kids"]),
                                        ([], [])])
def test_skip_profiles_is_a_list_of_names(tmp_path, monkeypatch, raw, read):
    assert _load({**BASE, "fallback": {"skip_profiles": raw}}, tmp_path, monkeypatch).fallback.skip_profiles == read


@pytest.mark.parametrize("raw", [[10], ["ok", ""], {"name": "x"}, 10])
def test_skip_profiles_that_isnt_names_is_refused(tmp_path, monkeypatch, raw):
    with pytest.raises(SystemExit, match=r"fallback\.skip_profiles has to be a list"):
        _load({**BASE, "fallback": {"skip_profiles": raw}}, tmp_path, monkeypatch)


def test_a_fallback_that_isnt_a_block_is_refused(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="fallback: has to be a block of settings"):
        _load({**BASE, "fallback": "on"}, tmp_path, monkeypatch)


# ── when ─────────────────────────────────────────────────────────────────────


def _local(day, hour, minute):
    """An aware time at this machine's local hour and minute: run_at is local time, and the
    suite can't set the zone on Windows (no time.tzset there)."""
    return dt.datetime(2026, 10, day, hour, minute).astimezone()


def test_the_next_run_is_today_until_its_time_and_tomorrow_after():
    assert fallback.next_run_after(_local(20, 3, 29), "03:30") == _local(20, 3, 30)
    assert fallback.next_run_after(_local(20, 3, 30), "03:30") == _local(21, 3, 30)
    assert fallback.next_run_after(_local(20, 23, 0), "03:30") == _local(21, 3, 30)


# ── the page's note ──────────────────────────────────────────────────────────


def test_run_now_is_taken_once(tmp_path):
    path = tmp_path / ".fallback.json"
    assert fallback.take(path) is False
    assert fallback.ask(path) is True
    assert fallback.asked(path) is not None
    assert fallback.take(path) is True
    assert fallback.take(path) is False
    assert fallback.asked(path) is None


def test_the_note_sits_beside_the_state_file():
    assert fallback.asks_path("/config/.fallback.json").name == ".fallback-asks.json"


# ── the process ──────────────────────────────────────────────────────────────


class Clock:
    def __init__(self, start):
        self.now = start
        self.slept = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += dt.timedelta(seconds=seconds)
        self.slept += seconds


def _daemon(tmp_path, monkeypatch, clock, **spec):
    cfg = SimpleNamespace(fallback=config_mod.FallbackSpec(**spec), dry_run=False,
                          fallback_file=tmp_path / ".fallback.json",
                          sonarr_url="http://sonarr.invalid", sonarr_api_key="k")
    monkeypatch.setattr(fallback.Config, "load", staticmethod(lambda path: cfg))
    runs = []
    monkeypatch.setattr(fallback, "run", lambda c, s, store, trigger, **kw: runs.append(trigger))
    daemon = fallback.Daemon("config.yml", cfg, clock=clock, sleep=clock.sleep,
                             sonarr_for=lambda c: object())
    return daemon, cfg, runs


def test_off_runs_nothing_and_drops_a_run_now_pressed_meanwhile(tmp_path, monkeypatch):
    clock = Clock(dt.datetime(2026, 10, 20, 3, 0, tzinfo=dt.timezone.utc))
    daemon, cfg, runs = _daemon(tmp_path, monkeypatch, clock, enabled=False)
    fallback.ask(cfg.fallback_file)

    assert daemon.step() == "off"
    assert runs == [] and fallback.asked(cfg.fallback_file) is None
    assert fallback.read(cfg.fallback_file)["state"] == "off"


def test_on_it_waits_for_its_time_then_runs(tmp_path, monkeypatch):
    clock = Clock(_local(20, 3, 28))
    daemon, cfg, runs = _daemon(tmp_path, monkeypatch, clock, enabled=True, run_at="03:30")

    assert daemon.step() == "waiting"  # a minute of waiting, then config.yml again
    state = fallback.read(cfg.fallback_file)
    assert state["state"] == "idle"
    assert dt.datetime.fromisoformat(state["next_run"]) == _local(20, 3, 30)
    assert daemon.step() == "schedule"
    assert runs == ["schedule"]


def test_the_turn_that_wakes_past_its_time_still_runs_today(tmp_path, monkeypatch):
    """The time waited for is kept from turn to turn. Worked out afresh, a turn that started
    just after 03:30 would see 03:30 tomorrow and skip today's run."""
    clock = Clock(_local(20, 3, 29))
    daemon, cfg, runs = _daemon(tmp_path, monkeypatch, clock, enabled=True, run_at="03:30")
    daemon.due, daemon.due_for = _local(20, 3, 30), "03:30"
    clock.now = _local(20, 3, 31)

    assert daemon.step() == "schedule"


def test_run_now_starts_a_run_at_once(tmp_path, monkeypatch):
    clock = Clock(dt.datetime(2026, 10, 20, 12, 0, tzinfo=dt.timezone.utc))
    daemon, cfg, runs = _daemon(tmp_path, monkeypatch, clock, enabled=True)
    fallback.ask(cfg.fallback_file)

    assert daemon.step() == "asked"
    assert runs == ["asked"] and clock.slept == 0


def test_a_run_that_raises_is_finished_with_its_type_and_the_process_goes_on(tmp_path, monkeypatch):
    clock = Clock(dt.datetime(2026, 10, 20, 12, 0, tzinfo=dt.timezone.utc))
    daemon, cfg, _ = _daemon(tmp_path, monkeypatch, clock, enabled=True)

    def broken(c, s, store, trigger, **kw):
        store.begin(trigger, False)
        raise KeyError("id")

    monkeypatch.setattr(fallback, "run", broken)
    fallback.ask(cfg.fallback_file)

    assert daemon.step() == "asked"
    run = fallback.read(cfg.fallback_file)["run"]
    assert run["note"] == "the run failed: KeyError" and run["finished"]


def test_a_config_that_stops_loading_leaves_the_last_good_one(tmp_path, monkeypatch):
    clock = Clock(dt.datetime(2026, 10, 20, 12, 0, tzinfo=dt.timezone.utc))
    daemon, cfg, runs = _daemon(tmp_path, monkeypatch, clock, enabled=True)

    def refused(path):
        raise SystemExit("config.yml: something")

    monkeypatch.setattr(fallback.Config, "load", staticmethod(refused))
    assert daemon.step() == "waiting"
    assert daemon.cfg is cfg and daemon.refused == "config.yml: something"


def test_a_run_cut_off_by_a_restart_is_said_to_have_stopped(tmp_path):
    path = tmp_path / ".fallback.json"
    path.write_text(json.dumps({"state": "running", "run": {
        "started": "2026-10-20T03:30:00+00:00", "finished": None, "trigger": "schedule"}}),
        encoding="utf-8")
    store = fallback.Store(path, clock=lambda: dt.datetime(2026, 10, 20, 4, 0, tzinfo=dt.timezone.utc))
    assert store.data["run"]["finished"] == "2026-10-20T04:00:00+00:00"
    assert store.data["run"]["note"] == "stopped part way: the container restarted"
