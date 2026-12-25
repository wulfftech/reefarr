"""A Sonarr API key written into config.yml is said, once, and never echoed.

The key belongs in SONARR_API_KEY: config.yml is the file people paste into issues
and copy between boxes. One written there anyway is still read where the
environment has none, so moving it never stops anything.
"""

from __future__ import annotations

import logging

import pytest

import reefarr.config as config_mod

KEY_IN_FILE = "0123456789abcdef-in-the-file"


@pytest.fixture(autouse=True)
def _nothing_said_yet(monkeypatch):
    monkeypatch.setattr(config_mod, "_WARNED", set())


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


def _said(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records
            if r.name == config_mod.__name__ and r.levelno == logging.WARNING]


def test_a_key_in_the_file_beside_one_in_the_environment_is_said_and_not_used(
        tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("SONARR_API_KEY", "from-the-environment")
    caplog.set_level(logging.WARNING)

    cfg = _load({"sonarr": {"api_key": KEY_IN_FILE}}, tmp_path, monkeypatch)

    assert cfg.sonarr_api_key == "from-the-environment"
    (said,) = _said(caplog)
    assert said.startswith("config.yml: sonarr.api_key is in the file")
    assert "isn't used: delete the line" in said
    assert KEY_IN_FILE not in said


def test_a_key_only_in_the_file_is_still_used_and_said(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("SONARR_API_KEY", raising=False)
    caplog.set_level(logging.WARNING)

    cfg = _load({"sonarr": {"api_key": KEY_IN_FILE}}, tmp_path, monkeypatch)

    assert cfg.sonarr_api_key == KEY_IN_FILE
    (said,) = _said(caplog)
    assert "is being used: move it there and delete the line" in said
    assert KEY_IN_FILE not in said


def test_it_is_said_once_however_often_the_file_is_loaded(tmp_path, monkeypatch, caplog):
    """The web container loads config.yml on every page and every 3-second poll."""
    monkeypatch.setenv("SONARR_API_KEY", "from-the-environment")
    caplog.set_level(logging.WARNING)

    for _ in range(3):
        _load({"sonarr": {"api_key": KEY_IN_FILE}}, tmp_path, monkeypatch)

    assert len(_said(caplog)) == 1


def test_no_key_in_the_file_says_nothing(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("SONARR_API_KEY", "from-the-environment")
    caplog.set_level(logging.WARNING)

    _load({"sonarr": {"url": "http://sonarr:8989"}}, tmp_path, monkeypatch)

    assert _said(caplog) == []
