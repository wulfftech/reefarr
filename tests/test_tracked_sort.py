"""The tracked-series table's heads sort it (web._tracked_sorted, web._tracked_heads).

Server-side, as Manage shows' Sortable Column Header is: a head is a link with
?sort= and ?dir=, and the page with neither is the server's own order, the rows
that want somebody first, which is the Status head. Ties keep that order, and a
row with nothing to sort by goes last whichever way. A sort nobody offers is
the default, never an error.
"""

from __future__ import annotations

import html
import re

import pytest

from test_web import _FakeSonarr, _rendered, _result, web_client  # noqa: F401
from reefarr import web as web_module
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.statuscache import StatusStore


def _row(title, complete=None, missing=None, attention_state=None, in_sonarr=True):
    return {"tvdb_id": hash(title) % 1000, "title": title, "complete": complete, "missing": missing,
            "in_sonarr": in_sonarr, "state": attention_state}


PROBLEM = {"counts": {"rejected": 1}, "problem_count": 1, "skip_reason": None}
QUIET = {"counts": {"no-match": 1}, "problem_count": 0, "skip_reason": None}
# Bravo is capitalised and alpha isn't, so a sort that minds case puts them the wrong way round
ROWS = [_row("Bravo", 50, 4, QUIET), _row("alpha", 90, 1, QUIET), _row("charlie", None, None, QUIET),
        _row("delta", 50, 9, PROBLEM)]


def _titles(rows):
    return [r["title"] for r in rows]


def test_with_no_sort_it_is_the_servers_order():
    rows, sort, direction = web_module._tracked_sorted(ROWS, None, None)

    assert (sort, direction) == ("status", "asc")
    assert _titles(rows) == ["delta", "alpha", "Bravo", "charlie"]


def test_status_reversed_puts_the_quiet_rows_first():
    rows, _, _ = web_module._tracked_sorted(ROWS, "status", "desc")

    assert _titles(rows)[-1] == "delta"


def test_series_sorts_by_title_without_case():
    assert _titles(web_module._tracked_sorted(ROWS, "series", "asc")[0]) == ["alpha", "Bravo", "charlie", "delta"]
    assert _titles(web_module._tracked_sorted(ROWS, "series", "desc")[0]) == ["delta", "charlie", "Bravo", "alpha"]


def test_have_and_missing_put_the_unknown_last_both_ways():
    for direction in ("asc", "desc"):
        assert _titles(web_module._tracked_sorted(ROWS, "have", direction)[0])[-1] == "charlie"
        assert _titles(web_module._tracked_sorted(ROWS, "missing", direction)[0])[-1] == "charlie"


def test_ties_keep_the_servers_order():
    """Bravo and delta are both 50% on disk: delta has a problem, so it comes first."""
    assert _titles(web_module._tracked_sorted(ROWS, "have", "asc")[0])[:2] == ["delta", "Bravo"]
    assert _titles(web_module._tracked_sorted(ROWS, "have", "desc")[0])[1:3] == ["delta", "Bravo"]


def test_missing_starts_with_the_most():
    rows, sort, direction = web_module._tracked_sorted(ROWS, "missing", None)

    assert direction == "desc"
    assert _titles(rows) == ["delta", "Bravo", "alpha", "charlie"]


@pytest.mark.parametrize("sort, direction", [("title", "asc"), ("", ""), ("<b>", "sideways"),
                                             (["missing"], None), ("status", "DESC")])
def test_a_sort_nobody_offers_is_the_default(sort, direction):
    rows, used, way = web_module._tracked_sorted(ROWS, sort, direction)

    assert used in web_module._TRACKED_SORTS and way in ("asc", "desc")
    if not (isinstance(sort, str) and sort in web_module._TRACKED_SORTS):
        assert (used, _titles(rows)) == ("status", ["delta", "alpha", "Bravo", "charlie"])


# ── the page ─────────────────────────────────────────────────────────────────


