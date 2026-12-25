"""The splitter's own three files in the hostile-state-file matrix (hostile.py).

.split.json is written by the splitter's process and read by the Episode splitter page and by the
process when it starts (Store); .split-history.json is written by the process and read by the
page; .split-asks.json is written by the page and claimed by the process. Whatever a hand edit puts
in any of them, the readers hand on only values of the right kind, keep the parts it didn't touch,
and raise nothing.
"""

from __future__ import annotations

import datetime as dt

from hostile import Family, assert_holds, run_matrix
from reefarr.split import state
from test_hostile_caches import _get_ok
from test_settings_sonarr import settings_client  # noqa: F401
from test_split_state import DIGEST, NOW, _finished, _series
from test_web import web_client  # noqa: F401

LATER = NOW + dt.timedelta(minutes=5)


def _write(path):
    store = state.Store(path, clock=lambda: NOW)
    store.series(295, _series(approved=DIGEST, approved_files={116547: DIGEST}))
    store.state("splitting", "Hey Arnold! 5x18-19", 12, 874)
    store.stop(295, 116549, "5x20-21", "import", "Sonarr said no", ["5x21"],
               "/staging/.split/116549/hold/original.mkv", "/tv/.recyclebin/Hey Arnold!",
               (NOW + dt.timedelta(days=7)).isoformat(), episode_ids=[27664, 27665])
    store.flight(295, 116547, "5x18-19", [27662, 27663])
    store.step("check", "done", "same file as measured")
    store.say("approved Hey Arnold!")


def _contract(got):
    assert got["state"] in state.STATES + (None,)
    assert isinstance(got["progress"], str)
    for key in ("measured", "to_measure"):
        assert got[key] is None or type(got[key]) is int
    for sid, series in got["series"].items():
        assert type(sid) is int and series["state"] in state.SERIES_STATES
        assert series["digest"] is None or len(series["digest"]) == 64
        assert all(type(k) is int and len(v) == 64 for k, v in series["approved_files"].items())
        for f in series["files"]:
            assert type(f["file_id"]) is int and len(f["episodes"]) >= 2
            assert f["fit"] in state.FITS and isinstance(f["proposed"], bool)
            assert f["digest"] is None or (f["proposed"] and len(f["digest"]) == 64)
            if f["proposed"]:
                assert f["reason"] is None
                assert len(f["cuts"]) == len(f["episodes"]) - 1 == len(f["pieces"]) - 1
            for c in f["cuts"]:
                assert c["kind"] in state.CUT_KINDS and set(c["pictures"]) <= set(state.PICTURES)
                assert type(c["k"]) is int and all(type(c[k]) is float for k in ("end", "start", "opens", "off"))
    if got["flight"] is not None:
        assert all(s["name"] in state.STEPS and s["state"] in state.STEP_STATES
                   for s in got["flight"]["steps"])
        assert all(type(i) is int for i in got["flight"]["episode_ids"])
        assert isinstance(state.import_sent(got["flight"]), bool)
        assert state.step_at(got["flight"]) in state.STEPS
    for row in got["stopped"]:
        assert type(row["file_id"]) is int and row["step"] in state.STEPS
        assert all(type(i) is int for i in row["episode_ids"])
        assert all(isinstance(w, str) for w in row["without"])
    for line in got["log"]:
        assert isinstance(line["line"], str) and line["line"]


def _use(got, tmp_path):
    """What the process does with the file it reads when it starts: carry on writing it."""
    store = state.Store.__new__(state.Store)
    store.path, store.clock, store.data = tmp_path / "use.json", (lambda: LATER), got
    store.say("a line")
    store.step("hold", "now")
    store.stop(295, 116547, "5x18-19", "hold", "why", [], None, None, None)
    store.unstop(116547)
    store.landed()
    store.save()
    assert state.read(store.path)["log"][0]["line"] == "a line"


def _pages(client) -> None:
    """/split draws whatever the file says. A series' page draws, or is not found once an edit
    has taken that series out of the file: never a 500."""
    _get_ok(client, "/split", "/split?page=2")
    resp = client.get("/split/295")
    assert resp.status_code in (200, 404), f"GET /split/295 answered {resp.status_code}"
    resp.data.decode("utf-8")


def _pages_reading(settings_client, path):  # noqa: F811
    """A web client whose config.yml names `path` as the splitter's file, switched on."""
    client, config_path = settings_client
    config_path.write_text(config_path.read_text(encoding="utf-8")
                           + f"\nsplit_file: {path.as_posix()}\nsplit:\n  enabled: true\n",
                           encoding="utf-8")
    return client


def test_the_splitters_file_survives_the_matrix(settings_client, tmp_path):  # noqa: F811
    path = tmp_path / "state" / ".split.json"
    client = _pages_reading(settings_client, path)
    fam = Family(
        name="split", path=path,
        write=lambda: _write(path),
        read=state.read,
        check=_contract,
        use=lambda got: _use(got, tmp_path),
        pages=lambda: _pages(client),
        parts=lambda got: dict(got),
        # series is keyed by Sonarr series id
        keyed=lambda parent: parent == ("series",),
        # the second file of the series is the first's shape, there to be left alone
        deep=lambda p: not (len(p) > 4 and p[:2] == ("series", "295") and p[3] == 1),
    )
    result = run_matrix(fam)
    assert_holds(result)
    written = state.read(path)
    assert written["flight"] is not None and written["stopped"] and written["series"][295]["files"]
    assert result.variants > 500 and result.pages_rendered > 50, result


def test_the_history_survives_the_matrix(settings_client, tmp_path):  # noqa: F811
    split_file = tmp_path / "state" / ".split.json"
    client = _pages_reading(settings_client, split_file)
    state.Store(split_file, clock=lambda: NOW).series(295, _series())
    path = state.history_path(split_file)

    def write():
        state.record(path, _finished(0))
        state.record(path, _finished(1, "stopped"))

    def check(got):
        for row in got:
            assert row["result"] in state.RESULTS and type(row["file_id"]) is int
            assert all(type(p["length"]) is float for p in row["pieces"])
            assert row["took"] is None or type(row["took"]) is float

    fam = Family(name="split-history", path=path, write=write, read=state.read_history,
                 check=check, use=lambda got: [dict(r) for r in got],
                 pages=lambda: _pages(client),
                 parts=lambda got: {"files": got},
                 deep=lambda p: not (len(p) > 2 and p[1] == 1))
    result = run_matrix(fam)
    assert_holds(result)
    assert len(state.read_history(path)) == 2


def test_the_asks_survive_the_matrix(tmp_path):
    path = tmp_path / "state" / ".split-asks.json"

    def write():
        for kind, key in (("propose", "295"), ("approve", f"295:{DIGEST}"),
                          ("approve_files", f"295:116547:{DIGEST}"), ("withdraw", "296"),
                          ("put_back", "116547"), ("carry_on", "116548")):
            state.ask(path, kind, key, NOW)

    def check(got):
        assert set(got) == set(state.ASK_KINDS)
        for kind, keys in got.items():
            assert all(state.ask_ok(kind, k) for k in keys)

    fam = Family(name="split-asks", path=path, write=write, read=state.pending_asks, check=check,
                 parts=lambda got: dict(got), cap=state.MAX_ASKS_BYTES,
                 keyed=lambda parent: len(parent) == 1)
    result = run_matrix(fam)
    assert_holds(result)
    assert all(state.pending_asks(path).values())
