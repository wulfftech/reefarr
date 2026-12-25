"""Addresses in text that reaches a page, a row or the log.

A row and a page are drawn with no login, so an address on one is replaced
whole (ADDRESS, network_failure). The log is the operator's own and has to say
which host something failed on, so there an address keeps its scheme, host and
path and loses only the parts that carry a secret (without_secrets). One module
for both, so the two can't drift apart: a pattern changed in one copy and not
the other would let an address onto a page through the other path.
"""

from __future__ import annotations

import re

# An address as a row or a page finds one: a scheme, then anything up to a
# space. Replaced by "<url>" (sources.base.said_on_a_row, nearmiss.on_a_row).
ADDRESS = re.compile(r"\b[a-z][a-z0-9+.-]*://\S+", re.I)


def network_failure(exc: Exception) -> str | None:
    """A network error said without its message, or None for anything else.

    requests quotes the URL it asked in the message of every exception it
    raises ("500 Server Error ... for url: http://host:8989/sonarr/api/v3/...",
    urllib3's "HTTPConnectionPool(host='host', port=8989): Max retries
    exceeded"), and a failed series' row is drawn on a page with no login and
    kept in .status.json. So this says the type, and the HTTP status if
    something answered: the choice web._sonarr_failed and manage._sonarr_failed
    make for the same reason.

    Told by shape, not by class. Every exception requests raises has a
    `response` slot (None when nothing answered), so does anything else a
    client library raises about an HTTP answer, and this module can't name
    requests' classes anyway: the suite stubs the module out whole. A
    `response` that can't be read is not asked again, and is not quoted
    either: the type is all this can say for it.
    """
    kind = type(exc).__name__
    try:
        if not hasattr(exc, "response"):
            return None
        status = getattr(exc.response, "status_code", None)
    except Exception:
        return kind
    return f"{kind}: HTTP {status}" if isinstance(status, int) else kind


# An address inside a sentence: its scheme, then an optional userinfo (whatever runs up to
# an "@" before any "/"), then the host and path, then an optional query or fragment.
ADDRESS_IN_TEXT = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?:[^/\s@'\"<>]*@)?(?P<hostpath>[^\s?#'\"<>)]*)(?:[?#][^\s'\"<>)]*)?")


def without_secrets(text: str) -> str:
    """`text` with every address in it cut down to its scheme, host and path.

    The userinfo, the query and the fragment are where an address keeps a secret
    (a login, a token, an API key that some services take as a parameter), and
    they are the parts of a quoted address that tell the operator nothing about
    which host went wrong. What stays is what does: the host, the port and the
    path. This is for the log, which is the operator's own and has to say which
    host a series failed on; the row on the tracked-series page says less than
    this and holds the address back whole (network_failure).
    """
    text = ADDRESS_IN_TEXT.sub(lambda m: m.group("scheme") + m.group("hostpath"), text)
    return _PATH_IN_TEXT.sub(lambda m: m.group("path"), text)


# urllib3 names the address it gave up on by its path alone ("Max retries exceeded
# with url: /api/v3/command/1?apikey=..."), with the host said separately; that
# path's query is cut the same way.
_PATH_IN_TEXT = re.compile(r"(?P<path>\burl: /[^\s?#'\"<>)]*)[?#][^\s'\"<>)]*")
