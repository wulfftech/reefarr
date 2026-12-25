"""The stored scan's `counts`, read as far as it can be.

`counts` is how many shows each platform's catalogue held at the last scan:
{"iview": 1599}, one line per platform on /manage. The file is JSON on disk and
hand-editable, and the template does report.counts.items() on it, so read as
found `"counts": 378`, a string, a list or None is a jinja2 UndefinedError on
/manage (and on the old /recon address that redirects there), and a report with
no `counts` at all does it too. Every field in the stored scan is read through
a reader that says what of it is usable, and that includes `counts` and, further
down, `first_seen`, `sonarr_series` and `last_scan`, which sit in the same table.

Read as far as it can be: a mapping of platform (a string) to a count (a whole
number, from 0 up, that a person could believe as a number of shows), or none.
What is kept of a mapping with some bad entries is the good ones, so a mangled
neighbour does not blank the line for a platform that is fine.
"""
from __future__ import annotations

import html
import json
import re

import pytest

from reefarr import manage
from reefarr.catalogues import platform_name

from test_web import _manage_state, web_client  # noqa: F401


# every shape `counts` can be, and what of it is a count. The mixed mappings are
# the ones a "drop the field whole" fix would fail: the platform that is fine
# keeps its line.
HOSTILE = {
    "an int": (378, {}),
    "a string": ("iview: 378", {}),
    "a list": ([378, 12], {}),
    "a list of pairs": ([["iview", 378]], {}),
    "a float": (1.5, {}),
    "a bool": (True, {}),
    "none": (None, {}),
    "an empty mapping": ({}, {}),
    "good entries": ({"iview": 1599, "curiositystream": 40},
                     {"iview": 1599, "curiositystream": 40}),
    "zero is a count": ({"iview": 0}, {"iview": 0}),
    "a string count": ({"iview": "1599", "youtube": 3}, {"youtube": 3}),
    "a null count": ({"iview": None, "youtube": 3}, {"youtube": 3}),
    "a bool count": ({"iview": True, "youtube": 3}, {"youtube": 3}),
    "a float count": ({"iview": 1599.0, "youtube": 3}, {"youtube": 3}),
    "a negative count": ({"iview": -4, "youtube": 3}, {"youtube": 3}),
    "a list count": ({"iview": [1599], "youtube": 3}, {"youtube": 3}),
    "a mapping count": ({"iview": {"n": 1599}, "youtube": 3}, {"youtube": 3}),
    "a count nobody has a catalogue that big for": ({"iview": 10 ** 30, "youtube": 3},
                                                     {"youtube": 3}),
    "a count of thousands of digits": ({"iview": 10 ** 4000, "youtube": 3}, {"youtube": 3}),
    "a blank name": ({"": 5, "  ": 6, "iview": 1599}, {"iview": 1599}),
    "an over-long name": ({"i" * 500: 5, "iview": 1599}, {"iview": 1599}),
    # blank to the eye and not to str.strip(): a row with a count under no label
    "a zero-width name": ({"\u200b": 3, "iview": 1599}, {"iview": 1599}),
    "a non-breaking-space name": ({"\u00a0": 3, "iview": 1599}, {"iview": 1599}),
    "a name with a newline": ({"x\nfoo": 2, "iview": 1599}, {"iview": 1599}),
    "a name with a bidi override": ({"a\u202eb": 1, "iview": 1599}, {"iview": 1599}),
    "a name with a NUL": ({"PLATFORM\x00": 7, "iview": 1599}, {"iview": 1599}),
    # letters and marks, not spaces or format characters: isprintable() passes
    # every one of these, and each is a row with a count and no visible label
    "a Hangul filler name": ({"\u3164": 9, "iview": 1599}, {"iview": 1599}),
    "a braille blank name": ({"\u2800": 9, "iview": 1599}, {"iview": 1599}),
    "a combining grapheme joiner name": ({"\u034f": 8, "iview": 1599}, {"iview": 1599}),
    "a name of stacked accents": ({"a" + "\u0301" * 62: 8, "iview": 1599}, {"iview": 1599}),
    "a name with a trailing newline": ({"iview\n": 8, "youtube": 3}, {"youtube": 3}),
    "a name that is not ASCII": ({"caf\u00e9": 8, "iview": 1599}, {"iview": 1599}),
    "a name that is markup": ({"<b>x</b>": 8, "iview": 1599}, {"iview": 1599}),
    "a name that starts with punctuation": ({"-iview": 8, ".x": 8, "iview": 1599},
                                            {"iview": 1599}),
    "a name of the longest allowed length": ({"i" * 64: 5, "iview": 1599},
                                             {"i" * 64: 5, "iview": 1599}),
    "a name one over the longest": ({"i" * 65: 5, "iview": 1599}, {"iview": 1599}),
}


