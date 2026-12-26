"""The Manual grab page's look-up of a pasted 10 episode, with the 10 login.

The look-up runs in a child (`reefarr probe-one`, manualgrab.probe_within), and
10's playback answers nobody who isn't logged in, so before this a 10 episode
couldn't even be looked up. With config.yml's manual_grab.tenplay_login on, the
web process tells the child where the login is kept (never the login), and the
child reads it there for an address that is exactly a 10 episode's and for
nothing else (sources.episode_login, whose hostile addresses are
test_tenplay_episode_address's). These pin both halves: what the web process
sends, and what the child does with it.

The child is driven in-process here (answer_probe, probe_child_main), with
yt-dlp's YoutubeDL replaced by a recorder, so what is pinned is exactly the
options yt-dlp would be constructed with.
"""

from __future__ import annotations

import io
import json
import logging
import os
import signal

import pytest

from test_manualgrab import _ep
from test_web import _FakeSonarr, web_client  # noqa: F401 — a fixture

from reefarr import credentials, manualgrab, ytdlopts
from reefarr import web as web_module
from reefarr.config import ManualGrabSpec
from reefarr.sources import base

EP = "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok"
# the address the same page has had since 10 rebuilt its site in December 2026
NEW_EP = "https://10.com.au/show/the-loud-house/season-1/episodes/video/tpv220616upbok"
USER = "viewer@example.com"
PASSWORD = "correct horse battery staple"

# addresses that pass the grab page's own check (check_url), so each reaches the
# look-up, and that are not exactly a 10 episode's
NOT_AN_EPISODE = [
    "https://10.com.au.evil.example/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://api.10.com.au/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://10.com.au:443/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://10.com.au./the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "http://10.com.au/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://10.com.au/the-loud-house/episodes/season-1/ep%2D1/tpv220616upbok",
    EP + "?next=https://evil.example/",
    EP + "#t=1",
    "https://10.com.au/the-loud-house",
    "https://www.youtube.com/watch?v=x14GvmeM1hk",
]


@pytest.fixture
def login(tmp_path, monkeypatch):
    """A 10 login in a credential file, none in the environment, and a record of
    every time anything looks a login up."""
    for var in credentials.ENV_VARS["10play"]:
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / "credentials.json"
    credentials.save(path, "10play", USER, PASSWORD)
    looked_up = []
    real_get = credentials.get
    monkeypatch.setattr(credentials, "get",
                        lambda *a, **k: looked_up.append(a) or real_get(*a, **k))
    return path, looked_up


class Recorder:
    """yt-dlp's YoutubeDL as probe_or_reason uses it: every option dict it is
    built with, and an answer per extract_info (an info dict, or an exception)."""

    built: list[dict] = []
    answers: list = []

    def __init__(self, opts):
        self.opts = opts
        type(self).built.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def extract_info(self, url, download=False):
        answer = type(self).answers.pop(0) if type(self).answers else {"title": "t", "id": "i"}
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def ydl(monkeypatch):
    Recorder.built, Recorder.answers = [], []
    monkeypatch.setattr(base, "YoutubeDL", Recorder)
    return Recorder


def _logged_in(opts: dict) -> bool:
    return "username" in opts or "password" in opts


# ── the child ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("url", [EP, NEW_EP])
def test_a_10_episode_is_probed_once_with_the_login_locked_to_10s_extractor(login, ydl, url):
    path, _ = login

    answer = manualgrab.answer_probe(url, 10, credentials_file=str(path))

    [opts] = ydl.built
    assert (opts["username"], opts["password"]) == (USER, PASSWORD)
    assert opts["allowed_extractors"] == ["10play"]
    assert "extractor_args" not in opts, "a player client is YouTube's, never asked of 10"
    assert opts["socket_timeout"] == 10
    assert answer == {"info": {"title": "t", "id": "i"}, "stored": {}, "reason": ""}


def test_a_10_episode_that_10_refuses_is_still_asked_once(login, ydl):
    """Five clients would be five logins wherever yt-dlp's token cache is empty,
    and with a wrong password five refused logins a paste."""
    path, _ = login
    ydl.answers = [base.DownloadError("ERROR: [10play] tpv220616upbok: Invalid username/password")]

    answer = manualgrab.answer_probe(EP, 10, credentials_file=str(path))

    assert len(ydl.built) == 1
    assert answer["info"] is None and "Invalid username/password" in answer["reason"]


