"""Episode verification's `verify:` block.

It ships off, and only a YAML `true` turns it on: switched on, the reefarr-verify container
answers the Episode verification page, fetches TVDB's stills from the internet and, with stt_url
set, sends episodes' audio to the speech-to-text service. stt_url is held to sonarr.web_url's
rules, because the Settings page shows it and nothing a page shows may carry a login.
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


def _verify(tmp_path, monkeypatch, block):
    return _load({**BASE, "verify": block}, tmp_path, monkeypatch).verify


def test_it_ships_off_with_no_speech_to_text(tmp_path, monkeypatch):
    cfg = _load(dict(BASE), tmp_path, monkeypatch)
    assert cfg.verify == config_mod.VerifySpec()
    assert (cfg.verify.enabled, cfg.verify.stt_url) == (False, None)
    assert cfg.verify_file.name == ".verify.json"


def test_an_empty_block_is_the_defaults(tmp_path, monkeypatch):
    assert _verify(tmp_path, monkeypatch, None) == config_mod.VerifySpec()
    assert _verify(tmp_path, monkeypatch, {}) == config_mod.VerifySpec()


@pytest.mark.parametrize("value", ["true", "yes", 1, [True], {"on": True}])
def test_only_a_yaml_true_switches_it_on(tmp_path, monkeypatch, value):
    assert _verify(tmp_path, monkeypatch, {"enabled": value}).enabled is False
    assert _verify(tmp_path, monkeypatch, {"enabled": True}).enabled is True


@pytest.mark.parametrize("url, kept", [
    ("http://192.0.2.10:8610", "http://192.0.2.10:8610"),
    ("  http://stt.example.lan:8610/  ", "http://stt.example.lan:8610"),
    ("https://stt.example.lan", "https://stt.example.lan"),
    ("", None),
])
def test_the_address_is_kept_without_its_trailing_slash(tmp_path, monkeypatch, url, kept):
    assert _verify(tmp_path, monkeypatch, {"stt_url": url}).stt_url == kept


@pytest.mark.parametrize("url, said", [
    ("http://user:pass@192.0.2.10:8610", "verify.stt_url has a login in it"),
    ("ftp://192.0.2.10", "verify.stt_url isn't an http:// or https:// address"),
    ("192.0.2.10:8610", "verify.stt_url isn't an http:// or https:// address"),
    ("http://192.0.2.10:8610/?k=v", "verify.stt_url has a query or fragment on it"),
    ("http://:8610", "verify.stt_url has no host in it"),
    ("http://host:99999", "verify.stt_url has a port that isn't one"),
    ("http://host\t:8610", "verify.stt_url has a character in it that can't be part of an address"),
    ("http://host/<x>", "verify.stt_url has a character in it that can't be part of an address"),
    (8610, "verify.stt_url isn't an address"),
])
def test_an_address_that_isnt_one_is_refused_by_name_and_never_quoted(tmp_path, monkeypatch,
                                                                       url, said):
    with pytest.raises(SystemExit) as refused:
        _verify(tmp_path, monkeypatch, {"stt_url": url})
    assert str(refused.value) == f"config.yml: {said}"
    assert "pass" not in str(refused.value)


def test_a_block_that_isnt_one_is_refused_by_name(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as refused:
        _verify(tmp_path, monkeypatch, "on")
    assert str(refused.value).startswith("config.yml: verify: has to be a block of settings")


def test_web_url_still_says_its_own_name():
    """The rules are shared with sonarr.web_url; its refusals still name it."""
    assert config_mod.web_url("http://a:b@sonarr:8989") == ("", "sonarr.web_url has a login in it")
    assert config_mod.web_url("http://sonarr:8989/") == ("http://sonarr:8989", "")
