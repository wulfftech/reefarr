"""A key under a block of settings that Config.load doesn't read is said, once.

`grace_dyas:` under fallback: ran the fallback on the default wait, and nothing said
so. The operator's choice (2026-10-21) is a warning, once per process, naming the key
and never its value, and the config still loads: a key a newer version reads, or a
note kept under a block, must not stop the loop. Top-level keys are not checked: a
config.yml can carry keys that belong to some other tool.
"""

from __future__ import annotations

import inspect
import logging
import re
from pathlib import Path

import pytest

from helpers import real_pyyaml

import reefarr.config as config_mod
from reefarr import ytdlopts

ROOT = Path(__file__).resolve().parent.parent
_PYYAML = real_pyyaml()

SOURCE = {"type": "iview", "show": "planet-america"}


@pytest.fixture(autouse=True)
def _nothing_said_yet(monkeypatch):
    monkeypatch.setattr(config_mod, "_WARNED", set())


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


def _said(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.name == config_mod.__name__ and r.levelno == logging.WARNING
            and "isn't one of its settings" in r.getMessage()]


# (how to put a key under the block, how the warning names the block)
BLOCKS = {
    "sonarr": (lambda k: {"sonarr": {"url": "http://sonarr:8989", k: "s3cret"}}, "sonarr:"),
    "notify": (lambda k: {"notify": {"enabled": False, k: "s3cret"}}, "notify:"),
    "series": (lambda k: {"series": [{"tvdb_id": 81189, "sources": [SOURCE], k: "s3cret"}]},
               "series 81189"),
    "source": (lambda k: {"series": [{"tvdb_id": 81189, "sources": [{**SOURCE, k: "s3cret"}]}]},
               "series 81189, source 1"),
    "providers": (lambda k: {"providers": {"youtube": {k: "s3cret"}}}, "providers.youtube:"),
    "manage": (lambda k: {"manage": {k: "s3cret"}}, "manage:"),
    "queue": (lambda k: {"queue": {k: "s3cret"}}, "queue:"),
    "fallback": (lambda k: {"fallback": {k: "s3cret"}}, "fallback:"),
    "yt_dlp": (lambda k: {"yt_dlp": {k: "s3cret"}}, "yt_dlp:"),
    "split": (lambda k: {"split": {k: "s3cret"}}, "split:"),
    "split_series": (lambda k: {"split": {"series": {295: {k: "s3cret"}}}}, "split.series.295:"),
    "verify": (lambda k: {"verify": {k: "s3cret"}}, "verify:"),
}


@pytest.mark.parametrize("block", BLOCKS)
def test_a_misspelt_key_is_said_by_name_and_the_config_still_loads(tmp_path, monkeypatch,
                                                                   caplog, block):
    put, where = BLOCKS[block]
    caplog.set_level(logging.WARNING)

    _load(put("grace_dyas"), tmp_path, monkeypatch)

    (said,) = _said(caplog)
    assert said.startswith(f"config.yml: {where} holds grace_dyas:, which isn't one of its "
                           "settings, so it changes nothing")
    assert "s3cret" not in said


@pytest.mark.parametrize("block", BLOCKS)
def test_every_key_a_block_reads_is_said_about_by_none(tmp_path, monkeypatch, caplog, block):
    """Kills a key missing from BLOCK_KEYS: loaded with each key the block reads,
    nothing is said. The values are ones each key takes."""
    put, _ = BLOCKS[block]
    caplog.set_level(logging.WARNING)
    good = {"sonarr": "url", "notify": "enabled", "series": "note", "source": "label",
            "providers": "max_per_run", "manage": "enabled", "queue": "enabled",
            "fallback": "enabled", "yt_dlp": "format", "split": "enabled",
            "split_series": "rule", "verify": "enabled"}[block]
    raw = put(good)
    # put() gave the key a word, which some of these refuse: give each a value it takes
    value = {"enabled": False, "max_per_run": 1, "url": "http://sonarr:8989",
             "note": "a note", "label": "a label", "format": "b", "rule": "middle"}[good]
    _set(raw, good, value)

    _load(raw, tmp_path, monkeypatch)

    assert _said(caplog) == []


