"""The two notes the web container leaves for the fetch loop, against every hostile shape.

.requests.json ("Run now") and .manual.json (a pasted address pointed at an
episode) are the two channels that point from the web UI to the loop, so both
are read on either side: the pages draw what is waiting, and the loop's wait,
which sits outside every try, claims it. See hostile.py for what the matrix
does and what it holds each reader to.

The loop's half is the one that costs the most when it is wrong. take() has
already cleared the file when it hands a note over, so a claimed note that
raises in the wait (a format string that wants a number and got a word) ends
the process and loses the note with it.
"""

from __future__ import annotations

import types

import pytest

from helpers import queued_grabs
from hostile import Family, assert_holds, is_int, is_number, run_matrix
from test_manualgrab import _ep, _runner
from test_web import _FakeSonarr, web_client  # noqa: F401  (a fixture, used by name)
from reefarr import __main__ as cli
from reefarr import manualgrab, runrequest

TVDB_MAX = 2 ** 31  # Sonarr's tvdbId is an int32


def _text(value) -> bool:
    return value is None or isinstance(value, str)


@pytest.fixture
def _library():
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]


def _get_ok(client, *urls) -> None:
    for url in urls:
        resp = client.get(url)
        assert resp.status_code == 200, f"GET {url} answered {resp.status_code}"
        resp.data.decode("utf-8")  # a lone surrogate in the page would already have raised


# ── run requests ─────────────────────────────────────────────────────────────


def _write_requests(path):
    runrequest.request(path, 1, "Some Show")
    runrequest.request(path, 2, "Other Show")
    # the strip's Run now for every series: a key of its own beside the series'
    runrequest.request_every(path)


def _read_requests(path) -> dict:
    """Both of the file's readers: the series' notes, and the ask for every series."""
    return {"series": runrequest.pending(path), "every": runrequest.every_asked(path)}


def _requests_contract(read) -> None:
    every = read["every"]
    assert every is None or isinstance(every, str), f"every {every!r}"
    reqs = read["series"]
    assert isinstance(reqs, list)
    seen = set()
    for req in reqs:
        assert isinstance(req, dict)
        assert is_int(req["tvdb_id"]) and 0 < req["tvdb_id"] < TVDB_MAX, f"tvdb_id {req['tvdb_id']!r}"
        assert req["tvdb_id"] not in seen, "one series asked for twice"
        seen.add(req["tvdb_id"])
        assert isinstance(req["title"], str) and isinstance(req["requested"], str)


def _requests_use(read, path) -> None:
    """The loop's wait: claims, logs the title, hands it to the schedule as the
    scope and to the Runner as the id, all outside every try. The ask for every
    series is left by that claim and taken by its own, which the wait and the
    top of each cycle make, also outside every try."""
    taken = runrequest.take(path)
    _requests_contract({"series": taken, "every": None})
    for req in taken:
        f"run requested from the web UI: {req['title']}"
    assert runrequest.pending(path) == [], "a claimed request must not be claimed again"
    assert runrequest.take_every(path) is (read["every"] is not None),         "the series' claim left the ask for every series, and only that one takes it"
    assert runrequest.every_asked(path) is None
    cli._claim(types.SimpleNamespace(request_file=path))
    runrequest.request(path, 3, "Third")
    assert 3 in {r["tvdb_id"] for r in runrequest.pending(path)}


def test_run_requests_survive_the_matrix(web_client, tmp_path, _library):  # noqa: F811
    client, _, _ = web_client
    path = tmp_path / "requests.json"
    fam = Family(
        name="run requests", path=path,
        write=lambda: _write_requests(path),
        read=_read_requests,
        check=_requests_contract,
        use=lambda read: _requests_use(read, path),
        pages=lambda: _get_ok(client, "/", "/?queued=Some+Show", "/?every=asked"),
        parts=lambda read: {**{str(r["tvdb_id"]): r for r in read["series"]},
                            runrequest.EVERY: read["every"]},
        keyed=lambda parent: len(parent) == 0,
    )
    assert_holds(run_matrix(fam))


# ── manual grabs ─────────────────────────────────────────────────────────────

VIDEO = "https://www.youtube.com/watch?v=x14GvmeM1hk"


def _grab(episode, title):
    return {"url": VIDEO, "tvdb_id": 81339, "season": 2, "episode": episode,
            "series_title": "Mr Men", "episode_title": title,
            "video_title": "Mr Men, " + title, "video_id": "x14GvmeM1hk",
            "duration": 437, "height": 480, "vcodec": "h264", "acodec": "aac",
            "has_drm": False, "source": "youtube", "ytdl": {"player_client": "android"}}


def _outcome(episode, title, state):
    return {"url": VIDEO, "series_title": "Mr Men", "season": 2, "episode": episode,
            "episode_title": title, "state": state, "release": f"Mr Men - S02E0{episode}",
            "detail": f"detail {episode}"}


def _write_manual(path):
    manualgrab.queue(path, _grab(6, "Mr Dizzy"))
    manualgrab.queue(path, _grab(7, "Mr Bump"))
    manualgrab.record(path, _outcome(4, "Mr Tall", "grabbed"))
    manualgrab.record(path, _outcome(5, "Mr Small", "failed"))


