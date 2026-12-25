"""A manual grab of a 10 episode through the download queue, with the 10 login.

With the queue on, the fetch loop's grab_manual offers a grab to the queue as a
manual entry, and a child (`reefarr fetch-one`) downloads it later. A manual
entry has no source type, and it gets no new field for this either: nothing in
.downloads.json, the child's payload or its report says "log in". The child
decides it for itself when it downloads (fetchone._options), from the entry's
address and the config.yml it has just loaded: an address that is exactly a
10 episode's, while manual_grab.tenplay_login is on, gets the 10 login and
yt-dlp's allowed_extractors held to 10's extractor, looked up the way a
scheduled 10 entry's login is. Anything else gets the grab's own block alone.
"""

from __future__ import annotations

import json
import logging

import pytest

from test_fetchone import Child, FakeDownload, NOW, manual
from test_queue_runner import FakeQueue, grab_rig, payload as grab

from reefarr import credentials, downloads, fetchone, ytdlopts
from reefarr.config import ManualGrabSpec

EP = "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok"
USER = "viewer@example.com"
PASSWORD = "correct horse battery staple"


@pytest.fixture
def login(tmp_path, monkeypatch):
    """A 10 login in the credential file the child's config names, none in the
    environment, and a record of every time a login is looked up."""
    for var in credentials.ENV_VARS["10play"]:
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / "credentials.json"
    credentials.save(path, "10play", USER, PASSWORD)
    looked_up = []
    real_get = credentials.get
    monkeypatch.setattr(credentials, "get",
                        lambda *a, **k: looked_up.append(a) or real_get(*a, **k))
    return path, looked_up


def _child(tmp_path, on: bool, **kw) -> Child:
    child = Child(tmp_path, **kw)
    child.cfg.manual_grab = ManualGrabSpec(tenplay_login=on)
    return child


def _ten(**over) -> downloads.Payload:
    """A manual entry's payload for a 10 episode, as the pump sends it."""
    return manual(**{"source": "tenplay", "video_id": "1234", "url": EP, "ytdl": {}, **over})


# ── the child ──────────────────────────────────────────────────────────────


def test_with_the_switch_on_the_child_downloads_a_10_episode_with_the_login(tmp_path, login):
    child = _child(tmp_path, True)

    assert child.run(_ten()) == fetchone.EXIT_OK

    opts = child.download.calls[0]["cand"].ytdl_opts
    assert (opts["username"], opts["password"]) == (USER, PASSWORD)
    assert opts["allowed_extractors"] == ["10play"], \
        "nothing but 10's extractor may be handed the login, so a hand-off can't take it"
    assert PASSWORD not in json.dumps(child.report())


def test_the_entrys_own_block_still_comes_with_it(tmp_path, login):
    child = _child(tmp_path, True)

    child.run(_ten(ytdl={"format": "b"}))

    opts = child.download.calls[0]["cand"].ytdl_opts
    assert opts["format"] == "b" and opts["password"] == PASSWORD


def test_with_the_switch_off_it_downloads_with_the_entrys_block_alone(tmp_path, login):
    _, looked_up = login
    child = _child(tmp_path, False)

    assert child.run(_ten(ytdl={"format": "b"})) == fetchone.EXIT_OK

    assert child.download.calls[0]["cand"].ytdl_opts == ytdlopts.resolve({"format": "b"})
    assert looked_up == []


def test_a_switch_turned_off_after_the_paste_is_off_for_the_download(tmp_path, login):
    """The child reads config.yml for itself; a grab queued while it was on
    carries nothing that says so."""
    child = _child(tmp_path, True)
    child.cfg.manual_grab = ManualGrabSpec(tenplay_login=False)

    child.run(_ten())

    assert "password" not in child.download.calls[0]["cand"].ytdl_opts


@pytest.mark.parametrize("url", [
    # each passes the queue file's own check on an address (check_url), so a hand
    # edit of .downloads.json can put it in a manual entry
    "https://10.com.au.evil.example/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://cdn.10play.com.au/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://10.com.au:443/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://10.com.au./the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "http://10.com.au/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "https://10.com.au/the-loud-house/episodes/season-1/ep%2D1/tpv220616upbok",
    "https://10.COM.AU/the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    EP + "?next=https://evil.example/",
    EP + "#x",
    "https://evil.example/redirect?to=" + EP,
])
def test_with_the_switch_on_anything_else_gets_no_login_and_none_is_looked_up(
        tmp_path, login, url):
    _, looked_up = login
    child = _child(tmp_path, True)

    assert child.run(_ten(url=url)) == fetchone.EXIT_OK

    opts = child.download.calls[0]["cand"].ytdl_opts
    assert not any(k in opts for k in ("username", "password", "allowed_extractors"))
    assert looked_up == []


def test_a_failure_that_repeats_the_password_is_withheld(tmp_path, login, caplog):
    boom = RuntimeError(f"10 refused {PASSWORD}")
    child = _child(tmp_path, True, download=FakeDownload(raises=boom))

    with caplog.at_level(logging.DEBUG):
        assert child.run(_ten()) == fetchone.EXIT_FAILED

    assert ytdlopts.WITHHELD in child.report()["outcome"]["detail"]
    assert PASSWORD not in json.dumps(child.report())
    assert PASSWORD not in caplog.text


# ── from the paste to the child, with the login written down nowhere ───────


def test_the_queue_file_and_the_payload_carry_no_login_and_the_child_adds_it(
        tmp_path, monkeypatch, login):
    """grab_manual with the switch on offers the grab as a manual entry with
    the stored block alone. The entry is written to .downloads.json, read back,
    and sent to a child as its payload, and none of those holds the login; the
    child, given that payload, downloads with it."""
    path, _ = login
    queue = FakeQueue()
    runner, world = grab_rig(tmp_path, monkeypatch, queue)
    runner.cfg.manual_grab = ManualGrabSpec(tenplay_login=True)
    runner.cfg.credentials_file = path

    outcome = runner.grab_manual(grab(url=EP, source="tenplay", video_id="1234", ytdl={}))

    assert outcome["state"] == "queued", outcome
    assert world.downloads == [], "queued, so nothing is downloaded inline"
    [offer] = queue.offers
    assert (offer.origin, offer.source_type, offer.url, offer.ytdl) == ("manual", None, EP, {})

    stored = tmp_path / "downloads.json"
    assert downloads.store(stored, queue.snap)
    on_disk = stored.read_bytes()
    entry = downloads.load(stored, NOW).entries[offer.key]
    entry.token, entry.started_at = "0123456789abcdef", NOW
    sent = downloads.child_payload(entry, ())
    for secret in (USER, PASSWORD):
        assert secret.encode() not in on_disk
        assert secret.encode() not in sent
    assert EP.encode() in on_disk

    child = _child(tmp_path, True)
    child.cfg.credentials_file = path
    assert child.run(downloads.parse_payload(sent)) == fetchone.EXIT_OK

    assert child.download.calls[0]["cand"].ytdl_opts["password"] == PASSWORD
    assert PASSWORD not in json.dumps(child.report())
