"""split.smart_cut: the switch for smart cuts, off by default and refused by name when it isn't one.

Off, a file with no keyframe near its black is left out, as it was before smart cuts. Only a YAML
true or false sets it: anything else is refused by name, so the fetch loop keeps the last config
that loaded and the page says which key is wrong, rather than a typo reading as either.
"""

from __future__ import annotations

import re

import pytest

import reefarr.config as config_mod
from test_config import ROOT, _example_block
from test_split_config import BASE, _load, _split


def test_it_ships_off(tmp_path, monkeypatch):
    assert config_mod.SplitSpec().smart_cut is False
    assert _load(dict(BASE), tmp_path, monkeypatch).split.smart_cut is False
    assert _split(tmp_path, monkeypatch, enabled=True).smart_cut is False


def test_a_real_true_turns_it_on_and_a_real_false_leaves_it_off(tmp_path, monkeypatch):
    assert _split(tmp_path, monkeypatch, smart_cut=True).smart_cut is True
    assert _split(tmp_path, monkeypatch, smart_cut=False).smart_cut is False


@pytest.mark.parametrize("raw", ["true", "yes", "on", 1, 0, [True], {"enabled": True}])
def test_anything_else_is_refused_by_name(tmp_path, monkeypatch, raw):
    with pytest.raises(SystemExit, match=r"split\.smart_cut has to be true or false"):
        _split(tmp_path, monkeypatch, smart_cut=raw)


def test_it_is_a_key_of_the_block(tmp_path, monkeypatch):
    """Not said as a key nobody reads (config._unread), and named where split: is refused."""
    assert "smart_cut" in config_mod.BLOCK_KEYS["split"]
    with pytest.raises(SystemExit, match=r"smart_cut:"):
        _load({**BASE, "split": "on"}, tmp_path, monkeypatch)


def test_a_new_install_starts_with_it_off():
    """config.example.yml is what a new install copies; it says the switch, off."""
    example = (ROOT / "config.example.yml").read_text(encoding="utf-8")
    assert "\n  smart_cut: false\n" in _example_block(example, "split")
    assert not re.search(r"^[ \t]*smart_cut:[ \t]*(?![ \t]|false\b)", example, re.M)
