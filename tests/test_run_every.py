"""Run now for every series: the tracked-series page's strip asks the fetch loop
to start its next cycle now.

The ask is one key in the run-request file (runrequest.EVERY), beside the
series' own notes, so pressing it twice is one ask and a series' note written
beside it carries it along. The loop's wait ends at the first poll that claims
it, and the cycle that follows is the next cycle: the one after is an interval
later. A cycle that starts claims an ask made before it, so an ask in the
wait's last seconds doesn't start a second sweep. The page refuses to ask while
it can see a whole cycle going, which is the run being asked for.
"""

from __future__ import annotations

import json
import os
import re

import pytest

from test_cli import _patch_run_deps, _RecordingRunner, _StopLoop, _TvdbRunner, _wait_deps
from test_cli import clock  # noqa: F401  (a fixture, used by name)
from test_web import _FakeSonarr, _iso, _rendered, _write_schedule, web_client  # noqa: F401
from reefarr import __main__ as cli
from reefarr import runrequest
from reefarr import web as web_module


def _full(src, dst):
    raise OSError(28, "No space left on device")


# ── the note ─────────────────────────────────────────────────────────────────


def test_pressing_it_twice_is_one_ask_with_the_first_time(tmp_path):
    path = tmp_path / "requests.json"
    runrequest.request_every(path)
    assert runrequest.every_asked(path), "the ask has a time"
    # the first press an hour ago, so a second one now would be a different time
    data = json.loads(path.read_text(encoding="utf-8"))
    data[runrequest.EVERY]["requested"] = "2026-11-22T04:00:00+00:00"
    path.write_text(json.dumps(data), encoding="utf-8")

    runrequest.request_every(path)

    assert runrequest.every_asked(path) == "2026-11-22T04:00:00+00:00"
    assert json.loads(path.read_text(encoding="utf-8")) == data, "a second press writes nothing"


def test_it_is_not_a_series_and_a_series_claim_leaves_it(tmp_path):
    path = tmp_path / "requests.json"
    runrequest.request(path, 7, "Seven")
    runrequest.request_every(path)

    assert [r["tvdb_id"] for r in runrequest.pending(path)] == [7]
    assert [r["tvdb_id"] for r in runrequest.take(path)] == [7]
    assert runrequest.every_asked(path) is not None, "take() claims series, never the cycle"


def test_a_series_asked_for_after_it_carries_it_along(tmp_path):
    path = tmp_path / "requests.json"
    runrequest.request_every(path)

    runrequest.request(path, 7, "Seven")

    assert runrequest.every_asked(path) is not None


def test_take_every_claims_it_and_leaves_the_series(tmp_path):
    path = tmp_path / "requests.json"
    runrequest.request_every(path)
    runrequest.request(path, 7, "Seven")

    assert runrequest.take_every(path) is True
    assert runrequest.every_asked(path) is None
    assert [r["tvdb_id"] for r in runrequest.pending(path)] == [7]
    assert runrequest.take_every(path) is False, "nothing left to claim"


def test_an_ask_that_cant_be_cleared_isnt_claimed(tmp_path, monkeypatch):
    path = tmp_path / "requests.json"
    runrequest.request_every(path)
    monkeypatch.setattr(os, "replace", _full)

    assert runrequest.take_every(path) is False
    assert runrequest.every_asked(path) is not None


# ── the loop ─────────────────────────────────────────────────────────────────


def test_the_wait_ends_at_the_first_poll_that_claims_it(clock, monkeypatch, tmp_path):  # noqa: F811
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _TvdbRunner)
    runrequest.request_every(cfg.request_file)
    runrequest.request(cfg.request_file, 7, "Seven")
    started = clock.now

    cli._wait(cfg, object(), args, schedule, 3600)

    assert clock.now - started < cli._REQUEST_POLL_SECONDS, "the next cycle starts now, not in an hour"
    assert runrequest.every_asked(cfg.request_file) is None
    # the series' own note is the cycle's to claim between its series, not this wait's
    assert _TvdbRunner.ran == []
    assert [r["tvdb_id"] for r in runrequest.pending(cfg.request_file)] == [7]


def test_an_ask_the_wait_cant_clear_doesnt_end_it(clock, monkeypatch, tmp_path):  # noqa: F811
    """/config full or read-only: ended on an ask nothing could clear, every wait
    would end at its first poll, a cycle after a cycle with no hour between."""
    cfg, args, schedule = _wait_deps(monkeypatch, tmp_path, _TvdbRunner)
    runrequest.request_every(cfg.request_file)
    monkeypatch.setattr(os, "replace", _full)
    started = clock.now

    cli._wait(cfg, object(), args, schedule, 60)

    assert clock.now - started == 60


def test_a_cycle_starting_answers_an_ask_made_before_it(monkeypatch, tmp_path):
    """Asked in the wait's last seconds, after its final poll: the cycle the
    clock starts is the run of every series, and the wait after it isn't cut."""
    _RecordingRunner.instances = []
    cfg = _patch_run_deps(monkeypatch, _RecordingRunner, tmp_path)
    runrequest.request_every(cfg.request_file)
    seen = []

    def wait(cfg, sonarr, args, schedule, seconds):
        seen.append(runrequest.every_asked(cfg.request_file))
        raise _StopLoop

    monkeypatch.setattr(cli, "_wait", wait)
    with pytest.raises(_StopLoop):
        cli.main(["run", "--interval", "60", "--no-refresh-ytdlp"])

    assert len(_RecordingRunner.instances) == 1
    assert seen == [None], "the cycle claimed it at its start"


