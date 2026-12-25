"""The original's record beside a held copy, in the hostile-state-file matrix (hostile.py).

The splitter writes it when it holds a copy of an original in staging, and reads it back to put
that original back: Sonarr has no record of the original by then. It sits in staging, where a hand
can reach it, so it is read as a state file is, and what put back hands Sonarr is rebuilt from
Sonarr's own fields and nothing else.
"""

from __future__ import annotations

from hostile import Family, assert_holds, run_matrix
from reefarr.split import flow
from test_split_flow import SDTV

RECORD = {"quality": SDTV, "languages": [{"id": 1, "name": "English"}, {"id": 8, "name": "Japanese"}],
          "releaseGroup": "GRP", "customFormatScore": 0}


def _contract(got):
    if got is None:
        return
    q = got["quality"]
    assert type(q["quality"]["id"]) is int and isinstance(q["quality"]["name"], str)
    assert isinstance(q["quality"]["source"], str) and type(q["quality"]["resolution"]) is int
    assert type(q["revision"]["version"]) is int and isinstance(q["revision"]["isRepack"], bool)
    assert all(type(x["id"]) is int and isinstance(x["name"], str) for x in got["languages"])
    assert isinstance(got["releaseGroup"], str)


def test_the_originals_record_survives_the_matrix(tmp_path):
    path = tmp_path / "hold" / flow.ORIGINAL
    path.parent.mkdir()
    fam = Family(name="split-original", path=path,
                 write=lambda: flow.write_original(path, RECORD),
                 read=flow.read_original, check=_contract,
                 # the record is one thing: without a quality there is nothing to put back with
                 parts=lambda got: {"record": got}, touches=lambda doc, p: {"record"})
    result = run_matrix(fam)
    assert_holds(result)
    assert flow.read_original(path) == {"quality": SDTV, "releaseGroup": "GRP",
                                        "languages": [{"id": 1, "name": "English"},
                                                      {"id": 8, "name": "Japanese"}]}
    assert result.variants > 100, result
