"""A file that can't be split doesn't hold up the ones that can.

A call to Sonarr that failed before a file's import used to leave the file approved with nothing
said: it was taken again every turn, copied and cut again each time, and no other file was split or
measured. Sonarr answering 404 for a file it has upgraded was the common one.
"""

from __future__ import annotations

import pytest

from reefarr.split import state
from test_split_failure_after_the_import_is_sent import Answered, Unanswered
from test_split_flow import _history, _imports, run  # noqa: F401


def _failing(exc):
    def call(*a, **k):
        raise exc
    return call


def _left_out(d, staging, step, why):
    (h,) = _history(d)
    assert (h["result"], h["file_id"]) == ("stopped", 116547)
    assert h["why"].startswith(f"at the {step}: {why}") and "http" not in h["why"]
    got = state.read(d.cfg.split_file)
    assert got["stopped"] == [] and got["flight"] is None
    assert list(got["series"][295]["approved_files"]) == [116548], "the next one is still to go"
    assert not (staging / ".split" / "116547").exists()


def test_a_file_sonarr_no_longer_has_is_left_out(run, monkeypatch):  # noqa: F811
    d, sonarr, _, staging, _ = run
    real = sonarr.episode_file
    monkeypatch.setattr(sonarr, "episode_file",
                        lambda fid: real(fid) if fid != 116547 else _failing(Answered(404))())
    assert d.step() == "splitting"
    _left_out(d, staging, "check", "Sonarr no longer has the file")
    d.step()
    assert _history(d)[0]["file_id"] == 116548 and _history(d)[0]["result"] == "split"


@pytest.mark.parametrize("name, exc, step", [
    ("episode_file", Answered(500), "check"), ("episode_rows", Answered(404), "check"),
    ("parse", Unanswered(), "name"), ("parse", Answered(503), "name"),
    ("_get", Unanswered(), "preview"), ("_get", ValueError("not json"), "preview"),
])
def test_a_call_that_fails_before_the_import_leaves_the_file_out(run, monkeypatch, name, exc, step):  # noqa: F811
    d, sonarr, _, staging, _ = run
    monkeypatch.setattr(sonarr, name, _failing(exc))
    assert d.step() == "splitting"
    _left_out(d, staging, step, f"failed with {type(exc).__name__}")
    assert _imports(sonarr) == []


def test_a_disk_that_fails_leaves_the_file_out(run, monkeypatch):  # noqa: F811
    d, sonarr, _, staging, _ = run
    monkeypatch.setattr("reefarr.split.flow.cutting.cut", _failing(OSError(28, "No space left")))
    d.step()
    _left_out(d, staging, "cut", "failed with OSError")


@pytest.mark.parametrize("exc", [Unanswered(), Answered(401), Answered(503)])
def test_sonarr_away_at_the_check_costs_no_approval(run, monkeypatch, exc):  # noqa: F811
    """Ending the file would go through every approval there is while Sonarr restarts."""
    d, sonarr, _, staging, _ = run
    monkeypatch.setattr(sonarr, "episode_file", _failing(exc))
    for _ in range(3):
        with pytest.raises(type(exc)):
            d.step()
    got = state.read(d.cfg.split_file)
    assert list(got["series"][295]["approved_files"]) == [116547, 116548]
    assert got["flight"] is None and got["stopped"] == [] and _history(d) == []


def test_a_file_that_couldnt_be_read_is_split_once_sonarr_answers(run, monkeypatch):  # noqa: F811
    d, sonarr, *_ = run
    real = sonarr.episode_file
    monkeypatch.setattr(sonarr, "episode_file", _failing(Unanswered()))
    with pytest.raises(Unanswered):
        d.step()
    monkeypatch.setattr(sonarr, "episode_file", real)
    d.step()
    assert [(h["file_id"], h["result"]) for h in _history(d)] == [(116547, "split")]
