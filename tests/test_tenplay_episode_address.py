"""Which pasted addresses may be given the 10 login, and what comes with it.

A manual grab has no source type, so until now it never had a login. The one
exception is an address that is, as a whole, a 10 episode's
(tenplay.episode_address), and sources.episode_login is what hands that one the
login, with yt-dlp's allowed_extractors held to 10's extractor. Everything that
gives a manual grab the 10 login goes through these two, so the hostile
addresses are pinned here once; each caller's own test file pins that it asks.

The gate is the whole parsed address: scheme, host, port and path, and nothing
else in the string. A prefix or a substring match (yt-dlp's _VALID_URL, and
LOGIN_URL, are prefix matches) is not enough for handing out the operator's
account.
"""

from __future__ import annotations

import pytest

from test_tenplay import replaying

from reefarr import credentials, downloads, manualgrab, sources
from reefarr.sources.tenplay import TenplaySource, episode_address

EP = "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok"
PATH = "/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok"
USER = "viewer@example.com"
PASSWORD = "correct horse battery staple"

GOOD = [
    EP,
    "https://www.10.com.au" + PATH,
    "https://10play.com.au" + PATH,
    "https://www.10play.com.au" + PATH,
    "https://10.com.au/neighbours/episodes/season-42/episode-9107/tpv240902nzqyp",
    "https://10.com.au/have-you-been-paying-attention/episodes/2026/"
    "have-you-been-paying-attention-2026-ep-7/tpv260303abcde",
    # the shape 10's own pages have had since December 2026
    "https://10.com.au/show/have-you-been-paying-attention/2026/episodes/video/tpv260720wzrvj",
    "https://www.10.com.au/show/the-loud-house/season-1/episodes/video/tpv220616upbok",
]
NEW = "https://10.com.au/show/the-loud-house/season-1/episodes/video/tpv220616upbok"

