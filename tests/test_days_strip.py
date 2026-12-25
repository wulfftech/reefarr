"""Each tracked-series row's fortnight of downloads (web._days, web._strip_of).

The history keeps a fortnight of what each download came to, and that is what
the strip draws: a bar a day, tall for a day an episode landed, half for one of
downloads that didn't, a tick for a day of none, and nothing before the history
began. Sonarr's refusals aren't in the history and aren't drawn; the column says
it is downloads. Days are 24 hours back from now, so the last bar is the figure
row's window.
"""

from __future__ import annotations

import datetime as dt
import re

from test_overview_figures import _three_series
from test_web import _rendered, web_client  # noqa: F401
from reefarr import history
from reefarr import web as web_module

NOW = dt.datetime(2026, 11, 21, 6, 0, tzinfo=dt.timezone.utc)
DAYS = web_module.STRIP_DAYS


def _held(*events, started="2026-11-01T00:00:00+00:00") -> dict:
    """(hours ago, tvdb id, episode number, outcome), oldest first, as history.load hands them."""
    return {"started": started, "events": [
        {"at": (NOW - dt.timedelta(hours=hours)).isoformat(timespec="seconds"), "tvdb_id": tvdb,
         "season": 1, "number": number, "outcome": outcome, "series_title": "", "episode_title": "",
         "source": "", "origin": "", "detail": ""}
        for hours, tvdb, number, outcome in events]}


def _kinds(strip) -> list[str]:
    return [b["kind"] for b in strip["bars"]]


# ── the days ─────────────────────────────────────────────────────────────────


def test_a_day_is_24_hours_back_from_now_and_the_last_is_the_figure_rows():
    days = web_module._days(_held((1, 1, 1, "imported"), (23.9, 1, 2, "imported"),
                                  (24.1, 1, 3, "imported"), (49, 1, 4, "failed")), NOW)

    counts = days["series"][1]
    assert len(counts) == DAYS
    assert counts[-1] == {"imported": 2, "missed": 0}
    assert counts[-2] == {"imported": 1, "missed": 0}
    assert counts[-3] == {"imported": 0, "missed": 1}


def test_an_episode_counts_by_its_latest_event_in_the_day():
    days = web_module._days(_held((5, 1, 1, "failed"), (2, 1, 1, "imported"),
                                  (5, 1, 2, "imported"), (2, 1, 2, "unimported")), NOW)

    assert days["series"][1][-1] == {"imported": 1, "missed": 1}


def test_an_event_ahead_of_now_is_today_and_one_past_the_fortnight_is_no_day():
    days = web_module._days(_held((-30, 1, 1, "imported"), (DAYS * 24 + 1, 1, 2, "imported")), NOW)

    assert days["series"][1][-1]["imported"] == 1
    assert sum(c["imported"] for c in days["series"][1]) == 1


def test_the_days_before_the_history_began_are_not_known():
    began = (NOW - dt.timedelta(days=3, hours=2)).isoformat()

    assert web_module._days(_held(started=began), NOW)["known"] == DAYS - 4
    assert web_module._days(_held(started="2026-01-01T00:00:00+00:00"), NOW)["known"] == 0
    assert web_module._days(_held(started=(NOW + dt.timedelta(days=2)).isoformat()), NOW)["known"] == DAYS - 1
    assert web_module._days({"started": None, "events": []}, NOW)["known"] is None


# ── the bars ─────────────────────────────────────────────────────────────────


def test_each_bar_says_its_kind_by_what_the_day_held():
    began = (NOW - dt.timedelta(days=4, hours=1)).isoformat()
    days = web_module._days(_held((1, 1, 1, "imported"), (2, 1, 2, "killed"),
                                  (30, 1, 3, "unimported"), started=began), NOW)

    kinds = _kinds(web_module._strip_of(days, 1))

    assert kinds[:DAYS - 5] == ["unknown"] * (DAYS - 5), "before the history began, nothing is known"
    assert kinds[DAYS - 5:] == ["none", "none", "none", "missed", "imported"]


