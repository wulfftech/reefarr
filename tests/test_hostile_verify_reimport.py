"""Reimport's fields in the hostile-state-file matrix (hostile.py): the reimport block of
.verify.json, and the roster, size and the two stories that a series' results carry for it. The
asks file's reimport kind is a row of test_hostile_verify's own matrix.
"""

from __future__ import annotations

import datetime as dt

from hostile import Family, assert_holds, run_matrix
from reefarr.verify import state
from reefarr.verify import verdict as v
from test_hostile_verify import (NOW, _contract, _episode, _pages, _pages_reading,
                                 _write)
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401


def _write_file(path):
    _write(path)
    store = state.Store(path, clock=lambda: NOW)
    store.data["check"] = None
    # two jobs of another series that stopped before this one
    for n in (1, 2):
        store.reimport_began(series_id=78, title="Arthur", state="stopped", step="confirm",
                             said="1x03 has not taken 1x04's file",
                             started=(NOW - dt.timedelta(hours=n)).isoformat(),
                             moves=[{"file_id": 803, "from": "1x04", "to": "1x03"}],
                             report=["1x03 has no file"])
    store.reimport_began(series_id=77, title="Seinfeld", state="stopped", step="import",
                   said="Sonarr's import failed", started=NOW.isoformat(),
                   moves=[{"file_id": 903, "from": "1x04", "to": "1x03"},
                          {"file_id": 904, "from": "1x03", "to": "1x04"},
                          {"file_id": 905, "from": "1x05+1x06", "to": "1x03+1x04"}],
                   report=["1x03 has file 904", "the copies are in /staging/.reimport/77-1"])


def _check_block(got):
    _contract(got)
    for block in got["stopped"]:
        assert block["state"] == "stopped" and state.ask_ok("dismiss", state.reimport_job(block))
    for block in filter(None, (got["reimport"], *got["stopped"])):
        _check_one(block)


def _check_one(block):
    assert type(block["series_id"]) is int and block["state"] in state.REIMPORT_STATES
    assert block["step"] is None or block["step"] in state.REIMPORT_STEPS
    assert isinstance(block["said"], str) and len(block["moves"]) <= state.MAX_MOVES
    for m in block["moves"]:
        assert type(m["file_id"]) is int and isinstance(m["from"], str) and isinstance(m["to"], str)
    assert len(block["report"]) <= state.REPORT_KEPT
    assert all(isinstance(r, str) and r for r in block["report"])


def test_the_reimport_block_survives_the_matrix(settings_client, tmp_path):  # noqa: F811
    path = tmp_path / "state" / ".verify.json"
    client = _pages_reading(settings_client, path)
    fam = Family(name="verify-reimport", path=path, write=lambda: _write_file(path),
                 read=state.read, check=_check_block, pages=lambda: _pages(client),
                 parts=lambda got: dict(got), keyed=lambda parent: parent == ("series",),
                 deep=lambda p: not (len(p) > 2 and p[0] in ("library", "queue", "reimport", "stopped")
                                     and p[1] == 1))
    assert_holds(run_matrix(fam))


def test_a_results_reimport_fields_survive_the_matrix(settings_client, tmp_path):  # noqa: F811
    verify_file = tmp_path / "state" / ".verify.json"
    path = state.results_path(verify_file, 77)
    client = _pages_reading(settings_client, verify_file)

    def write():
        looks = {**_episode(506, "3x06", v.LOOKS_LIKE, "3x22"), "size": 1234,
                 "stories": [{"episode_id": 522, "ident": "3x22", "title": "The Pez Dispenser"},
                             {"episode_id": 523, "ident": "3x23", "title": "The Pez Again"}]}
        state.write_results(path, {"title": "Seinfeld", "seasons": {
            3: {"checked": NOW.isoformat(), "stt": "off", "same_video": False,
                "roster": [{"episode_id": 506, "ident": "3x06", "title": "The Pez"},
                           {"episode_id": 522, "ident": "3x22", "title": "The Pez Dispenser"},
                           {"episode_id": 523, "ident": "3x23", "title": "The Pez Again"}],
                "episodes": [looks, {**_episode(522, "3x22", v.LOOKS_LIKE, "3x06"), "size": 77}]}}})

    def check(got):
        for season in got["seasons"].values():
            for o in season["roster"]:
                assert type(o["episode_id"]) is int and isinstance(o["ident"], str)
            for e in season["episodes"]:
                assert e["size"] is None or type(e["size"]) is int
                assert len(e["stories"]) in (0, 2)
                assert all(type(s["episode_id"]) is int and isinstance(s["ident"], str)
                           for s in e["stories"])

    fam = Family(name="verify-reimport-results", path=path, write=write, read=state.read_results,
                 check=check, parts=lambda got: dict(got), pages=lambda: _pages(client),
                 keyed=lambda parent: parent == ("seasons",),
                 deep=lambda p: not (len(p) > 3 and p[2] in ("episodes", "roster") and p[3] == 1))
    assert_holds(run_matrix(fam))


def test_a_stills_raw_correlations_survive_the_matrix(settings_client, tmp_path):  # noqa: F811
    verify_file = tmp_path / "state" / ".verify.json"
    path = state.results_path(verify_file, 77)
    client = _pages_reading(settings_client, verify_file)

    def write():
        still = {"verdict": v.LOOKS_LIKE, "other": "3x22", "own": 4.0, "best": 12.5, "sure": True,
                 "own_raw": 0.49, "best_raw": 0.42, "home_raw": 1.0, "shared": False}
        looks = {**_episode(506, "3x06", v.LOOKS_LIKE, "3x22"), "still": still,
                 "subtitles": {**still, "own_raw": None, "home_raw": None}}
        state.write_results(path, {"title": "Seinfeld", "seasons": {
            3: {"checked": NOW.isoformat(), "stt": "off", "same_video": False,
                "roster": [{"episode_id": 506, "ident": "3x06", "title": "The Pez"},
                           {"episode_id": 522, "ident": "3x22", "title": "The Pez Dispenser"}],
                "episodes": [looks, _episode(522, "3x22")]}}})

    def check(got):
        for season in got["seasons"].values():
            for e in season["episodes"]:
                for kind in state.KINDS:
                    k = e[kind]
                    if k is None:
                        continue
                    assert type(k["shared"]) is bool
                    for name in ("own_raw", "best_raw", "home_raw"):
                        assert k[name] is None or (type(k[name]) is float and -1 <= k[name] <= 1)

    fam = Family(name="verify-still-raw", path=path, write=write, read=state.read_results,
                 check=check, parts=lambda got: dict(got), pages=lambda: _pages(client),
                 keyed=lambda parent: parent == ("seasons",),
                 deep=lambda p: not (len(p) > 3 and p[2] in ("episodes", "roster") and p[3] == 1))
    assert_holds(run_matrix(fam))
