"""config.yml's dns_fallback: names this box's DNS won't answer, looked up over HTTPS.

A DNS that blocks ads answers 0.0.0.0 for pubads.g.doubleclick.net, which every 10
stream is asked for at (sources/tenplay.py). These pin that a listed name is
looked up another way only when the system's answer is no use, that nothing
else is ever touched, that what comes back is used only if it is a public
address, and that the processes the loop and the web UI start get the list.
Nothing here makes a request: the system's lookup and the resolvers are fakes.
"""

from __future__ import annotations

import socket

import pytest

import reefarr.__main__ as main_mod
from reefarr import config as config_mod
from reefarr import dnsfallback

AD = "pubads.g.doubleclick.net"


def _answer(address):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (address, 443))]


@pytest.fixture
def dns(monkeypatch):
    """The system's DNS as a dict (name -> address, or missing to fail), the
    public resolver as another, and the module put back as it was."""
    system, public, asked = {}, {}, []

    def real(host, port, *args, **kwargs):
        if host in system:
            return _answer(system[host])
        if host.replace(".", "").isdigit():
            return _answer(host)
        raise socket.gaierror(11001, "getaddrinfo failed")

    def ask(resolver, name):
        asked.append((resolver, name))
        return public.get((resolver, name))

    monkeypatch.setattr(socket, "getaddrinfo", real)
    monkeypatch.setattr(dnsfallback, "_real", None)
    monkeypatch.setattr(dnsfallback, "_hosts", frozenset())
    monkeypatch.setattr(dnsfallback, "_cache", {})
    monkeypatch.setattr(dnsfallback, "_said", set())
    monkeypatch.setattr(dnsfallback, "_ask", ask)
    # set and then deleted, so the undo takes it back to how it was: deleting a
    # variable that isn't set records nothing, and use() sets it
    monkeypatch.setenv(dnsfallback.ENV, "")
    monkeypatch.delenv(dnsfallback.ENV)
    yield system, public, asked


def _cloudflare(public, name=AD, address="142.250.124.155", ttl=300):
    public[(dnsfallback.RESOLVERS[0], name)] = (address, ttl)


def test_off_is_nothing_wrapped(dns):
    before = socket.getaddrinfo
    dnsfallback.use([])
    assert socket.getaddrinfo is before


@pytest.mark.parametrize("blocked", ["0.0.0.0", "::", "127.0.0.1", None])
def test_a_listed_name_the_dns_blocks_is_looked_up_over_https(dns, blocked):
    system, public, asked = dns
    if blocked:
        system[AD] = blocked
    _cloudflare(public)
    dnsfallback.use([AD])

    assert socket.getaddrinfo(AD, 443)[0][4][0] == "142.250.124.155"
    assert asked == [(dnsfallback.RESOLVERS[0], AD)]


def test_a_listed_name_that_resolves_costs_no_request(dns):
    system, public, asked = dns
    system[AD] = "142.250.1.1"
    _cloudflare(public)
    dnsfallback.use([AD])

    assert socket.getaddrinfo(AD, 443)[0][4][0] == "142.250.1.1"
    assert asked == []


def test_a_name_not_listed_is_never_touched_however_it_resolves(dns):
    system, public, asked = dns
    system["ads.example.com"] = "0.0.0.0"
    _cloudflare(public, name="ads.example.com")
    dnsfallback.use([AD])

    assert socket.getaddrinfo("ads.example.com", 443)[0][4][0] == "0.0.0.0"
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo("nowhere.example.com", 443)
    assert asked == []


def test_the_second_resolver_is_asked_when_the_first_gives_nothing(dns):
    system, public, asked = dns
    system[AD] = "0.0.0.0"
    public[(dnsfallback.RESOLVERS[1], AD)] = ("142.250.124.156", 300)
    dnsfallback.use([AD])

    assert socket.getaddrinfo(AD, 443)[0][4][0] == "142.250.124.156"
    assert [r for r, _ in asked] == list(dnsfallback.RESOLVERS)


def test_no_answer_anywhere_is_the_systems_own_answer(dns):
    system, _public, _asked = dns
    dnsfallback.use([AD])
    with pytest.raises(socket.gaierror):
        socket.getaddrinfo(AD, 443)
    system[AD] = "0.0.0.0"
    assert socket.getaddrinfo(AD, 443)[0][4][0] == "0.0.0.0"


def test_an_answer_is_kept_for_its_ttl(dns, monkeypatch):
    system, public, asked = dns
    system[AD] = "0.0.0.0"
    _cloudflare(public, ttl=300)
    clock = [1000.0]
    monkeypatch.setattr(dnsfallback.time, "monotonic", lambda: clock[0])
    dnsfallback.use([AD])

    socket.getaddrinfo(AD, 443)
    clock[0] += 299
    socket.getaddrinfo(AD, 443)
    assert len(asked) == 1
    clock[0] += 2
    socket.getaddrinfo(AD, 443)
    assert len(asked) == 2