def test_a_one_shot_run_leaves_it_for_the_loop(monkeypatch, tmp_path):
    """`reefarr run` typed by hand runs beside the loop and isn't its cycle."""
    _RecordingRunner.instances = []
    cfg = _patch_run_deps(monkeypatch, _RecordingRunner, tmp_path)
    runrequest.request_every(cfg.request_file)

    cli.main(["run"])

    assert runrequest.every_asked(cfg.request_file) is not None


# ── the page ─────────────────────────────────────────────────────────────────


def _configured():
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]


def _action(body: str) -> str:
    """What the strip holds beside the part the tick repaints."""
    strip = _rendered(body).split('<div class="strip">')[1].split("<h1")[0]
    return strip.split('id="strip">', 1)[1]


def _banners(body: str) -> list[str]:
    """The kind of each banner the page opens with, above its heading: "banner"
    for one that says something was done, "note" for one that says it wasn't."""
    top = _rendered(body).split('id="main">')[1].split('<div class="page-head">')[0]
    return re.findall(r'<p class="(banner|note)">', top)


def _button(body: str) -> str:
    return re.search(r'<form class="strip-run".*?</form>', _action(body), re.S).group(0)


def test_the_strip_offers_it_on_the_tracked_series_page(web_client):  # noqa: F811
    client, _, _ = web_client
    _configured()

    body = client.get("/").get_data(as_text=True)

    assert 'action="/run"' in _button(body)
    assert "disabled" not in _button(body)


def test_only_the_tracked_series_page_offers_it(web_client):  # noqa: F811
    client, _, _ = web_client
    _configured()

    for page in ("/settings", "/manage", "/fallback"):
        assert 'action="/run"' not in client.get(page).get_data(as_text=True), page


def test_pressing_it_asks_and_the_page_says_so(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _configured()

    resp = client.post("/run")

    assert resp.status_code == 302 and resp.headers["Location"].endswith("/?every=asked")
    asked = runrequest.every_asked(tmp_path / "requests.json")
    assert asked
    body = client.get("/?every=asked").get_data(as_text=True)
    assert _banners(body) == ["banner"]
    action = _action(body)
    assert 'action="/run"' not in action, "asked for, it says so in place of the button"
    queued = re.search(r'<span class="strip-asked">.*?</span>', action, re.S)
    assert queued and f'<time class="rel" datetime="{asked}"' in queued.group(0), "with when it was asked"


def test_the_banner_goes_once_the_loop_has_taken_it(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _configured()
    client.post("/run")
    assert runrequest.take_every(tmp_path / "requests.json") is True

    body = client.get("/?every=asked").get_data(as_text=True)

    assert _banners(body) == []
    assert 'action="/run"' in _action(body)


def test_nothing_is_asked_while_a_cycle_is_going(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _configured()
    _write_schedule(tmp_path / "schedule.json", state="running", scope="", started=_iso(minutes=-2))

    resp = client.post("/run")

    assert resp.headers["Location"].endswith("/?every=running")
    assert runrequest.every_asked(tmp_path / "requests.json") is None
    body = client.get("/?every=running").get_data(as_text=True)
    assert _banners(body) == ["note"], "the page says nothing more was queued"
    assert " disabled" in _button(body), "drawn disabled while it can't be pressed, not hidden"


def test_the_going_now_note_goes_with_the_cycle(web_client, tmp_path):  # noqa: F811
    """The address keeps the parameter for every reload, and the cycle ends."""
    client, _, _ = web_client
    _configured()
    _write_schedule(tmp_path / "schedule.json", state="sleeping")

    body = client.get("/?every=running").get_data(as_text=True)

    assert _banners(body) == []
    assert "disabled" not in _button(body)


def test_a_run_of_one_series_in_the_wait_is_not_a_cycle(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _configured()
    _write_schedule(tmp_path / "schedule.json", state="running", scope="Bluey", started=_iso(minutes=-1))

    client.post("/run")

    assert runrequest.every_asked(tmp_path / "requests.json") is not None


def test_with_no_series_there_is_nothing_to_run(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    # the fixture's one config, which every request reads
    web_module.Config.load("config.yml").series = []

    client.post("/run")
    body = client.get("/").get_data(as_text=True)

    assert runrequest.every_asked(tmp_path / "requests.json") is None
    assert 'action="/run"' not in body


def test_the_strip_wraps_fact_by_fact_beside_its_button(web_client):  # noqa: F811
    """With the button beside it there are widths above 860px where one line
    doesn't hold, and a flex row that can't wrap squeezes every fact into a
    column of words ("last run / finished / 23m / ago")."""
    client, _, _ = web_client
    _configured()

    style = client.get("/").get_data(as_text=True).split("<style>")[1].split("</style>")[0]

    assert re.search(r"\n\.strip-now \{ display: flex; flex-wrap: wrap;", style)
