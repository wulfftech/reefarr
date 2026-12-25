"""What a platform carries, as a flat list of shows.

Mostly here for the paginated half. iview's catalogue is one request and a
regex; CuriosityStream's is a hundred and twenty requests against an endpoint
that states a page count in one field and contradicts it in another, and the
walk got that wrong for as long as it existed — it stopped at page 13 of 118
and reported 30 series out of 385, which looks exactly like a small catalogue.
Nothing was testing it, so nothing said.
"""

from __future__ import annotations

import pytest

from reefarr import catalogues


class _Response:
    is_redirect = False

    def __init__(self, payload=None, text="", status_code=200):
        self._payload = payload
        self.text = text
        self.status_code = status_code

    def json(self):
        if self._payload is None:
            raise ValueError("no json here")
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _Api:
    """A paginated endpoint that behaves the way CuriosityStream's does.

    Two details are the point of the fake, because both broke the real walk:
    pages are served smaller than the limit asked for and some come back
    *empty*, and `total_count` counts rows the endpoint never actually hands
    over. Only `total_pages` can be believed.
    """

    def __init__(self, rows: dict, page_size: int = 12, empty_pages=(), total_count=None):
        self.rows = rows  # {path: [row, ...]}
        self.page_size = page_size
        self.empty_pages = set(empty_pages)
        self.total_count = total_count
        self.asked: list = []

    def get(self, url, params=None, timeout=None, headers=None, allow_redirects=True):
        params = params or {}
        path = url.rsplit("/", 1)[-1]
        self.asked.append((path, params.get("page"), params.get("limit"),
                           (headers or {}).get("X-Auth-Token")))
        rows = self.rows.get(path, [])
        pages = max(1, -(-len(rows) // self.page_size))
        page = int(params.get("page") or 1)
        served = [] if page in self.empty_pages else rows[(page - 1) * self.page_size:
                                                          page * self.page_size]
        return _Response({
            "data": served,
            "paginator": {"total_count": self.total_count if self.total_count is not None
                          else len(rows) * 4,
                          "total_pages": pages, "current_page": page,
                          "limit": self.page_size},
        })


def _rows(n, start=1):
    return [{"id": start + i, "title": f"Show {start + i}"} for i in range(n)]


@pytest.fixture
def api(monkeypatch):
    def _install(**kwargs):
        fake = _Api(**kwargs)
        monkeypatch.setattr(catalogues.requests, "get", fake.get, raising=False)
        return fake
    return _install


# ── the paginated walk ─────────────────────────────────────────────────────


def test_the_walk_follows_the_stated_page_count(api):
    fake = api(rows={"series": _rows(100)}, page_size=12)
    got, complete = catalogues._cs_pages("series", None, 30)
    assert len(got) == 100
    assert complete
    assert [p for _, p, _, _ in fake.asked] == list(range(1, 10))


def test_a_page_of_nothing_does_not_end_the_walk(api):
    fake = api(rows={"series": _rows(100)}, page_size=12, empty_pages=(3, 4))
    got, complete = catalogues._cs_pages("series", None, 30)
    assert len(got) == 100 - 24, "the empty pages' rows are lost, the rest is not"
    assert max(p for _, p, _, _ in fake.asked) == 9, "and the walk ran to the end"
    assert complete, "an endpoint dropping rows per page is its normal behaviour"


def test_a_repeated_page_does_not_end_the_walk(api):
    """A page whose ids were all seen before. The old walk stopped here, on the
    theory the endpoint was cycling rather than paginating."""
    fake = api(rows={"series": _rows(24)}, page_size=12)
    fake.rows["series"][12:] = fake.rows["series"][:12]  # page 2 repeats page 1
    fake.rows["series"] += _rows(12, start=100)          # ...and page 3 is real
    got, _ = catalogues._cs_pages("series", None, 30)
    assert sorted(row["id"] for row in got) == list(range(1, 13)) + list(range(100, 112))


def test_the_walk_asks_for_a_full_page(api):
    """Without a limit the endpoint serves three at a time, which is 471
    requests for the series list instead of 118."""
    fake = api(rows={"series": _rows(10)})
    catalogues._cs_pages("series", None, 30)
    assert all(limit == catalogues._CS_PAGE_SIZE for _, _, limit, _ in fake.asked)


def test_the_total_count_is_not_treated_as_a_target(api):
    """It counts rows the endpoint then drops: 1412 stated, 359 served. Chasing
    it would mean walking to _MAX_PAGES looking for shows that are not there."""
    fake = api(rows={"series": _rows(20)}, page_size=12, total_count=9999)
    got, complete = catalogues._cs_pages("series", None, 30)
    assert len(got) == 20
    assert complete, "the stated page count was reached; the row count is not the test"
    assert max(p for _, p, _, _ in fake.asked) == 2


def test_the_token_travels_on_every_page(api):
    fake = api(rows={"series": _rows(30)}, page_size=12)
    catalogues._cs_pages("series", "tok", 30)
    assert {token for _, _, _, token in fake.asked} == {"tok"}


def test_no_token_is_not_an_error(api):
    api(rows={"series": _rows(30)}, page_size=12)
    assert len(catalogues._cs_pages("series", None, 30)[0]) == 30


def test_an_endpoint_with_no_paginator_walks_until_empty(monkeypatch):
    """The fallback, for an endpoint that answers in one page and says nothing
    about how many there are."""
    served = []

    def get(url, params=None, timeout=None, headers=None, allow_redirects=True):
        page = int((params or {}).get("page") or 1)
        served.append(page)
        return _Response({"data": _rows(5, start=page * 10) if page <= 3 else []})

    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)
    got, complete = catalogues._cs_pages("series", None, 30)
    assert len(got) == 15
    assert complete, "walking to an empty page is this endpoint's own end condition"
    assert served == [1, 2, 3, 4]


def test_a_walk_longer_than_the_ceiling_says_so(api, caplog, monkeypatch):
    api(rows={"series": _rows(20)}, page_size=1)
    monkeypatch.setattr(catalogues, "_MAX_PAGES", 5)
    with caplog.at_level("WARNING"):
        got, complete = catalogues._cs_pages("series", None, 30)
    assert len(got) == 5, "stopped at the ceiling"
    assert not complete, "five pages of twenty is not the catalogue"
    assert "stopped at 5 pages" in caplog.text, "and a short catalogue is never silent"


def _dies_on_page(after: int, pages: int = 9):
    def get(url, params=None, timeout=None, headers=None, allow_redirects=True):
        page = int((params or {}).get("page") or 1)
        if page > after:
            raise OSError("connection reset")
        return _Response({"data": _rows(5, start=page * 10),
                          "paginator": {"total_pages": pages, "current_page": page}})
    return get


def test_a_failed_request_means_the_walk_did_not_finish(monkeypatch):
    monkeypatch.setattr(catalogues.requests, "get", _dies_on_page(2), raising=False)
    rows, complete = catalogues._cs_pages("series", None, 30)
    assert len(rows) == 10, "what it got is still returned, for the log line"
    assert not complete, "two pages of nine is not the catalogue"


def test_a_page_that_is_not_json_means_the_walk_did_not_finish(monkeypatch):
    def get(url, params=None, timeout=None, headers=None, allow_redirects=True):
        page = int((params or {}).get("page") or 1)
        if page > 1:
            return _Response(payload=None, text="<html>maintenance</html>")
        return _Response({"data": _rows(5), "paginator": {"total_pages": 4, "current_page": 1}})

    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)
    assert catalogues._cs_pages("series", None, 30) == ([*_rows(5)], False)


