"""A tracked-series row a cycle didn't reach (web._stale).

The page has no column of run times: every series runs in the same minute of a
cycle, and the strip says when. A cycle doesn't always reach every series,
though. A Sonarr failure ends it at once, and the series after that keep the
cycle before's rows, which then look as current as the rest. So a row more
than an interval and a half old says how old it is, and the figure row's Now
heading counts them.
"""

from __future__ import annotations

import datetime as dt
import re

from test_overview_figures import NOW, _caps, _numbers, _row_of, _three_series
from test_web import _iso, _result, _write_schedule, web_client  # noqa: F401
from reefarr import web as web_module
from reefarr.statuscache import StatusStore


def _ran(hours: float) -> dict:
    return {"last_run": (NOW - dt.timedelta(hours=hours)).isoformat(timespec="seconds")}


def test_a_row_is_behind_once_it_is_half_an_interval_past_its_cycle():
    """A row that is current is at most an interval and a cycle old; one a
    cycle didn't reach is an interval more."""
    assert not web_module._stale(_ran(1.4), 3600, NOW)
    assert web_module._stale(_ran(1.6), 3600, NOW)
    assert not web_module._stale(_ran(30), None, NOW), "a one-shot run has no cycle to be behind"
    assert not web_module._stale(None, 3600, NOW), "never run is its own row"
    assert not web_module._stale({"last_run": None}, 3600, NOW)


def test_a_row_a_cycle_didnt_reach_says_how_old_it_is(web_client, tmp_path):  # noqa: F811
    client, status_path = _three_series(web_client, tmp_path)
    _write_schedule(tmp_path / "schedule.json")          # hourly, sleeping
    store = StatusStore(status_path)
    store.record(1, [_result("no-match", 1, 1)])
    store.record(3, [_result("rejected", 1, 1, "Too Short")])
    last_run = _iso(hours=-3, minutes=-5)
    store.get(3)["last_run"] = last_run
    store.save()

    body = client.get("/").get_data(as_text=True)

    assert _behind(_row_of(body, "Charlie")) == last_run
    assert _behind(_row_of(body, "Alpha")) is None
    assert _numbers(_caps(body)[1]) == ["1"], "the Now caption counts the one row out of date"


def _behind(row: str) -> str | None:
    """When the out-of-date line at the head of a row's status column says it
    last ran, or None for a row without one."""
    cell = row.split('<div class="say">')[1]
    found = re.match(r'\s*<span class="warn-text"><svg class="i warn"[^>]*><use href="#i-clock"></use></svg>'
                     r'[^<]*<time class="rel" datetime="([^"]+)"', cell)
    return found.group(1) if found else None


def test_nothing_is_out_of_date_when_every_row_is_current(web_client, tmp_path):  # noqa: F811
    client, status_path = _three_series(web_client, tmp_path)
    _write_schedule(tmp_path / "schedule.json")
    store = StatusStore(status_path)
    store.record(1, [_result("no-match", 1, 1)])
    store.save()

    body = client.get("/").get_data(as_text=True)

    assert _caps(body)[1] is None, "the Now caption counts nothing out of date"
    assert all(_behind(_row_of(body, t)) is None for t in ("Alpha", "Bravo", "Charlie"))
