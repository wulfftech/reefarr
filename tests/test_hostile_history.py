"""The download history (.history.json) against every hostile shape the matrix has.

The loop reads it before every write (history.record reads, adds and replaces),
so a file that makes the reader raise is a download whose end goes unrecorded,
and every one after it. The tracked-series page reads it on every load. See
hostile.py for what the matrix does and what it holds each reader to.
"""

from __future__ import annotations

import datetime as dt

from hostile import Family, assert_holds, is_int, run_matrix
from test_hostile_caches import _get_ok, _text
from test_web import _FakeSonarr, web_client  # noqa: F401  (a fixture, used by name)
from reefarr import history
from reefarr import web as web_module
from reefarr.config import SeriesSpec, SourceSpec

NOW = dt.datetime(2026, 11, 21, 6, 0, tzinfo=dt.timezone.utc)
DETAILS = ("first", "second")


def _write(path) -> None:
    for n, detail in enumerate(DETAILS, start=1):
        history.record(path, tvdb_id=10 + n, series_title=f"Series {n}", season=1, number=n,
                       episode_title=f"Ep {n}", outcome="imported" if n == 1 else "unimported",
                       source="youtube", origin="cycle", detail=detail,
                       now=NOW + dt.timedelta(minutes=n))


def _contract(held) -> None:
    """What the page and history.record do with it: subtract each event's time
    from an aware now, count by tvdb id, and format season and number."""
    assert held["started"] is None or isinstance(held["started"], str)
    assert isinstance(held["events"], list)
    for e in held["events"]:
        assert isinstance(e, dict)
        assert is_int(e["tvdb_id"]) and is_int(e["season"]) and is_int(e["number"])
        assert e["outcome"] in history.OUTCOMES
        for key in ("at", "series_title", "episode_title", "source", "origin", "detail"):
            assert _text(e[key]) and e[key] is not None, f"{key} {e[key]!r}"
        assert dt.datetime.fromisoformat(e["at"]).utcoffset() is not None


def _use(held, path) -> None:
    """The loop's own use: one more event over whatever is there, and the page's
    window over what that leaves."""
    history.record(path, tvdb_id=99, series_title="New", season=1, number=1, episode_title="",
                   outcome="failed", now=NOW + dt.timedelta(hours=1))
    again = history.load(path)
    _contract(again)
    assert again["events"][-1]["tvdb_id"] == 99
    history.within(again, NOW + dt.timedelta(hours=2))
    # and each row's fortnight on the page (web._days, web._strip_of): a bar a
    # day, counted in whole numbers, whatever the times say
    days = web_module._days(held, NOW)
    assert days["known"] is None or 0 <= days["known"] < web_module.STRIP_DAYS
    for tvdb_id, counts in days["series"].items():
        assert is_int(tvdb_id) and len(counts) == web_module.STRIP_DAYS
        assert all(is_int(c["imported"]) and is_int(c["missed"]) for c in counts)
    for tvdb_id in (11, 12, 99):
        strip = web_module._strip_of(days, tvdb_id)
        assert strip is None or (len(strip["bars"]) == web_module.STRIP_DAYS
                                 and isinstance(strip["said"], str))


def _touches(doc, path) -> set:
    events = doc.get("events", [])
    if path[0] != "events":
        return {path[0]}
    if len(path) == 1:
        return {f"event:{e['detail']}" for e in events}
    return {f"event:{events[path[1]]['detail']}"}


def test_the_history_survives_the_matrix(web_client):  # noqa: F811
    client, _, status_path = web_client
    # where the page looks for it: beside the status cache (history.path_for)
    path = status_path.with_name(".history.json")
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True},
                          {"tvdbId": 11, "title": "Series 1", "id": 8, "monitored": True}]
    # a row for the first event's series, so its strip is drawn from what each edit left
    web_module.Config.load("config.yml").series.append(
        SeriesSpec(tvdb_id=11, sources=[SourceSpec(type="iview", options={"show": "s11"})]))
    fam = Family(
        name="download history", path=path,
        write=lambda: _write(path),
        read=history.load,
        check=_contract,
        use=lambda held: _use(held, path),
        pages=lambda: _get_ok(client, "/"),
        parts=lambda held: {"started": held["started"],
                            **{f"event:{e['detail']}": e for e in held["events"]}},
        touches=_touches,
        # the second event is the neighbour the first's edits must leave alone
        deep=lambda p: p != ("events", 1),
    )
    assert_holds(run_matrix(fam))
