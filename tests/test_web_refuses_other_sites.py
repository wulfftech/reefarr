"""A form sent by another web site changes nothing, and Reefarr can be told which names are its own.

The page has no login, so a page the operator had open elsewhere could post any of its forms: the
browser sends a plain form across sites without asking. It does say where the form came from.
"""

from __future__ import annotations

import logging

import pytest

from reefarr.web import create_app, sameorigin
from test_web import _BrowserClient, web_client  # noqa: F401

LAN = "192.0.2.10:8600"


@pytest.fixture
def client(web_client):  # noqa: F811
    return web_client[0]


def _press(client, host=LAN, **headers):
    """Run now for every series: a form with no fields that changes a file."""
    return client.post("/run", headers={"Host": host, **{k.replace("_", "-"): v
                                                         for k, v in headers.items()}}).status_code


@pytest.mark.parametrize("host, headers", [
    (LAN, {}),                                              # curl, a script
    (LAN, {"Origin": "http://192.0.2.10:8600"}),
    ("reefarr:8600", {"Origin": "http://REEFARR:8600"}),
    ("reefarr.example.com", {"Origin": "https://reefarr.example.com"}),     # a proxy ending https
    ("reefarr.example.com:443", {"Origin": "https://reefarr.example.com"}),
    ("reefarr.example.com", {"Origin": "http://reefarr.example.com"}),
    ("[2001:db8::1]:8600", {"Origin": "http://[2001:db8::1]:8600"}),
    (LAN, {"Sec-Fetch-Site": "same-origin", "Origin": "http://192.0.2.10:8600"}),
    # the browser's own word, where a proxy passes on another Host than the one asked for
    ("reefarr:8600", {"Sec-Fetch-Site": "same-origin", "Origin": "https://reefarr.example.com"}),
    (LAN, {"Sec-Fetch-Site": "none"}),
])
def test_its_own_forms_and_scripts_are_taken(client, host, headers):
    assert _press(client, host, **headers) in (302, 303)


@pytest.mark.parametrize("host, headers", [
    (LAN, {"Origin": "https://evil.example"}),
    (LAN, {"Origin": "null"}),
    (LAN, {"Origin": ""}),
    (LAN, {"Origin": "http://192.0.2.10"}),                 # another port is another program
    (LAN, {"Origin": "http://192.0.2.10:8601"}),
    (LAN, {"Origin": "https://192.0.2.10"}),
    ("reefarr.example.com", {"Origin": "https://reefarr.example.com:8443"}),
    ("reefarr.example.com", {"Origin": "https://reefarr.example.com.evil.example"}),
    ("reefarr.example.com", {"Origin": "https://sonarr.example.com"}),
    (LAN, {"Origin": "http://192.0.2.10:8600@evil.example"}),
    (LAN, {"Origin": "http://192.0.2.10:99999"}),
    (LAN, {"Origin": "file://"}),
    (LAN, {"Sec-Fetch-Site": "cross-site"}),
    (LAN, {"Sec-Fetch-Site": "same-site"}),
    # both: neither one's yes outweighs the other's no
    (LAN, {"Sec-Fetch-Site": "cross-site", "Origin": "http://192.0.2.10:8600"}),
])
def test_another_sites_form_is_refused(client, host, headers):
    assert _press(client, host, **headers) == 403


def test_every_route_that_changes_anything_is_covered(client):
    routes = [r for r in client.application.url_map.iter_rules() if r.methods - {"GET", "HEAD", "OPTIONS"}]
    assert len(routes) > 40
    for rule in routes:
        url = rule.build({a: 1 for a in rule.arguments})[1]
        for method in rule.methods - {"GET", "HEAD", "OPTIONS"}:
            got = client.open(url, method=method, headers={"Host": LAN, "Origin": "https://evil.example"})
            assert got.status_code == 403, rule


def test_a_refused_form_changes_nothing(web_client):  # noqa: F811
    client, config_path, _ = web_client
    before = config_path.read_bytes()
    got = client.post("/settings/checks", data={"notify_enabled": "1"},
                      headers={"Host": LAN, "Origin": "https://evil.example"})
    assert got.status_code == 403 and config_path.read_bytes() == before


def test_a_page_is_read_from_a_link_anywhere(client):
    """Plex sends the browser back here after signing in, and links are links."""
    got = client.get("/", headers={"Host": LAN, "Sec-Fetch-Site": "cross-site",
                                   "Origin": "https://app.plex.tv"})
    assert got.status_code == 200
    for method in ("HEAD", "OPTIONS"):
        assert client.open("/", method=method, headers={
            "Host": LAN, "Origin": "https://app.plex.tv"}).status_code == 200


# ── the names it is known by ─────────────────────────────────────────────────


@pytest.fixture
def named(web_client, monkeypatch):  # noqa: F811
    _, config_path, _ = web_client
    monkeypatch.setenv(sameorigin.HOSTS_VAR, " Reefarr.example.com , https://tv.example.org/ ,, ")
    app = create_app(str(config_path))
    app.test_client_class = _BrowserClient
    return app.test_client()


@pytest.mark.parametrize("host", [
    "reefarr.example.com", "REEFARR.example.com:443", "reefarr.example.com.", "tv.example.org",
    LAN, "127.0.0.1:8600", "[2001:db8::1]:8600", "localhost:8600", "reefarr:8600", "box.lan",
    "box.local:8600", "box.home.arpa", "box.internal"])
def test_a_name_it_is_known_by_and_a_local_one_are_answered(named, host):
    assert named.get("/healthz", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", [
    "evil.example", "evil.example:8600", "x.reefarr.example.com", "reefarr.example.com.evil.example",
    "192.0.2.10.evil.example", "lan.example", "a.evillan"])
def test_any_other_name_is_refused(named, host):
    assert named.get("/", headers={"Host": host}).status_code == 403
    assert named.get("/healthz", headers={"Host": host}).status_code == 403


def test_a_rebound_names_form_is_refused_though_it_looks_like_our_own(named):
    assert _press(named, "evil.example:8600", Origin="http://evil.example:8600") == 403


def test_a_listed_names_form_is_taken_through_a_proxy_that_changes_the_host(named):
    assert _press(named, "reefarr:8600", Origin="https://reefarr.example.com") in (302, 303)
    assert _press(named, "reefarr:8600", Origin="https://evil.example") == 403


@pytest.mark.parametrize("value", [None, "", " , ,"])
def test_with_no_names_set_none_is_checked(web_client, monkeypatch, value):  # noqa: F811
    _, config_path, _ = web_client
    if value is None:
        monkeypatch.delenv(sameorigin.HOSTS_VAR, raising=False)
    else:
        monkeypatch.setenv(sameorigin.HOSTS_VAR, value)
    client = create_app(str(config_path)).test_client()
    assert client.get("/healthz", headers={"Host": "anything.example"}).status_code == 200


def test_a_refusal_puts_nothing_of_the_request_in_the_log_or_the_page(named, caplog):
    with caplog.at_level(logging.WARNING):
        for url, host in (("/run", LAN), ("/run", "evil.example")):
            got = named.post(url, headers={"Host": host, "Origin": "https://evil.example"})
            assert "evil" not in got.get_data(as_text=True)
    assert len(caplog.records) == 2 and "evil" not in caplog.text


def test_compose_hands_the_names_to_the_web_container():
    from test_compose_bazarr import COMPOSE
    text = COMPOSE.read_text(encoding="utf-8")
    web = text.split("\n  reefarr-web:\n")[1].split("\n  reefarr-fallback:\n")[0]
    assert "- REEFARR_WEB_HOSTS=${REEFARR_WEB_HOSTS:-}" in web