@pytest.mark.parametrize("data, used", [
    ("142.250.124.155", True), ("10.0.0.5", False), ("192.168.0.1", False), ("127.0.0.1", False),
    ("0.0.0.0", False), ("::1", False), ("not an address", False), (5, False), (None, False),
    ("224.0.0.1", False), ("239.255.255.250", False),
])
def test_only_a_public_ipv4_address_is_used(data, used, monkeypatch):
    """What a resolver says is held to being a public address: a private one
    would send the connection somewhere on the LAN."""
    class Response:
        def __init__(self, body):
            self.body = body

        def read(self, n):
            return self.body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    import json
    body = json.dumps({"Status": 0, "Answer": [{"name": AD, "type": 1, "TTL": 60, "data": data}]}).encode()
    monkeypatch.setattr(dnsfallback.urllib.request, "urlopen", lambda req, timeout: Response(body))
    found = dnsfallback._ask(dnsfallback.RESOLVERS[0], AD)
    assert (found is not None) is used


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"Answer": 5}', b'{"Answer": [5, {"type": "1"}]}'])
def test_a_resolver_answer_of_the_wrong_shape_is_no_answer(body, monkeypatch):
    class Response:
        def read(self, n):
            return body

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(dnsfallback.urllib.request, "urlopen", lambda req, timeout: Response())
    assert dnsfallback._ask(dnsfallback.RESOLVERS[0], AD) is None


def test_a_resolver_that_cant_be_reached_is_no_answer(monkeypatch):
    def down(req, timeout):
        raise OSError("unreachable")
    monkeypatch.setattr(dnsfallback.urllib.request, "urlopen", down)
    assert dnsfallback._ask(dnsfallback.RESOLVERS[0], AD) is None


def test_asking_a_resolver_never_falls_back_for_its_own_name(dns, monkeypatch):
    """A listed resolver name is looked up by the system while it is being
    asked, or the fallback would ask itself forever."""
    system, _public, _asked = dns
    system["cloudflare-dns.com"] = "0.0.0.0"
    looked = []

    def ask(resolver, name):
        looked.append(socket.getaddrinfo("cloudflare-dns.com", 443)[0][4][0])
        return None
    monkeypatch.setattr(dnsfallback, "_ask", ask)
    dnsfallback.use(["cloudflare-dns.com"])

    assert socket.getaddrinfo("cloudflare-dns.com", 443)[0][4][0] == "0.0.0.0"
    assert looked == ["0.0.0.0", "0.0.0.0"]


def test_the_list_reaches_the_processes_this_one_starts(dns):
    dnsfallback.use([AD.upper(), "not a name", "x" * 300])
    assert dnsfallback._hosts == {AD}
    import os
    assert os.environ[dnsfallback.ENV] == AD
    dnsfallback.use([])
    assert dnsfallback.ENV not in os.environ


def test_a_child_takes_the_list_from_the_environment(dns, monkeypatch):
    monkeypatch.setenv(dnsfallback.ENV, f"{AD},../etc,")
    dnsfallback.install_from_env()
    assert dnsfallback._hosts == {AD}


def test_every_command_takes_the_list_from_the_environment_first(dns, monkeypatch):
    """The download child, the series form's check child and the grab page's
    look-up child read no config.yml; main hands each the parent's list first."""
    seen = []
    monkeypatch.setattr(dnsfallback, "install_from_env", lambda: seen.append("env"))
    monkeypatch.setattr(main_mod, "cmd_probe_one", lambda args: seen.append("probe-one") or 0)
    main_mod.main(["probe-one"])
    assert seen == ["env", "probe-one"]


def test_the_loop_takes_each_config_s_list(dns, monkeypatch, tmp_path):
    from types import SimpleNamespace
    fresh = SimpleNamespace(dns_fallback=[AD], sonarr_url="http://sonarr.invalid", sonarr_api_key="k")
    monkeypatch.setattr(main_mod.Config, "load", lambda path: fresh)
    seen = []
    monkeypatch.setattr(dnsfallback, "use", lambda hosts: seen.append(list(hosts)))
    main_mod._reload(SimpleNamespace(config="config.yml", limit=None), SimpleNamespace(), None)
    assert seen == [[AD]]


def test_the_web_ui_takes_each_config_s_list(dns, monkeypatch):
    from types import SimpleNamespace

    from reefarr import web
    monkeypatch.setattr(web.Config, "load", lambda path: SimpleNamespace(dns_fallback=[AD]))
    seen = []
    monkeypatch.setattr(dnsfallback, "use", lambda hosts: seen.append(list(hosts)))
    web._read_config("config.yml")
    assert seen == [[AD]]