def test_a_report_with_no_counts_has_none():
    assert manage.counts_in({}) == {}


@pytest.mark.parametrize("stored, kept", HOSTILE.values(), ids=HOSTILE.keys())
def test_counts_are_the_platforms_with_a_count(stored, kept):
    assert manage.counts_in({"counts": stored}) == kept


def test_a_name_that_is_not_a_string_is_no_platform():
    """JSON object keys are always strings, so a file cannot hold one: this is
    the reader holding to what it says (str to int) for a caller that hands it a
    report it built some other way, where None or a tuple would be drawn as the
    label of a table row."""
    assert manage.counts_in({"counts": {None: 1, 5: 2, ("a",): 3, "iview": 4}}) == {"iview": 4}


def test_the_order_a_scan_wrote_is_kept():
    stored = {"iview": 1, "curiositystream": 2, "youtube": 3}

    assert list(manage.counts_in({"counts": stored})) == ["iview", "curiositystream", "youtube"]


def test_the_edge_of_what_a_count_can_be():
    """A catalogue this tool walks is a few thousand shows at most. Nine
    million and a bit is where a number stops being a count of shows and starts
    being something for the layout to survive, and is the edge."""
    edge = manage.MAX_COUNT

    assert manage.counts_in({"counts": {"iview": edge, "youtube": edge + 1}}) == {"iview": edge}
    assert edge >= 1_000_000, "a real catalogue is never refused"


def test_only_so_many_platforms_are_kept():
    """Every entry of a mapping this size passes the bounds on a name and a
    count, and a page draws one row for each: two hundred thousand of them is
    fifteen megabytes for one GET. The first ones the file has are the ones
    kept, in its order."""
    stored = {f"p{i}": i for i in range(50_000)}

    kept = manage.counts_in({"counts": stored})

    assert len(kept) == manage._MAX_PLATFORMS
    assert list(kept.items()) == list(stored.items())[:manage._MAX_PLATFORMS]
    assert manage._MAX_PLATFORMS >= 8, "a scan of every platform there is is never cut"


def test_the_bad_entries_do_not_use_up_the_cap():
    stored = {f"bad{i}": -1 for i in range(1000)} | {"iview": 1599}

    assert manage.counts_in({"counts": stored}) == {"iview": 1599}


def test_a_scan_that_writes_counts_reads_back_as_it_was():
    """counts_in is not a second opinion on what scan() writes: everything a
    scan can put there is kept whole."""
    written = {"iview": 1599, "curiositystream": 0, "youtube": 12}

    assert manage.counts_in({"counts": written}) == written


# ── the page ────────────────────────────────────────────────────────────────


def _facts(body):
    """The rows of the page's summary table (table.facts), each a list of its
    cells' text. The first row is the last scan, the last is the arrivals, and
    between them are a row per counted platform and then, over a count, Sonarr's."""
    assert '<table class="facts">' in body, "the summary table is drawn"
    table = body.split('<table class="facts">', 1)[1].split("</table>", 1)[0]
    rows = []
    for tr in table.split("<tbody>", 1)[1].split("<tr>")[1:]:
        cells = re.findall(r"<td[^>]*>(.*?)</td>", tr, re.S)
        rows.append([" ".join(html.unescape(re.sub(r"<[^>]+>", "", c)).split()) for c in cells])
    return rows


def _last_scan_row(body):
    """The summary table's first row, as markup."""
    return body.split('<table class="facts">', 1)[1].split("<tbody>", 1)[1].split("</tr>", 1)[0]


def _number(cell):
    """The figure a value cell leads with."""
    return int(re.match(r"\d+", cell).group())


def _counted(body):
    """(label, figure) for each row between the last scan and the arrivals."""
    return [(label, _number(value)) for label, value in _facts(body)[1:-1]]


def _platforms(kept):
    return [(platform_name(p), n) for p, n in kept.items()]


