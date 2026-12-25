"""manage.platforms: is a list of platform names, and anything else is refused by name.

`platforms: iview`, read by list(), is five one-letter platforms: the weekly
scan would log "no catalogue for 'i'" five times, walk nothing, and write an
empty report that /manage renders as nothing to do. The scalar is refused by
name, as seasons:, series: and sources: are; what is left is a list with
something in it that isn't a name, and this pins the whole shape so the two
halves stay together.

The suite stubs PyYAML (see conftest.py), so the parsed dict is handed straight
to Config.load, as in test_config.py.
"""

from __future__ import annotations

import types

import pytest

import reefarr.__main__ as cli
import reefarr.config as config_mod


def _write(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return path


def _load(raw, tmp_path, monkeypatch):
    return config_mod.Config.load(_write(raw, tmp_path, monkeypatch))


def _platforms(value):
    return {"manage": {"platforms": value}}


@pytest.mark.parametrize("value", [
    "iview",                        # a bare string, which iterating reads as five platforms
    "iview, curiositystream",       # a comma list is a string, not a list
    {"iview": True},
    5,
    2.5,
    True,                           # `platforms: yes`
    False,                          # `platforms: no`: a falsy scalar is still no list
    0,
    "",                             # `platforms: ""`
], ids=["string", "comma-string", "mapping", "int", "float", "true", "false", "zero",
        "empty-string"])
def test_a_platforms_that_is_not_a_list_is_refused_by_name(tmp_path, monkeypatch, value):
    with pytest.raises(SystemExit) as raised:
        _load(_platforms(value), tmp_path, monkeypatch)

    said = str(raised.value)
    assert said.startswith("config.yml: manage.platforms: has to be a list of platform names")
    assert "config.example.yml" in said


@pytest.mark.parametrize("value", [
    [1],
    [None],                         # a bare `-` under platforms:
    ["iview", 2],
    ["iview", None],
    [{"iview": True}],              # unhashable: catalogues.CATALOGUES.get() raised on it
    [["iview"]],
    [True],
    [""],
    ["  "],
], ids=["int", "none", "int-after-name", "none-after-name", "mapping", "list-in-list",
        "bool", "blank", "spaces"])
def test_a_platform_that_is_not_a_name_is_refused_by_name(tmp_path, monkeypatch, value):
    """A mapping in the list would go as far as manage.scan, where
    CATALOGUES.get({...}) is a TypeError in the middle of the weekly scan; the
    rest would be a "no catalogue for 1" warning and a scan of nothing."""
    with pytest.raises(SystemExit) as raised:
        _load(_platforms(value), tmp_path, monkeypatch)

    said = str(raised.value)
    assert said.startswith("config.yml: manage.platforms: has to be a list of platform names")
    assert "config.example.yml" in said


def test_a_list_of_names_still_loads(tmp_path, monkeypatch):
    cfg = _load(_platforms(["iview", "curiositystream"]), tmp_path, monkeypatch)

    assert cfg.manage.platforms == ["iview", "curiositystream"]


@pytest.mark.parametrize("value, want", [
    ([" iview"], ["iview"]),
    (["iview "], ["iview"]),
    (["\tiview\n", " curiositystream "], ["iview", "curiositystream"]),
], ids=["leading", "trailing", "tab-newline-and-both-ends"])
def test_a_name_with_stray_whitespace_is_read_as_the_name(tmp_path, monkeypatch, value, want):
    """The blank check strips to decide a name is not blank, so the value has to
    be the stripped one too: `[' iview']` loaded as ' iview', which manage.scan
    looks up in the catalogues, logs "no catalogue for ' iview'" and scans
    nothing, the failure this whole shape check exists to stop."""
    assert _load(_platforms(value), tmp_path, monkeypatch).manage.platforms == want


@pytest.mark.parametrize("raw", [
    {"manage": {}},
    {"manage": {"platforms": None}},    # `platforms:` with nothing after it
    _platforms([]),
], ids=["absent", "nothing-after-the-key", "empty-list"])
def test_no_platforms_reads_as_the_default_which_is_iview(tmp_path, monkeypatch, raw):
    """An empty list is not "scan nothing": `enabled: false` is how the scan is
    turned off, and an empty platforms: reads as the default. Pinned so a
    change to that is a decision, not a side effect of tightening the type."""
    assert _load(raw, tmp_path, monkeypatch).manage.platforms == ["iview"]


def test_a_reload_that_finds_a_scalar_platforms_keeps_the_last_good_config(
        tmp_path, monkeypatch, caplog):
    """On first load the SystemExit stops the process; fifteen cycles in, the
    same typo keeps the loop on what worked and says so (see cli._reload)."""
    import logging

    path = _write(_platforms(["iview"]), tmp_path, monkeypatch)
    good = config_mod.Config.load(path)
    sonarr = object()
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: _platforms("iview"))
    monkeypatch.setattr(cli, "Sonarr", lambda *a: pytest.fail("rebuilt Sonarr from a bad config"))

    with caplog.at_level(logging.ERROR):
        cfg, kept = cli._reload(types.SimpleNamespace(config=path, limit=None), good, sonarr)

    assert cfg is good
    assert kept is sonarr
    assert "manage.platforms: has to be a list of platform names" in caplog.text
