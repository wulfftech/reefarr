"""The verification page's links to play an episode in Plex (reefarr/plex.py).

Plex is asked for its machine id, the show whose Guids hold the series' TVDB id, and that show's
episodes by season and number. The page never waits on it long, never shows a link without both
PLEX_URL and PLEX_TOKEN, and the token never goes in a URL.
"""

from __future__ import annotations

import threading

import pytest

from reefarr import plex
from reefarr.verify import state
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import _cell, _text
from test_verify_page_files import _by_episode, _page, _row, _season, _setup
from test_web import web_client  # noqa: F401

URL, TOKEN = "http://plex.test:32400", "tok-123"
SHOWS = [{"ratingKey": "50", "Guid": [{"id": "imdb://tt1"}, {"id": "tvdb://999"}]},
         {"ratingKey": "70", "Guid": [{"id": "tvdb://75886"}]}]
LEAVES = [{"ratingKey": "701", "parentIndex": 6, "index": 14},
          {"ratingKey": "702", "parentIndex": 6, "index": 11},
          {"ratingKey": "x9", "parentIndex": 6, "index": 12},      # not a key: left out
          {"ratingKey": "703", "parentIndex": "6", "index": 13}]   # not a number: left out


class Resp:
    def __init__(self, body, status=200):
        self.status_code, self._body = status, body
        self.content = b"{}"

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class Server:
    """Plex, as far as the look-up asks: every request kept, an answer for each path."""

    def __init__(self, **over):
        self.asked = []
        self.answers = {
            "/identity": {"MediaContainer": {"machineIdentifier": "abc123"}},
            "/library/sections": {"MediaContainer": {"Directory": [
                {"key": "1", "type": "movie"}, {"key": "x", "type": "show"}, {"key": "2", "type": "show"}]}},
            "/library/sections/2/all": {"MediaContainer": {"Metadata": SHOWS}},
            "/library/metadata/70/allLeaves": {"MediaContainer": {"Metadata": LEAVES}},
            **over}
        self.gate = None

    def get(self, url, params=None, timeout=None, allow_redirects=True, headers=None):
        self.asked.append({"url": url, "params": params, "headers": headers,
                           "timeout": timeout, "redirects": allow_redirects})
        if self.gate is not None:
            self.gate.wait(5)
        path = url[len(URL):]
        got = self.answers.get(path)
        if isinstance(got, Exception):
            raise got
        if isinstance(got, Resp):
            return got
        return Resp(got) if got is not None else Resp({}, 404)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _plex(server, clock=None):
    return plex.Plex(URL, TOKEN, session=server, clock=clock or Clock())


# ── turning it on ────────────────────────────────────────────────────────────


def _links(tmp_path, env, server=None):
    return plex.Links(tmp_path / ".plex.json", env=env, session=server or Server())


@pytest.mark.parametrize("env", [{}, {"PLEX_URL": URL}, {"PLEX_TOKEN": TOKEN},
                                 {"PLEX_URL": " ", "PLEX_TOKEN": TOKEN}, {"PLEX_URL": URL, "PLEX_TOKEN": ""}])
def test_it_takes_both_a_url_and_a_token(tmp_path, env):
    server = Server()
    assert _links(tmp_path, env, server).episodes(75886) == {} and server.asked == []


@pytest.mark.parametrize("url", ["ftp://plex:32400", "http://user:pw@plex:32400", "http://plex:32400/web",
                                 "http://plex:32400?x=1", "plex:32400", "http://plex:32400#a", "javascript:x"])
def test_a_url_that_is_not_a_bare_server_address_gives_no_links(tmp_path, url):
    server = Server()
    assert _links(tmp_path, {"PLEX_URL": url, "PLEX_TOKEN": TOKEN}, server).episodes(75886) == {}
    assert server.asked == []


def test_a_server_address_gives_links(tmp_path):
    for url in (URL, URL + "/"):
        assert _links(tmp_path, {"PLEX_URL": url, "PLEX_TOKEN": TOKEN}).episodes(75886)


