"""The tracked-series page as an overview: the figure row (web._overview), the
order of its rows (web._attention), the reason a row wants somebody, how long a
refusal has stood, and how long the last run took (the strip).

The page answers "did it land" first. Landing is counted from the download
history by episode, over a rolling 24 hours; refusals and waits are what stands
in each series' latest run. See run-history in docs/web-ui.md.
"""

from __future__ import annotations

import datetime as dt
import re

from test_web import _FakeSonarr, _iso, _rendered, _result, _write_schedule, web_client  # noqa: F401
from reefarr import history
from reefarr import web as web_module
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.statuscache import StatusStore

NOW = dt.datetime(2026, 11, 21, 6, 0, tzinfo=dt.timezone.utc)

# what didn't land, as the page words each outcome: the tests below check which
# outcome is said, not the word for it
_WORD = web_module._NOT_LANDED_WORDS


def _held(*events, started="2026-11-01T00:00:00+00:00") -> dict:
    """A history as history.load hands it over, newest last."""
    return {"started": started, "events": [
        {"at": (NOW - dt.timedelta(hours=hours)).isoformat(timespec="seconds"), "tvdb_id": tvdb,
         "season": 1, "number": number, "outcome": outcome, "series_title": "", "episode_title": "",
         "source": "", "origin": "", "detail": ""}
        for hours, tvdb, number, outcome in events]}


def _row(tvdb_id=1, counts=None, missing=0, problems=0, skip=None, in_sonarr=True, state=True, title="A") -> dict:
    return {"tvdb_id": tvdb_id, "title": title, "missing": missing, "in_sonarr": in_sonarr,
            "state": None if not state else {"counts": counts or {}, "problem_count": problems,
                                             "skip_reason": skip}}


# ── the figure row ───────────────────────────────────────────────────────────


def test_imports_are_counted_by_episode_within_the_last_24_hours():
    o = web_module._overview([_row()], _held(
        (25, 1, 1, "imported"),             # outside the window
        (20, 1, 2, "imported"), (2, 1, 2, "imported"),   # one episode, twice
        (3, 2, 7, "imported")), NOW)

    assert (o["imported"], o["imported_series"]) == (2, 2)
    assert o["imported_by_series"] == {1: 1, 2: 1}


def test_an_episode_counts_by_its_latest_event_in_the_window():
    """A download that failed and was retried and landed is an import, not a
    failure; one that landed and then failed is a failure the operator wants."""
    o = web_module._overview([_row()], _held(
        (5, 1, 1, "failed"), (1, 1, 1, "imported"),
        (5, 1, 2, "imported"), (1, 1, 2, "unimported")), NOW)

    assert (o["imported"], o["not_landed"]) == (1, 1)
    assert o["not_landed_said"] == f"1 {_WORD['unimported']}", "the one that didn't land is the unimport"


def test_what_didnt_land_is_said_most_first():
    o = web_module._overview([_row()], _held(
        (1, 1, 1, "failed"), (1, 1, 2, "failed"), (1, 1, 3, "killed"), (1, 1, 4, "refused")), NOW)

    assert o["not_landed"] == 4
    assert o["not_landed_said"].startswith(f"2 {_WORD['failed']}, ")
    assert sorted(o["not_landed_said"].split(", ")[1:]) == sorted(
        [f"1 {_WORD['killed']}", f"1 {_WORD['refused']}"])


def test_the_window_says_what_it_counts_from():
    assert web_module._overview([], {"started": None, "events": []}, NOW)["counted"] == "none"
    assert web_module._overview([], _held(started=(NOW - dt.timedelta(hours=3)).isoformat()), NOW)["counted"] == "since"
    assert web_module._overview([], _held(started=(NOW - dt.timedelta(hours=25)).isoformat()), NOW)["counted"] == "day"


def test_refusals_and_waits_are_what_stands_in_each_latest_run():
    rows = [_row(1, {"rejected": 2, "no-match": 9}), _row(2, {"parse-mismatch": 1, "budget": 3}),
            _row(3, {"queued": 1, "downloading": 1, "queue-full": 1}), _row(4, state=False)]

    o = web_module._overview(rows, _held(), NOW)

    assert (o["refused"], o["misread"]) == (3, 1)
    assert (o["waiting"], o["held"]) == (6, 3)


