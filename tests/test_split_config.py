"""The episode splitter's `split:` block.

It ships off, and only a YAML `true` turns it on: switched on, the splitter measures every file
in the library that holds more than one episode, and an approval on its page changes the
library. Each series' rule sits under split.series, keyed by TVDB id, and every value in it is
refused by name when it can't be used, the way the fallback's are, so the loop keeps its last
good config rather than cutting a series by a rule nobody wrote.
"""

from __future__ import annotations

import pytest

import reefarr.config as config_mod


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


BASE = {"sonarr": {"url": "http://sonarr:8989"}, "series": []}


def _split(tmp_path, monkeypatch, **block):
    return _load({**BASE, "split": block}, tmp_path, monkeypatch).split


# ── the block ────────────────────────────────────────────────────────────────


def test_it_ships_off_and_holds_the_original(tmp_path, monkeypatch):
    cfg = _load(dict(BASE), tmp_path, monkeypatch)
    assert cfg.split == config_mod.SplitSpec()
    assert (cfg.split.enabled, cfg.split.lead_seconds, cfg.split.hold_original,
            cfg.split.series) == (False, 2.0, True, {})
    # the suite moves /config under tmp_path (tests/_hygiene.py), so the name is what's fixed
    assert cfg.split_file.name == ".split.json"
    assert cfg.split_file.parent.name == "config"


@pytest.mark.parametrize("raw", ["true", "yes", 1, [True], {"enabled": True}])
def test_only_a_real_true_turns_it_on(tmp_path, monkeypatch, raw):
    assert _split(tmp_path, monkeypatch, enabled=raw).enabled is False
    assert _split(tmp_path, monkeypatch, enabled=True).enabled is True


@pytest.mark.parametrize("raw", ["false", "no", 0, None.__class__])
def test_the_held_copy_is_given_up_by_a_real_false_alone(tmp_path, monkeypatch, raw):
    """hold_original is on unless it's switched off, so a typo has to be refused, not read
    as off: off is the one setting that leaves the recycle bin as the only way back."""
    with pytest.raises(SystemExit, match=r"split\.hold_original has to be true or false"):
        _split(tmp_path, monkeypatch, hold_original=raw)
    assert _split(tmp_path, monkeypatch, hold_original=False).hold_original is False
    assert _split(tmp_path, monkeypatch).hold_original is True


@pytest.mark.parametrize("value", [-0.5, 10.5, "2", True, float("nan")])
def test_a_lead_it_cannot_use_is_refused_by_name(tmp_path, monkeypatch, value):
    with pytest.raises(SystemExit, match=r"split\.lead_seconds has to be a number from 0 to 10"):
        _split(tmp_path, monkeypatch, lead_seconds=value)


def test_a_lead_of_nothing_is_one(tmp_path, monkeypatch):
    assert _split(tmp_path, monkeypatch, lead_seconds=0).lead_seconds == 0


@pytest.mark.parametrize("value", [True, "on", 3, ["enabled"]])
def test_a_block_that_isnt_one_is_refused(tmp_path, monkeypatch, value):
    with pytest.raises(SystemExit, match=r"split: has to be a block of settings"):
        _load({**BASE, "split": value}, tmp_path, monkeypatch)


# ── a series' rule ───────────────────────────────────────────────────────────


def test_a_series_with_no_settings_is_cut_by_middle(tmp_path, monkeypatch):
    got = _split(tmp_path, monkeypatch, series={295: None})
    assert got.series == {295: config_mod.SplitRule()}
    assert got.series[295].rule == "middle"


def test_arthurs_rule_reads_as_written(tmp_path, monkeypatch):
    got = _split(tmp_path, monkeypatch, series={
        "79327": {"rule": "two_cuts", "at": 757.2, "gap_min": 60, "gap_max": 150,
                  "stretch": "first", "leave_out": [150818, 150824]},
        320849: {"rule": "two_cuts", "at": 725.8, "gap_max": 130, "min_black": 0.04,
                 "needs_silence": False},
        295: {"rule": "fixed", "at": 675},
    })
    assert got.series[79327] == config_mod.SplitRule(
        rule="two_cuts", at=757.2, gap_min=60, gap_max=150, stretch="first",
        leave_out=[150818, 150824])
    assert (got.series[320849].min_black, got.series[320849].needs_silence) == (0.04, False)
    assert (got.series[295].rule, got.series[295].at) == ("fixed", 675)


