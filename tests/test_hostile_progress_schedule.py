"""The progress snapshot and the schedule, against every hostile shape the matrix has.

Both are written by the fetch loop's container and read by the web one, on GET /
and on the poll every open tab makes every three seconds, and the status strip
they feed is on every page there is. So a value one of them cannot draw is
not one 500 but all of them, again every three seconds, until somebody finds the
file. See hostile.py for what the matrix does and what it holds each reader to.

Each of the three shapes a snapshot takes (the strip draws a different branch
for each) and each of the schedule's is its own Family, because a field only
reaches a template through the branch that draws it.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

from hostile import Family, assert_holds, is_int, is_number, run_matrix
from test_web import _FakeSonarr, web_client  # noqa: F401  (a fixture, used by name)
from reefarr import progress as progress_mod
from reefarr import schedule as schedule_mod
from reefarr.progress import Progress
from reefarr.schedule import Schedule

# the pages the strip is on and the poll it is repainted from: the strip is in
# base.html, so every page is one, and these are two that draw it from different
# templates, and the poll
_PAGES = ("/", "/progress.json", "/settings")


def _strict(text: str):
    """What a browser's JSON.parse does, which json.loads does not: refuse the
    tokens NaN, Infinity and -Infinity. A poll answered with one is a tick that
    silently stops painting."""
    def refuse(token):
        raise ValueError(f"the answer holds {token}, which JSON.parse would refuse")
    return json.loads(text, parse_constant=refuse)


def _render(client) -> None:
    for url in _PAGES:
        resp = client.get(url)
        assert resp.status_code == 200, f"GET {url} answered {resp.status_code}"
        text = resp.data.decode("utf-8")  # a lone surrogate would already have raised
        if url.endswith(".json"):
            _strict(text)


# ── the progress snapshot ────────────────────────────────────────────────────


def _write_downloading(path):
    p = Progress(path, min_interval=0)
    p.start_run(budget=5)
    p.start_series("Some Show")
    p.stage("probing 1/2")
    p.start_download("Some Show", 1, "S01E01", "Pilot", "Some Show - S01E01 - Pilot [720p]")
    p.finish_download(ok=True)
    p.start_download("Some Show", 1, "S01E02", "Second", "Some Show - S01E02 - Second [720p]")
    p.hook({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100,
            "speed": 1000.5, "eta": 5})


def _write_running(path):
    p = Progress(path, min_interval=0)
    p.start_run(budget=5)
    p.start_series("Some Show")
    p.stage("listing youtube")
    p.start_download("Some Show", 1, "S01E01", "Pilot", "Some Show - S01E01 - Pilot [720p]")
    p.finish_download(ok=False)
    p.stage("matching titles against youtube")


def _text_or_none(value) -> bool:
    return value is None or isinstance(value, str)


def _progress_contract(snap) -> None:
    """What the strip, the tick and /progress.json do with a snapshot: each of
    these is drawn, subtracted or put in a style attribute."""
    if snap is None:
        return
    assert isinstance(snap, dict)
    # is_stale subtracts it from an aware now, and a stamp with no zone raises there
    updated = snap.get("updated")
    assert updated is None or dt.datetime.fromisoformat(updated).utcoffset() is not None, \
        f"updated {updated!r} has no zone"
    assert _text_or_none(snap.get("state"))
    assert _text_or_none(snap.get("series")) and _text_or_none(snap.get("stage"))
    budget = snap.get("budget_remaining")
    assert budget is None or (is_int(budget) and abs(budget) <= 10 ** 9), f"budget_remaining {budget!r}"
    current = snap.get("current")
    if current is not None:
        assert isinstance(current, dict)
        for key in ("series", "ident", "episode_title", "release", "started"):
            assert _text_or_none(current.get(key)), f"current.{key} {current.get(key)!r}"
        assert current.get("tvdb_id") is None or is_int(current["tvdb_id"])
        pct = current.get("percent")
        # it goes into a style attribute: a number from 0 to 100, or nothing
        assert pct is None or (is_number(pct) and 0 <= pct <= 100), f"percent {pct!r}"
        for key in ("downloaded_bytes", "total_bytes", "speed", "eta"):
            n = current.get(key)
            assert n is None or (is_number(n) and n >= 0), f"current.{key} {n!r}"
    completed = snap.get("completed")
    assert completed is None or isinstance(completed, list)
    for row in completed or []:
        assert isinstance(row, dict)
        for key in ("series", "ident", "episode_title", "at"):
            assert _text_or_none(row.get(key)), f"completed.{key} {row.get(key)!r}"
        assert row.get("ok") is None or isinstance(row["ok"], bool)


def _progress_use(snap) -> None:
    progress_mod.is_stale(snap)


def _progress_family(tmp_path, client, name, write) -> Family:
    path = tmp_path / "progress.json"
    return Family(
        name=name, path=path,
        write=lambda: write(path),
        read=progress_mod.read,
        check=_progress_contract, use=_progress_use,
        pages=lambda: _render(client),
        parts=lambda snap: dict(snap) if isinstance(snap, dict) else {},
    )


@pytest.fixture
def _library():
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]


@pytest.mark.parametrize("name, write", [("progress (downloading)", _write_downloading),
                                         ("progress (running)", _write_running)])
def test_progress_survives_the_matrix(web_client, tmp_path, _library, name, write):  # noqa: F811
    client, _, _ = web_client
    result = run_matrix(_progress_family(tmp_path, client, name, write))
    assert_holds(result)


# ── the schedule ─────────────────────────────────────────────────────────────


def _write_sleeping(path):
    s = Schedule(path, interval=3600)
    s.starting(scope="Some Show")
    s.sleeping(3600)


def _write_running_schedule(path):
    Schedule(path, interval=3600).starting(scope="Some Show")


def _write_overdue(path):
    s = Schedule(path, interval=3600)
    s.starting()
    s.sleeping(-7200)  # next_run two hours ago, which the strip calls overdue


def _schedule_contract(snap) -> None:
    if snap is None:
        return
    assert isinstance(snap, dict)
    for key in ("state", "scope", "started", "last_run", "next_run", "updated"):
        assert _text_or_none(snap.get(key)), f"{key} {snap.get(key)!r}"
    interval = snap.get("interval")
    # drawn as `interval // 60` minutes
    assert interval is None or (is_int(interval) and interval > 0), f"interval {interval!r}"


def _schedule_use(snap, path) -> None:
    """The loop's own use: Schedule() reads the file first thing, and every
    write after it merges what was read into what it writes."""
    s = Schedule(path, interval=3600)
    s.starting(scope="x")
    s.sleeping(60)
    again = schedule_mod.read(path)
    assert again is not None and again["state"] == "sleeping"
    _schedule_contract(again)


def _schedule_family(tmp_path, client, name, write) -> Family:
    path = tmp_path / "schedule.json"
    return Family(
        name=name, path=path,
        write=lambda: write(path),
        read=schedule_mod.read,
        check=_schedule_contract,
        use=lambda snap: _schedule_use(snap, path),
        pages=lambda: _render(client),
        parts=lambda snap: dict(snap) if isinstance(snap, dict) else {},
    )


@pytest.mark.parametrize("name, write", [("schedule (sleeping)", _write_sleeping),
                                         ("schedule (running)", _write_running_schedule),
                                         ("schedule (overdue)", _write_overdue)])
def test_schedule_survives_the_matrix(web_client, tmp_path, _library, name, write):  # noqa: F811
    client, _, _ = web_client
    result = run_matrix(_schedule_family(tmp_path, client, name, write))
    assert_holds(result)