def test_half_a_walk_is_thrown_away_rather_than_reported_as_the_catalogue(monkeypatch, caplog):
    """The reason `complete` exists at all. The scan writes the keys a catalogue
    returns down as this week's baseline, so half a catalogue means the other
    half reads as newly arrived next week — 180 shows that were there all along.
    An empty list is the one answer the scan already knows not to trust; see
    manage.scan, which keeps the last known keys when a platform lists nothing.
    """
    monkeypatch.setattr(catalogues.requests, "get", _dies_on_page(2, pages=118),
                        raising=False)
    with caplog.at_level("WARNING"):
        assert catalogues.curiositystream_catalogue(None, 30) == []
    assert "discarding the catalogue" in caplog.text


def test_a_complete_series_walk_does_not_save_a_broken_collections_one(monkeypatch):
    """Both endpoints or neither. `series` finishing is no comfort when
    `collections` didn't: they land in one list and one set of remembered keys,
    so a short half is a short whole."""
    def get(url, params=None, timeout=None, headers=None, allow_redirects=True):
        page = int((params or {}).get("page") or 1)
        if url.endswith("collections") and page > 1:
            raise OSError("connection reset")
        return _Response({"data": _rows(5, start=page * 10),
                          "paginator": {"total_pages": 1 if url.endswith("series") else 4,
                                        "current_page": page}})

    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)
    assert catalogues.curiositystream_catalogue(None, 30) == []


