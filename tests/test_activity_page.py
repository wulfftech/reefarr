"""The Activity page: every part's own record of what it did, together and newest first.

It keeps nothing and asks Sonarr nothing. What each row says is its part's; what is pinned here is
which rows there are, their order, the filter, the pages and what is busy now.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import pytest

from hostile import Family, assert_holds, run_matrix
from reefarr import fallback, history
from reefarr.config import Config
from reefarr.split import state as split_state
from reefarr.verify import state as verify_state
from reefarr.web import activitypage
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401

NOW = dt.datetime.now(dt.timezone.utc)


def _ago(minutes: float) -> dt.datetime:
    return NOW - dt.timedelta(minutes=minutes)


@pytest.fixture
def parts(settings_client, tmp_path):  # noqa: F811
    """(client, cfg) with every file the page reads in a folder of its own, and all three parts on."""
    client, config_path = settings_client
    folder = tmp_path / "state"
    folder.mkdir(exist_ok=True)
    text = config_path.read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not line.startswith("status_cache:")]
    config_path.write_text("\n".join(lines) + f"""
status_cache: {(folder / ".status.json").as_posix()}
fallback_file: {(folder / ".fallback.json").as_posix()}
split_file: {(folder / ".split.json").as_posix()}
verify_file: {(folder / ".verify.json").as_posix()}
fallback:
  enabled: true
split:
  enabled: true
verify:
  enabled: true
""", encoding="utf-8")
    cfg = Config.load(str(config_path))
    return client, cfg


def _download(cfg, minutes, outcome="imported", title="Bluey", **more):
    history.record(history.path_for(cfg), tvdb_id=1, series_title=title, season=2, number=3,
                   episode_title="Rug Island", outcome=outcome, now=_ago(minutes), **more)


def _say(store_class, path, minutes, line, **data):
    store = store_class(path, clock=lambda: _ago(minutes))
    store.data.update(data)
    store.say(line)


def _fill(cfg):
    _download(cfg, 50, source="iview")
    _say(fallback.Store, cfg.fallback_file, 40, "run started (schedule)")
    _say(split_state.Store, cfg.split_file, 30, "Arthur 1x01+1x02: split into 2")
    _say(verify_state.Store, cfg.verify_file, 20, "SpongeBob SquarePants: reimported 2x01 as 2x03")
    _download(cfg, 10, outcome="failed", detail="HTTP 403")


def test_every_parts_record_is_there_newest_first(parts):
    _, cfg = parts
    _fill(cfg)
    got = activitypage.page(cfg, NOW)
    assert [r["part"] for r in got["rows"]] == ["downloads", "verify", "split", "fallback", "downloads"]
    assert "reimported 2x01 as 2x03" in got["rows"][1]["text"]
    assert got["rows"][0]["detail"] == "HTTP 403" and got["rows"][4]["detail"] == "iview"
    assert got["rows"][0]["pill"] != got["rows"][4]["pill"]


def test_times_in_other_zones_are_ordered_by_the_moment(parts):
    """Two parts' clocks may write their offsets differently: text order is not time order."""
    _, cfg = parts
    east = dt.timezone(dt.timedelta(hours=8))
    history.record(history.path_for(cfg), tvdb_id=1, series_title="Older", season=1, number=1,
                   episode_title="", outcome="imported", now=_ago(60).astimezone(east))
    _say(verify_state.Store, cfg.verify_file, 5, "Newer: checked")
    assert [r["text"].split()[0].rstrip(":") for r in activitypage.page(cfg, NOW)["rows"]] == ["Newer", "Older"]


def test_show_is_one_part_and_anything_else_is_all(parts):
    _, cfg = parts
    _fill(cfg)
    assert {r["part"] for r in activitypage.page(cfg, NOW, "verify")["rows"]} == {"verify"}
    for said in ("<script>", "", None, "Verify"):
        got = activitypage.page(cfg, NOW, said)
        assert got["show"] is None and len(got["rows"]) == 5


