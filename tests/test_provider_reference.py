"""providers.toml, the provider reference, against the code that reads it.

Adding a provider is a class in reefarr/sources/, a line in REGISTRY and an entry
in providers.toml. These hold the three to each other, so a provider missing from
one fails here and not as a KeyError in the fetch loop, and they hold the
reference to the values the tables it replaced had (2026-12-03), so moving them
changed nothing.
"""

from __future__ import annotations

import pytest

from reefarr import catalogues, credentials, downloads, providers
from reefarr.sources import REGISTRY


def test_every_registered_source_type_has_an_entry_and_nothing_else_does():
    assert set(providers.PROVIDERS) == set(REGISTRY)


@pytest.mark.parametrize("kind", sorted(REGISTRY))
def test_a_login_is_where_the_class_has_one_and_under_its_service(kind):
    service = REGISTRY[kind].NETRC_SERVICE
    login = providers.PROVIDERS[kind].login
    assert (login.service if login else None) == (service or None)


def test_the_values_are_the_ones_the_old_tables_had():
    assert downloads.GAP_MINUTES == {"youtube": 10, "iview": 5, "curiositystream": 30, "tenplay": 15}
    assert downloads.OTHER_GAP_MINUTES == 10
    assert downloads.MAX_CONCURRENT == {"curiositystream": 1, "tenplay": 1}
    assert credentials.ENV_VARS == {
        "curiositystream": ("CURIOSITYSTREAM_USERNAME", "CURIOSITYSTREAM_PASSWORD"),
        "10play": ("TENPLAY_USERNAME", "TENPLAY_PASSWORD")}
    assert catalogues.platform_name("iview") == "ABC iview"
    assert catalogues.platform_name("curiositystream") == "CuriosityStream"
    assert catalogues.platform_name("tenplay") == "Network 10"
    assert catalogues.PLATFORM_NETWORKS["tenplay"] == (
        "network 10", "10", "10 peach", "10 bold", "10 shake", "channel 10")
    assert "abc kids" in catalogues.PLATFORM_NETWORKS["iview"]


def test_every_provider_ships_with_year_seasons_off():
    """New behaviour ships off: a source turns it on in config.yml."""
    assert not any(p.year_seasons for p in providers.PROVIDERS.values())


@pytest.mark.parametrize("url, provider", [
    ("https://youtu.be/abc", "youtube"),
    ("https://www.youtube.com/watch?v=abc", "youtube"),
    ("https://m.youtube.com/watch?v=abc", "youtube"),
    ("https://www.youtube-nocookie.com/embed/abc", "youtube"),
    ("https://evil-youtube.com/watch", "other"),
    ("https://youtu.be.evil.example/abc", "other"),
    ("https://iview.abc.net.au/video/NC2607H023S00", "iview"),
    ("https://abc.net.au/iview", "other"),
    ("https://curiositystream.com/video/1", "curiositystream"),
    ("https://app.curiositystream.com/video/1", "curiositystream"),
    ("https://10.com.au/show/episodes/1/2/tpv1", "tenplay"),
    ("https://WWW.10Play.com.au./show", "tenplay"),
    ("https://cdn.10.com.au/show", "other"),
    ("https://vimeo.com/1", "other"),
    ("http://[::1", "other"),
])
def test_an_address_is_its_providers_by_the_references_hosts(url, provider):
    assert downloads.provider_for(None, url) == provider


def _write(tmp_path, text):
    path = tmp_path / "providers.toml"
    path.write_text(text, encoding="utf-8")
    return path


GOOD = """
[providers.x]
name = "X"
gap_minutes = 5
hosts = []
domains = ["x.example"]
networks = []
year_seasons = false

[other]
gap_minutes = 10
"""


def test_a_good_file_loads(tmp_path):
    known, other = providers.load(_write(tmp_path, GOOD))
    assert other == 10 and known["x"].domains == ("x.example",)
    assert known["x"].login is None and known["x"].max_concurrent is None


@pytest.mark.parametrize("change", [
    ("year_seasons = false", 'year_seasons = "yes please"'),
    ("year_seasons = false", "year_seasons = 1"),
    ("gap_minutes = 5", "gap_minutes = -1"),
    ("gap_minutes = 5", "gap_minutes = true"),
    ("gap_minutes = 5", "gap_minutes = 5\nmax_concurrent = 0"),
    ("gap_minutes = 5", "gap_minutes = 5\nmax_concurrent = 1.5"),
    ('domains = ["x.example"]', 'domains = "x.example"'),
    ('domains = ["x.example"]', 'domains = [""]'),
    ('name = "X"', 'name = ""'),
    ("networks = []\n", ""),
    ("networks = []\n", 'networks = []\ncolour = "red"\n'),
    ("networks = []\n", 'networks = []\nlogin = { service = "x" }\n'),
    ("networks = []\n", 'networks = []\nlogin = { service = "x", env = ["ONE"] }\n'),
    ("[other]\ngap_minutes = 10", "[other]\ngap_minutes = 10\nmax_concurrent = 1"),
    ("[other]\ngap_minutes = 10\n", ""),
])
def test_a_mistake_refuses_the_whole_file(tmp_path, change):
    old, new = change
    assert old in GOOD
    with pytest.raises(ValueError):
        providers.load(_write(tmp_path, GOOD.replace(old, new)))
