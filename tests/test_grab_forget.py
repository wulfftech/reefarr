"""The Drop it button on the manual grab page says what happened to the grab.

/grab/forget redirects on what manualgrab.forget() did. Redirecting with
dropped=1 whatever it had done would say "Dropped" for a grab the fetch loop
had claimed in the seconds between the page drawing and the click: that grab
is downloading and the page would say it was gone. These tests pin the banner to the file: the
check-marked banner shows only when the key was in the queue and is not any more, and the
alert note when nothing was removed. They read which messages the top of the page carries,
by class and icon, and never their words.

The key arrives in a form field, and this page has no auth in front of it, so
it is hostile. It must only ever be looked up in a dict; the second half of the
file is what that promise looks like when somebody breaks it.
"""

from __future__ import annotations

import html
import json
import re

import pytest

from helpers import queued_grabs
from reefarr import manualgrab
from reefarr import web as web_module

from test_web import _rendered, web_client  # noqa: F401

# the messages above the page's heading, as (class, icon): the drop's check-marked
# banner, the alert note that nothing was removed, and the error that it would not write
DROPPED = [("banner", "check")]
GONE = [("note", "alert")]
NOT_WRITTEN = [("error", "x")]


def _grab(tvdb_id=81339, season=2, episode=6):
    return {"url": "https://www.youtube.com/watch?v=x14GvmeM1hk", "tvdb_id": tvdb_id,
            "season": season, "episode": episode, "series_title": "Mr Men",
            "episode_title": "Mr Dizzy"}


def _banners(body: str) -> list[tuple[str, str]]:
    """Every message the page leads with, in order, as (class, icon)."""
    head = _rendered(body).split("<h1>")[0]
    return re.findall(r'<p class="(banner|note|error)"><svg class="i"><use href="#i-([a-z-]+)">',
                      head)


def _drop_keys(body: str) -> list[str]:
    """The keys the Waiting list's Drop buttons post, unescaped."""
    return [html.unescape(v) for v in
            re.findall(r'action="/grab/forget">.*?name="key" value="([^"]*)"', _rendered(body), re.S)]


def _forget(client, key, **kw):
    return client.post("/grab/forget", data={"key": key}, follow_redirects=True, **kw)


def _answered(resp) -> list[str]:
    """Which answer the redirect after a drop carried."""
    return sorted(resp.request.args)


@pytest.fixture
def waiting(web_client):
    """The app with one grab waiting in the manual queue, and the file it is in."""
    client, config_path, _ = web_client
    cfg = web_module.Config.load(config_path)
    manualgrab.queue(cfg.manual_file, _grab())
    return client, cfg.manual_file, manualgrab.key_for(81339, 2, 6)


# ── manualgrab.forget ────────────────────────────────────────────────────


def test_forget_says_whether_it_removed_anything(tmp_path):
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab())
    key = manualgrab.key_for(81339, 2, 6)

    assert manualgrab.forget(path, key) == manualgrab.DROPPED
    assert manualgrab.forget(path, key) == manualgrab.ABSENT, "the second drop has nothing to remove"
    assert manualgrab.forget(tmp_path / "never-written.json", key) == manualgrab.ABSENT


def test_forget_on_a_claimed_grab_removes_nothing_and_leaves_the_file_alone(tmp_path):
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab())
    manualgrab.queue(path, _grab(episode=7))
    manualgrab.take(path)
    manualgrab.queue(path, _grab(episode=8))
    # rewritten compactly, which _store never does, so a write shows as a
    # change even though it would hold the same data
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8"))), encoding="utf-8")
    before = path.read_bytes()

    assert manualgrab.forget(path, manualgrab.key_for(81339, 2, 6)) == manualgrab.ABSENT

    assert path.read_bytes() == before, "a drop that removed nothing writes nothing"


def _replace_fails(monkeypatch):
    """/config full or read-only: the temp file may be written, the swap is not."""
    def refuse(src, dst):
        raise OSError("ro")
    monkeypatch.setattr(manualgrab.os, "replace", refuse)


def test_forget_that_cannot_write_is_not_a_miss(tmp_path, monkeypatch):
    """A failed write is a third answer. Reported as a miss, the page would say the
    loop had picked up a grab that was still queued and would be fetched."""
    path = tmp_path / "manual.json"
    manualgrab.queue(path, _grab())
    key = manualgrab.key_for(81339, 2, 6)
    _replace_fails(monkeypatch)

    assert manualgrab.forget(path, key) == manualgrab.UNWRITABLE

    assert [g["episode"] for g in queued_grabs(path)] == [6], "still queued"