def _three(web_client):  # noqa: F811
    client, _, status_path = web_client
    web_module.Config.load("config.yml").series = [
        SeriesSpec(tvdb_id=n, sources=[SourceSpec(type="iview", options={"show": f"s{n}"})])
        for n in (1, 2, 3)]
    _FakeSonarr.series = [{"tvdbId": n, "title": t, "id": 100 + n, "monitored": True}
                          for n, t in ((1, "Alpha"), (2, "Bravo"), (3, "Charlie"))]
    _FakeSonarr.progress_by_series_id = {101: {"present": 9, "missing": 1, "total": 10},
                                         102: {"present": 2, "missing": 8, "total": 10},
                                         103: {"present": 5, "missing": 5, "total": 10}}
    store = StatusStore(status_path)
    store.record(1, [_result("rejected", 1, 1, "Too Short")])
    store.save()
    return client


def _order(body):
    return re.findall(r'class="title" href="[^"]*">([^<]+)</a>', _rendered(body))


# the sorting heads, in the order the table draws them
SORTING = ["series", "have", "missing", "status"]


def _heads(body):
    """Each sorting head's aria-sort and link, by the column it sorts (by place,
    not by what the head says)."""
    head = _rendered(body).split('<table class="tracked sortable">')[1].split("</thead>")[0]
    found = re.findall(r'<th(?: class="[^"]*")?(?: aria-sort="(\w+)")?><a href="([^"]*)">[^<]*<svg', head)
    assert len(found) == len(SORTING), "a head for each sort"
    return {name: (aria, html.unescape(href)) for name, (aria, href) in zip(SORTING, found)}


def test_the_page_is_in_the_servers_order_and_says_so(web_client):  # noqa: F811
    client = _three(web_client)

    body = client.get("/").get_data(as_text=True)
    heads = _heads(body)

    assert _order(body) == ["Alpha", "Bravo", "Charlie"]
    assert heads["status"] == ("ascending", "/?sort=status&dir=desc")
    assert heads["missing"] == ("", "/?sort=missing")
    assert heads["series"] == ("", "/?sort=series")
    assert heads["have"] == ("", "/?sort=have")
    assert body.count("#i-chev") >= 4, "every sortable head says it sorts"


def test_a_head_sorts_and_pressed_again_reverses(web_client):  # noqa: F811
    client = _three(web_client)

    body = client.get("/?sort=missing").get_data(as_text=True)
    heads = _heads(body)

    assert _order(body) == ["Bravo", "Charlie", "Alpha"]
    assert heads["missing"] == ("descending", "/?sort=missing&dir=asc")
    assert heads["status"] == ("", "/"), "back to the server's order is the page's own address"
    reversed_ = client.get("/?sort=missing&dir=asc").get_data(as_text=True)
    assert _order(reversed_) == ["Alpha", "Charlie", "Bravo"]


def test_have_sorts_by_how_much_is_on_disk(web_client):  # noqa: F811
    client = _three(web_client)

    assert _order(client.get("/?sort=have").get_data(as_text=True)) == ["Bravo", "Charlie", "Alpha"]


def test_a_hostile_sort_is_the_page_as_it_always_was(web_client):  # noqa: F811
    client = _three(web_client)

    resp = client.get("/?sort=%3Cscript%3E&dir=%22%3E")

    assert resp.status_code == 200
    assert _order(resp.get_data(as_text=True)) == ["Alpha", "Bravo", "Charlie"]
    assert "<script>" not in _rendered(resp.get_data(as_text=True)).split("<table")[1]


def test_the_downloads_head_is_a_label_and_the_phone_drops_it(web_client):  # noqa: F811
    client = _three(web_client)

    body = client.get("/").get_data(as_text=True)

    head = re.search(r'<th class="days-head"[^>]*>(.*?)</th>', body, re.S)
    assert head and "<a " not in head.group(1), "a label, not a link that sorts"
    assert ".tracked thead th.days-head { display: none; }" in body