HOSTILE = {
    # lookalike hosts, subdomains, and 10's name somewhere other than the host
    "lookalike-suffix": "https://10.com.au.evil.example" + PATH,
    "lookalike-prefix": "https://evil10.com.au" + PATH,
    "lookalike-hyphen": "https://evil-10.com.au" + PATH,
    "lookalike-dash-for-dot": "https://10-com.au" + PATH,
    "lookalike-co": "https://10.co.au" + PATH,
    "lookalike-com": "https://10.com" + PATH,
    "subdomain-api": "https://api.10.com.au" + PATH,
    "subdomain-cdn": "https://cdn.10play.com.au" + PATH,
    "subdomain-www2": "https://www2.10.com.au" + PATH,
    "subdomain-deep": "https://www.www.10.com.au" + PATH,
    "old-name-suffix": "https://10play.com.au.evil.example" + PATH,
    "ip-address": "https://203.0.113.10" + PATH,
    "host-in-path": "https://evil.example/10.com.au" + PATH,
    "host-in-query": "https://evil.example/?u=" + EP,
    # a login in front of the host
    "userinfo-user": "https://user@10.com.au" + PATH,
    "userinfo-user-pass": "https://user:pass@10.com.au" + PATH,
    "userinfo-empty": "https://@10.com.au" + PATH,
    "userinfo-colon": "https://:@10.com.au" + PATH,
    "userinfo-10-then-evil": "https://10.com.au@evil.example" + PATH,
    "userinfo-10-pass-then-evil": "https://10.com.au:443@evil.example" + PATH,
    "userinfo-two-ats": "https://a@10.com.au@evil.example" + PATH,
    # explicit ports, the default one included
    "port-443": "https://10.com.au:443" + PATH,
    "port-80": "https://10.com.au:80" + PATH,
    "port-8443": "https://10.com.au:8443" + PATH,
    "port-empty": "https://10.com.au:" + PATH,
    "port-past-65535": "https://10.com.au:99999" + PATH,
    "port-on-www": "https://www.10play.com.au:443" + PATH,
    # percent-encoding, anywhere
    "pct-host-dot": "https://10%2Ecom.au" + PATH,
    "pct-host-at": "https://10.com.au%40evil.example" + PATH,
    "pct-path-hyphen": "https://10.com.au/the-loud-house/episodes/season-1/ep%2D1/tpv220616upbok",
    "pct-path-letter": "https://10.com.au/the-loud-house/episodes/season-1/ep-1/%74pv220616upbok",
    "pct-path-slash": "https://10.com.au/the-loud-house%2Fepisodes/season-1/ep-1/tpv220616upbok",
    "pct-dot-segments": EP + "%2F..%2F..%2Fevil",
    "pct-nul": EP + "%00",
    # Unicode that reads as 10's address or normalises into one
    "fullwidth-digits-host": "https://１０.com.au" + PATH,
    "cyrillic-o-host": "https://10.cоm.au" + PATH,
    "fullwidth-at-host": "https://10.com.au＠evil.example" + PATH,
    "fullwidth-colon-host": "https://10.com.au：443" + PATH,
    "fullwidth-solidus": "https://10.com.au／the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "zero-width-space-host": "https://10.com.au​" + PATH,
    "arabic-indic-digits-id": "https://10.com.au/the-loud-house/episodes/season-1/ep-1/"
                              "tpv٢٢٠٦١٦upbok",
    "kelvin-sign-id": EP[:-1] + "K",
    "accented-slug": "https://10.com.au/the-loûd-house/episodes/season-1/ep-1/tpv220616upbok",
    "idna-punycode-host": "https://xn--10-ylb.com.au" + PATH,
    # the DNS root, which provider_for folds away and yt-dlp does not
    "trailing-dot": "https://10.com.au." + PATH,
    "trailing-dot-www": "https://www.10play.com.au." + PATH,
    # scheme
    "http": "http://10.com.au" + PATH,
    "scheme-capitals": "HTTPS://10.com.au" + PATH,
    "scheme-mixed": "Https://10.com.au" + PATH,
    "scheme-relative": "//10.com.au" + PATH,
    "scheme-ftp": "ftp://10.com.au" + PATH,
    "scheme-one-slash": "https:/10.com.au" + PATH,
    "scheme-three-slashes": "https:///10.com.au" + PATH,
    "scheme-none": "10.com.au" + PATH,
    # case, which yt-dlp's _VALID_URL doesn't fold
    "host-capitals": "https://10.COM.AU" + PATH,
    "path-capitals": "https://10.com.au/The-Loud-House/episodes/season-1/ep-1/tpv220616upbok",
    "id-capitals": "https://10.com.au/the-loud-house/episodes/season-1/ep-1/TPV220616UPBOK",
    # paths that aren't one episode's own page
    "show-page": "https://10.com.au/the-loud-house",
    "season-page": "https://10.com.au/the-loud-house/episodes/season-1",
    "web-extra": "https://10.com.au/australian-survivor/web-extras/season-10-brains-v-brawn-ii/"
                 "myless-journey/tpv250414jdmtf",
    "id-under-the-show": "https://10.com.au/the-loud-house/tpv220616upbok",
    "id-alone": "https://10.com.au/tpv220616upbok",
    "article-id": "https://10.com.au/the-loud-house/episodes/season-1/ep-1/tpa220616upbok",
    "short-id": "https://10.com.au/the-loud-house/episodes/season-1/ep-1/tpv22061upbok",
    "new-show-page": "https://10.com.au/show/the-loud-house",
    "new-extra": "https://10.com.au/show/the-loud-house/extras/video/tpv220616upbok",
    "new-news-clip": "https://10.com.au/news/10s-late-news/video/tpv261218lbsjh",
    "new-lookalike": "https://10.com.au.evil.example/show/the-loud-house/season-1/episodes/video/tpv220616upbok",
    "new-query": NEW + "?autoplay=1",
    "new-trailing-slash": NEW + "/",
    "new-http": NEW.replace("https", "http", 1),
    "new-dot-segment": "https://10.com.au/show/../season-1/episodes/video/tpv220616upbok",
    "new-other-first-word": "https://10.com.au/shows/the-loud-house/season-1/episodes/video/tpv220616upbok",
    "trailing-slash": EP + "/",
    "trailing-letter": EP + "x",
    "trailing-segment": EP + "/evil",
    "second-id": EP + "/tpv220616upbok",
    "extra-segment": "https://10.com.au/a/b/episodes/season-1/ep-1/tpv220616upbok",
    "double-slash": "https://10.com.au//the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "dot-segments": "https://10.com.au/the-loud-house/episodes/season-1/../../x/episodes/a/b/"
                    "tpv220616upbok",
    "dot-segment-alone": "https://10.com.au/the-loud-house/episodes/./ep-1/tpv220616upbok",
    "backslash": "https://10.com.au\\the-loud-house/episodes/season-1/ep-1/tpv220616upbok",
    "semicolon-params": EP + ";x=1",
    # a query or a fragment, an empty one included, and the open-redirect shapes
    "empty-query": EP + "?",
    "query": EP + "?autoplay=1",
    "query-redirect": EP + "?next=https://evil.example/",
    "redirect-path": "https://10.com.au/redirect?to=https://evil.example" + PATH,
    "empty-fragment": EP + "#",
    "fragment": EP + "#t=10",
    "fragment-at": EP + "#@evil.example",
    # what urlsplit drops before it parses
    "leading-space": " " + EP,
    "trailing-space": EP + " ",
    "tab-inside": EP[:20] + "\t" + EP[20:],
    "newline-inside": EP[:30] + "\n" + EP[30:],
    "carriage-return-end": EP + "\r",
    "nul-end": EP + "\x00",
    "leading-control": "\x01" + EP,
    # an unclosed IPv6 bracket, which urlsplit refuses
    "unclosed-bracket": "https://[10.com.au" + PATH,
}