@pytest.mark.parametrize("stored, kept", HOSTILE.values(), ids=HOSTILE.keys())
def test_manage_renders_over_a_hand_edited_counts(web_client, tmp_path, stored, kept):
    """`"counts": 378` would be `.items()` on an int, a bare 500 until the next
    weekly scan wrote the file again."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", counts=stored, sonarr_series=None)

    resp = client.get("/manage")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert _counted(body) == _platforms(kept)


def test_manage_renders_a_report_with_no_counts_at_all(web_client, tmp_path):
    client, _, _ = web_client
    report = _manage_state(tmp_path / "manage.json")
    del report["counts"]
    (tmp_path / "manage.json").write_text(json.dumps(report), encoding="utf-8")

    resp = client.get("/manage")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert [n for _, n in _counted(body)] == [430], "Sonarr's row and no platform's"


def test_the_old_address_renders_over_it_too(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", counts=378)

    assert client.get("/recon", follow_redirects=True).status_code == 200


def test_without_counts_the_rest_of_the_summary_is_still_there(web_client, tmp_path):
    """Nothing is drawn for a platform nobody counted: no heading over nothing,
    and no row saying "0 shows" that the file never said. The rest of the table
    is what it was."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", counts="lots", sonarr_series=430)

    body = client.get("/manage").get_data(as_text=True)
    rows = _facts(body)

    assert "<time" in _last_scan_row(body), \
        "the last scan's row leads"
    assert _counted(body) == [(rows[1][0], 430)], "Sonarr's row and no platform's"
    assert _number(rows[-1][1]) == 0, "the arrivals row ends it"


def test_a_good_counts_renders_as_it_always_did(web_client, tmp_path):
    client, _, _ = web_client
    counts = {"iview": 1599, "curiositystream": 40, "youtube": 0}
    _manage_state(tmp_path / "manage.json", counts=counts, sonarr_series=None)

    body = client.get("/manage").get_data(as_text=True)

    assert _counted(body) == _platforms(counts), "each platform, in the file's order"


def test_a_platform_name_that_is_markup_draws_no_row(web_client, tmp_path):
    """A name is an identifier, so markup in one is not a name at all: no row,
    and nothing of it in the page, escaped or otherwise. (Autoescape is still
    on underneath, but nothing that reaches the template can be markup.)"""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  counts={"<script>alert(1)</script>": 5, "iview": 1599}, sonarr_series=None)

    body = client.get("/manage").get_data(as_text=True)

    assert "alert(1)" not in body
    assert _counted(body) == _platforms({"iview": 1599})


def test_a_page_over_a_huge_counts_is_a_page_and_not_a_megabytes_of_rows(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", counts={f"p{i}": i for i in range(50_000)},
                  sonarr_series=None)

    resp = client.get("/manage")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert len(_counted(body)) == manage._MAX_PLATFORMS
    assert len(body) < 500_000


def test_a_name_that_only_looks_blank_draws_no_row(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  counts={"\u200b": 3, "x\nfoo": 2, "a\u202eb": 1, "\u3164": 9, "\u2800": 7,
                          "\u034f": 8, "a" + "\u0301" * 62: 6, "iview": 1599},
                  sonarr_series=None)

    body = client.get("/manage").get_data(as_text=True)

    assert _counted(body) == _platforms({"iview": 1599})
    for looks_blank in ("\u200b", "\u202e", "\u3164", "\u2800", "\u034f", "\u0301"):
        assert looks_blank not in body


# ── the rest of the summary table, off the same file ────────────────────────
#
# `counts` is not the only field of the table that a hand edit can break: the
# cells beside it are read through readers of their own, and a hand edit of any
# of them would otherwise be the same bare 500, or the same unbounded cell.

FIRST_SEEN = {
    "an int": (5, []),
    "a bool": (True, []),
    "a string": ("iview", []),
    "a mapping": ({"iview": 1}, []),
    "none": (None, []),
    "a list holding a list": ([[1]], []),
    "a list holding a mapping": ([{}], []),
    "a list holding numbers": ([1, 2.5, True, None], []),
    "blank and hostile names": (["", "  ", "​", "a\nb", "iview"], ["iview"]),
    "an over-long name": (["i" * 500, "iview"], ["iview"]),
    "names that only look blank": (["\u3164", "\u2800", "\u034f", "a" + "\u0301" * 62, "iview"],
                                   ["iview"]),
    "good names": (["iview", "curiositystream"], ["iview", "curiositystream"]),
}


@pytest.mark.parametrize("stored, kept", FIRST_SEEN.values(), ids=FIRST_SEEN.keys())
def test_first_seen_is_the_names_in_it(stored, kept):
    assert manage.first_seen_in({"first_seen": stored}) == kept


def test_first_seen_is_bounded_too():
    stored = [f"p{i}" for i in range(50_000)]

    assert manage.first_seen_in({"first_seen": stored}) == stored[:manage._MAX_PLATFORMS]


