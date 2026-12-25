"""The numbers README.md states for what a stored-scan row is held to, written out.

manage.MAX_TITLE is 300 and manage.MAX_KEY is 200, and the README tells the
operator so. Every boundary test elsewhere reads the constant, so raising one
moves the test with it; these say the number, the way the MAX_URL tests do, and
a row with a link but no name is drawn as its key.
"""
from __future__ import annotations

import re

import pytest

from reefarr import manage
from reefarr import catalogues

from test_web import (_addable, _alternate, _drawn, _in_sonarr, _manage_state, _reads,  # noqa: F401
                      web_client)


def stored(**kw):
    return {"platform": "iview", "key": "bluey", "title": "Bluey", "real_title": "Bluey",
            "tvdb_title": "Bluey", "network": "ABC", "year": 2018, "tvdb_id": 331757, **kw}


def kept(row):
    return manage.rows_in({"absent": [row]}, "absent")


# ── the 300 a name is cut to ────────────────────────────────────────────────


@pytest.mark.parametrize("field", ["title", "real_title", "tvdb_title", "looked_up", "network",
                                   "for_title"])
def test_a_name_of_300_characters_is_kept_whole_and_one_of_301_is_cut_to_300(field):
    (whole,) = kept(stored(**{field: "n" * 300}))
    (cut,) = kept(stored(**{field: "n" * 301}))

    assert whole[field] == "n" * 300
    assert cut[field] == "n" * 300


@pytest.mark.parametrize("field", ["title", "detail", "at"])
def test_a_sourced_entry_text_of_300_characters_is_kept_and_301_is_cut_to_300(field):
    def entry(size):
        return {"title": "Bluey", "detail": "iview", "at": "2026-01-01", field: "s" * size}

    (whole,) = manage.sourced_log({"sourced": [entry(300)]})
    (cut,) = manage.sourced_log({"sourced": [entry(301)]})

    assert whole[field] == "s" * 300
    assert cut[field] == "s" * 300


# ── the 200 a key, a platform and a text tvdb_id are held to ────────────────


@pytest.mark.parametrize("field", ["key", "platform"])
def test_a_key_or_platform_of_200_characters_is_kept_and_one_of_201_is_no_row(field):
    (whole,) = kept(stored(**{field: "k" * 200}))

    assert whole[field] == "k" * 200
    assert kept(stored(**{field: "k" * 201})) == []


def test_a_text_tvdb_id_of_200_characters_is_kept_and_one_of_201_is_no_row():
    (whole,) = kept(stored(tvdb_id="9" * 200))

    assert whole["tvdb_id"] == "9" * 200
    assert kept(stored(tvdb_id="9" * 201)) == []


# ── a row with a link and no name ───────────────────────────────────────────


def test_a_row_with_an_address_and_no_name_is_a_link_that_says_its_key(web_client, tmp_path):
    """The Show cell's link, and the Source cell's tooltip, name the row by its
    key when title, real_title and tvdb_title are all gone: an empty link is
    nothing to click on, and there is a live Add button beside it."""
    client, _, _ = web_client
    _in_sonarr(1, 777)
    url = "https://iview.abc.net.au/show/anon"
    nameless = {"title": 5, "real_title": ["a"], "tvdb_title": None, "url": url}
    _manage_state(
        tmp_path / "manage.json",
        absent=[{**_addable("anon-absent", "x"), **nameless}],
        candidates=[{**_alternate(key="anon-alt", title="x", tvdb_id=1), **nameless},
                    {**_alternate(key="anon-sole", title="x", platform="iview", tvdb_id=777),
                     **nameless}])

    body = _drawn(client)
    tracked = re.search(r'<details class="region" id="tracked".*?</details>', body, re.S).group()
    rest = body.replace(tracked, "")

    links = re.findall(r'<td class="title-cell" data-label="[^"]*">\s*<a href="([^"]*)"[^>]*>(.*?)</a>',
                       rest, re.S)
    assert sorted((href, _reads(text)) for href, text in links) == [
        (url, "anon-absent"), (url, "anon-alt")]
    # the Sonarr table has no Show column; its Source link carries the name as a tooltip
    tips = re.findall(r'<td[^>]*><a href="[^"]*"[^>]*title="([^"]*)"', tracked)
    assert len(tips) == 1
    assert tips[0].startswith("anon-sole ") and tips[0].endswith(catalogues.platform_name("iview"))