def _said(said: str) -> tuple[list[str], list[str]]:
    """A bar's or a strip's words as the numbers in them: the ones before the
    colon (which day, or how many days) and the ones after it (the counts)."""
    head, counts = said.split(": ", 1)
    return re.findall(r"\d+", head), re.findall(r"\d+", counts)


def test_a_day_with_both_is_an_import_and_says_both():
    strip = web_module._strip_of(web_module._days(_held((1, 1, 1, "imported"), (1.5, 1, 3, "imported"),
                                                        (2, 1, 2, "failed")), NOW), 1)

    assert strip["bars"][-1]["kind"] == "imported"
    assert strip["bars"][-1]["said"].startswith(web_module._ago_words(DAYS - 1) + ": ")
    assert _said(strip["bars"][-1]["said"])[1] == ["2", "1"], "the imports, then what didn't land"
    assert _said(strip["bars"][-2]["said"]) == (["1"], []), "a day back, and nothing to count"
    assert _said(strip["bars"][0]["said"])[0] == [str(DAYS - 1)]


def test_the_fortnight_is_one_sentence_for_a_screen_reader():
    days = web_module._days(_held((1, 1, 1, "imported"), (2, 1, 2, "imported"), (50, 1, 3, "imported"),
                                  (60, 1, 4, "failed")), NOW)

    assert _said(web_module._strip_of(days, 1)["said"]) == ([str(DAYS)], ["3", "2", "1"]), \
        "3 imported on 2 days, 1 that didn't land, over the fortnight"
    assert _said(web_module._strip_of(days, 2)["said"]) == ([str(DAYS)], [])
    assert web_module._strip_of(days, 2)["said"] != web_module._strip_of(days, 1)["said"]


def test_no_history_is_no_strip():
    assert web_module._strip_of(web_module._days({"started": None, "events": []}, NOW), 1) is None


# ── the page ─────────────────────────────────────────────────────────────────


def _row(body: str, title: str) -> str:
    return _rendered(body).split(f">{title}</a>")[1].split("</tr>")[0]


def test_the_page_draws_a_bar_a_day_for_every_row(web_client, tmp_path):  # noqa: F811
    client, status_path = _three_series(web_client, tmp_path)
    path = history.path_for(type("Cfg", (), {"status_cache": status_path})())
    now = dt.datetime.now(dt.timezone.utc)
    history.record(path, tvdb_id=1, series_title="Alpha", season=1, number=1, episode_title="",
                   outcome="imported", now=now - dt.timedelta(days=20))
    history.record(path, tvdb_id=1, series_title="Alpha", season=1, number=2, episode_title="",
                   outcome="imported", now=now - dt.timedelta(hours=2))

    body = client.get("/").get_data(as_text=True)
    alpha, bravo = _row(body, "Alpha"), _row(body, "Bravo")

    assert re.findall(r'<i class="(\w+)"', alpha) == ["none"] * (DAYS - 1) + ["imported"]
    assert re.findall(r'<i class="(\w+)"', bravo) == ["none"] * DAYS
    cell = alpha.split('<td class="days-cell"')[1].split("</td>")[0]
    assert '<span class="days" aria-hidden="true">' in cell
    sentence = re.search(r'</span><span class="vh">([^<]*)</span>', cell)
    assert sentence and _said(sentence.group(1)) == ([str(DAYS)], ["1", "1"]), \
        "a screen reader is told the fortnight: 1 imported on 1 day"
    head = _rendered(body).split("<thead>")[1].split("</thead>")[0]
    assert '<th class="days-head"' in head, "the column has its head"


def test_with_no_history_the_column_is_a_dash_not_a_fortnight_of_nothing(web_client, tmp_path):  # noqa: F811
    client, _ = _three_series(web_client, tmp_path)

    alpha = _row(client.get("/").get_data(as_text=True), "Alpha")

    assert "<i class=" not in alpha
    assert 'class="days-none"' in alpha.split('<td class="days-cell"')[1].split("</td>")[0]
