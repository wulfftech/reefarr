"""A 10 source can pin whether its show is in segments: `segments: true|false`.

Whether a show is in segments is worked out from what 10 lists today
(TenplaySource._candidates). If 10 expires the slashed seasons, a show flips: its ids
change from "tpvX-1" to "tpvX", which loses what the probe and dead-video caches knew,
and 10's half-hour numbers are stated again, bringing back the misnumbering of a
single-name card. Left out, it is worked out as before; the
one configured 10 source, The Loud House, sets none.
"""

from __future__ import annotations

import json

import pytest

from reefarr.cataloguecache import LISTED_WITH
from reefarr.config import SOURCE_OPTIONS
from reefarr.sources.tenplay import TenplaySource

from test_tenplay import FIXTURES


def _replayed(name, **options):
    """The source with `options`, answered from the 2026-10-08 recording."""
    recorded = json.loads((FIXTURES / f"tenplay_{name}_2026_10_08.json").read_text(encoding="utf-8"))
    src = TenplaySource(recorded["show"], **options)

    def get(path, params=None, text=False):
        for r in recorded["responses"]:
            if (r["path"], r["params"], r["text"]) == (path, params, text):
                return r["body"]
        raise AssertionError(f"not a request the recording made: {path} {params}")
    src._get = get
    return src


def _segmented(listed) -> bool:
    return any("-" in c.id for c in listed)


def test_left_out_it_is_worked_out_as_before():
    assert _segmented(_replayed("the_loud_house").enumerate(10_000))
    assert not _segmented(_replayed("masterchef").enumerate(10_000))


def test_pinned_false_a_show_in_segments_is_listed_by_the_half_hour():
    listed = _replayed("the_loud_house", segments=False).enumerate(10_000)
    assert listed and not _segmented(listed)


def test_pinned_true_a_show_not_in_segments_is_listed_as_segments():
    worked_out = _replayed("masterchef").enumerate(10_000)
    pinned = _replayed("masterchef", segments=True).enumerate(10_000)
    assert all(c.numbering is None for c in pinned)
    assert any(c.numbering is not None for c in worked_out)


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_anything_but_a_real_bool_is_worked_out(value):
    assert TenplaySource(show="x", segments=value).segments is None


def test_config_takes_it_as_true_or_false_and_a_change_lists_again():
    kind = SOURCE_OPTIONS["segments"]
    assert kind.takes(True) and kind.takes(False) and not kind.takes("yes")
    assert "segments" in LISTED_WITH
