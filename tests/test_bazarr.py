"""Removing a subtitle file through Bazarr (reefarr/bazarr.py): which call it makes, with what,
and what it never sends.

Bazarr is faked as its 1.6 API answers: an episode's listing carries its subtitle files with
Bazarr's own paths, and its history the provider and id of each fetch."""

from __future__ import annotations

import pytest

from reefarr import bazarr

SERIES, EP = 20, 9005
OWN = "/tv/Arthur/01x05-06 - D.W. All Wet.en.srt"


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.content = b"x" * 10

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    def __init__(self, subs=None, history=None, status=None):
        self.calls = []
        self.subs = [{"path": OWN, "code2": "en", "forced": False, "hi": False}] if subs is None else subs
        self.history = [{"provider": "opensubtitles", "subs_id": "abc123", "subtitles_path": OWN,
                         "action": 1}] if history is None else history
        self.status = status or {}

    def request(self, method, url, params=None, headers=None, timeout=None, allow_redirects=True):
        self.calls.append((method, url, dict(params or {}), dict(headers or {})))
        path = url.split("/api/", 1)[1]
        status = self.status.get((method, path), 200)
        if method == "GET" and path == "episodes":
            return Resp(status, {"data": [{"sonarrEpisodeId": params["episodeid[]"],
                                           "subtitles": self.subs if params["episodeid[]"] == EP else []}]})
        if method == "GET" and path == "episodes/history":
            return Resp(status, {"data": self.history if params["episodeid"] == EP else []})
        return Resp(status if status != 200 else 204)

    def changes(self):
        return [(m, u.split("/api/", 1)[1], p) for m, u, p, _ in self.calls if m != "GET"]


def _bz(session):
    return bazarr.Bazarr("http://bazarr:6767/", "s3cret", session=session)


def test_a_file_bazarr_fetched_is_blacklisted_with_its_fetch_and_bazarrs_own_path():
    s = FakeSession()
    assert _bz(s).remove(SERIES, [9004, EP], "01x05-06 - D.W. All Wet.en.srt") == "blacklisted"
    assert s.changes() == [("POST", "episodes/blacklist",
                            {"seriesid": SERIES, "episodeid": EP, "provider": "opensubtitles",
                             "subs_id": "abc123", "language": "en", "subtitles_path": OWN})]


def test_the_newest_fetch_of_that_file_is_the_one_blacklisted_and_another_files_is_not():
    s = FakeSession(history=[
        {"provider": "podnapisi", "subs_id": "other", "subtitles_path": "/tv/Arthur/another.en.srt"},
        {"provider": "addic7ed", "subs_id": "newest", "subtitles_path": OWN},
        {"provider": "opensubtitles", "subs_id": "older", "subtitles_path": OWN}])
    _bz(s).remove(SERIES, [EP], "01x05-06 - D.W. All Wet.en.srt")
    (change,) = s.changes()
    assert (change[2]["provider"], change[2]["subs_id"]) == ("addic7ed", "newest")


def test_a_fetch_kept_under_another_spelling_of_the_folder_is_still_that_files():
    s = FakeSession(history=[{"provider": "opensubtitles", "subs_id": "abc123",
                              "subtitles_path": "C:\\tv\\Arthur\\01x05-06 - D.W. All Wet.en.srt"}])
    assert _bz(s).remove(SERIES, [EP], "01x05-06 - D.W. All Wet.en.srt") == "blacklisted"
    assert s.changes()[0][2]["subtitles_path"] == OWN, "the path Bazarr lists now is the one sent"


@pytest.mark.parametrize("history", [[], [{"provider": "", "subs_id": "x", "subtitles_path": OWN}],
                                     [{"provider": "opensubtitles", "subs_id": None, "subtitles_path": OWN}]])
def test_a_file_bazarr_never_fetched_is_deleted_through_it_with_nothing_blacklisted(history):
    s = FakeSession(subs=[{"path": OWN, "code2": "en", "forced": False, "hi": True}], history=history)
    assert _bz(s).remove(SERIES, [EP], "01x05-06 - D.W. All Wet.en.srt") == "deleted"
    assert s.changes() == [("DELETE", "episodes/subtitles",
                            {"seriesid": SERIES, "episodeid": EP, "language": "en",
                             "forced": "false", "hi": "true", "path": OWN})]


def test_a_file_bazarr_does_not_list_is_refused_and_nothing_is_changed():
    s = FakeSession()
    with pytest.raises(bazarr.BazarrError):
        _bz(s).remove(SERIES, [EP], "01x05-06 - Something Else.en.srt")
    assert s.changes() == []


def test_a_name_is_matched_whole_not_as_the_end_of_a_longer_one():
    s = FakeSession(subs=[{"path": "/tv/Arthur/X 01x05-06 - D.W. All Wet.en.srt", "code2": "en"}])
    with pytest.raises(bazarr.BazarrError):
        _bz(s).remove(SERIES, [EP], "01x05-06 - D.W. All Wet.en.srt")
    assert s.changes() == []


@pytest.mark.parametrize("language", [None, "", "english", "e n", 3])
def test_a_listing_with_no_language_bazarr_takes_is_refused(language):
    s = FakeSession(subs=[{"path": OWN, "code2": language}])
    with pytest.raises(bazarr.BazarrError):
        _bz(s).remove(SERIES, [EP], "01x05-06 - D.W. All Wet.en.srt")
    assert s.changes() == []


