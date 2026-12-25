"""What a download report's numbers, and a stored scan's counts, are held to.

A report's two byte counts are statefile.whole from 0 to 2**40
(downloads.REPORT_NUMBER_MAX), as the child writes them (_dump_report) and as the
pump and the web read them back (read_report): an int written as an int, never
a bool, a float or a string, the same object handed back.

A report's rate and time left (downloads._amount) and a stored scan's count of
shows (manage._is_count) are held the way statefile.number and statefile.whole
hold a field, on every value a file can carry; the table below is that claim.
They are their own functions because they take a subclass of int (and _amount
one of float), which the statefile checks refuse. JSON never writes one, and
yt-dlp's progress hook hands a report plain numbers, so nothing a file or a
download says can tell the two apart.

The bounds are written out, not read off the constants.
"""

from __future__ import annotations

import enum
import json
import math

import pytest

from reefarr import downloads, manage, statefile

from test_downloads import TOKEN, _read

CEILING = 2 ** 40
MAX_COUNT = 9_999_999


class _IntE(enum.IntEnum):
    FIVE = 5


class _Int(int):
    pass


class _Float(float):
    pass


# what JSON can carry: every one of these can be written in a report or a scan
WRITTEN = [
    True, False, 0, 0.0, -0.0, 1, 1.0, 1.5, 5, -1, -1.5, -2 ** 63, MAX_COUNT, MAX_COUNT + 1,
    CEILING, CEILING + 1, float(CEILING), CEILING + 0.5, 10 ** 30, 1e300, 2 ** 63 - 1, 2 ** 63,
    2 ** 64, 10 ** 400, "5", "", None, [5], {},
]
# and what only Python can: NaN and the infinities (a file's read as null), and subclasses
NOT_WRITTEN = [math.nan, math.inf, -math.inf, _IntE.FIVE, _Int(5), _Float(5.0)]


def _the_same(got, expected) -> bool:
    """The same answer: the very value handed back, or both None."""
    return got is expected or (got is None and expected is None)


@pytest.mark.parametrize("value", WRITTEN + NOT_WRITTEN, ids=repr)
def test_a_report_writes_its_byte_counts_as_statefile_whole(value):
    report = downloads.Report(token=TOKEN, phase="downloading", downloaded_bytes=value, total_bytes=value)

    dumped = downloads._dump_report(report)

    expected = statefile.whole(value, 0, CEILING)
    assert _the_same(dumped["downloaded_bytes"], expected)
    assert _the_same(dumped["total_bytes"], expected)


@pytest.mark.parametrize("value", WRITTEN, ids=repr)
def test_a_report_reads_its_byte_counts_as_statefile_whole(tmp_path, value):
    """Off the file, parsed the way read_report parses one (exactly: a wide int is
    the int it was written as, and held to the bound by the check)."""
    report = _read(tmp_path, {"token": TOKEN, "phase": "downloading",
                              "downloaded_bytes": value, "total_bytes": value})

    expected = statefile.whole(json.loads(json.dumps(value)), 0, CEILING)
    assert report.downloaded_bytes == expected and type(report.downloaded_bytes) is type(expected)
    assert report.total_bytes == expected and type(report.total_bytes) is type(expected)


@pytest.mark.parametrize("value", WRITTEN, ids=repr)
def test_a_reports_rate_and_time_left_are_held_as_statefile_number_holds_them(value):
    assert _the_same(downloads._amount(value), statefile.number(value, 0, CEILING))


@pytest.mark.parametrize("value", WRITTEN, ids=repr)
def test_a_count_of_shows_is_held_as_statefile_whole_holds_it(value):
    assert manage._is_count(value) is (statefile.whole(value, 0, MAX_COUNT) is not None)