def _set(doc, key, value):
    if isinstance(doc, dict):
        for k in doc:
            if k == key:
                doc[k] = value
            else:
                _set(doc[k], key, value)
    elif isinstance(doc, list):
        for item in doc:
            _set(item, key, value)


def test_it_is_said_once_however_often_the_file_is_loaded(tmp_path, monkeypatch, caplog):
    """The web container loads config.yml for every page and every 3-second poll."""
    caplog.set_level(logging.WARNING)

    for _ in range(3):
        _load({"fallback": {"grace_dyas": 1}}, tmp_path, monkeypatch)

    assert len(_said(caplog)) == 1


def test_two_different_keys_are_each_said(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)

    _load({"fallback": {"grace_dyas": 1, "windw_days": 2}}, tmp_path, monkeypatch)

    assert len(_said(caplog)) == 2


@pytest.mark.parametrize("key, said", [
    (5, "a key that isn't plain text"),
    ("two\nlines", "a key that isn't plain text"),
    ("x" * 41, "x" * 40 + "…:"),
    ("x" * 40, "x" * 40 + ":"),
])
def test_a_key_is_said_on_one_line_and_cut_short(tmp_path, monkeypatch, caplog, key, said):
    caplog.set_level(logging.WARNING)

    _load({"queue": {key: 1}}, tmp_path, monkeypatch)

    (message,) = _said(caplog)
    assert f"queue: holds {said}," in message


def test_top_level_keys_of_another_tool_are_said_about_by_none(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)

    _load({"sonarr": {"url": "http://sonarr:8989"}, "somebody_elses_tool": {"x": 1}},
          tmp_path, monkeypatch)

    assert _said(caplog) == []


@pytest.mark.skipif(_PYYAML is None, reason="PyYAML isn't installed")
def test_the_example_config_says_nothing(tmp_path, monkeypatch, caplog):
    """Every key config.example.yml writes is one Config.load reads."""
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod, "yaml", _PYYAML)
    path = tmp_path / "config.yml"
    path.write_bytes((ROOT / "config.example.yml").read_bytes())
    caplog.set_level(logging.WARNING)

    config_mod.Config.load(path)

    assert _said(caplog) == []


# ── BLOCK_KEYS is what load() reads ─────────────────────────────────────────

# the variable each block is held in inside Config.load
_HELD_AS = {"sonarr": "sonarr", "notify": "notify_raw", "series": "entry",
            "providers": "block", "manage": "manage_raw", "queue": "queue_raw",
            "fallback": "fallback_raw", "yt_dlp": "ytdl", "split": "split_raw",
            "split_series": "rule_raw", "verify": "verify_raw"}
# keys a block reads some other way than <var>.get("key") or <var>["key"]
_READ_OTHERWISE = {"providers": {ytdlopts.SOURCE_KEY}, "manage": {"auto_add"},
                   # each way of checking's key, read through config.METHOD_KEYS
                   "verify": set(config_mod.METHOD_KEYS.values())}
# blocks read in a function of their own rather than in Config.load itself
_READ_IN = {"split": config_mod._split_block, "split_series": config_mod._split_block,
            "verify": config_mod._verify_block}


@pytest.mark.parametrize("block", _HELD_AS)
def test_block_keys_is_exactly_what_load_reads(block):
    source = inspect.getsource(_READ_IN.get(block, config_mod.Config.load))
    var = _HELD_AS[block]
    read = set(re.findall(rf'\b{var}\.get\("(\w+)"', source))
    read |= set(re.findall(rf'\b{var}\["(\w+)"\]', source))
    read |= _READ_OTHERWISE.get(block, set())

    assert read == set(config_mod.BLOCK_KEYS[block])


def test_a_sources_known_keys_are_its_options_and_its_three_own_checks():
    assert config_mod.BLOCK_KEYS["source"] == (
        set(config_mod.SOURCE_OPTIONS) | {"type", "season", ytdlopts.SOURCE_KEY})
