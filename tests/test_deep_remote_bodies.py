"""A CuriosityStream page json can't decode, or decodes to the wrong shape.

r.json() on "[[[[..." raises RecursionError, which is neither ValueError nor
OSError: an except that names only those lets it out of the source and out of the
scan. requests' Response.json() is json.loads over the body, so the fake here
decodes the same way and raises whatever json really raises, rather than
raising what we assume it does. (conftest stubs requests out of the suite, so
the real class isn't to hand.)

A page that can't be read ends the walk as incomplete, the same as a page that
wasn't JSON at all, and curiositystream_catalogue throws an incomplete walk away
rather than baseline half a catalogue. So does one that decodes to something that
isn't a page: a list or string where an object should be, rows that aren't a
list, a paginator that isn't an object. Those raised AttributeError or
TypeError from outside the try, out of the source and the scan, exactly as the
too-deep one did.
"""

from __future__ import annotations

import json

import pytest

from test_catalogues import _rows
from reefarr import catalogues

BAD_BODIES = {
    # what json recurses on: no error of its own, a RecursionError
    "too-deep": ("[" * 100000).encode("ascii"),
    "garbage": b"<html>502 bad gateway</html>",
    "binary": b"\xff\xfe\x00\x80\x93\x94\x00\xc3\x28",
}


class _Page:
    status_code = 200

    def __init__(self, body: bytes):
        self.body = body

    def raise_for_status(self):
        pass

    def json(self):
        return json.loads(self.body.decode("utf-8", "replace"))


# valid json, wrong shape: each of these got past the decode and then raised
WRONG_SHAPES = {
    "list": b"[1]",
    "string": b'"x"',
    "rows-not-a-list": b'{"data": 5}',
    "rows-a-string": b'{"data": "abc"}',
    "paginator-a-string": b'{"data": [], "paginator": "x"}',
    "paginator-a-list": b'{"data": [], "paginator": [1]}',
}


@pytest.fixture(params=sorted(BAD_BODIES))
def bad_body(request):
    return BAD_BODIES[request.param]


@pytest.fixture(params=sorted(WRONG_SHAPES))
def wrong_shape(request):
    return WRONG_SHAPES[request.param]


def test_a_page_that_cant_be_decoded_ends_the_walk_as_incomplete(monkeypatch, bad_body, caplog):
    def get(url, params=None, timeout=None, headers=None):
        page = int((params or {}).get("page") or 1)
        if page == 1:
            return _Page(b'{"data": [{"id": 1}, {"id": 2}], "paginator": {"total_pages": 3}}')
        return _Page(bad_body)

    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)
    with caplog.at_level("WARNING"):
        rows, complete = catalogues._cs_pages("series", None, 30)

    assert [row["id"] for row in rows] == [1, 2]
    assert complete is False
    assert "page 2 was not json" in caplog.text


def test_the_catalogue_is_thrown_away_when_a_page_cant_be_decoded(monkeypatch, bad_body):
    def get(url, params=None, timeout=None, headers=None):
        page = int((params or {}).get("page") or 1)
        if page == 1:
            return _Page(b'{"data": [{"id": 1}], "paginator": {"total_pages": 2}}')
        return _Page(bad_body)

    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)

    assert catalogues.curiositystream_catalogue(None, 30) == []


def test_a_walk_of_readable_pages_is_unaffected(monkeypatch):
    def get(url, params=None, timeout=None, headers=None):
        return _Page(json.dumps({"data": _rows(3), "paginator": {"total_pages": 1}}).encode())

    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)

    rows, complete = catalogues._cs_pages("series", None, 30)
    assert len(rows) == 3 and complete


def test_a_page_of_the_wrong_shape_ends_the_walk_as_incomplete(monkeypatch, wrong_shape, caplog):
    def get(url, params=None, timeout=None, headers=None):
        page = int((params or {}).get("page") or 1)
        if page == 1:
            return _Page(b'{"data": [{"id": 1}, {"id": 2}], "paginator": {"total_pages": 3}}')
        return _Page(wrong_shape)

    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)
    with caplog.at_level("WARNING"):
        rows, complete = catalogues._cs_pages("series", None, 30)

    assert [row["id"] for row in rows] == [1, 2]
    assert complete is False
    assert "page 2 was not a page of rows" in caplog.text


def test_a_first_page_of_the_wrong_shape_ends_the_walk_with_nothing(monkeypatch, wrong_shape):
    monkeypatch.setattr(catalogues.requests, "get",
                        lambda url, params=None, timeout=None, headers=None: _Page(wrong_shape),
                        raising=False)

    assert catalogues._cs_pages("series", None, 30) == ([], False)


def test_the_catalogue_is_thrown_away_when_a_page_is_the_wrong_shape(monkeypatch, wrong_shape):
    def get(url, params=None, timeout=None, headers=None):
        page = int((params or {}).get("page") or 1)
        if page == 1:
            return _Page(b'{"data": [{"id": 1}], "paginator": {"total_pages": 2}}')
        return _Page(wrong_shape)

    monkeypatch.setattr(catalogues.requests, "get", get, raising=False)

    assert catalogues.curiositystream_catalogue(None, 30) == []


@pytest.mark.parametrize("body", [b"{}", b"[]", b"null", b'{"data": null, "paginator": null}',
                                  b'{"data": [], "paginator": {}}'])
def test_an_empty_page_is_still_an_empty_page_not_a_broken_one(monkeypatch, body):
    monkeypatch.setattr(catalogues.requests, "get",
                        lambda url, params=None, timeout=None, headers=None: _Page(body),
                        raising=False)

    assert catalogues._cs_pages("series", None, 30) == ([], True)
