"""tools/probe_cs_seasons.py reads `counts` from the stored scan the way the
page does, through manage.counts_in, and this pins that it goes on doing so.

The probe is piped into the container by hand and pointed at .manage.json, which
is hand-editable; its header prints the CuriosityStream catalogue total off
`counts`. test_manage_season covers the whole probe over a counts that is no
mapping. This is the header on its own, over the values a mapping can hold that
only counts_in refuses: reading the field raw (or with an isinstance and no more)
takes a bool for a number, a negative for a total, and a 4000-digit integer down
in the f-string, where str() of it raises past 4300 digits.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

PLATFORM = "curiositystream"


def _probe():
    path = Path(__file__).resolve().parent.parent / "tools" / "probe_cs_seasons.py"
    loaded = importlib.util.spec_from_file_location("probe_cs_seasons_counts", path)
    module = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(module)
    return module


def _header_text(counts, capsys) -> str:
    _probe().header({"counts": counts, "last_scan": "2026-09-01T00:00:00+00:00"}, [], "p")
    return " ".join(capsys.readouterr().out.split())


NOT_A_TOTAL = {
    "an int": 378,
    "a string": "378",
    "a list": [PLATFORM, 378],
    "none": None,
    "a mapping holding a bool": {PLATFORM: True},
    "a mapping holding a negative": {PLATFORM: -4},
    "a mapping holding a float": {PLATFORM: 378.0},
    "a mapping holding a string": {PLATFORM: "378"},
    "a mapping holding a null": {PLATFORM: None},
    "a mapping holding a huge int": {PLATFORM: 10 ** 4000},
    "a mapping holding an int past the ceiling": {PLATFORM: 10 ** 12},
    "a mapping with the platform under a hostile name": {PLATFORM + "\n": 378},
    "a mapping of other platforms": {"iview": 1599},
    "an empty mapping": {},
}


@pytest.mark.parametrize("counts", NOT_A_TOTAL.values(), ids=NOT_A_TOTAL.keys())
def test_the_header_states_no_total_over_a_counts_that_holds_none(counts, capsys):
    out = _header_text(counts, capsys)

    assert "CuriosityStream rows in the stored report: 0" in out
    assert "this is not the catalogue's total.)" in out
    assert "counted as" not in out


def test_the_header_states_the_total_the_scan_counted(capsys):
    out = _header_text({PLATFORM: 378, "iview": 1599}, capsys)

    assert "this is not the catalogue's total, which the last scan counted as 378.)" in out
