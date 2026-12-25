"""A DNS fallback lookup waits no longer than LOOKUP_BUDGET across both resolvers.

urlopen's timeout is per socket operation, so one ask could take several of
them, and a lookup asks two resolvers: a listed name could hold a probe or a
download for well over ten seconds. Each ask runs on a thread and is abandoned
at the lookup's deadline (dnsfallback._within).
"""

from __future__ import annotations

import threading
import time

from reefarr import dnsfallback


def test_a_dns_fallback_lookup_waits_no_longer_than_its_budget(monkeypatch):
    """Both resolvers stalling cost LOOKUP_BUDGET, not two of them."""
    release = threading.Event()
    asked = []

    def stalls(resolver, name):
        asked.append(resolver)
        release.wait(5)
        return ("142.250.124.155", 300)
    monkeypatch.setattr(dnsfallback, "_ask", stalls)
    monkeypatch.setattr(dnsfallback, "_cache", {})
    monkeypatch.setattr(dnsfallback, "LOOKUP_BUDGET", 0.3)

    started = time.monotonic()
    try:
        assert dnsfallback._lookup("pubads.g.doubleclick.net") is None
    finally:
        release.set()
    assert time.monotonic() - started < 1.0
    assert asked == [dnsfallback.RESOLVERS[0]], "the budget was spent on the first; the second isn't started"


def test_a_dns_fallback_ask_marks_its_own_thread(monkeypatch):
    """The ask runs on a thread of its own, so the mark that sends its own lookup
    of the resolver's name to the system has to be set there."""
    seen = []
    monkeypatch.setattr(dnsfallback, "_ask",
                        lambda resolver, name: seen.append(getattr(dnsfallback._asking, "on", False)))

    dnsfallback._within(time.monotonic() + 1, dnsfallback.RESOLVERS[0], "pubads.g.doubleclick.net")

    assert seen == [True]
