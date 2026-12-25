"""10's login: from the Settings page's file, or from the environment, which wins.

credentials.py keeps a login under the name yt-dlp's extractor has for the
service ("10play"), and the environment's pair for it is TENPLAY_*, because a
variable's name can't start with a digit. docker-compose.yml has to hand that
pair to both containers: compose only passes on what it names.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from reefarr import credentials
from reefarr.sources import resolve_opts

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def no_env(monkeypatch):
    for var in ("TENPLAY_USERNAME", "TENPLAY_PASSWORD"):
        monkeypatch.delenv(var, raising=False)
    return monkeypatch


def test_a_login_set_on_the_settings_page_reaches_yt_dlp(tmp_path, no_env):
    store = tmp_path / "credentials.json"
    credentials.save(store, "10play", "viewer@example.com", "hunter2")
    opts = resolve_opts("tenplay", None, store)
    assert (opts["username"], opts["password"]) == ("viewer@example.com", "hunter2")


def test_the_environment_beats_the_file(tmp_path, no_env):
    store = tmp_path / "credentials.json"
    credentials.save(store, "10play", "file@example.com", "from-the-file")
    no_env.setenv("TENPLAY_USERNAME", "env@example.com")
    no_env.setenv("TENPLAY_PASSWORD", "from-the-env")
    opts = resolve_opts("tenplay", None, store)
    assert (opts["username"], opts["password"]) == ("env@example.com", "from-the-env")
    assert credentials.status(store, "10play") == {"set": True, "username": "env@example.com", "from_env": True}


def test_curiositystreams_login_is_not_10s(tmp_path, no_env):
    store = tmp_path / "credentials.json"
    credentials.save(store, "curiositystream", "viewer@example.com", "hunter2")
    assert "password" not in resolve_opts("tenplay", None, store)


@pytest.mark.parametrize("service", ["reefarr", "reefarr-web"])
def test_compose_hands_both_containers_the_pair(service):
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    block = text.split(f"\n  {service}:\n", 1)[1].split("\n  reefarr", 1)[0]
    for var in credentials.ENV_VARS["10play"]:
        assert f"- {var}=${{{var}:-}}" in block
