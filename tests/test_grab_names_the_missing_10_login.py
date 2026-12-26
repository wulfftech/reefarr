"""A 10 address refused on Manual grab without the login says what it went without.

10's playback answers nobody who isn't logged in, and yt-dlp's own refusal doesn't say
which of three things is missing here: a login on Settings, the switch in config.yml, or an
address the login goes to. sources.login_wanted works out which, and the page puts it in
front of yt-dlp's words. The words are not pinned; which state is told from which is.
"""

from __future__ import annotations

import json
import types

import pytest

from test_web import _FakeSonarr, web_client  # noqa: F401

from reefarr import credentials, manualgrab
from reefarr import web as web_module
from reefarr.config import ManualGrabSpec
from reefarr.sources import login_wanted

EP = "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok"
USER, PASSWORD = "viewer@example.com", "correct horse battery staple"


@pytest.fixture(autouse=True)
def _no_login_in_the_environment(monkeypatch):
    for var in credentials.ENV_VARS["10play"]:
        monkeypatch.delenv(var, raising=False)


def _cfg(tmp_path, *, stored: bool, on: bool):
    path = tmp_path / "credentials.json"
    if stored:
        credentials.save(path, "10play", USER, PASSWORD)
    return types.SimpleNamespace(credentials_file=path, manual_grab=ManualGrabSpec(tenplay_login=on))


@pytest.mark.parametrize("stored, on, said", [
    (False, True, "unset"), (True, False, "off"), (False, False, "both"), (True, True, "")])
def test_it_is_the_login_the_switch_or_both(tmp_path, stored, on, said):
    assert login_wanted(_cfg(tmp_path, stored=stored, on=on), EP) == said


@pytest.mark.parametrize("url", [EP + "?autoplay=1", EP.replace("https", "http", 1),
                                 "https://10.com.au/the-loud-house", "https://10.COM.au./x"])
def test_with_both_set_an_address_the_login_does_not_go_to_is_what_is_wrong(tmp_path, url):
    assert login_wanted(_cfg(tmp_path, stored=True, on=True), url) == "address"


@pytest.mark.parametrize("url", ["https://www.youtube.com/watch?v=x14GvmeM1hk",
                                 "https://10.com.au.evil.example/x", "https://evil.example/10.com.au",
                                 "https://[", None])
def test_another_site_never_wants_10s_login(tmp_path, url):
    assert login_wanted(_cfg(tmp_path, stored=False, on=False), url) == ""


def _look(web_client, monkeypatch, tmp_path, url, *, stored, on):
    client, config_path, _ = web_client
    _FakeSonarr.series = []
    monkeypatch.setattr(manualgrab, "start_child", lambda argv: object())
    monkeypatch.setattr(manualgrab, "wait_or_kill", lambda *a: (0, json.dumps(
        {"info": None, "stored": {}, "reason": "refused by the site"}).encode()))
    made, cfg = _cfg(tmp_path, stored=stored, on=on), web_module.Config.load(config_path)
    cfg.manual_grab, cfg.credentials_file = made.manual_grab, made.credentials_file
    resp = client.post("/grab/look", data={"url": url})
    body = resp.get_data(as_text=True)
    assert resp.status_code == 400
    start = body.index('<p class="error">')
    return body[start:body.index("</p>", start)], body


def test_the_page_says_it_in_front_of_the_sites_own_refusal(web_client, monkeypatch, tmp_path):  # noqa: F811
    """Each state reads differently, the site's words are kept, and the login is not on the page."""
    plain, _ = _look(web_client, monkeypatch, tmp_path, "https://www.youtube.com/watch?v=x14GvmeM1hk",
                     stored=False, on=False)
    seen = {plain}
    for stored, on in ((False, False), (False, True), (True, False)):
        # a login stored by one turn is still there at the next, so the stored state goes last
        error, body = _look(web_client, monkeypatch, tmp_path, EP, stored=stored, on=on)
        assert "refused by the site" in error
        assert USER not in body and PASSWORD not in body
        seen.add(error)
    assert len(seen) == 4
    assert ("tenplay_login" in error), "the key the operator has to set"


def test_with_the_login_sent_the_sites_refusal_stands_alone(web_client, monkeypatch, tmp_path):  # noqa: F811
    logged_in, _ = _look(web_client, monkeypatch, tmp_path, EP, stored=True, on=True)
    elsewhere, _ = _look(web_client, monkeypatch, tmp_path, "https://www.youtube.com/watch?v=x14GvmeM1hk",
                         stored=True, on=True)
    assert logged_in == elsewhere
