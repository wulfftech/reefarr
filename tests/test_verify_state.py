"""The shape of the page's asks to the verify container (reefarr/verify/state.py's ask_ok).

The page refuses what isn't a series or a season with files the container listed; the state file
refuses what isn't the shape the page writes, on its own, because anything can write the file.
"""

from __future__ import annotations

import pytest

from reefarr.verify import state


@pytest.mark.parametrize("kind, key, ok", [
    ("check", "77", True), ("check", "77:3", True), ("check", "77:0", True),
    ("check", "77:03", False), ("check", "077", False), ("check", "77:", False),
    ("check", "77:3:1", False), ("check", "77:-1", False), ("check", "0", False),
    ("check", "77:12345", False), ("check", 77, False), ("check", " 77", False),
    ("stop", "77", True), ("stop", "77:3", False), ("approve", "77", False),
])
def test_an_ask_is_only_the_shape_the_page_writes(kind, key, ok):
    assert state.ask_ok(kind, key) is ok


def test_a_refused_ask_leaves_the_file_as_it_was(tmp_path):
    path = tmp_path / ".verify-asks.json"
    assert state.ask(path, "check", "77:3")
    before = path.read_bytes()
    assert not state.ask(path, "check", "77:03")
    assert path.read_bytes() == before


# ── Remove Subtitles' ask ────────────────────────────────────────────────────


def test_an_unsub_ask_is_a_series_and_a_file_and_nothing_else():
    from reefarr.verify import state as st
    assert st.parse_unsub("77:1419") == (77, 1419)
    for bad in ("77", "77:", ":1419", "77:1419:3", "077:1419", "77:01419", "77:-1", "77:1419,1406",
                "77: 1419", "١٤:١٤", 77, None, "1" * 11 + ":1"):
        assert st.parse_unsub(bad) is None, bad
        assert not st.ask_ok("unsub", bad)
    assert st.ask_ok("unsub", "77:1419")
