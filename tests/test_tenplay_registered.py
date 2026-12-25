"""10 as a source type: built from config.yml, paced as 10, and given its login.

The listing is tests/test_tenplay.py's. These pin what the rest of the program
has to know for a `type: tenplay` entry to work: the registry, which host is
10's (the download queue's child refuses a login to an address that isn't on
its type's site), and the series form's note when a check fails on the login.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from test_validate_probe import _beside_a_warning, _codes, _hint, _series, _wont_play
from test_web import web_client  # noqa: F401 — a fixture

from reefarr import downloads, fetchone
from reefarr.sources import REGISTRY, build
from reefarr.sources.tenplay import TenplaySource
from reefarr.web import _paid_types


def test_a_tenplay_entry_builds_the_10_source_from_a_pasted_address():
    source = build("tenplay", {"show": "https://10.com.au/the-loud-house/episodes/season-1"})
    assert isinstance(source, TenplaySource)
    assert source.show == "the-loud-house"


def test_it_needs_a_login_and_names_one_show():
    assert REGISTRY["tenplay"].NETRC_SERVICE == "10play"
    assert REGISTRY["tenplay"].address == "show"
    assert REGISTRY["tenplay"].takes_season is False


@pytest.mark.parametrize("url", [
    "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok",
    "https://www.10.com.au/x/tpv220616upbok",
    "https://10play.com.au/x/tpv220616upbok",
    "https://10.COM.AU./x",
])
def test_10s_addresses_are_paced_as_10(url):
    assert downloads.provider_for(None, url) == "tenplay"


@pytest.mark.parametrize("url", [
    "https://not10.com.au/x", "https://10.com.au.example.invalid/x", "https://example.invalid/10.com.au",
    # under 10's domain, but no host yt-dlp's 10play extractor takes: given the
    # login, it would be the generic extractor's
    "https://api.10.com.au/x/tpv220616upbok", "https://cdn.10play.com.au/x",
])
def test_an_address_that_only_looks_like_10s_is_not(url):
    assert downloads.provider_for(None, url) == "other"


def test_a_queued_10_episode_is_given_its_login():
    """fetchone gives a typed entry its type's login only on its type's site.
    Without 10's host known, every scheduled 10 download would be refused."""
    payload = SimpleNamespace(source_type="tenplay", url="https://10.com.au/the-loud-house/x/tpv220616upbok")
    assert fetchone._foreign_address(payload) is None
    elsewhere = SimpleNamespace(source_type="tenplay", url="https://example.invalid/tpv220616upbok")
    assert "isn't on tenplay's site" in fetchone._foreign_address(elsewhere)


@pytest.mark.parametrize("url", [
    "https://10.com.au./the-loud-house/episodes/season-1/episode-1/tpv220616upbok",
    "https://10.com.au:443/the-loud-house/episodes/season-1/episode-1/tpv220616upbok",
    "https://10.COM.AU/the-loud-house/episodes/season-1/episode-1/tpv220616upbok",
    "https://10.com.au/the-loud-house",
    "https://10.com.au/tpv220616upbok",
])
def test_an_address_on_10s_host_that_its_extractor_doesnt_take_gets_no_login(url):
    """It would go to yt-dlp's generic extractor, with the 10 login in hand."""
    refused = fetchone._foreign_address(SimpleNamespace(source_type="tenplay", url=url))
    assert refused and "extractor takes" in refused


@pytest.mark.parametrize("url", [
    "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok",
    "https://www.10play.com.au/how-to-stay-married/web-extras/season-1/terrys-talks/tpv190915ylupc",
])
def test_an_episode_address_the_extractor_takes_gets_its_login(url):
    assert fetchone._foreign_address(SimpleNamespace(source_type="tenplay", url=url)) is None


def test_the_form_offers_10_once_a_login_is_set():
    assert _paid_types()["tenplay"] == "10play"


def test_a_10_check_that_wont_play_points_at_the_login(web_client):  # noqa: F811
    client, _, _ = web_client
    _series()
    play = _wont_play(source="tenplay", reason="Login required to access this video")

    hue, mark, text = _beside_a_warning(client, play)

    assert (hue, mark) == ("warn", "alert")
    assert 'href="/settings#panel-providers"' in (_hint(text) or ""), "sent to where the login is kept"
    assert _codes(text) == [], "not to a rebuild or a player client"
