"""Every percent a page draws is held to 0 to 100 by one function, statefile.percent.

A percent goes into a style attribute and into the JSON the strip's tick paints
from, so what reaches a page is a float from 0 to 100, or None, whatever a file
said. Three places hold one: progress.read, for the Run's own download off
.progress.json; downloads, for a queued download's report, as the child writes it
(_dump_report) and as the pump and the web read it (read_report); and
web._percent_out, which rounds the report's to one place for the strip and the
Downloads table. They hold it the same way, by the rule their docstrings
give and the tick's own pctOf follows: past 100 is 100 and below 0 is
0, however far past (a stream yt-dlp only had an estimate for can send more than
it estimated, and a hand-edited file can say anything), and what is not a finite
int or float, as JSON writes them, is None.

The numbers are written out, not read off a constant.
"""

from __future__ import annotations

import enum
import json
import math

import pytest

from reefarr import downloads, progress, statefile
from reefarr import web as web_module


class _Pct(enum.IntEnum):
    FIFTY = 50


class _Float(float):
    pass


# (what a file or a child said, what every reader of it holds it to)
EDGES = [
    (-5, 0.0), (-1, 0.0), (0, 0.0), (0.5, 0.5), (33.333, 33.333), (50, 50.0), (50.0, 50.0),
    (99.96, 99.96), (100, 100.0), (100.04, 100.0), (150, 100.0),
    # far past either end is still past it: no bound of a size or a rate applies to a percent
    (2 ** 40, 100.0), (2 ** 40 + 1, 100.0), (10 ** 13, 100.0), (2 ** 63, 100.0), (10 ** 400, 100.0),
    (1e300, 100.0), (-2 ** 40 - 1, 0.0), (-1e300, 0.0),
    # not a finite number as JSON writes one
    (math.inf, None), (-math.inf, None), (math.nan, None), (True, None), (False, None), ("50", None),
    (None, None), ([50], None), ({"percent": 50}, None), (_Pct.FIFTY, None), (_Float(50.0), None),
]
IDS = ["-5", "-1", "0", "0.5", "33.333", "50", "50.0", "99.96", "100", "100.04", "150", "2**40",
       "2**40 + 1", "10**13", "2**63", "10**400", "1e300", "-2**40 - 1", "-1e300", "inf", "-inf", "nan",
       "true", "false", "a string", "null", "a list", "a dict", "an IntEnum", "a float subclass"]


def _same(got, expected) -> bool:
    """Equal and of the same type: a float, or None. 50 and 50.0 are equal and the
    page draws them differently ("50%" and "50.0%")."""
    return got is None if expected is None else (type(got) is float and got == expected)


@pytest.mark.parametrize("value, expected", EDGES, ids=IDS)
def test_the_percent(value, expected):
    assert _same(statefile.percent(value), expected)


@pytest.mark.parametrize("value, expected", EDGES, ids=IDS)
def test_the_runs_percent_is_held_the_same_way(value, expected):
    assert _same(progress._current({"percent": value})["percent"], expected)


@pytest.mark.parametrize("value, expected", EDGES, ids=IDS)
def test_a_childs_report_is_held_the_same_way_as_it_is_written(value, expected):
    report = downloads.Report(token="0123456789abcdef", phase="downloading", percent=value)

    assert _same(downloads._dump_report(report)["percent"], expected)


@pytest.mark.parametrize("value, expected", EDGES, ids=IDS)
def test_what_the_strip_is_given_is_held_the_same_way_and_rounded(value, expected):
    assert _same(web_module._percent_out(value), None if expected is None else round(expected, 1))


def test_the_runs_percent_far_past_a_hundred_draws_as_a_hundred(tmp_path):
    """Off the file, as the strip and /progress.json read it. An int as wide as an
    int64 is the widest the Run's file can carry: statefile.load reads a wider one
    as null, before any percent rule sees it."""
    path = tmp_path / "progress.json"
    for value, expected in ((2 ** 40 + 1, 100.0), (2 ** 63 - 1, 100.0), (-2 ** 40 - 1, 0.0), (1e300, 100.0),
                            (2 ** 63, None)):
        path.write_text(json.dumps({"current": {"percent": value}}), encoding="utf-8")
        assert _same(progress.read(path)["current"]["percent"], expected), value