@pytest.mark.parametrize("url", NOT_AN_EPISODE)
def test_anything_else_is_looked_up_as_it_always_was_with_no_login_read(login, ydl, url):
    """Every client, as before the switch, and no login anywhere near it: the
    address is judged before the credential file is opened."""
    path, looked_up = login
    ydl.answers = [base.DownloadError("ERROR: [generic] x: nope")] * len(manualgrab.PLAYER_CLIENTS)

    manualgrab.answer_probe(url, 10, credentials_file=str(path))

    assert len(ydl.built) == len(manualgrab.PLAYER_CLIENTS)
    assert not any(_logged_in(opts) for opts in ydl.built)
    assert not any("allowed_extractors" in opts for opts in ydl.built)
    assert looked_up == []


def test_no_credential_file_is_no_login_even_for_a_10_episode(login, ydl):
    """What the web sends while manual_grab.tenplay_login is off."""
    _, looked_up = login
    ydl.answers = [base.DownloadError("ERROR: [10play] x: Login required")] * 5

    manualgrab.answer_probe(EP, 10, credentials_file=None)

    assert not any(_logged_in(opts) for opts in ydl.built)
    assert looked_up == []


def test_a_redirect_off_10s_extractor_cant_take_the_login_with_it(login, ydl):
    """yt-dlp offers a login in its options to every extractor that can log in, and
    a hand-off (url_result) from 10's extractor to another site's address is
    extracted again by whichever extractor takes that address. So no YoutubeDL
    holding the login is built without allowed_extractors naming 10's alone:
    with it, yt-dlp 2026.08.19 refuses the hand-off ("No suitable extractor
    found") and never initialises another extractor, checked offline against
    the real yt-dlp when this was written. The refusal comes back as the
    look-up's reason, with the login nowhere in it."""
    path, _ = login
    ydl.answers = [base.DownloadError(
        "ERROR: No suitable extractor found for URL https://www.youtube.com/watch?v=x14GvmeM1hk")]

    answer = manualgrab.answer_probe(EP, 10, credentials_file=str(path))

    held = [opts for opts in ydl.built if _logged_in(opts)]
    assert held and all(opts["allowed_extractors"] == ["10play"] for opts in held)
    assert "No suitable extractor" in answer["reason"]
    assert PASSWORD not in json.dumps(answer) and USER not in json.dumps(answer)


def test_what_10_says_back_with_the_password_in_it_is_withheld(login, ydl, caplog):
    path, _ = login
    ydl.answers = [base.DownloadError(f"ERROR: [10play] tpv220616upbok: {PASSWORD} refused")]

    with caplog.at_level(logging.DEBUG):
        answer = manualgrab.answer_probe(EP, 10, credentials_file=str(path))

    assert answer["reason"] == ytdlopts.WITHHELD
    assert PASSWORD not in caplog.text


def test_a_yt_dlp_exception_with_the_password_in_it_is_withheld(login, monkeypatch, caplog):
    """The other way a probe ends: yt-dlp raising something that isn't a
    DownloadError. Its traceback goes to the log and its text to the page."""
    path, _ = login

    class Refused(Exception):
        pass
    Refused.__module__ = "yt_dlp.networking.exceptions"

    def probe(url, timeout, login):
        raise Refused(f"refused {login['password']}")
    monkeypatch.setattr(manualgrab, "probe_logged_in", probe)

    with caplog.at_level(logging.DEBUG):
        answer = manualgrab.answer_probe(EP, 10, credentials_file=str(path))

    assert answer["reason"] == ytdlopts.WITHHELD
    assert PASSWORD not in caplog.text
    assert ytdlopts.WITHHELD in caplog.text, "the traceback is withheld whole"


# ── the child's request ────────────────────────────────────────────────────


