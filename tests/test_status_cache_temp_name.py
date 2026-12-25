"""The status cache is written through a name of its own. It was one fixed name, written as it
stood: a link planted under it was written through, and the loop and a one-shot run beside it
wrote one file between them."""

from __future__ import annotations

import os

from reefarr.statuscache import StatusStore


def _saved(path):
    store = StatusStore(path)
    store.record(77, [])
    store.save()
    return StatusStore(path).get(77)


def test_what_is_under_the_old_name_is_not_written_through(tmp_path):
    path, victim = tmp_path / "status.json", tmp_path / "victim"
    victim.write_text("mine", encoding="utf-8")
    os.link(victim, tmp_path / "status.json.tmp")
    assert _saved(path)["results"] == []
    assert victim.read_text(encoding="utf-8") == "mine"


def test_two_writers_never_share_a_name(tmp_path, monkeypatch):
    path, names, real = tmp_path / "status.json", [], os.replace

    def replace(src, dst):
        names.append(str(src))
        real(src, dst)
    monkeypatch.setattr(os, "replace", replace)
    _saved(path)
    _saved(path)
    assert len(set(names)) == 2
    assert [p.name for p in tmp_path.iterdir()] == ["status.json"]
