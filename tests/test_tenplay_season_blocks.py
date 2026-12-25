"""A 10 season of more than one block says so.

Every season of every recorded show (2026-10-08) is one block of `content`, and only
the first is read. A second is 10 changing the page, and its cards would have been
missing from the listing without a word: the one quiet path in that source.
"""

from __future__ import annotations

import logging

from test_tenplay import card, carousel, page, source

_ONE = carousel("Episodes", card("tpv260101aaaaa", "S1 Ep. 1 - A", ident=1))


def _season(*blocks):
    return source({"/show": page(), "/api/shows/show/episodes/season-1": {"content": list(blocks)}})


def test_a_season_of_two_blocks_says_so(caplog):
    src = _season({"components": [_ONE]}, {"components": []})

    with caplog.at_level(logging.WARNING):
        cands = src.enumerate(40)

    assert [c.id for c in cands] == ["tpv260101aaaaa"]
    assert "season season-1 has 2 blocks and only the first is read" in caplog.text


def test_a_season_of_one_block_says_nothing(caplog):
    with caplog.at_level(logging.WARNING):
        _season({"components": [_ONE]}).enumerate(40)

    assert "blocks" not in caplog.text
