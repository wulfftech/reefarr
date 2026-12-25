"""Which requests the web UI answers at all: a form only from its own pages, and, once the names it
is reached by are set, only a page asked for by one of them.

The page has no login, on purpose, and this is not one: anybody on the LAN can open it and press
every button. What it keeps out is a web page somewhere else, open in a browser that can reach this
one, sending a form here without the person knowing. Every form here is a plain urlencoded one, which
a browser sends across sites without asking first.

- **A form's sender** (sent_from_elsewhere). A browser says which site a form came from in Origin,
  and, over https or on localhost, in Sec-Fetch-Site. No page can change either. Neither there is no
  browser: curl or a script, which no other site can drive.
- **The name in the address** (host_refused). A site can point its own name at this machine's
  address (DNS rebinding), and a browser then takes the two for one site. Only knowing the names this
  one goes by tells them apart, so it is checked only when REEFARR_WEB_HOSTS lists them. A name the
  public DNS can't hold needs no listing: an address, a name with no dot, or one under a suffix kept
  for local networks.
"""

from __future__ import annotations

import ipaddress
from urllib.parse import urlsplit

# REEFARR_WEB_HOSTS in the environment: the names a reverse proxy serves this under, comma-separated
HOSTS_VAR = "REEFARR_WEB_HOSTS"
_PORTS = {"http": 80, "https": 443}
# names no public DNS answers for: RFC 6761, 6762, 8375 and ICANN's .internal, and .lan and .home,
# which routers use and were never delegated
_LOCAL = (".localhost", ".local", ".home.arpa", ".internal", ".lan", ".home")


def _split(netloc) -> tuple | None:
    """(name, port or None) of a Host or an Origin's host, or None for what is neither."""
    try:
        parts = urlsplit(f"//{netloc}")
        name, port = parts.hostname, parts.port
    except ValueError:
        return None
    if not name or parts.path or parts.query or parts.fragment or "@" in parts.netloc:
        return None
    return name.rstrip("."), port


def names(value) -> frozenset:
    """The names in REEFARR_WEB_HOSTS. A port or a scheme typed with one is dropped, since the name
    is all that is compared."""
    out = set()
    for item in str(value or "").split(","):
        got = _split(item.strip().rpartition("://")[2].rstrip("/"))
        if got is not None:
            out.add(got[0])
    return frozenset(out)


def host_refused(host: str, allowed: frozenset) -> bool:
    """Whether a request for `host` is for a name this isn't known by. Never while none are set."""
    if not allowed:
        return False
    got = _split(host)
    if got is None:
        return True
    name = got[0]
    if name in allowed or name.endswith(_LOCAL) or not ("." in name or ":" in name):
        return False
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return True
    return False


def sent_from_elsewhere(headers, host: str, allowed: frozenset) -> bool:
    """Whether a browser sent this form from a page that isn't one of ours."""
    site = headers.get("Sec-Fetch-Site")
    if site is not None and site != "none":
        # another name on the same domain is another site here: it is another program's page
        return site != "same-origin"
    origin = headers.get("Origin")
    if origin is None:
        return False
    scheme, sep, netloc = origin.partition("://")
    theirs, ours = _split(netloc), _split(host)
    if not sep or theirs is None or scheme not in _PORTS:
        return True  # "null", which a sandboxed frame or a local file sends, among others
    if theirs[0] in allowed:
        return False  # a proxy that passes its own Host on rather than the one asked for
    if ours is None or theirs[0] != ours[0]:
        return True
    # by port and not by scheme: behind a proxy that ends https the page is https and this
    # request is not. A Host with no port is one on the page's own scheme's
    port = theirs[1] or _PORTS[scheme]
    return port != (ours[1] or _PORTS[scheme])
