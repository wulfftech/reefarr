"""The credential store.

Two properties this file is really about, and neither is about JSON:

  * a password is never handed to anything that renders a page (status() vs get()),
  * the environment beats the file, because whoever owns the host beats whoever
    can reach an unauthenticated LAN page.
"""

from __future__ import annotations

import json
import os
import stat
import sys

import pytest

from reefarr import credentials

SERVICE = "curiositystream"


@pytest.fixture
def store(tmp_path, monkeypatch):
    # the real environment may genuinely have these set on a dev box, and an
    # ambient value would make half of these tests pass for the wrong reason
    for var in credentials.ENV_VARS[SERVICE]:
        monkeypatch.delenv(var, raising=False)
    return tmp_path / "credentials.json"


# ── nothing set ────────────────────────────────────────────────────────────


def test_a_missing_file_is_no_credentials_not_a_crash(store):
    assert credentials.get(store, SERVICE) is None
    assert credentials.status(store, SERVICE) == {"set": False, "username": "", "from_env": False}


def test_a_corrupt_file_is_no_credentials_too(store):
    store.write_text("{not json", encoding="utf-8")
    assert credentials.get(store, SERVICE) is None


def test_a_file_nested_too_deep_to_decode_is_no_credentials_and_is_saved_over(store):
    """json.loads raises RecursionError on "[[[[...", which is neither of the
    errors this caught, so the settings page, the add form and every
    CuriosityStream download raised it until somebody deleted the file."""
    store.write_text("[" * 100_000, encoding="utf-8")

    assert credentials.status(store, SERVICE)["set"] is False
    credentials.save(store, SERVICE, "viewer@example.com", "hunter2")
    assert credentials.get(store, SERVICE) == {
        "username": "viewer@example.com", "password": "hunter2"}


def test_an_unknown_service_has_nothing(store):
    assert credentials.get(store, "nope") is None


# ── round trip ─────────────────────────────────────────────────────────────


def test_saving_then_reading_back(store):
    credentials.save(store, SERVICE, "viewer@example.com", "hunter2")
    assert credentials.get(store, SERVICE) == {
        "username": "viewer@example.com", "password": "hunter2"}


def test_status_reports_the_username_and_never_the_password(store):
    credentials.save(store, SERVICE, "viewer@example.com", "hunter2")
    reported = credentials.status(store, SERVICE)
    assert reported == {"set": True, "username": "viewer@example.com", "from_env": False}
    assert "hunter2" not in json.dumps(reported)


def test_saving_a_second_service_leaves_the_first_alone(store):
    credentials.save(store, SERVICE, "one@example.com", "a")
    credentials.save(store, "somethingelse", "two@example.com", "b")
    assert credentials.get(store, SERVICE)["username"] == "one@example.com"


def test_clearing_removes_only_that_service(store):
    credentials.save(store, SERVICE, "one@example.com", "a")
    credentials.save(store, "somethingelse", "two@example.com", "b")
    credentials.clear(store, SERVICE)
    assert credentials.get(store, SERVICE) is None
    assert credentials.get(store, "somethingelse") is not None


def test_clearing_something_that_was_never_set_is_not_an_error(store):
    credentials.clear(store, SERVICE)  # no file at all
    assert credentials.get(store, SERVICE) is None


def test_half_a_login_is_no_login(store):
    """Reachable by hand-editing the file. Acting on it means yt-dlp attempting
    a login that cannot succeed, on every download, forever."""
    store.write_text(json.dumps({SERVICE: {"username": "viewer@example.com"}}), encoding="utf-8")
    assert credentials.get(store, SERVICE) is None


# ── the environment wins ───────────────────────────────────────────────────


def test_the_environment_beats_the_stored_file(store, monkeypatch):
    credentials.save(store, SERVICE, "web-ui@example.com", "typed-in-a-browser")
    user_var, password_var = credentials.ENV_VARS[SERVICE]
    monkeypatch.setenv(user_var, "operator@example.com")
    monkeypatch.setenv(password_var, "from-dot-env")

    assert credentials.get(store, SERVICE) == {
        "username": "operator@example.com", "password": "from-dot-env"}
    assert credentials.status(store, SERVICE)["from_env"] is True


def test_half_an_environment_falls_back_to_the_file(store, monkeypatch):
    credentials.save(store, SERVICE, "web-ui@example.com", "stored")
    monkeypatch.setenv(credentials.ENV_VARS[SERVICE][0], "operator@example.com")

    got = credentials.get(store, SERVICE)
    assert got["username"] == "web-ui@example.com"
    assert credentials.status(store, SERVICE)["from_env"] is False


# ── on disk ────────────────────────────────────────────────────────────────


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes; the container is Linux")
def test_the_file_is_not_readable_by_anyone_else(store):
    credentials.save(store, SERVICE, "viewer@example.com", "hunter2")
    assert stat.S_IMODE(os.stat(store).st_mode) == 0o600


def test_the_temp_file_does_not_survive_a_write(store):
    credentials.save(store, SERVICE, "viewer@example.com", "hunter2")
    assert not store.with_name(store.name + ".tmp").exists()


# ── how the environment gets there ─────────────────────────────────────────


def test_compose_hands_the_login_in_the_env_file_to_both_containers():
    """README, config.example.yml and this module all say the login can go in
    the .env beside docker-compose.yml. Compose reads .env only to fill in
    ${...} in the file, so a variable no service names never reaches either
    container: every download fails, and the add form says no login is set.
    Both need it — the fetch loop downloads with it, and the web container
    gates the add form and checks a source with it. Read as text, because the
    yaml module is stubbed in this suite."""
    from pathlib import Path

    compose = (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text(
        encoding="utf-8")
    loop, web = compose.split("\n  reefarr-web:", 1)
    for var in credentials.ENV_VARS[SERVICE]:
        line = f"- {var}=${{{var}:-}}"
        assert line in loop, f"the fetch loop doesn't get {var}"
        assert line in web, f"the web container doesn't get {var}"
        assert f"{var}:?" not in compose, "optional: the Settings page is the other way in"
