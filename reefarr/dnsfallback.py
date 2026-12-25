"""Names this box's DNS won't answer, looked up another way: config.yml's `dns_fallback:`.

Every 10 stream is asked for at pubads.g.doubleclick.net, Google's ad server
(10's streams are ad-inserted by Google DAI; yt-dlp drops the ad segments). A
network whose DNS blocks ads answers 0.0.0.0 for that name, and then every 10
probe and download fails. So the operator can list names
here, and for those names alone, when the system's answer is no use, the name
is asked of a public resolver over HTTPS (DNS-over-HTTPS) instead.

"No use" is exactly: the lookup failed, or every address it gave is one a
blocker answers with, the unspecified address (0.0.0.0, ::) or a loopback one.
An ordinary answer is used as it is, so a name that resolves never costs a
request, and a name that isn't listed is never touched, however it resolves.
What comes back from the public resolver is used only if it is a public IPv4
address. Only the lookup changes: the connection is still made to the name, so
TLS still checks the certificate against it.

It works by wrapping socket.getaddrinfo, which every connection yt-dlp,
requests and urllib make from Python goes through, once per process. Empty is
off: nothing is wrapped until a list is first given, and a process that had one
and is given an empty list keeps the wrapper, which then passes every lookup
straight through. A program yt-dlp starts does its own lookups and gets none of
this: ffmpeg, which yt-dlp hands a stream only when its own downloader can't
take it (10's HLS it takes). The processes this one starts get the list through
the environment (ENV): the download child reads config.yml for other things but
takes this list from there, and the series form's check child and the grab
page's look-up child read no config.yml at all; each calls install_from_env as
it starts. So a running download keeps the list it started with.

Only an IPv4 address comes back from the fallback, so a lookup that asks for
IPv6 alone, or one that says its host is already an address (AI_NUMERICHOST),
is the system's to answer.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import socket
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)

ENV = "TVG_DNS_FALLBACK"
# asked in turn; the second only if the first gives no usable answer
RESOLVERS = ("https://cloudflare-dns.com/dns-query", "https://dns.google/resolve")
TIMEOUT = 5
# the most one lookup of a listed name waits, across both resolvers (_within)
LOOKUP_BUDGET = 10
# a name as config.yml may list one: letters, digits and hyphens, dotted, with a
# top-level part of letters. Not an address, not a pattern, not a wildcard
# (ASCII: re.I alone lets "İ" and the Kelvin sign through as letters)
HOSTNAME = re.compile(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", re.I | re.A)
# how long an answer is kept: the resolver's TTL, held between these. Having no
# answer from either resolver is kept for the shorter, so a resolver the box
# can't reach costs one wait a minute and not one per lookup
_MIN_TTL, _MAX_TTL = 60, 3600

_lock = threading.Lock()
_hosts: frozenset[str] = frozenset()
_cache: dict[str, tuple[str | None, float]] = {}
_said: set[str] = set()
_real = None
# set while this thread asks a resolver: its own lookup of the resolver's name
# goes straight to the system, even where that name is listed
_asking = threading.local()


def _name(host) -> str | None:
    return host.lower().rstrip(".") if isinstance(host, str) else None


def _blocked(answer) -> bool:
    """Every address in a getaddrinfo answer is one a DNS blocker gives."""
    try:
        addresses = [ipaddress.ip_address(entry[4][0].split("%")[0]) for entry in answer]
    except (ValueError, IndexError, TypeError):
        return False
    return bool(addresses) and all(a.is_unspecified or a.is_loopback for a in addresses)


def _ask(resolver: str, name: str) -> tuple[str, int] | None:
    """(a public IPv4 address for `name`, its TTL) from one resolver, or None."""
    url = f"{resolver}?{urllib.parse.urlencode({'name': name, 'type': 'A'})}"
    request = urllib.request.Request(url, headers={"accept": "application/dns-json"})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            data = json.loads(response.read(65536))
    except Exception as exc:  # noqa: BLE001 — a resolver that can't be asked is no answer
        log.warning("dns_fallback: %s couldn't be asked about %s (%s)", resolver, name, type(exc).__name__)
        return None
    answers = data.get("Answer") if isinstance(data, dict) else None
    for answer in answers if isinstance(answers, list) else []:
        if not isinstance(answer, dict) or answer.get("type") != 1:
            continue
        try:
            address = ipaddress.IPv4Address(answer.get("data"))
        except ValueError:
            continue
        # is_global is true of multicast too (224.0.0.1, 239.255.255.250),
        # which is no host to connect to
        if address.is_global and not address.is_multicast:
            ttl = answer.get("TTL")
            return str(address), ttl if isinstance(ttl, int) and not isinstance(ttl, bool) else _MIN_TTL
    return None


def _within(deadline: float, resolver: str, name: str) -> tuple[str, int] | None:
    """_ask, given what is left of the lookup's LOOKUP_BUDGET and no more.

    urlopen's timeout is per socket operation, not per request: a resolver that
    answers a byte at a time, or a slow connect followed by a slow TLS handshake,
    can hold one ask for several TIMEOUTs, and a lookup asks two resolvers. A
    lookup is made inside somebody else's connection (a probe, a download, a
    page's request), so it is asked on a thread and abandoned at the deadline.
    An abandoned ask runs on and is thrown away; it holds no lock, and its own
    lookup of the resolver's name goes to the system (_asking, set on the
    asking thread)."""
    left = deadline - time.monotonic()
    if left <= 0:
        return None
    answer: list = []

    def ask() -> None:
        # _asking is per thread, so the caller's mark doesn't reach this one
        _asking.on = True
        answer.append(_ask(resolver, name))

    asker = threading.Thread(target=ask, name="dns-fallback", daemon=True)
    asker.start()
    asker.join(left)
    if asker.is_alive():
        log.warning("dns_fallback: %s didn't answer about %s within %ss", resolver, name, LOOKUP_BUDGET)
        return None
    return answer[0] if answer else None


def _lookup(name: str) -> str | None:
    with _lock:
        kept = _cache.get(name)
        if kept and kept[1] > time.monotonic():
            return kept[0]
    deadline = time.monotonic() + LOOKUP_BUDGET
    for resolver in RESOLVERS:
        found = _within(deadline, resolver, name)
        if found:
            address, ttl = found
            with _lock:
                _cache[name] = (address, time.monotonic() + min(max(ttl, _MIN_TTL), _MAX_TTL))
            return address
    with _lock:
        _cache[name] = (None, time.monotonic() + _MIN_TTL)
    return None


def _getaddrinfo(host, port, *args, **kwargs):
    name = _name(host)
    # getaddrinfo(host, port, family=0, type=0, proto=0, flags=0)
    family = kwargs.get("family", args[0] if args else 0)
    flags = kwargs.get("flags", args[3] if len(args) > 3 else 0)
    if (name not in _hosts or getattr(_asking, "on", False)
            or family == socket.AF_INET6 or flags & socket.AI_NUMERICHOST):
        return _real(host, port, *args, **kwargs)
    try:
        answer, failed = _real(host, port, *args, **kwargs), None
    except socket.gaierror as exc:
        answer, failed = None, exc
    if answer is not None and not _blocked(answer):
        return answer
    _asking.on = True
    try:
        address = _lookup(name)
    finally:
        _asking.on = False
    if address is None:
        if failed is not None:
            raise failed
        return answer
    if name not in _said:
        _said.add(name)
        log.info("dns_fallback: this box's DNS gave no usable address for %s; using %s from DNS-over-HTTPS",
                 name, address)
    return _real(address, port, *args, **kwargs)


def use(hosts) -> None:
    """Fall back for these names from now on, in this process and in what it
    starts. Called with config.yml's list each time it is read, so a change
    reaches a running loop at its next cycle. An empty list is off."""
    global _hosts, _real
    names = frozenset(n for n in (_name(h) for h in hosts or ()) if n and HOSTNAME.fullmatch(n))
    with _lock:
        if names and _real is None:
            _real = socket.getaddrinfo
            socket.getaddrinfo = _getaddrinfo
        _hosts = names
    # written only when it changes: the web UI calls this on every request, and
    # setting the environment while another thread starts a child is best done
    # as seldom as possible
    value = ",".join(sorted(names))
    if os.environ.get(ENV, "") != value:
        if value:
            os.environ[ENV] = value
        else:
            os.environ.pop(ENV, None)


def install_from_env() -> None:
    """For a child: the list its parent set (use). Anything in it that isn't a
    name is dropped, as config.yml's would have been refused."""
    raw = os.environ.get(ENV)
    if raw:
        use(raw.split(","))
