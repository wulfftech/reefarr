"""A manual grab of a 10 episode downloaded inline by the fetch loop, with the 10 login.

With the download queue off (or draining), runner.grab_manual downloads a grab
in the loop's own process. With config.yml's manual_grab.tenplay_login on, an
address that is exactly a 10 episode's is downloaded with the 10 login and
yt-dlp's allowed_extractors held to 10's extractor (sources.manual_login);
anything else is downloaded as a pasted address always was, with its own stored
block and no login. The login goes on the download alone, never on anything a
grab writes down or says, and a failure that repeats it says it withheld.
"""

from __future__ import annotations

import json
import logging

import pytest

from test_manualgrab import _payload, _runner

from reefarr import credentials, ytdlopts
from reefarr.config import ManualGrabSpec

EP = "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok"
USER = "viewer@example.com"
PASSWORD = "correct horse battery staple"


def _ten(**kw):
    """A grab of a 10 episode, as the page queues one: the default client, so no block."""
    return _payload(**{"url": EP, "source": "tenplay", "video_id": "1234", "ytdl": {}, **kw})


@pytest.fixture
def loop(tmp_path, monkeypatch):
    """A Runner over the grab path's fakes, a 10 login in its credential file and
    none in the environment, and the switch to turn."""
    for var in credentials.ENV_VARS["10play"]:
        monkeypatch.delenv(var, raising=False)
    runner, fetched, imported = _runner(tmp_path, monkeypatch)
    runner.cfg.credentials_file = tmp_path / "credentials.json"
    credentials.save(runner.cfg.credentials_file, "10play", USER, PASSWORD)

    def switch(on: bool):
        runner.cfg.manual_grab = ManualGrabSpec(tenplay_login=on)

    return runner, fetched, switch


def test_with_the_switch_on_a_10_episode_is_downloaded_with_the_login(loop):
    runner, fetched, switch = loop
    switch(True)

    outcome = runner.grab_manual(_ten())

    assert outcome["state"] == "grabbed"
    [got] = fetched
    assert got["url"] == EP
    assert (got["opts"]["username"], got["opts"]["password"]) == (USER, PASSWORD)
    assert got["opts"]["allowed_extractors"] == ["10play"], \
        "nothing but 10's extractor may be handed the login, so a hand-off can't take it"


def test_the_grabs_own_block_still_comes_with_it(loop):
    runner, fetched, switch = loop
    switch(True)

    runner.grab_manual(_ten(ytdl={"format": "b"}))

    assert fetched[0]["opts"]["format"] == "b"
    assert fetched[0]["opts"]["password"] == PASSWORD


def test_with_the_switch_off_it_is_downloaded_with_no_login(loop):
    runner, fetched, switch = loop
    switch(False)

    runner.grab_manual(_ten())

    assert fetched[0]["opts"] == {}


def test_a_config_with_no_switch_at_all_is_off(loop):
    runner, fetched, _ = loop
    del runner.cfg.manual_grab

    runner.grab_manual(_ten())

    assert fetched[0]["opts"] == {}


@pytest.mark.parametrize("url", [
    "https://10.com.au.evil.example/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://www2.10.com.au/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://10.com.au:8443/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://10.com.au./the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://10.com.au/the-loud-house/episodes/season-1/ep%2D1/tpv220616upbok",
    "https://user:pass@10.com.au/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    EP + "?next=https://evil.example/",
    "https://evil.example/" + EP,
])
def test_with_the_switch_on_anything_else_is_downloaded_with_no_login(loop, url):
    """The queue file is hand-editable, so a grab can reach the loop with an
    address the page would have refused: the gate is asked again here."""
    runner, fetched, switch = loop
    switch(True)

    runner.grab_manual(_ten(url=url))

    assert fetched and not any(k in fetched[0]["opts"] for k in
                               ("username", "password", "allowed_extractors"))


def test_the_outcome_carries_no_login(loop):
    """What run_manual hands back is logged by the loop and recorded in
    .manual.json for the grab page's Recently."""
    runner, _, switch = loop
    switch(True)

    outcome = runner.run_manual(_ten())

    text = json.dumps(outcome)
    assert USER not in text and PASSWORD not in text


def test_a_grab_that_raises_with_the_password_in_it_withholds_it(loop, monkeypatch, caplog):
    runner, _, switch = loop
    switch(True)

    def boom(cand, *a, **k):
        raise OSError(f"cannot log in with {cand.ytdl_opts['password']}")
    monkeypatch.setattr("reefarr.runner.download", boom)

    with caplog.at_level(logging.DEBUG):
        outcome = runner.run_manual(_ten())

    assert outcome["state"] == "failed"
    assert outcome["detail"] == ytdlopts.WITHHELD
    assert PASSWORD not in caplog.text
    assert ytdlopts.WITHHELD in caplog.text


def test_a_grab_that_raises_with_no_secret_says_what_it_raised(loop, monkeypatch):
    runner, _, switch = loop
    switch(True)
    monkeypatch.setattr("reefarr.runner.download",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))

    outcome = runner.run_manual(_ten())

    assert outcome["detail"] == "OSError: disk full"


def test_the_password_is_withheld_before_the_detail_is_cut(loop, monkeypatch):
    """Cut first, a password straddling the cut would no longer be the whole
    password, and its first half would show on the page."""
    runner, _, switch = loop
    switch(True)
    monkeypatch.setattr("reefarr.runner.download",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("x" * 290 + PASSWORD)))

    outcome = runner.run_manual(_ten())

    assert outcome["detail"] == ytdlopts.WITHHELD
