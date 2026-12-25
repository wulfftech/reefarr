"""Add from Sonarr served a filtered page at a time, and one display name per provider.

Which series a page lists is what is pinned, never what the page calls anything."""

from __future__ import annotations

import pytest

from reefarr import catalogues
from reefarr.sources import REGISTRY
from reefarr.web import ADDABLE_PAGE_SIZE
from test_web import _FakeSonarr, web_client  # noqa: F401 - the fixture


@pytest.mark.parametrize("kind", sorted(REGISTRY))
def test_a_provider_has_one_display_name(kind):
    assert catalogues.platform_name(kind) == REGISTRY[kind].display_name


def _many(count):
    _FakeSonarr.series = [{"tvdbId": 5000 + i, "title": f"Show {i:03d}", "monitored": True}
                          for i in range(count)]


def _listed(client, url):
    body = client.get(url).get_data(as_text=True)
    return [s["title"] for s in _FakeSonarr.series if s["title"] in body]


def _titles(*numbers):
    return [f"Show {i:03d}" for i in numbers]


def test_discover_serves_one_page_at_a_time(web_client):
    client, _, _ = web_client
    _many(ADDABLE_PAGE_SIZE + 5)

    assert _listed(client, "/discover") == _titles(*range(ADDABLE_PAGE_SIZE))
    assert _listed(client, "/discover?page=2") == _titles(*range(ADDABLE_PAGE_SIZE, ADDABLE_PAGE_SIZE + 5))


def test_discover_filters_by_name_across_every_page(web_client):
    client, _, _ = web_client
    _many(ADDABLE_PAGE_SIZE + 5)
    wanted = ADDABLE_PAGE_SIZE + 3

    assert _listed(client, f"/discover?q=sHoW+{wanted:03d}") == _titles(wanted)


def test_discover_lists_nothing_for_a_filter_that_matches_nothing(web_client):
    client, _, _ = web_client
    _many(3)

    assert _listed(client, "/discover?q=zebra") == []