@pytest.mark.parametrize("key", [True, -1, 0, 2.5, "abc", "²95", "29 5"])
def test_a_key_that_isnt_a_tvdb_id_is_refused(tmp_path, monkeypatch, key):
    with pytest.raises(SystemExit, match=r"split\.series has a key that isn't a TVDB id"):
        _split(tmp_path, monkeypatch, series={key: {"rule": "middle"}})


def test_a_series_twice_is_refused(tmp_path, monkeypatch):
    """ruamel writes 295, and a hand edit can add "295" beside it: two rules for one series,
    and which one ran would depend on the order of the file."""
    with pytest.raises(SystemExit, match=r"split\.series has 295 twice"):
        _split(tmp_path, monkeypatch, series={295: {}, "295": {"rule": "fixed"}})


@pytest.mark.parametrize("rule", ["two cuts", "Middle", "", 1, True])
def test_a_rule_it_doesnt_have_is_refused(tmp_path, monkeypatch, rule):
    with pytest.raises(SystemExit, match=r"split\.series\.295\.rule has to be one of middle, "
                                         r"two_cuts, fixed"):
        _split(tmp_path, monkeypatch, series={295: {"rule": rule}})


@pytest.mark.parametrize("stretch", ["episode1", "First", "", 2])
def test_a_stretch_it_doesnt_have_is_refused(tmp_path, monkeypatch, stretch):
    with pytest.raises(SystemExit, match=r"split\.series\.295\.stretch has to be one of first, "
                                         r"second, dropped"):
        _split(tmp_path, monkeypatch, series={295: {"rule": "two_cuts", "at": 10,
                                                    "stretch": stretch}})


def test_two_cuts_without_where_to_look_is_refused(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match=r"split\.series\.295\.at is needed for two_cuts"):
        _split(tmp_path, monkeypatch, series={295: {"rule": "two_cuts"}})


def test_fixed_without_a_time_cuts_at_the_middle(tmp_path, monkeypatch):
    assert _split(tmp_path, monkeypatch, series={295: {"rule": "fixed"}}).series[295].at is None


@pytest.mark.parametrize("key, value, said", [
    ("at", -1, r"split\.series\.295\.at has to be a number from 0 to 86400"),
    ("at", "757", r"split\.series\.295\.at has to be a number from 0 to 86400, without quotes"),
    ("gap_min", 0, r"split\.series\.295\.gap_min has to be a number from 1 to 3600"),
    ("gap_max", 3601, r"split\.series\.295\.gap_max has to be a number from 1 to 3600"),
    ("min_black", 0.01, r"split\.series\.295\.min_black has to be a number from 0\.02 to 5"),
    ("min_black", float("inf"), r"split\.series\.295\.min_black has to be a number"),
    ("needs_silence", "no", r"split\.series\.295\.needs_silence has to be true or false"),
    ("leave_out", 150818, r"split\.series\.295\.leave_out has to be a list of Sonarr file ids"),
    ("leave_out", ["150818"], r"split\.series\.295\.leave_out has to be a list of Sonarr file"),
    ("leave_out", [0], r"split\.series\.295\.leave_out has to be a list of Sonarr file ids"),
    ("leave_out", [True], r"split\.series\.295\.leave_out has to be a list of Sonarr file ids"),
    ("leave_out", [2.5], r"split\.series\.295\.leave_out has to be a list of Sonarr file ids"),
])
def test_a_setting_it_cannot_use_is_refused_by_name(tmp_path, monkeypatch, key, value, said):
    with pytest.raises(SystemExit, match=said):
        _split(tmp_path, monkeypatch, series={295: {"rule": "two_cuts", "at": 10, key: value}})


@pytest.mark.parametrize("gap_min, gap_max", [(150, 60), (90, 90)])
def test_a_gap_that_holds_nothing_is_refused(tmp_path, monkeypatch, gap_min, gap_max):
    with pytest.raises(SystemExit, match=r"split\.series\.295\.gap_max has to be more than "
                                         r"gap_min"):
        _split(tmp_path, monkeypatch, series={295: {"rule": "two_cuts", "at": 10,
                                                    "gap_min": gap_min, "gap_max": gap_max}})


def test_a_file_left_out_twice_is_one_file(tmp_path, monkeypatch):
    got = _split(tmp_path, monkeypatch, series={295: {"leave_out": [7, 7.0, 9]}})
    assert got.series[295].leave_out == [7, 9]


def test_a_series_block_that_isnt_one_is_refused(tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match=r"split\.series\.295: has to be a block of settings"):
        _split(tmp_path, monkeypatch, series={295: "middle"})