def test_still_missing_is_sonarrs_sum_and_unknown_when_sonarr_said_nothing():
    assert web_module._overview([_row(missing=3), _row(missing=4)], _held(), NOW)["missing"] == 7
    assert web_module._overview([_row(missing=None), _row(missing=None)], _held(), NOW)["missing"] is None
    assert web_module._overview([], _held(), NOW)["missing"] == 0


# ── the order of the rows ────────────────────────────────────────────────────


def test_the_rows_that_want_somebody_come_first():
    rows = {
        "problem": _row(counts={"rejected": 1}, problems=1),
        "skipped": _row(skip="failed: TypeError"),
        "gone": _row(in_sonarr=False),
        "waiting": _row(counts={"budget": 2}),
        "never": _row(state=False),
        "quiet": _row(counts={"no-match": 5}),
        "done": _row(counts={}),
    }
    ranks = {name: web_module._attention(row) for name, row in rows.items()}

    assert ranks["problem"] == ranks["skipped"] == ranks["gone"] == 0
    assert ranks["waiting"] == 1 and ranks["never"] == 2
    assert ranks["quiet"] == ranks["done"] == 3


def _three_series(web_client, tmp_path):  # noqa: F811
    client, _, status_path = web_client
    cfg = web_module.Config.load("config.yml")
    cfg.series = [SeriesSpec(tvdb_id=n, sources=[SourceSpec(type="iview", options={"show": f"s{n}"})])
                  for n in (1, 2, 3)]
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Alpha", "id": 101, "monitored": True},
                          {"tvdbId": 2, "title": "Bravo", "id": 102, "monitored": True},
                          {"tvdbId": 3, "title": "Charlie", "id": 103, "monitored": True}]
    return client, status_path


def test_the_page_draws_them_in_that_order(web_client, tmp_path):  # noqa: F811
    client, status_path = _three_series(web_client, tmp_path)
    store = StatusStore(status_path)
    store.record(1, [_result("no-match", 1, 1)])
    store.record(3, [_result("rejected", 1, 1, "Too Short")])
    store.save()

    body = _rendered(client.get("/").get_data(as_text=True))

    titles = re.findall(r'class="title" href="[^"]*">([^<]+)</a>', body)
    assert titles == ["Charlie", "Bravo", "Alpha"]


# ── the figure row on the page ───────────────────────────────────────────────


# where each figure is in the row, in the order the page draws them
IMPORTED, NOT_LANDED, REFUSED, WAITING, MISSING = range(5)


def _figures(body: str) -> list[dict]:
    """The figure row's figures, in order: each one's value, whether it is drawn
    blank (a figure nothing backs), the mark it carries and the line under it."""
    part = _rendered(body).split('class="figs"')[1].split("</section>")[0]
    return [{"value": value.strip(), "blank": "none" in klass.split(), "icon": icon,
             "said": " ".join(re.sub(r"<[^>]+>", " ", said).split())}
            for klass, value, icon, said in re.findall(
                r'<div class="fig([^"]*)">\s*<span class="v">(.*?)</span>\s*'
                r'<span class="k">.*?#i-([\w-]+)".*?</span>\s*(?:<span class="d">(.*?)</span>)?\s*</div>',
                part, re.S)]


def _caps(body: str) -> list[str | None]:
    """The aside on each group's caption (the 24 hours', then Now's), as HTML, or
    None for a caption with none."""
    part = _rendered(body).split('class="figs"')[1].split("</section>")[0]
    asides = [re.search(r"<span>(.*)</span>", cap, re.S)
              for cap in re.findall(r'<p class="cap">(.*?)</p>', part, re.S)]
    return [a.group(1) if a else None for a in asides]


def _numbers(text: str) -> list[str]:
    return re.findall(r"\d+", text)


def _row_of(body: str, title: str) -> str:
    """The tracked-series row of the series called `title`, from its title on."""
    return _rendered(body).split(f">{title}</a>")[1].split("</tr>")[0]