def test_a_signed_in_account_gives_links_and_the_environment_wins_over_it(tmp_path):
    import json
    (tmp_path / ".plex.json").write_text(json.dumps({
        "client_id": "reefarr-client-1", "token": "signed-in-token",
        "server": {"name": "Home", "url": URL, "machine": "abc123"}}), encoding="utf-8")
    server = Server()
    links = _links(tmp_path, {}, server)
    assert links.episodes(75886)
    assert {a["headers"]["X-Plex-Token"] for a in server.asked} == {"signed-in-token"}
    server.asked.clear()
    links.env = {"PLEX_TOKEN": TOKEN}
    assert links.episodes(75886), "a change of token is asked afresh, not served from what was kept"
    assert server.asked and {a["headers"]["X-Plex-Token"] for a in server.asked} == {TOKEN}
    (tmp_path / ".plex.json").unlink()
    links.env = {}
    assert links.episodes(75886) == {}, "signed out: no links"


# ── the look-up ──────────────────────────────────────────────────────────────


def test_each_episode_is_linked_by_its_season_and_number():
    links = _plex(Server()).episodes(75886)
    assert sorted(links) == [(6, 11), (6, 14)]
    assert links[(6, 14)] == plex.link("abc123", "701")
    assert "abc123" in links[(6, 14)] and "%2Flibrary%2Fmetadata%2F701" in links[(6, 14)]
    assert links[(6, 14)].startswith("https://app.plex.tv/")


@pytest.mark.parametrize("tvdb", [7588, 5886, 758860])
def test_a_show_is_found_by_its_whole_tvdb_id_and_not_by_part_of_another(tvdb):
    assert _plex(Server()).episodes(tvdb) == {}


def test_a_show_plex_has_not_got_has_no_links():
    server = Server()
    assert _plex(server).episodes(12345) == {}
    assert not any("allLeaves" in a["url"] for a in server.asked)


@pytest.mark.parametrize("tvdb", [None, 0, -4, "75886", 1.5, True])
def test_a_series_with_no_tvdb_id_asks_nothing(tvdb):
    server = Server()
    assert _plex(server).episodes(tvdb) == {} and server.asked == []


def test_the_token_goes_in_a_header_and_never_in_a_url():
    server = Server()
    p = _plex(server)
    p.episodes(75886)
    assert server.asked and all(a["headers"]["X-Plex-Token"] == TOKEN for a in server.asked)
    assert not any(TOKEN in a["url"] or TOKEN in str(a["params"]) for a in server.asked)
    assert TOKEN not in repr(p) and TOKEN not in str(p)
    assert all(a["redirects"] is False and a["timeout"] for a in server.asked)


@pytest.mark.parametrize("over", [
    {"/identity": Resp({}, 401)},
    {"/identity": Resp({"MediaContainer": {"machineIdentifier": "abc123"}}, 401)},
    {"/identity": {"MediaContainer": {"machineIdentifier": "a/b"}}},
    {"/identity": OSError("down")},
    {"/library/sections": Resp(ValueError("not json"))},
    {"/library/sections": {"nothing": 1}},
    {"/library/metadata/70/allLeaves": Resp({}, 500)},
])
def test_a_server_that_fails_gives_no_links_and_no_exception(over):
    assert _plex(Server(**over)).episodes(75886) == {}


def test_a_shows_key_that_is_not_a_number_is_not_asked_after():
    shows = [{"ratingKey": "../x", "Guid": [{"id": "tvdb://75886"}]}]
    server = Server(**{"/library/sections/2/all": {"MediaContainer": {"Metadata": shows}}})
    assert _plex(server).episodes(75886) == {}
    assert not any("allLeaves" in a["url"] for a in server.asked)


def test_what_is_found_is_kept_for_a_while_then_asked_again():
    server, clock = Server(), Clock()
    p = _plex(server, clock)
    first = p.episodes(75886)
    n = len(server.asked)
    clock.now += plex.KEPT - 1
    assert p.episodes(75886) == first and len(server.asked) == n
    clock.now += 2
    assert p.episodes(75886) == first and len(server.asked) > n