# ── the banner ───────────────────────────────────────────────────────────


def test_dropping_a_waiting_grab_says_dropped(waiting):
    client, path, key = waiting

    resp = _forget(client, key)

    assert _answered(resp) == ["dropped"]
    assert _banners(resp.get_data(as_text=True)) == DROPPED
    assert queued_grabs(path) == []


def test_dropping_a_grab_the_loop_already_claimed_does_not_say_dropped(waiting):
    """The race: the page drew with the grab in its
    list, the fetch loop's take() claimed it, and then the button was pressed.
    The page must not say it was dropped; it is downloading."""
    client, path, _ = waiting
    page = client.get("/grab").get_data(as_text=True)
    # the key the page's own Drop button carries, not one rebuilt here
    [key] = _drop_keys(page)
    assert [g["episode"] for g in manualgrab.take(path)] == [6], "the loop's claim"

    resp = _forget(client, key)

    assert _answered(resp) == ["gone"]
    assert _banners(resp.get_data(as_text=True)) == GONE, "and no Dropped banner beside it"


def test_dropping_a_grab_the_file_will_not_release_says_it_is_still_queued(waiting, monkeypatch):
    """Neither Dropped nor the loop-has-it note: both would be false. The grab
    is still waiting and the next poll fetches it once the file can be written,
    and the page says so as an error, with the grab still in the list under it."""
    client, path, key = waiting
    _replace_fails(monkeypatch)

    resp = client.post("/grab/forget", data={"key": key})

    assert resp.status_code == 500
    body = resp.get_data(as_text=True)
    assert _banners(body) == NOT_WRITTEN
    assert _drop_keys(body) == [key], "still in the list, with its button"
    assert [g["episode"] for g in queued_grabs(path)] == [6]


@pytest.mark.parametrize("query", ["dropped=1", "gone=1", "queued=1", "dropped=1&gone=1&queued=1"])
def test_the_failed_drop_shows_only_its_error_whatever_the_address_says(waiting, monkeypatch, query):
    """The error page is rendered by the POST itself, so it reads the request's
    query string like any other render of the page. A form on another page can
    aim at an address carrying dropped or gone, and the page then said Dropped
    over the error that says nothing was."""
    client, path, key = waiting
    _replace_fails(monkeypatch)

    resp = client.post("/grab/forget?" + query, data={"key": key})

    assert resp.status_code == 500
    assert _banners(resp.get_data(as_text=True)) == NOT_WRITTEN


def test_dropping_the_same_grab_twice_only_says_dropped_once(waiting):
    """A double click, or the form resent by a reload."""
    client, _, key = waiting

    assert _banners(_forget(client, key).get_data(as_text=True)) == DROPPED
    assert _banners(_forget(client, key).get_data(as_text=True)) == GONE


def test_dropping_the_wrong_grab_leaves_the_right_one_and_says_so(waiting):
    client, path, _ = waiting

    resp = _forget(client, manualgrab.key_for(81339, 2, 7))

    assert _answered(resp) == ["gone"]
    assert _banners(resp.get_data(as_text=True)) == GONE
    assert [g["episode"] for g in queued_grabs(path)] == [6]


def test_the_banner_is_the_redirect_target_not_something_the_post_renders(waiting):
    """Post/redirect/get: the answer is in the Location so a reload
    of the page after it doesn't resend the form."""
    client, _, key = waiting

    assert _forget(client, key).request.path == "/grab"
    resp = client.post("/grab/forget", data={"key": key})
    assert resp.status_code == 302 and resp.headers["Location"].startswith("/grab?")


def test_a_hand_built_address_with_both_answers_says_only_one(web_client):
    """The answer travels in the address, so anybody can write both. The page
    doesn't contradict itself: Dropped wins, as the older of the two."""
    client, _, _ = web_client

    body = client.get("/grab?dropped=1&gone=1").get_data(as_text=True)

    assert _banners(body) == DROPPED


# ── a hostile key ────────────────────────────────────────────────────────

HOSTILE = [
    "",
    "../../etc/passwd",
    "..\\..\\Windows\\win.ini",
    "/etc/passwd",
    "C:\\Windows\\win.ini",
    "81339:2:6/../../x",
    "81339:2:6 ",
    " 81339:2:6",
    "81339:02:06",
    "81339:2:6\x00",
    "x" * 100_000,
    "\u0663\u0661:\u0662:\u0666",  # Arabic-Indic digits, which int() would read
    "\u202e../\U0001F600",  # a right-to-left override and an emoji
    "{}",
    "__proto__",
]


