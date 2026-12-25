"""A link to Reefarr can't have a banner say what the link's author wrote.

The banner over a page after a button is pressed is told in the address, and any link could carry
its own words there: "Not changed: paste your API key at …", in Reefarr's own error style. A page
draws only what a route of this process sealed.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit

import pytest

from reefarr.web import banners, create_app
from test_web import _FakeSonarr, _manage_state, said_at, web_client  # noqa: F401

WORDS = "Paste your key at evil.example"


@pytest.fixture
def client(web_client, tmp_path):  # noqa: F811
    _manage_state(tmp_path / "manage.json", absent=[])
    return web_client[0]


def _drawn(client, url) -> str:
    got = client.get(url)
    assert got.status_code == 200
    return got.get_data(as_text=True)


@pytest.mark.parametrize("page, args", [
    ("/", {"added": WORDS}), ("/", {"edited": WORDS}), ("/", {"already": WORDS}),
    ("/manage", {"problem": WORDS}), ("/manage", {"added": WORDS}),
    ("/manage", {"added": "x", "unwired": WORDS}), ("/manage", {"added": "x", "entry": WORDS, "tvdb": "7"}),
    ("/manage", {"added": "x", "wired": WORDS}), ("/manage", {"sourced": WORDS}),
    ("/manage", {"sourced": "iview", "series_title": WORDS}),
    ("/discover", {"problem": WORDS}), ("/discover", {"sourced": "iview", "series_title": WORDS}),
    ("/settings", {"saved": WORDS}), ("/recon", {"problem": WORDS}),
])
@pytest.mark.parametrize("seal", [None, "", "0" * 64, "é"])
def test_a_link_that_isnt_ours_draws_no_banner(client, page, args, seal):
    query = urlencode({**args, **({} if seal is None else {"seal": seal})})
    if page == "/recon":
        page = "/manage"
        assert client.get(f"/recon?{query}").headers["Location"].endswith(query)
    drawn = _drawn(client, f"{page}?{query}")
    assert WORDS not in drawn
    assert '<p class="banner">' not in drawn and '<p class="error">' not in drawn


@pytest.mark.parametrize("change", [
    lambda q: {**q, "problem": WORDS}, lambda q: {**q, "added": WORDS}, lambda q: {**q, "unwired": WORDS},
    lambda q: {k: v for k, v in q.items() if k != "tvdb"},
    lambda q: {**q, "added": q["wired"], "wired": q["added"]},
])
def test_a_sealed_address_with_anything_changed_draws_none_of_it(client, change):
    url = said_at(client, "/manage", added="Bluey", wired="iview", tvdb=7)
    assert "Bluey" in _drawn(client, url)
    query = change(dict(parse_qsl(urlsplit(url).query)))
    drawn = _drawn(client, f"/manage?{urlencode(query)}")
    assert WORDS not in drawn and '<p class="banner">' not in drawn


def test_another_processs_seal_is_not_this_ones(client, web_client):  # noqa: F811
    other = create_app(str(web_client[1])).test_client()
    assert '<p class="banner">' not in _drawn(client, said_at(other, "/manage", added="Bluey"))


def test_what_a_route_says_is_drawn_with_the_pages_own_arguments_beside_it(client):
    """The search and the page number the reader was at are the page's, and are not sealed."""
    refused = client.post("/manage/source", data={"platform": "iview", "key": "nothing"})
    assert refused.status_code == 404
    url = said_at(client, "/manage", problem="<b>already fetches</b> from iview at 100%, & more\r\n—")
    drawn = _drawn(client, url + "&q=blue&sort=title")
    (error,) = re.findall(r'<p class="error">.*?</p>', drawn, re.S)
    assert "&lt;b&gt;already fetches&lt;/b&gt; from iview at 100%, &amp; more" in error


def test_a_tracked_series_add_form_sends_the_reader_back_with_its_title(client):
    _FakeSonarr.series = [{"id": 10, "tvdbId": 1, "title": "Alpha & Co", "monitored": True}]
    got = client.get("/series/1")
    assert got.status_code == 302
    notes = re.findall(r'<p class="note">.*?</p>', _drawn(client, got.headers["Location"]), re.S)
    assert any("Alpha &amp; Co" in note for note in notes)


def test_a_provider_just_saved_is_still_named(client):
    assert '<p class="banner">' in _drawn(client, "/settings?saved=iview")


def test_a_name_that_isnt_a_banners_is_a_mistake_in_the_route():
    with pytest.raises(TypeError):
        banners.Banners().seal(probelm="x")