def test_shows_and_sources_added_from_the_scan_are_rows(parts):
    _, cfg = parts
    path = cfg.manage.state_file
    with open(path, "w", encoding="utf-8") as fh:
        json.dump({"added": [{"title": "Bluey", "at": _ago(9).isoformat()}, {"title": ["x"], "at": _ago(8).isoformat()},
                             {"title": "No time"}],
                   "sourced": [{"title": "Arthur", "detail": "iview", "at": _ago(7).isoformat()}]}, fh)
    rows = activitypage.page(cfg, NOW, "shows")["rows"]
    assert [(r["text"].split(":")[0], r["detail"]) for r in rows] == [("Arthur", "iview"), ("Bluey", "")]


def test_pages_hold_the_rest_and_a_page_past_the_end_is_the_last(parts, monkeypatch):
    _, cfg = parts
    _fill(cfg)
    monkeypatch.setattr(activitypage, "PAGE", 2)
    first, last = activitypage.page(cfg, NOW), activitypage.page(cfg, NOW, None, "99")
    assert (len(first["rows"]), first["page"], first["pages"]) == (2, 1, 3)
    assert (len(last["rows"]), last["page"]) == (1, 3)
    assert activitypage.page(cfg, NOW, None, "x")["page"] == 1


def test_a_busy_part_says_what_it_is_doing(parts):
    client, cfg = parts
    _say(verify_state.Store, cfg.verify_file, 1, "x", state="reimporting", progress="SpongeBob: import")
    got = activitypage.page(cfg, NOW)["now"]
    assert [(n["part"], n["state"], n["progress"]) for n in got] == [("verify", "reimporting", "SpongeBob: import")]
    assert 'http-equiv="refresh"' in client.get("/activity").get_data(as_text=True)


def test_an_idle_part_and_one_whose_container_stopped_are_not_busy(parts):
    client, cfg = parts
    _say(split_state.Store, cfg.split_file, 1, "x", state="idle", progress="")
    _say(verify_state.Store, cfg.verify_file, 60 * 24, "x", state="checking", progress="Seinfeld")
    _say(fallback.Store, cfg.fallback_file, 60 * 24, "x", state="running", progress="3 of 9")
    assert activitypage.page(cfg, NOW)["now"] == []
    assert 'http-equiv="refresh"' not in client.get("/activity").get_data(as_text=True)


def test_the_page_draws_with_nothing_recorded_and_escapes_what_is(parts):
    client, cfg = parts
    assert client.get("/activity").status_code == 200
    _download(cfg, 5, title="<script>alert(1)</script>")
    _say(verify_state.Store, cfg.verify_file, 5, "<script>alert(2)</script>")
    for address in ("/activity", "/activity?show=verify", "/activity?show=<script>alert(3)</script>&page=<b>"):
        answer = client.get(address)
        assert answer.status_code == 200
        assert not re.search(r"<script>alert\(", answer.get_data(as_text=True)), address


def test_the_rows_survive_a_hostile_history(parts):
    client, cfg = parts
    path = history.path_for(cfg)

    def write():
        path.unlink(missing_ok=True)
        _download(cfg, 5, source="iview")
        _download(cfg, 4, outcome="failed", detail="HTTP 403")

    def draw():
        assert client.get("/activity").status_code == 200

    assert_holds(run_matrix(Family(
        name="activity history", path=path, write=write, read=history.load,
        check=lambda got: None, use=lambda got: activitypage.page(cfg, NOW), pages=draw,
        parts=lambda got: dict(got))))


def test_the_rows_survive_hostile_adds(parts):
    client, cfg = parts
    path = Path(cfg.manage.state_file)

    def write():
        path.write_text(json.dumps({
            "added": [{"title": "Bluey", "at": _ago(9).isoformat(), "platform": "iview", "key": "bluey"}],
            "sourced": [{"title": "Arthur", "detail": "iview", "at": _ago(7).isoformat()}]}), encoding="utf-8")

    def draw():
        assert client.get("/activity").status_code == 200

    assert_holds(run_matrix(Family(
        name="activity adds", path=path, write=write,
        read=lambda p: {"rows": [{k: r[k] for k in ("at", "text", "detail")}
                                 for r in activitypage._shows(cfg) if r is not None]},
        check=lambda got: None, use=lambda got: activitypage.page(cfg, NOW), pages=draw,
        parts=lambda got: dict(got))))
