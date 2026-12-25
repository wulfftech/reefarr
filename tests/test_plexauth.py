"""Signing Reefarr in to Plex from Settings (reefarr/plexauth.py and its routes).

A PIN from plex.tv, the browser sent to app.plex.tv to sign in and approve Reefarr, and back: the
PIN's token and the account's own server kept in a file of their own at 0600. The password is never
typed into Reefarr, the token never drawn on a page, and PLEX_TOKEN in .env wins.
"""

from __future__ import annotations

import os
import re
import stat
from urllib.parse import parse_qs, urlparse

import pytest

from reefarr import plex, plexauth
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import _text
from test_web import web_client  # noqa: F401

TOKEN = "signed-in-token-1"
RESOURCES = [
    {"name": "Friend's", "provides": "server", "owned": False, "clientIdentifier": "friend1",
     "connections": [{"address": "10.0.0.9", "port": 32400, "local": True, "relay": False}]},
    {"name": "Player", "provides": "client,player", "owned": True, "clientIdentifier": "phone1",
     "connections": [{"address": "192.0.2.30", "port": 32500, "local": True, "relay": False}]},
    {"name": "Home", "provides": "server", "owned": True, "clientIdentifier": "abc123",
     "connections": [
         {"address": "203.0.113.5", "port": 32400, "local": False, "relay": False},
         {"address": "relay.plex", "port": 8443, "local": True, "relay": True},
         {"address": "192.0.2.20", "port": 32400, "local": True, "relay": False}]},
]


class Resp:
    def __init__(self, body, status=200):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