@pytest.fixture
def child(monkeypatch, tmp_path):
    """probe_child_main past its request check, made safe to run in-process:
    what answer_probe was asked, and the answer written to a file."""
    seen = {}
    sink = open(tmp_path / "answer", "wb")
    real_dup = os.dup
    monkeypatch.setattr(os, "dup", lambda fd: real_dup(sink.fileno()))
    monkeypatch.setattr(os, "dup2", lambda *a: None)
    monkeypatch.setattr(manualgrab, "guard_memory", lambda limit: None)
    monkeypatch.setattr(signal, "SIGALRM", 14, raising=False)
    monkeypatch.setattr(signal, "alarm", lambda n: None, raising=False)
    monkeypatch.setattr(manualgrab, "answer_probe",
                        lambda url, timeout, credentials_file=None:
                        seen.update(url=url, credentials_file=credentials_file) or {"ok": 1})
    yield seen
    sink.close()


def _ask(**request) -> int:
    body = {"url": EP, "timeout": 5, "lifetime": 20, **request}
    return manualgrab.probe_child_main(io.BytesIO(json.dumps(body).encode()))


def test_the_child_takes_where_the_login_is_from_its_request(child):
    assert _ask(credentials_file="/config/.credentials.json") == 0
    assert child == {"url": EP, "credentials_file": "/config/.credentials.json"}


@pytest.mark.parametrize("request_", [{}, {"credentials_file": None}], ids=["absent", "null"])
def test_a_request_without_one_is_a_look_up_with_no_login(child, request_):
    assert _ask(**request_) == 0
    assert child["credentials_file"] is None


@pytest.mark.parametrize("value", [7, True, ["/config/.credentials.json"], {"path": "x"}])
def test_a_credentials_file_that_isnt_text_is_no_request(child, capsys, value):
    assert _ask(credentials_file=value) == 2
    assert child == {}
    assert "no usable request" in capsys.readouterr().err


# ── the web process ────────────────────────────────────────────────────────


def _loud_house():
    _FakeSonarr.series = [{"tvdbId": 338186, "title": "The Loud House", "id": 50, "monitored": True}]
    _FakeSonarr.episodes_by_series_id = {50: [_ep(1, 1, "Left in the Dark"),
                                             _ep(1, 2, "Get the Message")]}


@pytest.fixture
def sent(monkeypatch):
    """What the web process hands the look-up child, caught where it would go
    down the pipe, and the child's answer for a 10 episode."""
    requests = []

    def fake_wait(proc, request, budget, what):
        requests.append(request)
        return 0, json.dumps({"info": {"title": "S1 Ep. 1 - Left in the Dark", "id": "1234",
                                       "duration": 1290, "extractor_key": "TenPlay"},
                              "stored": {}, "reason": ""}).encode()

    monkeypatch.setattr(manualgrab, "start_child", lambda argv: object())
    monkeypatch.setattr(manualgrab, "wait_or_kill", fake_wait)
    return requests


def _switch(config_path, on: bool, credentials_file):
    cfg = web_module.Config.load(config_path)
    cfg.manual_grab = ManualGrabSpec(tenplay_login=on)
    cfg.credentials_file = credentials_file
    return cfg


@pytest.mark.parametrize("url", [EP, NEW_EP])
def test_with_the_switch_on_the_child_is_told_where_the_login_is(web_client, sent, login, url):
    client, config_path, _ = web_client
    path, looked_up = login
    _loud_house()
    _switch(config_path, True, path)

    resp = client.post("/grab/look", data={"url": url})
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200, body
    [request] = sent
    assert json.loads(request)["credentials_file"] == str(path)
    for secret in (USER, PASSWORD):
        assert secret.encode() not in request
        assert secret not in body
    assert looked_up == [], "the web process never reads the login; the child does"
    assert "Left in the Dark" in body


def test_with_the_switch_off_the_child_is_told_nothing(web_client, sent, login):
    client, config_path, _ = web_client
    path, looked_up = login
    _loud_house()
    _switch(config_path, False, path)

    client.post("/grab/look", data={"url": EP})

    [request] = sent
    assert "credentials_file" not in json.loads(request), "the request it always was"
    assert looked_up == []


def test_a_config_with_no_switch_at_all_tells_it_nothing(web_client, sent):
    """The shipped state: nothing in config.yml, nothing sent."""
    client, _, _ = web_client
    _loud_house()

    client.post("/grab/look", data={"url": EP})

    [request] = sent
    assert "credentials_file" not in json.loads(request), "the request it always was"