def test_a_failure_is_kept_for_less_long():
    server, clock = Server(**{"/identity": Resp({}, 500)}), Clock()
    p = _plex(server, clock)
    assert p.episodes(75886) == {}
    n = len(server.asked)
    clock.now += plex.FAILED_KEPT - 1
    p.episodes(75886)
    assert len(server.asked) == n, "not asked again at once"
    clock.now += 2
    server.answers["/identity"] = {"MediaContainer": {"machineIdentifier": "abc123"}}
    assert p.episodes(75886), "and asked again after"
    assert plex.FAILED_KEPT < plex.KEPT


def test_a_slow_server_is_not_waited_on_and_its_answer_is_kept_for_the_next_draw():
    server = Server()
    server.gate = threading.Event()
    p = _plex(server)
    assert p.episodes(75886, wait=0.05) == {}
    server.gate.set()
    p._running.get(75886) and p._running[75886].join(5)
    assert p.episodes(75886, wait=0.05)
    assert sum(a["url"].endswith("/identity") for a in server.asked) == 1, "one look-up, not two"


# ── the library listing keeps the TVDB id ────────────────────────────────────


def test_the_library_listing_keeps_a_series_tvdb_id(tmp_path):
    path = tmp_path / ".verify.json"
    store = state.Store(path)
    store.data["library"] = [{"id": 77, "title": "Seinfeld", "tvdb": 79169, "seasons": [6]},
                             {"id": 78, "title": "Old", "seasons": [1]},
                             {"id": 79, "title": "Bad", "tvdb": "79169", "seasons": [1]}]
    store.save()
    got = {r["id"]: r["tvdb"] for r in state.read(path)["library"]}
    assert got == {77: 79169, 78: None, 79: None}


# ── the page ─────────────────────────────────────────────────────────────────


def _with_tvdb(verify_file, tvdb):
    store = state.Store(verify_file)
    store.data["library"] = [{"id": 77, "title": "Seinfeld", "tvdb": tvdb, "seasons": [6]}]
    store.save()


def _build(verify_file):
    _season(verify_file, [_row(614, "6x14", 1014), _row(611, "6x11", 1011)])
    _with_tvdb(verify_file, 79169)


@pytest.fixture
def plexed(monkeypatch):
    asked = []

    def look_up(self, tvdb):
        asked.append(tvdb)
        return {(6, 14): plex.link("abc123", "701")}
    monkeypatch.setattr(plex.Plex, "_look_up", look_up)
    monkeypatch.setenv("PLEX_URL", URL)
    monkeypatch.setenv("PLEX_TOKEN", TOKEN)
    return asked


def _href(cell):
    import re
    return re.findall(r'<a href="([^"]*)"', cell)


def test_an_episode_plex_has_is_a_link_to_it_and_one_it_hasnt_is_not(plexed, settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, _build)
    page = _page(client)
    (row,) = _by_episode(page, "6x14")
    assert [h.replace("&amp;", "&") for h in _href(_cell(row, "Title"))] == [plex.link("abc123", "701")]
    (row,) = _by_episode(page, "6x11")
    assert not any("plex" in h for h in _href(_cell(row, "Title")))
    assert plexed == [79169], "asked by the series' TVDB id"
    assert TOKEN not in page


@pytest.fixture
def unplexed(plexed, monkeypatch):
    """The look-up as plexed has it, with the token missing from the environment."""
    monkeypatch.delenv("PLEX_TOKEN")
    return plexed


def test_without_plex_set_up_no_title_is_a_link(unplexed, settings_client, tmp_path):  # noqa: F811
    plexed = unplexed
    client, _, _ = _setup(settings_client, tmp_path, _build)
    (row,) = _by_episode(_page(client), "6x14")
    assert not any("plex" in h for h in _href(_cell(row, "Title"))) and plexed == []


def test_a_series_listed_without_its_tvdb_id_has_no_links(plexed, settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path, _build)
    _with_tvdb(verify_file, None)
    (row,) = _by_episode(_page(client), "6x14")
    assert not any("plex" in h for h in _href(_cell(row, "Title"))) and plexed == []
