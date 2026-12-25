"""A tracked-series row's imports, and the figure that adds them up
(web._overview, web._grabbed_since).

A row counts the larger of the download history's imports and its latest run's
own grabbed rows, never the sum. The grabbed rows count only when that run was
inside the 24 hours: one stays until the series runs again, which with the loop
stopped is days. The imported figure is what the rows say, so the two agree,
before there is a history too.
"""

from __future__ import annotations

import datetime as dt

from test_overview_figures import IMPORTED, NOT_LANDED, NOW, _caps, _figures, _held, _numbers, _row, _row_of, _statuses, _three_series
from test_web import _iso, _rendered, _result, web_client  # noqa: F401
from reefarr import web as web_module
from reefarr.statuscache import StatusStore


def _ran(hours: float) -> dict:
    return {"last_run": (NOW - dt.timedelta(hours=hours)).isoformat(timespec="seconds")}


def _grabbed(tvdb_id: int, count: int, hours: float) -> dict:
    row = _row(tvdb_id, {"grabbed": count})
    return {**row, "state": {**row["state"], **_ran(hours)}}


def _status_cell(body: str, title: str) -> str:
    """The status column of the row of the series called `title`, as HTML."""
    return _row_of(body, title).split('<div class="say">')[1].split("</div>")[0]


def test_a_rows_own_grabs_count_only_from_a_run_inside_the_window():
    o = web_module._overview([_grabbed(1, 2, 1), _grabbed(2, 1, 72)], _held((2, 1, 1, "imported")), NOW)

    assert o["imported_by_series"] == {1: 2}, "the larger of the two for series 1; nothing for a run days old"
    assert (o["imported"], o["imported_series"]) == (2, 1), "the figure is what the rows say"


def test_the_figure_is_the_rows_and_the_history_of_series_no_row_has():
    o = web_module._overview([_grabbed(1, 1, 1)], _held((3, 1, 1, "imported"), (3, 9, 4, "imported")), NOW)

    assert (o["imported"], o["imported_series"]) == (2, 2)


def test_with_no_history_a_rows_own_grabs_are_still_counted():
    o = web_module._overview([_grabbed(1, 1, 1)], {"started": None, "events": []}, NOW)

    assert (o["counted"], o["imported"], o["imported_by_series"]) == ("none", 1, {1: 1})


def test_before_there_is_a_history_a_rows_own_grab_is_the_figure(web_client, tmp_path):  # noqa: F811
    """The day it is deployed: no history, and the latest run grabbed one."""
    client, status_path = _three_series(web_client, tmp_path)
    store = StatusStore(status_path)
    store.record(1, [_result("grabbed", 1, 1)])
    store.save()

    body = client.get("/").get_data(as_text=True)
    figures = _figures(body)

    assert _statuses(_row_of(body, "Alpha")) == [("check", 1, False)]
    assert _caps(body)[0] is None, "no time it counts from"
    assert (figures[IMPORTED]["value"], figures[IMPORTED]["blank"]) == ("1", False)
    assert _numbers(figures[IMPORTED]["said"]) == ["1"], "in one series"
    assert (figures[NOT_LANDED]["value"], figures[NOT_LANDED]["blank"]) == ("–", True), \
        "a failure is the history's alone to say"


def test_a_grab_from_a_run_days_ago_says_nothing_missing(web_client, tmp_path):  # noqa: F811
    client, status_path = _three_series(web_client, tmp_path)
    store = StatusStore(status_path)
    store.record(1, [_result("grabbed", 1, 1)])
    store.get(1)["last_run"] = _iso(days=-3)
    store.save()

    statuses = _statuses(_row_of(client.get("/").get_data(as_text=True), "Alpha"))

    assert statuses == [("check", None, True)], "nothing missing, and no count of imports"