def _read_manual(path):
    return {"queue": manualgrab.pending_keyed(path), "outcomes": manualgrab.outcomes(path)}


def _grab_contract(g) -> None:
    """What the loop's wait and Runner.grab_manual do with a claimed grab."""
    assert isinstance(g, dict)
    url, refused = manualgrab.check_url(g.get("url"))
    assert not refused and url == g["url"], f"url {g.get('url')!r}"
    assert is_int(g["tvdb_id"]) and 0 < g["tvdb_id"] < TVDB_MAX, f"tvdb_id {g['tvdb_id']!r}"
    for key in ("season", "episode"):
        assert is_int(g[key]) and 0 <= g[key] < 10 ** 5, f"{key} {g[key]!r}"
    for key in ("series_title", "episode_title", "video_title", "video_id", "source", "vcodec",
                "acodec", "requested"):
        assert _text(g.get(key)), f"{key} {g.get(key)!r}"
    for key in ("duration", "height"):
        n = g.get(key)
        assert n is None or (is_number(n) and n >= 0), f"{key} {n!r}"
    assert g.get("has_drm") in (None, True, False)
    assert isinstance(g.get("ytdl", {}), dict)


def _outcome_contract(o) -> None:
    """What grab.html does with a recorded outcome: format season and episode
    as numbers, draw the rest."""
    assert isinstance(o, dict)
    for key in ("series_title", "episode_title", "state", "detail", "at", "release", "url"):
        assert _text(o.get(key)), f"{key} {o.get(key)!r}"
    for key in ("season", "episode"):
        n = o.get(key)
        assert n is None or (is_int(n) and 0 <= n < 10 ** 5), f"{key} {n!r}"


def _manual_contract(out) -> None:
    assert set(out) == {"queue", "outcomes"}
    keys = set()
    for key, g in out["queue"]:
        assert isinstance(key, str) and key not in keys
        keys.add(key)
        _grab_contract(g)
    for o in out["outcomes"]:
        _outcome_contract(o)


def _manual_use(out, path, runner) -> None:
    """The loop's wait, for a grab: claim, label it (a format string outside
    every try), then run_manual, which is meant never to raise."""
    for grab in manualgrab.take(path):
        _grab_contract(grab)
        f"{grab.get('series_title')} S{grab.get('season', 0):02d}E{grab.get('episode', 0):02d}"
        outcome = runner.run_manual(grab)
        # a DRM flag that is not plainly false refuses the grab, which is the
        # careful reading of a flag that isn't clear
        want = "refused" if grab.get("has_drm") else "dry-run"
        if (grab["season"], grab["episode"]) not in {(2, 6), (2, 7)}:
            want = "failed"  # a season 0 or an episode 0 is a real number that the fake Sonarr has no episode for
        assert outcome.get("state") == want, f"run_manual said {outcome.get('state')}: {outcome.get('detail')}"
        manualgrab.record(path, outcome)
    assert queued_grabs(path) == [], "a claimed grab must not be claimed again"
    manualgrab.queue(path, _grab(6, "Mr Dizzy"))
    assert len(queued_grabs(path)) == 1


def _manual_touches(doc, path):
    queue, outcomes = doc["queue"], doc["outcomes"]
    if path[0] == "queue":
        if len(path) == 1:
            return {f"queue:{k}" for k in queue}
        return {f"queue:{path[1]}"}
    if len(path) == 1:
        return {f"outcome:{o['detail']}" for o in outcomes}
    return {f"outcome:{outcomes[path[1]]['detail']}"}


def _manual_parts(out) -> dict:
    parts = {f"queue:{k}": g for k, g in out["queue"]}
    parts.update({f"outcome:{o.get('detail')}": o for o in out["outcomes"]})
    return parts


def test_manual_grabs_survive_the_matrix(web_client, tmp_path, monkeypatch, _library):  # noqa: F811
    client, _, _ = web_client
    path = tmp_path / "manual.json"
    runner, _, _ = _runner(tmp_path, monkeypatch,
                           episodes=[_ep(2, 6, "Mr Dizzy"), _ep(2, 7, "Mr Bump")])
    runner.dry_run = True  # the naming and the candidate are the real code; nothing is fetched
    fam = Family(
        name="manual grabs", path=path,
        write=lambda: _write_manual(path),
        read=_read_manual,
        check=_manual_contract,
        use=lambda out: _manual_use(out, path, runner),
        pages=lambda: _get_ok(client, "/grab"),
        # what the loop claims is the queue, and has nothing to do with the outcomes
        use_snapshot=lambda out: repr(out["queue"]),
        parts=_manual_parts,
        touches=_manual_touches,
        keyed=lambda parent: parent == ("queue",),
        names=True,
        # the second of each is a neighbour for the first's edits to leave alone
        deep=lambda p: p not in {("queue", "81339:2:7"), ("outcomes", 1)},
    )
    assert_holds(run_matrix(fam))
