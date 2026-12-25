"""10's shows index as a catalogue for Manage shows (manage.platforms: [tenplay]).

Manage shows couldn't discover 10 shows: there was no catalogue for 10. /api/shows is the list https://10.com.au/shows itself fetches. It
pages by being told the ids already handed over (skipIdList), so each address is
longer than the last, and 10 refuses one past about 820 shows (414). It is walked
A to Z as far as an address goes, then Z to A until it meets the first walk.
Measured on 2026-11-04: 955 shows, every one titled. Off unless
manage.platforms names it (the default is [iview]).
"""

from __future__ import annotations

import pytest

from reefarr import catalogues


def _index(names, page=12, refuse_past=None):
    """A fake /api/shows over `names`, A to Z or Z to A, paged by skipIdList, that
    answers 414 once the skip list holds more than `refuse_past` ids."""
    shows = [{"id": 1000 + n, "name": name, "url": f"https://10.com.au/{name.lower().replace(' ', '-')}"}
             for n, name in enumerate(names)]
    asked = []

    class _Answer:
        def __init__(self, status, body=None):
            self.status_code, self._body = status, body

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(f"HTTP {self.status_code}")

        def json(self):
            return self._body

    def get(url, params=None, timeout=None, headers=None):
        params = params or {}
        skip = set(filter(None, params.get("skipIdList", "").split(",")))
        asked.append((params.get("sortDirection"), len(skip)))
        if refuse_past is not None and len(skip) > refuse_past:
            return _Answer(414)
        order = sorted(shows, key=lambda s: s["name"], reverse=params.get("sortDirection") == "descending")
        left = [s for s in order if str(s["id"]) not in skip]
        return _Answer(200, {"items": left[:page], "hasMore": len(left) > page})

    return get, asked


def _names(n):
    return [f"Show {i:03d}" for i in range(n)]


def test_a_short_index_is_read_in_one_walk_and_one_page_back(monkeypatch):
    get, asked = _index(_names(30))
    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)

    shows = catalogues.tenplay_catalogue()

    assert len(shows) == 30 and all(s.title_exact and s.key_is_slug for s in shows)
    assert shows[0].key == "show-000" and shows[0].platform == "tenplay"
    assert [d for d, _ in asked].count("descending") == 1, "the walk back meets the first at once"


def test_an_index_too_long_for_one_address_is_met_from_the_other_end(monkeypatch):
    """As on 10: one walk reaches most of the index (about 820 of 955)."""
    get, asked = _index(_names(100), refuse_past=72)
    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)

    shows = catalogues.tenplay_catalogue()

    assert sorted(s.key for s in shows) == sorted(f"show-{i:03d}" for i in range(100))


def test_a_414_is_the_end_of_a_walk_and_not_a_warning(monkeypatch, caplog):
    get, _ = _index(_names(100), refuse_past=72)
    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)

    with caplog.at_level("WARNING", logger=catalogues.log.name):
        catalogues.tenplay_catalogue()

    assert caplog.text == ""


def test_two_walks_that_dont_meet_say_some_shows_are_missing(monkeypatch, caplog):
    get, _ = _index(_names(100), refuse_past=36)
    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)

    with caplog.at_level("WARNING", logger=catalogues.log.name):
        shows = catalogues.tenplay_catalogue()

    assert len(shows) < 100
    assert "aren't listed" in caplog.text


@pytest.mark.parametrize("item", [
    {"id": 1, "name": "Has No Address"},
    {"id": 2, "name": "Elsewhere", "url": "https://example.test/elsewhere"},
    {"id": 3, "name": "", "url": "https://10.com.au/blank"},
    {"id": 4, "name": "Deep", "url": "https://10.com.au/a/b"},
    "not a show",
])
def test_an_item_that_isnt_a_show_on_10_is_left_out(monkeypatch, item):
    good = {"id": 9, "name": "Good", "url": "https://10.com.au/good"}

    class _Answer:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"items": [item, good], "hasMore": False}
    monkeypatch.setattr(catalogues.requests, "get", lambda *a, **k: _Answer(), raising=False)

    assert [s.key for s in catalogues.tenplay_catalogue()] == ["good"]


def test_a_dead_index_is_an_empty_scan(monkeypatch):
    def down(*a, **k):
        raise OSError("unreachable")
    monkeypatch.setattr(catalogues.requests, "get", down, raising=False)

    assert catalogues.tenplay_catalogue() == []


def test_it_is_a_catalogue_by_its_source_type_and_named_10():
    assert "tenplay" in catalogues.CATALOGUES
    assert catalogues.platform_name("tenplay") == "Network 10"
