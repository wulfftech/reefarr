"""The rail's aria-current: which link is marked as the page you are on.

One assertion of this is worth more than it looks. The mark is the only thing
on a page that says which of four sections you are in, the rail is drawn on
every page including the two error pages, and every way of getting it wrong is
silent — a missing attribute renders, validates and 200s.

Both bugs these tests pin were exactly that shape. base.html tested
`request.endpoint == "settings"`, so a refused save — which re-renders
settings.html from a POST handler rather than redirecting — took the mark off
the page the reader was still looking at. And the index link tested
`new_series_form`, a name no route in the app has ever had, so /series/<id>
went unmarked from the day it was written.

The fix moved the answer into web._NAV_PAGE, and the first test below is the
one that makes the second bug findable at all: a name in a template is checked
by nothing, a name in a dict can be checked against app.url_map.
"""

from __future__ import annotations

import re

import pytest

from reefarr import web as web_module
from test_web import _FakeSonarr, web_client  # noqa: F401


def _app(web_client):
    """The Flask app behind the fixture's test client."""
    client, _, _ = web_client
    return client.application


def _marked_pages(body: str) -> list[str]:
    """The rail links carrying aria-current, by where they go, so a test of which
    page is marked doesn't depend on what the rail calls it.

    Read off the rendered page rather than from the map, because the map being
    right and the page being right are two different claims and this file is
    here for the second one.
    """
    rail = re.search(r'<nav class="rail".*?</nav>', body, re.S)
    assert rail, "no rail on the page"
    return [re.search(r'href="([^"]*)"', attrs).group(1)
            for attrs in re.findall(r'<a class="nav"([^>]*)>', rail.group(0))
            if 'aria-current="page"' in attrs]


# ── the map against the app ──────────────────────────────────────────────


def test_every_endpoint_the_app_has_says_which_rail_link_it_is(web_client):
    """A route added later has to answer this, rather than joining the set that
    silently marks nothing.

    Equality in both directions, which is the point. The "every key is a real
    endpoint" half is what `new_series_form` needed and never had: a template
    testing a misspelled name tests false forever and nothing anywhere
    complains. The "every endpoint is a key" half is what stops the next
    handler from being added without the question being asked.
    """
    endpoints = {rule.endpoint for rule in _app(web_client).url_map.iter_rules()}
    mapped = set(web_module._NAV_PAGE)

    assert mapped - endpoints == set(), \
        f"_NAV_PAGE names endpoints that don't exist: {sorted(mapped - endpoints)}"
    assert endpoints - mapped == set(), \
        f"endpoints with no _NAV_PAGE answer: {sorted(endpoints - mapped)}"


def test_the_rail_links_are_the_only_pages_the_map_points_at(web_client):
    """The values are a closed set too — a typo in one ("setting") would mark
    nothing, and reads exactly like a page that draws no rail on purpose."""
    named = {page for page in web_module._NAV_PAGE.values() if page is not None}
    assert named == {"index", "manage", "discover", "grab", "fallback", "split", "verify",
                     "activity", "settings"}


# ── the GET pages, which worked before and have to go on working ─────────


@pytest.mark.parametrize("path", ["/", "/manage", "/discover", "/fallback", "/split", "/verify",
                                  "/activity", "/settings"])
def test_each_page_marks_its_own_rail_link(web_client, path):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7,
                           "monitored": True, "titleSlug": "already-configured"}]

    assert _marked_pages(client.get(path).get_data(as_text=True)) == [path]


# ── the bug: a page re-rendered from a POST ──────────────────────────────


def test_a_refused_settings_save_still_marks_settings(web_client):
    """The reported bug, at its cheapest reproduction: a POST with no
    `sonarr_web_url` field at all is refused by save_sonarr_address and
    re-renders settings.html at 400."""
    client, _, _ = web_client

    resp = client.post("/settings/sonarr", data={})

    assert resp.status_code == 400  # precondition: this is the re-render, not a redirect
    assert _marked_pages(resp.get_data(as_text=True)) == ["/settings"]


def test_a_refused_scan_save_still_marks_settings(web_client):
    """The same shape through a second handler, because the fix is a set of
    endpoints and one of them being right proves nothing about the rest."""
    client, _, _ = web_client

    resp = client.post("/settings/scanning", data={"enabled": "1", "interval_days": "not a number"})

    assert resp.status_code == 400
    assert _marked_pages(resp.get_data(as_text=True)) == ["/settings"]


def test_a_refused_provider_save_still_marks_settings(web_client):
    client, _, _ = web_client

    resp = client.post("/settings", data={"provider": "iview", "max_per_run": "-1"})

    assert resp.status_code == 400
    assert _marked_pages(resp.get_data(as_text=True)) == ["/settings"]


# ── the bug nobody reported: a name no route ever had ────────────────────


def test_the_add_a_source_form_marks_tracked_series(web_client):
    """`new_series_form` was the rail's spelling for this page's endpoint, and
    the endpoint is `add_series_form`. The form is what /discover's "Add a
    source" button opens, so the mark was missing from the one page somebody
    lands on from a *different* section of the rail — the case where knowing
    where you are matters most."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 99, "title": "Not Configured Yet", "id": 9,
                           "monitored": True, "titleSlug": "not-configured-yet"}]

    resp = client.get("/series/99")

    assert resp.status_code == 200
    assert _marked_pages(resp.get_data(as_text=True)) == ["/"]


def test_the_edit_form_marks_tracked_series(web_client):
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7,
                           "monitored": True, "titleSlug": "already-configured"}]

    resp = client.get("/series/1/edit")

    assert resp.status_code == 200
    assert _marked_pages(resp.get_data(as_text=True)) == ["/"]


# ── one at a time, whatever the page ─────────────────────────────────────


def test_no_page_marks_two_rail_links(web_client):
    """Four links, one page. Two marks is as wrong as none and would read as
    the rail being broken rather than as a bug in one branch."""
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7,
                           "monitored": True, "titleSlug": "already-configured"}]

    for path in ("/", "/manage", "/discover", "/settings", "/series/1/edit"):
        assert len(_marked_pages(client.get(path).get_data(as_text=True))) == 1, path