def test_no_answer_from_either_resolver_is_kept_for_a_minute(dns, monkeypatch):
    """A resolver the box can't reach costs one wait a minute, not one a lookup."""
    system, _public, asked = dns
    system[AD] = "0.0.0.0"
    clock = [1000.0]
    monkeypatch.setattr(dnsfallback.time, "monotonic", lambda: clock[0])
    dnsfallback.use([AD])

    socket.getaddrinfo(AD, 443)
    socket.getaddrinfo(AD, 443)
    assert len(asked) == len(dnsfallback.RESOLVERS)
    clock[0] += 61
    socket.getaddrinfo(AD, 443)
    assert len(asked) == 2 * len(dnsfallback.RESOLVERS)


@pytest.mark.parametrize("ttl, kept", [(5, 60), (300, 300), (999_999, 3600)])
def test_an_answer_is_kept_between_a_minute_and_an_hour(dns, monkeypatch, ttl, kept):
    system, public, asked = dns
    system[AD] = "0.0.0.0"
    _cloudflare(public, ttl=ttl)
    clock = [1000.0]
    monkeypatch.setattr(dnsfallback.time, "monotonic", lambda: clock[0])
    dnsfallback.use([AD])

    socket.getaddrinfo(AD, 443)
    clock[0] += kept - 1
    socket.getaddrinfo(AD, 443)
    assert len(asked) == 1
    clock[0] += 2
    socket.getaddrinfo(AD, 443)
    assert len(asked) == 2


@pytest.mark.parametrize("call", [
    lambda: socket.getaddrinfo(AD, 443, socket.AF_INET6),
    lambda: socket.getaddrinfo(AD, 443, family=socket.AF_INET6),
    lambda: socket.getaddrinfo(AD, 443, 0, 0, 0, socket.AI_NUMERICHOST),
    lambda: socket.getaddrinfo(AD, 443, flags=socket.AI_NUMERICHOST),
])
def test_a_lookup_the_fallback_cant_answer_is_the_systems(dns, call):
    """It has only IPv4 to give, and a host said to be an address is no name."""
    system, public, asked = dns
    system[AD] = "0.0.0.0"
    _cloudflare(public)
    dnsfallback.use([AD])
    assert call()[0][4][0] == "0.0.0.0"
    assert asked == []


def test_the_environment_is_written_only_when_the_list_changes(dns, monkeypatch):
    """The web UI calls use() on every request."""
    import os

    class Recording(dict):
        writes = 0

        def __setitem__(self, key, value):
            Recording.writes += 1
            super().__setitem__(key, value)

        def pop(self, key, *default):
            Recording.writes += 1
            return super().pop(key, *default)

    env = Recording(os.environ)
    monkeypatch.setattr(dnsfallback.os, "environ", env)
    dnsfallback.use([AD])
    dnsfallback.use([AD])
    dnsfallback.use([AD.upper()])
    assert Recording.writes == 1
    dnsfallback.use([])
    dnsfallback.use([])
    assert Recording.writes == 2


def test_the_name_is_said_once_a_process(dns, caplog):
    import logging
    system, public, _asked = dns
    system[AD] = "0.0.0.0"
    _cloudflare(public)
    dnsfallback.use([AD])
    with caplog.at_level(logging.INFO, logger="reefarr.dnsfallback"):
        socket.getaddrinfo(AD, 443)
        socket.getaddrinfo(AD, 443)
    assert caplog.text.count("no usable address for pubads.g.doubleclick.net") == 1


# ── config.yml ─────────────────────────────────────────────────────────────


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


def _config(**top):
    return {"series": [{"tvdb_id": 1, "sources": [{"type": "iview", "show": "x"}]}], **top}


def test_it_ships_off(tmp_path, monkeypatch):
    assert _load(_config(), tmp_path, monkeypatch).dns_fallback == []
    assert _load(_config(dns_fallback=None), tmp_path, monkeypatch).dns_fallback == []


def test_names_are_read_lowercased_once_each(tmp_path, monkeypatch):
    cfg = _load(_config(dns_fallback=["PubAds.G.DoubleClick.net.", AD]), tmp_path, monkeypatch)
    assert cfg.dns_fallback == [AD]


@pytest.mark.parametrize("raw, said", [
    (AD, "has to be a list"), ({"hosts": [AD]}, "has to be a list"), (True, "has to be a list"),
    ([AD, 5], "item 2 is not a host name"), (["*.doubleclick.net"], "item 1"),
    (["142.250.124.155"], "item 1"), (["http://pubads.g.doubleclick.net"], "item 1"), ([""], "item 1"),
    (["\u0130nfo.example.com"], "item 1"), (["\u212aelvin.example.com"], "item 1"),
])
def test_a_list_that_isnt_one_of_names_is_refused_by_name(raw, said, tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as refused:
        _load(_config(dns_fallback=raw), tmp_path, monkeypatch)
    assert "dns_fallback:" in str(refused.value) and said in str(refused.value)