def _statuses(row: str) -> list[tuple]:
    """What a row's status column draws, in order, as (mark, count, quiet): the
    icon's name, the number it says (None for none) and whether it is drawn soft.
    The out-of-date line, which carries a time, is not one of them."""
    cell = row.split('<div class="say">')[1].split("</div>")[0]
    return [(icon, int(n) if n else None, "soft" in klass.split())
            for klass, icon, n in re.findall(
                r'<span(?: class="([^"]*)")?><svg class="i [^"]*" aria-hidden="true">'
                r'<use href="#i-([\w-]+)"></use></svg>(\d*)[^<]*</span>', cell)]


def test_no_history_is_drawn_as_nothing_counted_yet_not_as_zero(web_client, tmp_path):  # noqa: F811
    client, _ = _three_series(web_client, tmp_path)

    body = client.get("/").get_data(as_text=True)
    figures = _figures(body)

    assert _caps(body)[0] is None, "the dashes are all that is said"
    assert [(f["value"], f["blank"]) for f in figures[:2]] == [("–", True), ("–", True)]
    assert not any(f["blank"] for f in figures[2:]), "what stands now is the rows', history or none"


def test_the_history_is_what_the_figures_say(web_client, tmp_path):  # noqa: F811
    client, status_path = _three_series(web_client, tmp_path)
    path = history.path_for(type("Cfg", (), {"status_cache": status_path})())
    now = dt.datetime.now(dt.timezone.utc)
    history.record(path, tvdb_id=1, series_title="Alpha", season=1, number=1, episode_title="",
                   outcome="imported", now=now - dt.timedelta(days=2))
    history.record(path, tvdb_id=1, series_title="Alpha", season=1, number=2, episode_title="",
                   outcome="imported", now=now - dt.timedelta(hours=1))
    history.record(path, tvdb_id=2, series_title="Bravo", season=1, number=1, episode_title="",
                   outcome="unimported", now=now - dt.timedelta(hours=1))

    body = client.get("/").get_data(as_text=True)
    figures = _figures(body)

    assert (figures[IMPORTED]["value"], _numbers(figures[IMPORTED]["said"])) == ("1", ["1"]), \
        "one import, in one series"
    assert (figures[NOT_LANDED]["value"], figures[NOT_LANDED]["said"]) == ("1", f"1 {_WORD['unimported']}")
    assert _caps(body)[0] is None, "a history older than the window counts the whole day"
    # and the row it landed on says so
    assert ("check", 1, False) in _statuses(_row_of(body, "Alpha"))
    assert not any(icon == "check" and n for icon, n, _ in _statuses(_row_of(body, "Bravo")))


def test_a_history_begun_inside_the_window_says_when(web_client, tmp_path):  # noqa: F811
    client, status_path = _three_series(web_client, tmp_path)
    path = history.path_for(type("Cfg", (), {"status_cache": status_path})())
    history.record(path, tvdb_id=1, series_title="Alpha", season=1, number=1, episode_title="",
                   outcome="imported", now=dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3))

    aside = _caps(client.get("/").get_data(as_text=True))[0]

    started = history.load(path)["started"]
    assert started and f'datetime="{started}"' in aside
    assert f">{web_module.ago(started)}</time>" in aside


# ── the reason a row wants somebody ──────────────────────────────────────────


def test_a_refusal_says_how_long_it_has_stood_once_it_is_a_day(web_client, tmp_path):  # noqa: F811
    client, status_path = _three_series(web_client, tmp_path)
    store = StatusStore(status_path)
    store.record(1, [_result("rejected", 5, 18, "Arnold's Halloween", detail="parses as 5x18-19")])
    store.record(2, [_result("rejected", 1, 1, "Fresh", detail="too short")])
    store.get(1)["results"][0]["since"] = _iso(days=-3, minutes=-5)
    store.get(2)["results"][0]["since"] = _iso(hours=-20)
    store.save()

    body = client.get("/").get_data(as_text=True)
    alpha = _row_of(body, "Alpha").split('<div class="why">')[1].split("</div>")[0]
    bravo = _row_of(body, "Bravo").split('<div class="why">')[1].split("</div>")[0]

    assert "#i-x" in alpha and "parses as 5x18-19" in alpha
    assert 'action="/run/1/5/18"' in alpha, "the episode refused, with its own Fetch now"
    since = re.search(r'<span class="since">(.*?)</span>', alpha)
    assert since and _numbers(since.group(1)) == ["3"]
    assert 'class="since"' not in bravo, "a refusal under a day old says nothing more than its reason"