def test_rows_with_no_id_are_dropped(monkeypatch):
    def get(url, params=None, timeout=None, headers=None, allow_redirects=True):
        return _Response({"data": [{"id": 1}, {"title": "no id"}, "not even a dict"],
                          "paginator": {"total_pages": 1, "current_page": 1}})

    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)
    assert [row["id"] for row in catalogues._cs_pages("series", None, 30)[0]] == [1]


# ── what the two catalogues produce ────────────────────────────────────────


def test_the_curiositystream_catalogue_covers_both_endpoints(api):
    api(rows={"series": _rows(3), "collections": _rows(2, start=50)}, page_size=12)
    shows = catalogues.curiositystream_catalogue(None, 30)
    assert sorted(s.key for s in shows) == ["1", "2", "3", "50", "51"]
    assert all(s.platform == "curiositystream" for s in shows)
    assert all(s.title_exact and s.kind == "series" for s in shows), \
        "the API gives real titles, so nothing further has to be fetched"


def test_a_curiositystream_key_is_not_a_slug(api):
    """Its keys are numbers, and comparing one against Sonarr's titleSlug
    matched series 24 to the show *24*. See manage.in_sonarr."""
    api(rows={"series": _rows(3)}, page_size=12)
    assert all(not s.key_is_slug for s in catalogues.curiositystream_catalogue(None, 30))


def test_an_iview_key_is_a_slug(monkeypatch):
    sitemap = ("<urlset>"
               "<url><loc>https://iview.abc.net.au/show/planet-america</loc></url>"
               "<url><loc>https://iview.abc.net.au/show/hard-quiz</loc></url>"
               "<url><loc>https://iview.abc.net.au/video/NC2101H001S00</loc></url>"
               "</urlset>")
    monkeypatch.setattr(catalogues.requests, "get",
                        lambda *a, **k: _Response(text=sitemap), raising=False)
    shows = catalogues.iview_catalogue(30)
    assert [s.key for s in shows] == ["hard-quiz", "planet-america"]
    assert all(s.key_is_slug for s in shows)
    assert not any(s.title_exact for s in shows), "a slug-derived title is not the real one"


def test_a_dead_catalogue_is_an_empty_list_not_a_crash(monkeypatch):
    def boom(*a, **k):
        raise OSError("dns went away")

    monkeypatch.setattr(catalogues.requests, "get", boom, raising=False)
    assert catalogues.iview_catalogue(30) == []
    assert catalogues.curiositystream_catalogue(None, 30) == []


# ── the login, which the catalogue turns out not to need ───────────────────


def test_a_token_is_asked_for_when_there_is_a_login(monkeypatch):
    posted = {}

    def post(url, data=None, timeout=None, headers=None, allow_redirects=True):
        posted.update(url=url, data=data)
        return _Response({"message": {"auth_token": "tok"}})

    monkeypatch.setattr(catalogues.requests, "post", post, raising=False)
    token = catalogues.curiositystream_token({"username": "a@b.c", "password": "pw"}, 30)
    assert token == "tok"
    assert posted["data"] == {"email": "a@b.c", "password": "pw"}


def test_half_a_login_asks_for_nothing(monkeypatch):
    def post(*a, **k):
        raise AssertionError("should not have tried to log in")

    monkeypatch.setattr(catalogues.requests, "post", post, raising=False)
    assert catalogues.curiositystream_token({"username": "a@b.c"}, 30) is None
    assert catalogues.curiositystream_token(None, 30) is None


def test_a_failed_login_is_not_fatal_and_says_nothing_secret(monkeypatch, caplog):
    def post(*a, **k):
        raise OSError("401 Client Error for url: https://api.curiositystream.com/v1/login")

    monkeypatch.setattr(catalogues.requests, "post", post, raising=False)
    with caplog.at_level("INFO"):
        assert catalogues.curiositystream_token(
            {"username": "a@b.c", "password": "hunter2"}, 30) is None
    assert "hunter2" not in caplog.text, "a wrong password must not reach a log file"


def test_the_catalogue_is_the_same_with_a_login_that_failed(api, monkeypatch):
    """A login that stops working does not shorten the catalogue, because the
    catalogue never depended on it — see curiositystream_token. It is worth a
    line in the log all the same, since downloads *do* depend on it."""
    monkeypatch.setattr(catalogues.requests, "post",
                        lambda *a, **k: _Response({"message": {}}), raising=False)
    api(rows={"series": _rows(7)}, page_size=12)
    signed_out = catalogues.curiositystream_catalogue(None, 30)
    api(rows={"series": _rows(7)}, page_size=12)
    broken = catalogues.curiositystream_catalogue({"username": "a", "password": "b"}, 30)
    assert sorted(s.key for s in signed_out) == sorted(s.key for s in broken)
