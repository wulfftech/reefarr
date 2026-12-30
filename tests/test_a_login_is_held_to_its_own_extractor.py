"""A source's login goes to its own site's yt-dlp extractor and to no other.

yt-dlp puts a username and password in its options in front of every extractor that can log in, so
an address handed on from the source's extractor to another site would take the login there. With
allowed_extractors holding the source's own extractor there is no other to hand it to."""

from __future__ import annotations

import pytest

from reefarr import credentials, sources, ytdlopts
from reefarr.sources import REGISTRY, build, resolve_opts
from reefarr.sources.base import Source

LOGINS = {"curiositystream": "curiositystream", "tenplay": "10play"}
ADDRESS = {"curiositystream": {"series": "1234"}, "tenplay": {"show": "neighbours"}}


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = tmp_path / "credentials.json"
    for service, names in credentials.ENV_VARS.items():
        for name in names:
            monkeypatch.delenv(name, raising=False)
        credentials.save(path, service, "viewer@example.com", "hunter2")
    return path


def test_every_source_with_a_login_names_its_extractor():
    assert {name: cls.EXTRACTOR for name, cls in REGISTRY.items() if cls.NETRC_SERVICE} == LOGINS


@pytest.mark.parametrize("kind", LOGINS)
def test_a_scheduled_sources_login_comes_with_the_lock(store, kind):
    for opts in (resolve_opts(kind, None, store), build(kind, ADDRESS[kind], store).ytdl_opts):
        assert opts == {"username": "viewer@example.com", "password": "hunter2",
                        "allowed_extractors": [LOGINS[kind]]}


def test_nothing_else_in_the_options_takes_the_lock_off(store):
    opts = resolve_opts("tenplay", {"format": "best"}, store, {"format": "worst"})
    merged = ytdlopts.merge({"allowed_extractors": ["default"]}, opts)
    assert merged["allowed_extractors"] == ["10play"] and merged["format"] == "best"


@pytest.mark.parametrize("kind", ["youtube", "iview"])
def test_a_source_with_no_login_has_no_lock(store, kind):
    assert resolve_opts(kind, None, store) == {}


@pytest.mark.parametrize("kind", LOGINS)
def test_with_no_login_set_there_is_no_lock(tmp_path, monkeypatch, kind):
    for names in credentials.ENV_VARS.values():
        for name in names:
            monkeypatch.delenv(name, raising=False)
    assert resolve_opts(kind, None, tmp_path / "none.json") == {}


def test_a_login_with_no_extractor_to_hold_it_to_is_refused():
    class Other(Source):
        name, NETRC_SERVICE = "other", "other"
    with pytest.raises(ValueError, match="other"):
        sources.locked(Other, {"username": "a", "password": "b"})


def test_videos_already_probed_under_a_login_keep_their_place_in_the_cache():
    login = {"username": "viewer@example.com", "password": "hunter2"}
    assert ytdlopts.fingerprint({**login, "allowed_extractors": ["10play"]}) == ytdlopts.fingerprint(login)
    assert ytdlopts.fingerprint(login) != ytdlopts.fingerprint({**login, "format": "best"})
