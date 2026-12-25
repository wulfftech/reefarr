"""config.yml's manual_grab.tenplay_login: off unless it says true, and refused by name
when it says anything else.

The switch gives a pasted 10 episode the operator's 10 login (docs/sources/tenplay.md),
so it ships off. A value that isn't true or false is refused rather than read as off:
read as off, `tenplay_login: "true"` would leave the operator believing it was on while
every 10 paste failed for want of a login. The refusal names the key and never repeats
the value.
"""

from __future__ import annotations

import inspect
import logging
import re
from pathlib import Path

import pytest

from helpers import real_pyyaml

import reefarr.config as config_mod
from reefarr import sources
from reefarr.config import Config, ManualGrabSpec

ROOT = Path(__file__).resolve().parent.parent
_PYYAML = real_pyyaml()


@pytest.fixture(autouse=True)
def _nothing_said_yet(monkeypatch):
    monkeypatch.setattr(config_mod, "_WARNED", set())


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return Config.load(path)


@pytest.mark.parametrize("raw", [
    {"sonarr": {"url": "http://sonarr:8989"}},
    {"manual_grab": None},
    {"manual_grab": {}},
    {"manual_grab": False},
    {"manual_grab": {"tenplay_login": None}},
    {"manual_grab": {"tenplay_login": False}},
], ids=["absent", "null-block", "empty-block", "false-block", "null-switch", "false"])
def test_it_ships_off(tmp_path, monkeypatch, raw):
    cfg = _load(raw, tmp_path, monkeypatch)

    assert cfg.manual_grab == ManualGrabSpec(tenplay_login=False)
    assert sources.manual_login_file(cfg) is None


def test_true_turns_it_on(tmp_path, monkeypatch):
    cfg = _load({"manual_grab": {"tenplay_login": True}}, tmp_path, monkeypatch)

    assert cfg.manual_grab.tenplay_login is True
    assert sources.manual_login_file(cfg) == cfg.credentials_file


@pytest.mark.parametrize("value", ["true", "yes", "on", "s3cret", 1, 0, 1.0, [True], {"on": True}])
def test_anything_but_true_or_false_is_refused_by_name(tmp_path, monkeypatch, value):
    with pytest.raises(SystemExit) as refused:
        _load({"manual_grab": {"tenplay_login": value}}, tmp_path, monkeypatch)

    said = str(refused.value)
    assert said == "config.yml: manual_grab.tenplay_login has to be true or false"
    assert "s3cret" not in said


@pytest.mark.parametrize("block", [True, "tenplay_login", 1, ["tenplay_login"]])
def test_a_block_that_isnt_one_is_refused_by_name(tmp_path, monkeypatch, block):
    with pytest.raises(SystemExit) as refused:
        _load({"manual_grab": block}, tmp_path, monkeypatch)

    assert str(refused.value).startswith(
        "config.yml: manual_grab: has to be a block of settings, each indented under it "
        "(tenplay_login:)")


def test_a_misspelt_key_is_said_once_by_name_and_left_off(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.WARNING)

    for _ in range(3):
        cfg = _load({"manual_grab": {"tenplay_logn": True}}, tmp_path, monkeypatch)

    said = [r.getMessage() for r in caplog.records if "isn't one of its settings" in r.getMessage()]
    assert said == ["config.yml: manual_grab: holds tenplay_logn:, which isn't one of its "
                    "settings, so it changes nothing. Check the spelling against "
                    "config.example.yml"]
    assert cfg.manual_grab.tenplay_login is False


def test_block_keys_is_exactly_what_the_block_reads():
    source = inspect.getsource(config_mod._manual_grab_block)
    read = set(re.findall(r'\bgrab_raw\.get\("(\w+)"', source))

    assert read == set(config_mod.BLOCK_KEYS["manual_grab"]) == {"tenplay_login"}
    assert "manual_grab" in config_mod.TOP_LEVEL_KEYS


def test_a_config_holding_only_the_switch_is_a_config(tmp_path, monkeypatch):
    """Config.load refuses a file with none of its keys; this one is one of them."""
    assert _load({"manual_grab": {"tenplay_login": False}}, tmp_path, monkeypatch)


def test_a_config_with_no_manual_grab_at_all_is_off():
    """A stand-in config (a test's SimpleNamespace, or one an older caller builds) has
    no manual_grab: off, not an AttributeError on every look-up and download."""
    class Bare:
        credentials_file = "/config/.credentials.json"

    assert sources.manual_login_file(Bare()) is None


@pytest.mark.skipif(_PYYAML is None, reason="PyYAML isn't installed")
def test_the_example_config_ships_it_off(tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod, "yaml", _PYYAML)
    path = tmp_path / "config.yml"
    path.write_bytes((ROOT / "config.example.yml").read_bytes())

    cfg = Config.load(path)

    assert cfg.manual_grab.tenplay_login is False
    assert b"\nmanual_grab:\n  tenplay_login: false" in path.read_bytes().replace(b"\r\n", b"\n")
