"""The splitter's three state files: its own, its history, and the page's asks.

.split.json is written by the process alone and read back by the page and by the process when it
starts; a file in flight when the process went is said as stopped there. The history is written
once per finished file. The asks are the page's inbox: an ask that isn't the shape the page writes
is not acted on, and claiming them clears exactly what was claimed, so a press made in between
survives.
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

from reefarr.split import state

NOW = dt.datetime(2026, 11, 6, 11, 0, tzinfo=dt.timezone.utc)
DIGEST = "a" * 64


def _file(file_id=116547, proposed=True):
    return {"file_id": file_id, "ident": "5x18-19", "fit": "fits", "length": 1418.417,
            "size": 253835508, "proposed": proposed, "reason": None if proposed else "no moment near the middle",
            "left_out": False, "done": False, "held": False, "blocked": False, "replaces": [],
            "digest": DIGEST if proposed else None,
            "episodes": [{"id": 27662, "ident": "5x18", "title": "Beaned"},
                         {"id": 27663, "ident": "5x19", "title": "Old Iron Man"}],
            "cuts": [{"k": 1, "end": 709.375, "start": 710.009, "kind": "clean", "opens": 0.0,
                      "off": 0.168, "black": [708.575, 710.176], "stretch": None,
                      "pictures": ["before", "after"]}] if proposed else [],
            "pieces": [[0.0, 709.375], [710.009, 1418.417]] if proposed else []}


def _series(**kw):
    return {"title": "Hey Arnold!", "tvdb": 76271, "rule": "middle", "state": "to approve",
            "digest": DIGEST, "approved": None, "approved_at": None, "approved_files": {},
            "files": [_file(), _file(116548, proposed=False)], **kw}


def test_the_files_are_named_from_split_json(tmp_path):
    split = tmp_path / ".split.json"
    assert state.history_path(split) == tmp_path / ".split-history.json"
    assert state.asks_path(split) == tmp_path / ".split-asks.json"
    assert state.pictures_dir(split) == tmp_path / ".split.d"
    assert state.picture_name(116547, 1, "before") == "116547-1-before.jpg"


# ── .split.json ──────────────────────────────────────────────────────────────


def test_what_the_process_writes_reads_back(tmp_path):
    path = tmp_path / ".split.json"
    store = state.Store(path, clock=lambda: NOW)
    store.series(295, _series())
    store.state("splitting", "Hey Arnold! 5x18-19", 12, 874)
    store.flight(295, 116547, "5x18-19")
    store.step("check", "done", "same file as measured")
    store.step("hold", "now")
    store.say("approved Hey Arnold!")
    got = state.read(path)
    assert got["series"] == {295: _series()}
    assert (got["state"], got["progress"], got["measured"], got["to_measure"]) == (
        "splitting", "Hey Arnold! 5x18-19", 12, 874)
    assert [(s["name"], s["state"]) for s in got["flight"]["steps"][:3]] == [
        ("check", "done"), ("hold", "now"), ("cut", "to come")]
    assert got["log"] == [{"at": NOW.isoformat(), "line": "approved Hey Arnold!"}]
    assert got["updated"] == NOW.isoformat()


def test_a_file_in_flight_when_the_process_went_is_said_as_stopped(tmp_path):
    path = tmp_path / ".split.json"
    store = state.Store(path, clock=lambda: NOW)
    store.flight(295, 116547, "5x18-19")
    store.step("import", "now")

    again = state.Store(path, clock=lambda: NOW)

    assert again.data["flight"] is None
    (row,) = again.data["stopped"]
    assert (row["file_id"], row["step"], row["why"]) == (
        116547, "import", "the container restarted part way through this file")


def test_a_stopped_file_is_one_row_however_often_it_stops(tmp_path):
    store = state.Store(tmp_path / ".split.json", clock=lambda: NOW)
    for why in ("first", "second"):
        store.stop(295, 116547, "5x18-19", "import", why, ["5x19"], "/staging/x", None, None)
    assert [r["why"] for r in store.data["stopped"]] == ["second"]
    store.unstop(116547)
    assert store.data["stopped"] == []


def test_the_log_keeps_the_newest_first_and_no_more_than_it_keeps(tmp_path):
    store = state.Store(tmp_path / ".split.json", clock=lambda: NOW)
    for n in range(state.LOG_KEPT + 5):
        store.say(f"line {n}")
    log = state.read(tmp_path / ".split.json")["log"]
    assert len(log) == state.LOG_KEPT and log[0]["line"] == f"line {state.LOG_KEPT + 4}"


def test_a_proposal_whose_cuts_dont_add_up_is_no_proposal(tmp_path):
    path = tmp_path / ".split.json"
    bad = _file()
    bad["pieces"] = bad["pieces"][:1]
    path.write_text(json.dumps({"series": {"295": _series(files=[bad])}}), encoding="utf-8")
    (f,) = state.read(path)["series"][295]["files"]
    assert (f["proposed"], f["reason"], f["cuts"], f["pieces"]) == (
        False, "the stored proposal is incomplete", [], [])


@pytest.mark.parametrize("edit", [
    lambda s: s.update(state="split"), lambda s: s.update(state=None),
    lambda s: s["files"][0].update(ident="S05E18"), lambda s: s["files"][0].update(fit="long"),
])
def test_a_series_or_file_of_the_wrong_shape_is_left_out_and_the_rest_kept(tmp_path, edit):
    path = tmp_path / ".split.json"
    series = _series()
    edit(series)
    path.write_text(json.dumps({"series": {"295": series, "296": _series()}}), encoding="utf-8")
    got = state.read(path)["series"]
    assert got[296] == _series()
    assert 295 not in got or len(got[295]["files"]) == 1


def test_an_approval_is_kept_file_by_file(tmp_path):
    path = tmp_path / ".split.json"
    store = state.Store(path, clock=lambda: NOW)
    store.series(295, _series(approved=DIGEST, approved_files={116547: "b" * 64}))
    assert state.read(path)["series"][295]["approved_files"] == {116547: "b" * 64}
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["series"]["295"]["approved_files"] = {"116547": "b" * 64, "0116548": "c" * 64,
                                              "116549": "C" * 64, "116550": 5}
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert state.read(path)["series"][295]["approved_files"] == {116547: "b" * 64}


@pytest.mark.parametrize("digest", ["A" * 64, "a" * 63, "g" * 64, 5])
def test_a_digest_that_isnt_one_is_none(tmp_path, digest):
    path = tmp_path / ".split.json"
    path.write_text(json.dumps({"series": {"295": _series(digest=digest, approved=digest)}}),
                    encoding="utf-8")
    got = state.read(path)["series"][295]
    assert (got["digest"], got["approved"]) == (None, None)


def test_a_pictures_list_names_only_the_three(tmp_path):
    path = tmp_path / ".split.json"
    f = _file()
    f["cuts"][0]["pictures"] = ["after", "../../x", "before", 3]
    path.write_text(json.dumps({"series": {"295": _series(files=[f])}}), encoding="utf-8")
    assert state.read(path)["series"][295]["files"][0]["cuts"][0]["pictures"] == ["before", "after"]


# ── the history ──────────────────────────────────────────────────────────────


def _finished(n=0, result="split"):
    return {"at": NOW.isoformat(), "series_id": 295, "series": "Hey Arnold!", "file_id": 116547 + n,
            "ident": "5x18-19", "result": result,
            "pieces": [{"ident": "5x18", "length": 709.375, "score": 0},
                       {"ident": "5x19", "length": 708.408, "score": 0}],
            "score": 0, "took": 12.5, "why": ""}


def test_the_history_keeps_the_newest_first(tmp_path):
    path = tmp_path / ".split-history.json"
    state.record(path, _finished(0))
    state.record(path, _finished(1, "stopped"))
    assert [r["file_id"] for r in state.read_history(path)] == [116548, 116547]
    assert state.read_history(path)[1] == _finished(0)


def test_the_history_is_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "HISTORY_KEPT", 3)
    path = tmp_path / ".split-history.json"
    for n in range(5):
        state.record(path, _finished(n))
    assert [r["file_id"] for r in state.read_history(path)] == [116551, 116550, 116549]
    # on disk too, not just as read: the file is rewritten whole each time a file finishes
    assert len(json.loads(path.read_text(encoding="utf-8"))["files"]) == 3


# ── the asks ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind, key, ok", [
    ("propose", "295", True), ("withdraw", "295", True), ("put_back", "116547", True),
    ("carry_on", "116547", True), ("approve", f"295:{DIGEST}", True),
    ("approve", "295", False), ("approve", f"295:{'A' * 64}", False), ("approve", f"x:{DIGEST}", False),
    ("approve", f"0295:{DIGEST}", False), ("propose", "0295", False), ("propose", "-1", False),
    ("propose", "295 ", False), ("propose", 295, False), ("delete", "295", False),
    ("put_back", "../x", False),
])
def test_an_ask_is_the_shape_the_page_writes_or_nothing(kind, key, ok):
    assert state.ask_ok(kind, key) is ok


def test_a_refused_ask_leaves_the_file_as_it_was(tmp_path):
    path = tmp_path / ".split-asks.json"
    assert state.ask(path, "propose", "295", NOW)
    before = path.read_bytes()
    assert not state.ask(path, "approve", "295:nope", NOW)
    assert path.read_bytes() == before


def test_asks_are_claimed_once_and_one_made_in_between_survives(tmp_path, monkeypatch):
    path = tmp_path / ".split-asks.json"
    state.ask(path, "approve", f"295:{DIGEST}", NOW)
    state.ask(path, "put_back", "116547", NOW)
    load = state._load_asks
    calls = []

    def load_then_press(p):
        got = load(p)
        calls.append(1)
        if len(calls) == 1:
            # the page writes a withdraw between the claim's read and its write
            state.ask(path, "withdraw", "296", NOW)
        return got

    monkeypatch.setattr(state, "_load_asks", load_then_press)
    got = state.take_asks(path)
    monkeypatch.setattr(state, "_load_asks", load)
    assert got["approve"] == [f"295:{DIGEST}"] and got["put_back"] == ["116547"]
    assert state.pending_asks(path) == {**{k: [] for k in state.ASK_KINDS}, "withdraw": ["296"]}
    assert state.take_asks(path)["withdraw"] == ["296"]
    assert not any(state.take_asks(path).values())


def test_asks_that_cant_be_cleared_are_not_claimed(tmp_path, monkeypatch):
    path = tmp_path / ".split-asks.json"
    state.ask(path, "propose", "295", NOW)
    monkeypatch.setattr(state, "_store_asks", lambda p, d: False)
    assert not any(state.take_asks(path).values())


def test_an_asks_file_too_big_is_no_asks(tmp_path):
    path = tmp_path / ".split-asks.json"
    path.write_text(json.dumps({"propose": {"295": NOW.isoformat()}, "pad": "x" * state.MAX_ASKS_BYTES}),
                    encoding="utf-8")
    assert not any(state.pending_asks(path).values())


def test_a_kind_keeps_its_newest_asks(tmp_path, monkeypatch):
    monkeypatch.setattr(state, "MAX_ASKS", 2)
    path = tmp_path / ".split-asks.json"
    for sid in ("1", "2", "3"):
        state.ask(path, "propose", sid, NOW)
    state.ask(path, "propose", "2", NOW)
    assert state.pending_asks(path)["propose"] == ["3", "2"]