class PlexTv:
    """plex.tv, as far as the sign-in asks."""

    def __init__(self, token=TOKEN, resources=RESOURCES, pin=None):
        self.asked = []
        self.token, self.resources = token, resources
        self.pin = pin if pin is not None else {"id": 42, "code": "abcd1234"}

    def post(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        self.asked.append(("post", url, params, headers))
        return Resp(self.pin, 201)

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        self.asked.append(("get", url, params, headers))
        if url.endswith("/api/v2/pins/42"):
            return Resp({"id": 42, "authToken": self.token})
        if url.endswith("/api/v2/resources"):
            if isinstance(self.resources, Exception):
                raise self.resources
            return Resp(self.resources)
        return Resp({}, 404)


# ── the module ───────────────────────────────────────────────────────────────


def test_the_client_identifier_is_made_once_and_kept(tmp_path):
    path = tmp_path / ".plex.json"
    first = plexauth.client_id(path)
    assert plexauth.client_id(path) == first and re.fullmatch(r"[A-Za-z0-9\-]{8,64}", first)


def test_a_pin_is_asked_for_as_reefarr_and_the_browser_sent_to_sign_in_with_it(tmp_path):
    path, tv = tmp_path / ".plex.json", PlexTv()
    pin = plexauth.start(path, tv)
    assert pin == {"id": 42, "code": "abcd1234"}
    (_, url, params, headers), = tv.asked
    assert url == "https://plex.tv/api/v2/pins" and params == {"strong": "true"}
    assert headers["X-Plex-Client-Identifier"] == plexauth.client_id(path)
    got = urlparse(plexauth.auth_url(path, pin["code"], "http://reefarr:8600/back"))
    assert f"{got.scheme}://{got.netloc}" == "https://app.plex.tv"
    asked = parse_qs(got.fragment.lstrip("?"))
    assert asked["code"] == ["abcd1234"] and asked["clientID"] == [plexauth.client_id(path)]
    assert asked["forwardUrl"] == ["http://reefarr:8600/back"]


@pytest.mark.parametrize("pin", [{"id": "42", "code": "abc"}, {"id": 42, "code": "a b"}, {"id": 0, "code": "a"},
                                 {"id": True, "code": "a"}, {"code": "a"}, [1]])
def test_a_pin_that_is_not_one_is_refused(tmp_path, pin):
    with pytest.raises(RuntimeError):
        plexauth.start(tmp_path / ".plex.json", PlexTv(pin=pin))


def test_an_approved_pin_keeps_the_token_and_the_accounts_own_server_at_0600(tmp_path):
    path, tv = tmp_path / ".plex.json", PlexTv()
    assert plexauth.finish(path, {"id": 42, "code": "abcd1234"}, tv)
    assert plexauth.account(path, {}) == {"url": "http://192.0.2.20:32400", "token": TOKEN}
    assert plexauth.status(path, {}) == {"from_env": False, "signed_in": True, "server": "Home"}
    resources = [a for a in tv.asked if a[1].endswith("/resources")]
    assert resources and resources[0][3]["X-Plex-Token"] == TOKEN
    assert not any(TOKEN in a[1] or TOKEN in str(a[2]) for a in tv.asked), "the token is never in a URL"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("token", [None, "", "short", "has space in it", 12345678])
def test_a_pin_not_yet_approved_keeps_nothing(tmp_path, token):
    path = tmp_path / ".plex.json"
    assert not plexauth.finish(path, {"id": 42, "code": "abcd1234"}, PlexTv(token=token))
    assert plexauth.status(path, {})["signed_in"] is False


@pytest.mark.parametrize("resources", [[], OSError("down"), {"not": "a list"}, [
    {**RESOURCES[2], "connections": [{"address": "192.0.2.20", "port": "32400", "local": True}]}], [
    {**RESOURCES[2], "connections": [{"address": "a/b", "port": 32400, "local": True}]}], [
    {**RESOURCES[2], "clientIdentifier": "../x"}], [{**RESOURCES[2], "owned": "true"}]])
def test_signed_in_with_no_server_found_keeps_the_token_without_one(tmp_path, resources):
    path = tmp_path / ".plex.json"
    assert plexauth.finish(path, {"id": 42, "code": "abcd1234"}, PlexTv(resources=resources))
    assert plexauth.account(path, {}) == {"url": None, "token": TOKEN}
    assert plexauth.status(path, {})["server"] is None


def test_an_owned_server_with_a_bad_identifier_is_passed_over_for_the_next(tmp_path):
    path = tmp_path / ".plex.json"
    bad = {**RESOURCES[2], "name": "Bad", "clientIdentifier": "../x"}
    assert plexauth.finish(path, {"id": 42, "code": "abcd1234"}, PlexTv(resources=[bad, RESOURCES[2]]))
    assert plexauth.status(path, {})["server"] == "Home"


def test_signing_out_drops_the_token_and_server_and_keeps_the_device(tmp_path):
    path = tmp_path / ".plex.json"
    plexauth.finish(path, {"id": 42, "code": "abcd1234"}, PlexTv())
    device = plexauth.client_id(path)
    plexauth.clear(path)
    assert plexauth.account(path, {}) == {"url": None, "token": None}
    assert plexauth.client_id(path) == device


def test_the_environment_wins_over_the_signed_in_account(tmp_path):
    path = tmp_path / ".plex.json"
    plexauth.finish(path, {"id": 42, "code": "abcd1234"}, PlexTv())
    env = {"PLEX_URL": "http://other:32400", "PLEX_TOKEN": "env-token-123"}
    assert plexauth.account(path, env) == {"url": "http://other:32400", "token": "env-token-123"}
    assert plexauth.status(path, env)["from_env"] is True


@pytest.mark.parametrize("raw", ['{"token": "a b", "server": {"name": "x", "url": "http://h:1", "machine": "m"}}',
                                 '{"token": "' + TOKEN + '", "server": {"name": "x", "url": "javascript:x", "machine": "m"}}',
                                 "[[[[", '{"token": 5}'])
def test_a_file_that_is_not_what_was_written_gives_no_url_or_token_it_should_not(tmp_path, raw):
    path = tmp_path / ".plex.json"
    path.write_text(raw, encoding="utf-8")
    got = plexauth.account(path, {})
    assert got["url"] is None and got["token"] in (None, TOKEN)


# ── the routes ───────────────────────────────────────────────────────────────


@pytest.fixture
def tv(monkeypatch):
    """plex.tv faked for the routes, and no Plex in the environment."""
    fake = PlexTv()
    monkeypatch.setattr(plexauth, "requests", fake)
    monkeypatch.delenv("PLEX_TOKEN", raising=False)
    monkeypatch.delenv("PLEX_URL", raising=False)
    return fake


def test_sign_in_sends_the_browser_to_plex_and_coming_back_signs_in(tv, settings_client, tmp_path):  # noqa: F811
    client, _ = settings_client
    resp = client.post("/settings/plex/sign-in")
    assert resp.status_code == 303 and resp.headers["Location"].startswith("https://app.plex.tv/auth#?")
    forward = parse_qs(urlparse(resp.headers["Location"]).fragment.lstrip("?"))["forwardUrl"][0]
    assert urlparse(forward).path == "/settings/plex/signed-in"
    back = client.get("/settings/plex/signed-in")
    assert back.status_code == 303 and "plex=in" in back.headers["Location"]
    page = _text(client.get("/settings?block=plex"))
    assert "Home" in page and TOKEN not in page and "/settings/plex/sign-out" in page
    assert "/settings/plex/sign-in" not in page
    # and out again
    assert "plex=out" in client.post("/settings/plex/sign-out").headers["Location"]
    page = _text(client.get("/settings?block=plex"))
    assert "/settings/plex/sign-in" in page and "Home" not in page


def test_coming_back_with_no_sign_in_started_signs_nothing_in(tv, settings_client):  # noqa: F811
    client, _ = settings_client
    back = client.get("/settings/plex/signed-in")
    assert "plex=failed" in back.headers["Location"]
    assert not any(a[1].endswith("/pins/42") for a in tv.asked)
    assert "/settings/plex/sign-in" in _text(client.get("/settings?block=plex&plex=failed"))


def test_coming_back_before_approving_says_it_failed_and_the_sign_in_can_finish_later(tv, settings_client):  # noqa: F811
    client, _ = settings_client
    client.post("/settings/plex/sign-in")
    tv.token = None
    assert "plex=failed" in client.get("/settings/plex/signed-in").headers["Location"]
    tv.token = TOKEN
    assert "plex=in" in client.get("/settings/plex/signed-in").headers["Location"]


def test_a_sign_in_that_took_too_long_is_not_finished(tv, settings_client, monkeypatch):  # noqa: F811
    client, _ = settings_client
    client.post("/settings/plex/sign-in")
    now = __import__("time").monotonic()
    monkeypatch.setattr("reefarr.web.time.monotonic", lambda: now + plexauth.PIN_LIFE + 1)
    assert "plex=failed" in client.get("/settings/plex/signed-in").headers["Location"]


def test_plex_tv_unreachable_says_the_sign_in_failed(tv, settings_client, monkeypatch):  # noqa: F811
    client, _ = settings_client

    def down(*a, **k):
        raise OSError("down")
    monkeypatch.setattr(tv, "post", down)
    resp = client.post("/settings/plex/sign-in")
    assert resp.status_code == 303 and "plex=failed" in resp.headers["Location"]


def test_with_the_token_in_env_there_is_no_sign_in(tv, settings_client, monkeypatch):  # noqa: F811
    client, _ = settings_client
    monkeypatch.setenv("PLEX_TOKEN", "env-token-123")
    assert "plex=env" in client.post("/settings/plex/sign-in").headers["Location"]
    assert tv.asked == []
    page = _text(client.get("/settings?block=plex"))
    assert "/settings/plex/sign-in" not in page and "env-token-123" not in page


def test_signed_in_the_verification_page_links_without_a_restart(tv, settings_client, tmp_path, monkeypatch):  # noqa: F811
    from test_verify_page_files import _by_episode, _page, _setup
    from test_plex import _build, _href
    from test_verify_page import _cell
    monkeypatch.setattr(plex.Plex, "_look_up", lambda self, tvdb: {(6, 14): plex.link(self._token[:6] + "x", "701")})
    client, _, _ = _setup(settings_client, tmp_path, _build)
    (row,) = _by_episode(_page(client), "6x14")
    assert not _href(_cell(row, "Title")), "not signed in: no link"
    client.post("/settings/plex/sign-in")
    client.get("/settings/plex/signed-in")
    (row,) = _by_episode(_page(client), "6x14")
    assert _href(_cell(row, "Title")), "signed in: a link, with nothing restarted"
