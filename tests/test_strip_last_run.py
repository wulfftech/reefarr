"""The strip's last run, said once: the idle line's, the right side's, and the
tick's (progress_json's `finished`, web._finished).

Between runs the idle line says when the last one finished and how long it
took. The right side then doesn't say the time again for a one-shot schedule,
and an overdue run is a late one, not "No repeating schedule". A run that ends
while the page is open is drawn by the tick, which is told the same line.
"""

from __future__ import annotations

import re

from test_overview_figures import _strip
from test_web import _iso, _rendered, _write_schedule, web_client  # noqa: F401


def _right(body: str) -> str:
    """The strip's right-hand span, as HTML."""
    return _rendered(body).split('<span class="right">')[1].split("</div>")[0]


def _words(html: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _times(html: str) -> list[str]:
    return re.findall(r'<time class="rel" datetime="([^"]+)"', html)


def test_a_one_shot_schedule_says_its_last_run_once(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    last_run = _iso(minutes=-17, seconds=-5)
    _write_schedule(tmp_path / "schedule.json", next_run=None, interval=None, last_run=last_run)

    body = client.get("/").get_data(as_text=True)

    assert _times(_strip(body)) == [last_run], "the idle line says when the last run finished"
    assert _words(_right(body)), "the right side says the schedule doesn't repeat"
    assert _times(_right(body)) == [] and 'class="last"' not in _right(body), "and not the time again"


def test_a_one_shot_run_going_now_still_says_when_the_last_finished(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    last_run = _iso(minutes=-17, seconds=-5)
    _write_schedule(tmp_path / "schedule.json", state="running", next_run=None, interval=None,
                    last_run=last_run)

    right = _right(client.get("/").get_data(as_text=True))

    last = re.search(r'<span class="last">(.*?)</span>', right, re.S)
    assert last and _times(last.group(1)) == [last_run]
    assert _words(right.split('<span class="last">')[0]), "after saying the schedule doesn't repeat"


def test_an_overdue_run_is_not_called_no_repeating_schedule(web_client, tmp_path):  # noqa: F811
    """The next run is late, not missing: the left side says so."""
    client, _, _ = web_client
    _write_schedule(tmp_path / "schedule.json", next_run=_iso(minutes=-10))

    body = client.get("/").get_data(as_text=True)

    assert '<span class="state late">' in _strip(body)
    assert _words(_right(body)) == "", "the right side says nothing of a schedule"


def test_the_tick_is_told_when_the_last_run_finished(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _write_schedule(tmp_path / "schedule.json", started=_iso(minutes=-20, seconds=-5),
                    last_run=_iso(minutes=-17, seconds=-5))

    finished = client.get("/progress.json").get_json()["finished"]

    assert (finished["ago"], finished["took"]) == ("17m ago", "3m")
    assert finished["at"] and finished["local"]


def test_the_tick_is_told_nothing_while_a_run_is_going(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _write_schedule(tmp_path / "schedule.json", state="running")

    assert "finished" not in client.get("/progress.json").get_json()