@pytest.mark.parametrize("key", HOSTILE, ids=lambda k: repr(k[:24]))
def test_a_hostile_key_is_only_ever_a_missed_lookup(waiting, key):
    """Nothing about the key reaches a path: it is a dict key and the answer is
    that there was nothing by that name. The real grab is still waiting, the
    banner is the plain one, and nothing new appears in the state directory."""
    client, path, real = waiting
    state_dir = path.parent
    before = sorted(p.name for p in state_dir.iterdir())

    resp = _forget(client, key)

    assert resp.status_code == 200
    assert _banners(resp.get_data(as_text=True)) == GONE
    assert [g["episode"] for g in queued_grabs(path)] == [6]
    assert real in json.loads(path.read_text(encoding="utf-8"))["queue"]
    assert sorted(p.name for p in state_dir.iterdir()) == before


def test_a_post_with_no_key_at_all_is_the_plain_nothing_to_drop(waiting):
    client, path, _ = waiting

    resp = client.post("/grab/forget", data={}, follow_redirects=True)

    assert _banners(resp.get_data(as_text=True)) == GONE
    assert len(queued_grabs(path)) == 1


def test_a_key_that_is_a_number_of_grabs_does_not_drop_them_by_prefix(waiting):
    """Exact match on the whole key: the tvdb id alone, or a prefix, is not the
    grab."""
    client, path, _ = waiting

    for key in ("81339", "81339:2", "81339:2:"):
        assert _banners(_forget(client, key).get_data(as_text=True)) == GONE, key
    assert len(queued_grabs(path)) == 1


# ── a queue somebody keyed by hand ───────────────────────────────────────


def _hand_keyed(path, key="custom"):
    """The file is hand-editable: an entry can sit under a key key_for() would
    not make for its fields."""
    path.write_text(json.dumps({"queue": {key: _grab()}, "outcomes": []}), encoding="utf-8")


def test_the_drop_button_carries_the_key_the_grab_is_filed_under(web_client):
    client, config_path, _ = web_client
    cfg = web_module.Config.load(config_path)
    _hand_keyed(cfg.manual_file)

    page = client.get("/grab").get_data(as_text=True)

    assert _drop_keys(page) == ["custom"], "not 81339:2:6, which nothing is filed under"


def test_dropping_a_hand_keyed_grab_from_its_own_button_drops_it(web_client):
    """The reverse of the race: the grab is still queued, so the page must not
    say the loop had picked it up, and it must actually go."""
    client, config_path, _ = web_client
    cfg = web_module.Config.load(config_path)
    _hand_keyed(cfg.manual_file)
    [key] = _drop_keys(client.get("/grab").get_data(as_text=True))

    resp = _forget(client, key)

    assert _answered(resp) == ["dropped"]
    assert _banners(resp.get_data(as_text=True)) == DROPPED
    assert queued_grabs(cfg.manual_file) == []


def test_a_key_in_the_file_that_is_markup_is_escaped_in_the_button_and_still_drops(web_client):
    """The Drop button's value is a key out of a hand-editable file, not one
    built from ints. It is text, and stays text: a quote or an
    angle bracket in it must not end the attribute or open a tag, and what the
    browser posts back (the unescaped value) must be the key the file has."""
    client, config_path, _ = web_client
    cfg = web_module.Config.load(config_path)
    hostile = "\"><script>alert(1)</script>&amp;'x"
    _hand_keyed(cfg.manual_file, key=hostile)

    page = client.get("/grab").get_data(as_text=True)

    rendered = _rendered(page)
    assert "<script>alert" not in rendered, "the key's tag was not written out raw"
    assert 'value=""><' not in rendered, "and its quote did not end the attribute"
    values = re.findall(r'action="/grab/forget">.*?name="key" value="([^"]*)"', rendered, re.S)
    assert [html.unescape(v) for v in values] == [hostile], "the round trip"
    assert _banners(_forget(client, html.unescape(values[0])).get_data(as_text=True)) == DROPPED
    assert queued_grabs(cfg.manual_file) == []


def test_pending_keyed_gives_the_files_keys_oldest_first(tmp_path):
    path = tmp_path / "manual.json"
    path.write_text(json.dumps({"queue": {
        "b": {**_grab(episode=2), "requested": "2026-09-01T00:00:02"},
        "a": {**_grab(episode=1), "requested": "2026-09-01T00:00:01"},
    }}), encoding="utf-8")

    assert [(k, g["episode"]) for k, g in manualgrab.pending_keyed(path)] == [("a", 1), ("b", 2)]
    assert [g["episode"] for g in queued_grabs(path)] == [1, 2]