@pytest.mark.parametrize("status", [401, 403, 500])
def test_a_refusal_from_bazarr_is_an_error_and_nothing_after_it_is_sent(status):
    s = FakeSession(status={("GET", "episodes"): status})
    with pytest.raises(bazarr.BazarrError):
        _bz(s).remove(SERIES, [EP], "01x05-06 - D.W. All Wet.en.srt")
    assert s.changes() == []


@pytest.mark.parametrize("status", [400, 404, 500])
def test_a_blacklist_bazarr_refuses_is_an_error(status):
    s = FakeSession(status={("POST", "episodes/blacklist"): status})
    with pytest.raises(bazarr.BazarrError):
        _bz(s).remove(SERIES, [EP], "01x05-06 - D.W. All Wet.en.srt")


def test_bazarr_not_answering_is_an_error():
    class Down(FakeSession):
        def request(self, *a, **k):
            raise ConnectionError("down")
    with pytest.raises(bazarr.BazarrError):
        _bz(Down()).remove(SERIES, [EP], "x.en.srt")


def test_the_key_goes_in_a_header_and_never_in_a_query():
    s = FakeSession()
    _bz(s).remove(SERIES, [EP], "01x05-06 - D.W. All Wet.en.srt")
    assert s.calls and all(h == {"X-API-KEY": "s3cret"} for _, _, _, h in s.calls)
    assert all("s3cret" not in str(p) and "s3cret" not in u for _, u, p, _ in s.calls)


@pytest.mark.parametrize("env", [{}, {"BAZARR_URL": "http://bazarr:6767"}, {"BAZARR_API_KEY": "k" * 32},
                                 {"BAZARR_URL": "http://bazarr:6767/api", "BAZARR_API_KEY": "k" * 32},
                                 {"BAZARR_URL": "http://user:pw@bazarr:6767", "BAZARR_API_KEY": "k" * 32},
                                 {"BAZARR_URL": "ftp://bazarr", "BAZARR_API_KEY": "k" * 32}])
def test_no_bazarr_unless_both_are_set_and_the_url_is_a_bare_server(env, tmp_path):
    assert bazarr.configured(tmp_path / ".bazarr.json", env) is None


def test_a_bare_server_and_a_key_are_a_bazarr(tmp_path):
    got = bazarr.configured(tmp_path / ".bazarr.json",
                            {"BAZARR_URL": " http://bazarr:6767/ ", "BAZARR_API_KEY": "k" * 32})
    assert got is not None and got.url == "http://bazarr:6767"


# ── Settings' file, and the environment over it ──────────────────────────────


KEY, OTHER = "a" * 32, "b" * 32


def test_settings_alone_make_a_bazarr(tmp_path):
    path = bazarr.path_for(tmp_path / ".credentials.json")
    bazarr.save(path, url="http://bazarr:6767/", key=KEY)
    got = bazarr.configured(path, {})
    assert got is not None and (got.url, got._key) == ("http://bazarr:6767", KEY)


def test_the_environment_wins_value_by_value(tmp_path):
    path = tmp_path / ".bazarr.json"
    bazarr.save(path, url="http://stored:6767", key=KEY)
    assert bazarr.settings(path, {"BAZARR_URL": "http://env:6767"}) == {"url": "http://env:6767", "key": KEY}
    assert bazarr.settings(path, {"BAZARR_API_KEY": OTHER}) == {"url": "http://stored:6767", "key": OTHER}


def test_the_page_is_told_where_each_value_is_from_and_never_the_key(tmp_path):
    path = tmp_path / ".bazarr.json"
    bazarr.save(path, url="http://stored:6767", key=KEY)
    got = bazarr.status(path, {"BAZARR_API_KEY": OTHER})
    assert got == {"url": "http://stored:6767", "url_from_env": False, "key_set": True,
                   "key_from_env": True, "stored": True}
    assert KEY not in str(got) and OTHER not in str(got)


def test_saving_one_value_keeps_the_other_and_clearing_forgets_both(tmp_path):
    path = tmp_path / ".bazarr.json"
    bazarr.save(path, url="http://stored:6767", key=KEY)
    bazarr.save(path, url="http://stored:6767/")
    assert bazarr.settings(path, {}) == {"url": "http://stored:6767", "key": KEY}
    bazarr.save(path, key="b2" * 16)
    assert bazarr.settings(path, {}) == {"url": "http://stored:6767", "key": "b2" * 16}
    bazarr.clear(path)
    assert bazarr.settings(path, {}) == {"url": None, "key": None}


def test_the_file_is_readable_by_its_owner_alone(tmp_path):
    import os
    import stat
    path = tmp_path / ".bazarr.json"
    bazarr.save(path, key=KEY)
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("raw", ['{"url": "http://x:1/api", "key": "short"}', '{"url": 7, "key": ["k"]}',
                                 "not json", '["a"]'])
def test_a_hand_edited_file_with_nothing_right_in_it_is_no_bazarr(tmp_path, raw):
    path = tmp_path / ".bazarr.json"
    path.write_text(raw, encoding="utf-8")
    assert bazarr.configured(path, {}) is None
