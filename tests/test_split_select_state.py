"""Per-file approval in the splitter's files: each file's own digest in `.split.json`, and the
`approve_files` ask that names one file by it.

The page leaves one ask a file, in one write; the splitter reads each as
"<series id>:<file id>:<64 hex digest>". The asks file is written by an unauthenticated page, so a
key of another shape is no ask, and one refused among several leaves the file as it was.
"""

from __future__ import annotations

import json

import pytest

from reefarr.split import state
from test_split_state import DIGEST, NOW, _file, _series


def _stored(tmp_path, **file_changes):
    path = tmp_path / ".split.json"
    f = {**_file(), **file_changes}
    path.write_text(json.dumps({"series": {"295": _series(files=[f])}}), encoding="utf-8")
    return state.read(path)["series"][295]["files"]


def test_a_proposed_file_keeps_its_own_digest(tmp_path):
    (got,) = _stored(tmp_path, digest="b" * 64)
    assert got["digest"] == "b" * 64


@pytest.mark.parametrize("digest", ["B" * 64, "b" * 63, "g" * 64, 5, None, ["b" * 64]])
def test_a_digest_that_isnt_one_is_none(tmp_path, digest):
    (got,) = _stored(tmp_path, digest=digest)
    assert got["digest"] is None


def test_a_file_that_is_not_proposed_has_no_digest(tmp_path):
    (got,) = _stored(tmp_path, proposed=False, reason="not measured yet", digest="b" * 64)
    assert got["digest"] is None


@pytest.mark.parametrize("key, ok", [
    (f"295:116547:{DIGEST}", True),
    (f"295:116547:{'A' * 64}", False), (f"295:116547:{'a' * 63}", False),
    (f"295:{DIGEST}", False), ("295:116547", False), ("295::" + DIGEST, False),
    (f"0295:116547:{DIGEST}", False), (f"295:0116547:{DIGEST}", False),
    (f"x:116547:{DIGEST}", False), (f"295:-1:{DIGEST}", False),
    (f"295:116547:{DIGEST}:1", False), (f"295:116547:{DIGEST}\n", False),
    (f"295:１１６５４７:{DIGEST}", False), (116547, False),
])
def test_an_approve_files_key_is_series_file_and_digest_or_nothing(key, ok):
    assert state.ask_ok("approve_files", key) is ok


def test_several_asks_are_one_write(tmp_path, monkeypatch):
    path = tmp_path / ".split-asks.json"
    writes = []
    real = state._store_asks
    monkeypatch.setattr(state, "_store_asks", lambda p, d: writes.append(1) or real(p, d))
    keys = [f"295:{n}:{DIGEST}" for n in (116547, 116548, 116549)]
    assert state.ask_many(path, "approve_files", keys, NOW)
    assert len(writes) == 1
    assert state.pending_asks(path)["approve_files"] == keys


def test_one_key_refused_leaves_the_file_as_it_was(tmp_path):
    path = tmp_path / ".split-asks.json"
    assert state.ask(path, "propose", "295", NOW)
    before = path.read_bytes()
    assert not state.ask_many(path, "approve_files", [f"295:1:{DIGEST}", "295:2:nope"], NOW)
    assert not state.ask_many(path, "approve_files", [], NOW)
    assert path.read_bytes() == before


def test_a_file_ask_is_kept_past_the_other_kinds_cap(tmp_path):
    path = tmp_path / ".split-asks.json"
    keys = [f"2000:{n}:{DIGEST}" for n in range(1, state.MAX_FILE_ASKS + 20)]
    assert state.ask_many(path, "approve_files", keys, NOW)
    kept = state.pending_asks(path)["approve_files"]
    assert len(kept) == state.MAX_FILE_ASKS and len(kept) > state.MAX_ASKS
    assert kept[-1] == keys[-1], "the newest are the ones kept"
    # and the file is still small enough to be read back whole
    assert path.stat().st_size < state.MAX_ASKS_BYTES


def test_the_other_kinds_keep_their_cap(tmp_path):
    path = tmp_path / ".split-asks.json"
    for n in range(1, state.MAX_ASKS + 5):
        state.ask(path, "propose", str(n), NOW)
    assert len(state.pending_asks(path)["propose"]) == state.MAX_ASKS
