"""A piece Sonarr reads at another length than was cut stops its file, with the original kept.

A short or damaged piece used to be recorded as split with a note in the history, and the held
original was deleted with the rest of staging.
"""

from __future__ import annotations

import pytest

from reefarr.split import flow, state
from test_split_flow import _history, run  # noqa: F401


def _read_at(sonarr, monkeypatch, run_time):
    """Sonarr's reading of 5x19's new file, the second one imported."""
    real = sonarr.episode_file
    monkeypatch.setattr(sonarr, "episode_file", lambda fid: (
        {**real(fid), "mediaInfo": {"runTime": run_time}} if fid == 197562 else real(fid)))


@pytest.mark.parametrize("run_time", ["0:41", "23:38"])
def test_a_piece_off_its_length_stops_the_file(run, monkeypatch, run_time):  # noqa: F811
    d, sonarr, _, staging, _ = run
    _read_at(sonarr, monkeypatch, run_time)
    d.step()
    (row,) = state.read(d.cfg.split_file)["stopped"]
    assert row["step"] == "confirm" and "5x19" in row["why"] and "5x18" not in row["why"]
    assert row["without"] == [], "both have a file: it is the file that is wrong"
    assert (staging / ".split" / "116547" / "hold" / "original.mkv").exists() and _history(d) == []


@pytest.mark.parametrize("off, result", [(flow.LENGTH_WITHIN, "split"), (flow.LENGTH_WITHIN + 0.5, None)])
def test_the_length_is_held_to_within_what_a_keyframe_can_move_it(run, monkeypatch, off, result):  # noqa: F811
    d, sonarr, *_ = run
    monkeypatch.setattr(flow, "_seconds", lambda run_time: _cut_lengths[0] + off)
    _cut_lengths = []
    real = flow.Flow._confirm

    def confirm(self, store, s, sid, candidate, pieces, had):
        _cut_lengths.append(pieces[0].length)
        for p in pieces:
            p.length = pieces[0].length
        return real(self, store, s, sid, candidate, pieces, had)

    monkeypatch.setattr(flow.Flow, "_confirm", confirm)
    d.step()
    assert [h["result"] for h in _history(d)] == ([result] if result else [])


def test_a_file_sonarr_gives_no_length_for_is_no_reason_to_stop(run, monkeypatch):  # noqa: F811
    """Sonarr can have its reading of media switched off. The piece's own checks were made."""
    d, sonarr, *_ = run
    _read_at(sonarr, monkeypatch, None)
    d.step()
    assert [h["result"] for h in _history(d)] == ["split"]