@pytest.mark.parametrize("url", GOOD)
def test_an_episodes_own_address_is_one(url):
    assert episode_address(url)


@pytest.mark.parametrize("url", HOSTILE.values(), ids=HOSTILE.keys())
def test_anything_else_is_not(url):
    assert not episode_address(url)


@pytest.mark.parametrize("value", [None, 7, b"https://10.com.au", [EP], {"url": EP}, ""])
def test_a_value_that_isnt_text_is_not(value):
    assert not episode_address(value)


@pytest.mark.parametrize("url", GOOD)
def test_every_address_it_takes_is_10s_by_every_other_rule(url):
    """yt-dlp's 10 extractor takes it (LOGIN_URL is its _VALID_URL), the download
    queue paces it as 10, the grab page accepts it as a paste, and a queued 10
    entry would be given the login for it too: the gate is narrower than each."""
    assert TenplaySource.LOGIN_URL.match(url)
    assert downloads.provider_for(None, url) == "tenplay"
    assert manualgrab.check_url(url) == (url, "")
    assert downloads.login_refusal("tenplay", url) is None


@pytest.mark.parametrize("recording", [
    "tenplay_the_loud_house_2026_10_08.json", "tenplay_neighbours_2026_10_08.json",
    "tenplay_masterchef_2026_10_08.json", "tenplay_paw_patrol_2026_10_08.json",
    "tenplay_hybpa_2026_10_08.json", "tenplay_hybpa_2026_12_27.json", "tenplay_the_loud_house_2026_12_27.json",
])
def test_every_episode_the_listing_builds_is_one(recording):
    """The addresses this source's own listing makes, off what 10 answered on
    2026-10-08 and, rebuilt, on 2026-12-27: 10's JSON kept the shape they had."""
    urls = {c.url for c in replaying(recording).enumerate(10_000)}

    assert urls
    assert [u for u in urls if not episode_address(u)] == []


# ── the login that goes with it ────────────────────────────────────────────


@pytest.fixture
def login(tmp_path, monkeypatch):
    """A 10 login in the credential file and none in the environment, and a
    record of every time a login is looked up."""
    for var in credentials.ENV_VARS["10play"]:
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / "credentials.json"
    credentials.save(path, "10play", USER, PASSWORD)
    looked_up = []
    real_get = credentials.get
    monkeypatch.setattr(credentials, "get",
                        lambda *a, **k: looked_up.append(a) or real_get(*a, **k))
    return path, looked_up


@pytest.mark.parametrize("url", GOOD)
def test_an_episode_gets_the_10_login_locked_to_10s_extractor(login, url):
    path, _ = login

    assert sources.episode_login(url, path) == {
        "username": USER, "password": PASSWORD, "allowed_extractors": ["10play"]}


def test_the_lock_names_the_extractor_yt_dlp_calls_10s():
    """TenPlayIE.IE_NAME in yt-dlp 2026.08.19; allowed_extractors matches it whole
    and case-blind, so this is the one extractor that can be handed the login."""
    assert TenplaySource.EXTRACTOR == "10play"


@pytest.mark.parametrize("url", list(HOSTILE.values()) + [None, 7],
                         ids=list(HOSTILE.keys()) + ["none", "int"])
def test_anything_else_gets_nothing_and_no_login_is_looked_up(login, url):
    path, looked_up = login

    assert sources.episode_login(url, path) == {}
    assert looked_up == []


def test_no_credential_file_is_no_login(login):
    _, looked_up = login

    assert sources.episode_login(EP, None) == {}
    assert looked_up == []


def test_no_10_login_set_is_nothing_and_no_lock_either(tmp_path, monkeypatch):
    for var in credentials.ENV_VARS["10play"]:
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / "credentials.json"
    credentials.save(path, "curiositystream", USER, PASSWORD)

    assert sources.episode_login(EP, path) == {}


def test_the_environment_login_wins_as_it_does_for_a_10_source(login, monkeypatch):
    path, _ = login
    monkeypatch.setenv("TENPLAY_USERNAME", "box@example.com")
    monkeypatch.setenv("TENPLAY_PASSWORD", "from the environment")

    got = sources.episode_login(EP, path)

    assert (got["username"], got["password"]) == ("box@example.com", "from the environment")
    assert got["allowed_extractors"] == ["10play"]