# ── how long the last run took ───────────────────────────────────────────────


def _strip(body: str) -> str:
    """The strip's left side, as HTML: everything before its right-hand span."""
    return _rendered(body).split('id="strip">')[1].split('<span class="right">')[0]


def _after_last_time(strip: str) -> str:
    """The strip's words after its last time, tags gone."""
    return " ".join(re.sub(r"<[^>]+>", " ", strip.rsplit("</time>", 1)[1]).split())


def test_the_strip_says_a_short_run_took_under_a_minute(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    last_run = _iso(minutes=-5)
    _write_schedule(tmp_path / "schedule.json", started=_iso(minutes=-5, seconds=-40), last_run=last_run)

    strip = _strip(client.get("/").get_data(as_text=True))

    assert f'datetime="{last_run}"' in strip
    assert _after_last_time(strip).endswith(web_module.took(40)), "its length, after the finish"


def test_a_finish_before_its_start_is_no_duration(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    last_run = _iso(minutes=-5)
    _write_schedule(tmp_path / "schedule.json", started=_iso(minutes=-1), last_run=last_run)

    strip = _strip(client.get("/").get_data(as_text=True))

    assert f'datetime="{last_run}"' in strip, "the finish is still said"
    assert _after_last_time(strip) == "", "with no length after it"


def test_took_is_minutes_hours_or_under_a_minute():
    assert web_module.took(40) == "under a minute"
    assert web_module.took(73) == "1m"
    assert web_module.took(3 * 3600 + 5) == "3h"
    assert web_module.took(None) == "" and web_module.took(-1) == ""


def test_standing_is_empty_under_a_day():
    assert web_module.standing((NOW - dt.timedelta(hours=23, minutes=59)).isoformat(), NOW) == ""
    assert web_module.standing((NOW - dt.timedelta(hours=26)).isoformat(), NOW) == "26h"
    assert web_module.standing((NOW - dt.timedelta(days=3)).isoformat(), NOW) == "3d"
    assert web_module.standing("not a time", NOW) == ""


def test_each_platform_a_series_fetches_from_is_a_chip_once(web_client, tmp_path):  # noqa: F811
    client, _ = _three_series(web_client, tmp_path)
    cfg = web_module.Config.load("config.yml")
    cfg.series[0] = SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="youtube", options={"url": "u"}),
                                                   SourceSpec(type="tenplay", options={"show": "s"}),
                                                   SourceSpec(type="youtube", options={"url": "v"})])

    body = _rendered(client.get("/").get_data(as_text=True))
    alpha = body.split(">Alpha</a>")[1].split("</td>")[0]

    assert re.findall(r'class="chip">([^<]+)<', alpha) == ["YouTube", "Network 10"], \
        "named as the series form names a source type (web._type_name)"


def test_a_run_going_now_has_no_duration_yet(tmp_path):
    """Its start is this run's and its finish the last one's: subtracting them
    would be a length of nothing."""
    cfg = type("Cfg", (), {"schedule_file": tmp_path / "schedule.json"})()
    _write_schedule(cfg.schedule_file, state="running", started=_iso(minutes=-1), last_run=_iso(minutes=-30))
    assert web_module._schedule(cfg)["took"] is None
    _write_schedule(cfg.schedule_file, state="sleeping", started=_iso(minutes=-31), last_run=_iso(minutes=-30))
    assert 50 < web_module._schedule(cfg)["took"] < 70


def test_an_import_seen_from_both_sides_is_one_import(web_client, tmp_path):  # noqa: F811
    """The latest run's own grab is in the history too: the row says the larger
    count, never the two added up."""
    client, status_path = _three_series(web_client, tmp_path)
    store = StatusStore(status_path)
    store.record(1, [_result("grabbed", 1, 1)])
    store.save()
    path = history.path_for(type("Cfg", (), {"status_cache": status_path})())
    history.record(path, tvdb_id=1, series_title="Alpha", season=1, number=1, episode_title="",
                   outcome="imported", now=dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=30))

    body = client.get("/").get_data(as_text=True)

    assert _statuses(_row_of(body, "Alpha")) == [("check", 1, False)]
