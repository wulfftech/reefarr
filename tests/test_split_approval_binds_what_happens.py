"""An approval holds for what the page showed: which episode each piece goes to, and which files go.

The cuts alone don't say either. TVDB swapping two episodes' numbers swaps the pieces' order with
no cut moving, and an episode with no file when a held file was approved can get one before the
split, which would then be recycled without anyone having been shown it.
"""

from __future__ import annotations

from reefarr.split import daemon, state
from test_split_daemon import NOW, _approve, _until_idle, box  # noqa: F401
from test_split_held import OTHER, _entry, _hold


def _find_again(d):
    state.ask(state.asks_path(d.cfg.split_file), "propose", "295", NOW)
    d.step()
    return state.read(d.cfg.split_file)["series"][295]


def test_two_episodes_swapping_numbers_ends_the_approval_of_their_file(box):  # noqa: F811
    d, _, sonarr, *_ = box
    _until_idle(d)
    assert sorted(_approve(d, 295)["approved_files"]) == [116547, 116548]
    files = sonarr.series[295]["files"]
    files[0] = (*files[0][:3], [(27662, 5, 19), (27663, 5, 18)])
    got = _find_again(d)
    assert sorted(got["approved_files"]) == [116548]
    assert [e["id"] for e in got["files"][0]["episodes"]] == [27663, 27662]


def _approved_held(d, sonarr, other_file):
    _hold(d, sonarr, other_file=other_file)
    _until_idle(d)
    f = _entry(d)
    assert f["proposed"]
    state.ask(state.asks_path(d.cfg.split_file), "approve_files", f"295:116549:{f['digest']}", NOW)
    d.step()
    assert list(state.read(d.cfg.split_file)["series"][295]["approved_files"]) == [116549]


def test_a_file_arriving_on_an_episode_ends_the_approval(box):  # noqa: F811
    d, _, sonarr, *_ = box
    _approved_held(d, sonarr, other_file=0)
    files = sonarr.series[295]["files"]
    files[-1] = (116600, *files[-1][1:])
    got = _find_again(d)
    f = next(f for f in got["files"] if f["file_id"] == 116549)
    assert [(r["id"], r["file_id"]) for r in f["replaces"]] == [(OTHER, 116600)]
    assert f["proposed"] and got["approved_files"] == {}


def test_nothing_changing_keeps_it(box):  # noqa: F811
    d, _, sonarr, *_ = box
    _approved_held(d, sonarr, other_file=116600)
    assert list(_find_again(d)["approved_files"]) == [116549]
    assert d.proposals[295][116549].replaces == [[OTHER, 116600]]
    assert daemon.file_digest(d.proposals[295][116549]) == _entry(d)["digest"]