def test_a_report_with_no_first_seen_has_none():
    assert manage.first_seen_in({}) == []


def _new_since(body):
    """What the facts table's last row says is new since the last scan."""
    table = body.split('<table class="facts">', 1)[1].split("</tbody>", 1)[0]
    return re.findall(r"<td>(.*?)</td>", table, re.S)[-1]


@pytest.mark.parametrize("stored, kept", FIRST_SEEN.values(), ids=FIRST_SEEN.keys())
def test_manage_renders_over_a_hand_edited_first_seen(web_client, tmp_path, stored, kept):
    """`"first_seen": 5` would be iterating an int, and `[[1]]` a list handed to a
    dict lookup: a bare 500 on /manage."""
    client, _, _ = web_client

    _manage_state(tmp_path / "manage.json", first_seen=stored)
    resp = client.get("/manage")

    assert resp.status_code == 200
    assert (_new_since(resp.get_data(as_text=True)) == "&mdash;") is bool(kept), \
        "a platform scanned for the first time leaves nothing to count against"


SERIES = {
    "an int": (430, 430),
    "zero": (0, 0),
    "a string": ("430", None),
    "a list": ([430], None),
    "a mapping": ({"n": 430}, None),
    "a float": (430.0, None),
    "a bool": (True, None),
    "none": (None, None),
    "a negative": (-1, None),
    "past the ceiling": (10 ** 30, None),
    "thousands of digits": (10 ** 4000, None),
    "a string of a megabyte": ("9" * 1_000_000, None),
}


@pytest.mark.parametrize("stored, kept", SERIES.values(), ids=SERIES.keys())
def test_series_is_a_count_or_nothing(stored, kept):
    assert manage.series_in({"sonarr_series": stored}) == kept


def test_a_report_with_no_series_has_none():
    assert manage.series_in({}) is None


@pytest.mark.parametrize("stored, kept", SERIES.values(), ids=SERIES.keys())
def test_manage_draws_the_sonarr_row_only_over_a_count(web_client, tmp_path, stored, kept):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", sonarr_series=stored)

    resp = client.get("/manage")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert len(body) < 500_000
    counted = [n for _, n in _counted(body)]
    assert counted == [1599] + ([] if kept is None else [kept])


def test_a_report_with_no_sonarr_series_at_all(web_client, tmp_path):
    client, _, _ = web_client
    report = _manage_state(tmp_path / "manage.json")
    del report["sonarr_series"]
    (tmp_path / "manage.json").write_text(json.dumps(report), encoding="utf-8")

    resp = client.get("/manage")

    assert resp.status_code == 200
    assert _counted(resp.get_data(as_text=True)) == _platforms({"iview": 1599})


SCANNED = {
    "a timestamp": ("2026-09-24T03:00:00+00:00", "2026-09-24T03:00:00+00:00"),
    "with microseconds": ("2026-09-24T03:00:00.123456+00:00", "2026-09-24T03:00:00.123456+00:00"),
    "a huge string": ("x" * 1_000_000, ""),
    "a list": (["2026-09-24T03:00:00+00:00"], ""),
    "an int": (5, ""),
    "none": (None, ""),
}


@pytest.mark.parametrize("stored, kept", SCANNED.values(), ids=SCANNED.keys())
def test_the_timestamp_is_a_string_the_size_of_one(stored, kept):
    assert manage.scanned_at({"last_scan": stored}) == kept


def test_a_huge_last_scan_is_not_copied_into_the_page(web_client, tmp_path):
    """The table is still there, over a stamp that says nothing, which is what
    an unparseable one draws. What is not there is the megabyte,
    written twice: once into datetime= and once through the filters."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", last_scan="x" * 1_000_000)

    resp = client.get("/manage")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert 'datetime=""' in _last_scan_row(body)
    assert len(body) < 500_000


def _new_since_cell(body):
    """What the arrivals row, the summary table's last, says."""
    return _facts(body)[-1][-1]


def test_the_arrivals_cell_is_a_dash_only_over_a_first_seen_that_is_readable(web_client, tmp_path):
    """The cell reads first_seen too: a first_seen with nothing usable in it
    says nothing about a first scan, and the count of arrivals is the truth."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", first_seen=[5, ""])
    unreadable = _new_since_cell(client.get("/manage").get_data(as_text=True))
    _manage_state(tmp_path / "manage.json", first_seen=["iview"])
    readable = _new_since_cell(client.get("/manage").get_data(as_text=True))

    assert unreadable == "0"
    assert readable == "\u2014"
