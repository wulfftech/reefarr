"""The reefarr-split container's turn: find, measure, propose, and record what the page approves.

Switched off it writes "off" and clears what the page asked. Switched on it asks Sonarr which files
are on more than one episode, measures one file a turn, proposes every series from what it has
measured, and records an approval only for the proposal the page showed: by its digest, and file by
file, so a file whose cuts move after the approval is not cut on it. Sonarr is faked; ffmpeg is the
measurement tests' fake; the library is a folder of real (empty) files under tmp.
"""

from __future__ import annotations

import datetime as dt
import os

import pytest

import reefarr.config as config_mod
from reefarr import health
from reefarr.split import daemon, measure, pictures, state
from test_split_measure import FakeRun

NOW = dt.datetime(2026, 11, 6, 11, 0, tzinfo=dt.timezone.utc)


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


class FakeSonarr:
    def __init__(self, root, series=None):
        self.root = root
        self.series = series if series is not None else {
            # TVDB's eleven minutes, and a single-story file of the same
            295: {"title": "Hey Arnold!", "tvdbId": 76271, "runtime": 11,
                  "files": [(116547, "05x18-19.mkv", "23:38", [(27662, 5, 18), (27663, 5, 19)]),
                            (116548, "05x20-21.mkv", "23:38", [(27664, 5, 20), (27665, 5, 21)]),
                            (116549, "05x22.mkv", "11:49", [(27666, 5, 22)])]},
            300: {"title": "The Loud House", "tvdbId": 283730, "runtime": 11,
                  "files": [(195800, "01x15-18.mkv", "22:30",
                             [(1, 1, 15), (2, 1, 16), (3, 1, 17), (4, 1, 18)]),
                            (195801, "01x01-02.mkv", "22:30", [(5, 1, 1), (6, 1, 2)]),
                            (195802, "01x03-04.mkv", "22:30", [(7, 1, 3), (8, 1, 4)])]}}

    def root_folders(self):
        return [{"path": str(self.root)}]

    def all_series(self):
        return [{"id": sid, "title": s["title"], "tvdbId": s["tvdbId"], "runtime": s["runtime"]}
                for sid, s in self.series.items()]

    def episode_rows(self, sid):
        return [{"id": eid, "seasonNumber": season, "episodeNumber": number, "episodeFileId": fid,
                 "title": f"Episode {number}", "monitored": True}
                for fid, _, _, eps in self.series[sid]["files"] for eid, season, number in eps]

    def episode_files(self, sid):
        return [{"id": fid, "path": str(self.root / self.series[sid]["title"] / name),
                 "size": 253835508, "mediaInfo": {"runTime": run}}
                for fid, name, run, _ in self.series[sid]["files"]]


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A config.yml with the splitter switched on, a library of real files, and a Daemon."""
    root = tmp_path / "tv"
    sonarr = FakeSonarr(root)
    for s in sonarr.series.values():
        (root / s["title"]).mkdir(parents=True)
        for _, name, _, _ in s["files"]:
            (root / s["title"] / name).write_bytes(b"x")
    raw = {"sonarr": {"url": "http://sonarr:8989"}, "series": [],
           "split_file": str(tmp_path / "config" / ".split.json"),
           "split": {"enabled": True}}
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    clock = Clock()
    slept = []
    d = daemon.Daemon(path, config_mod.Config.load(path), clock=clock, sleep=slept.append,
                      sonarr_for=lambda c: sonarr, run=FakeRun())
    return d, raw, sonarr, clock, slept, tmp_path


def _until_idle(d, limit=20):
    said = []
    for _ in range(limit):
        said.append(d.step())
        if said[-1] == "idle":
            return said
    raise AssertionError(said)


# ── off ──────────────────────────────────────────────────────────────────────


def test_off_writes_its_heartbeat_and_clears_what_was_asked(box):
    d, raw, _, _, slept, tmp_path = box
    raw["split"]["enabled"] = False
    asks = state.asks_path(d.cfg.split_file)
    state.ask(asks, "approve", "295:" + "a" * 64, NOW)
    assert d.step() == "off"
    got = state.read(d.cfg.split_file)
    assert got["state"] == "off" and got["updated"] is not None
    assert not any(state.pending_asks(asks).values()), "an approval pressed while off isn't saved up"
    assert slept == [daemon.RELOAD]


# ── finding, measuring, proposing ────────────────────────────────────────────


def test_it_measures_a_file_a_turn_then_proposes_and_waits(box):
    d, _, _, _, slept, _ = box
    said = _until_idle(d)
    # four files measured, one a turn: The Loud House's four-episode half-hour is a mapping
    # problem, and the single-episode file isn't a candidate. Then a turn of pictures (the fake
    # ffmpeg makes none, and they aren't tried again), then nothing to do
    assert said == ["measuring"] * 4 + ["pictures", "idle"]
    got = state.read(d.cfg.split_file)
    arnold, loud = got["series"][295], got["series"][300]
    assert arnold["state"] == "to approve" and len(arnold["digest"]) == 64
    assert [f["proposed"] for f in arnold["files"]] == [True, True]
    assert arnold["files"][0]["cuts"][0]["start"] == 710.009
    short = next(f for f in loud["files"] if f["file_id"] == 195800)
    assert (short["fit"], short["proposed"], short["reason"]) == (
        "short", False, "too short for 4 episodes: 5:38 an episode")
    assert 195800 not in measure.read_cache(d.cache_path), "a mapping problem is never measured"
    assert slept == [daemon.RELOAD]


def test_a_file_outside_sonarrs_root_folders_isnt_read(box):
    d, _, sonarr, _, _, tmp_path = box
    outside = tmp_path / "elsewhere.mkv"
    outside.write_bytes(b"x")
    sonarr.series[295]["files"][0] = (116547, "../../elsewhere.mkv", "23:38",
                                      [(27662, 5, 18), (27663, 5, 19)])
    _until_idle(d)
    f = state.read(d.cfg.split_file)["series"][295]["files"][0]
    assert f["reason"] == "not a file this container can read inside Sonarr's root folders"


def test_a_series_with_nothing_left_on_two_episodes_is_done(box):
    d, _, sonarr, clock, _, _ = box
    _until_idle(d)
    del sonarr.series[295]
    clock.now += daemon.FIND_EVERY
    d.step()
    got = state.read(d.cfg.split_file)["series"][295]
    assert (got["state"], got["files"], got["digest"]) == ("done", [], None)


def test_sonarr_is_asked_again_only_every_six_hours_or_when_asked(box):
    d, _, sonarr, clock, _, _ = box
    calls = []
    real = sonarr.all_series
    sonarr.all_series = lambda: calls.append(1) or real()
    _until_idle(d)
    assert len(calls) == 1
    clock.now += daemon.FIND_EVERY - dt.timedelta(seconds=1)
    d.step()
    assert len(calls) == 1
    state.ask(state.asks_path(d.cfg.split_file), "propose", "295", NOW)
    d.step()
    assert len(calls) == 2


# ── approving ────────────────────────────────────────────────────────────────


def _approve(d, sid, digest=None):
    entry = state.read(d.cfg.split_file)["series"][sid]
    state.ask(state.asks_path(d.cfg.split_file), "approve", f"{sid}:{digest or entry['digest']}", NOW)
    d.step()
    return state.read(d.cfg.split_file)["series"][sid]


def test_an_approval_of_the_proposal_shown_is_recorded_file_by_file(box):
    d, *_ = box
    _until_idle(d)
    got = _approve(d, 295)
    assert got["state"] == "approved" and got["approved"] == got["digest"]
    assert sorted(got["approved_files"]) == [116547, 116548]
    assert state.read(d.cfg.split_file)["log"][0]["line"] == "Hey Arnold!: approved, 2 files to split"


def test_an_approval_of_a_proposal_that_has_changed_approves_nothing(box):
    d, *_ = box
    _until_idle(d)
    got = _approve(d, 295, "b" * 64)
    assert got["state"] == "to approve" and got["approved_files"] == {}
    assert "has changed since" in state.read(d.cfg.split_file)["log"][0]["line"]


def test_a_file_left_out_isnt_approved(box):
    d, raw, *_ = box
    raw["split"]["series"] = {76271: {"leave_out": [116548]}}
    _until_idle(d)
    assert sorted(_approve(d, 295)["approved_files"]) == [116547]


def test_a_file_whose_cuts_move_after_the_approval_drops_out_of_it(box):
    d, raw, *_ = box
    _until_idle(d)
    _approve(d, 295)
    raw["split"]["series"] = {76271: {"rule": "fixed", "at": 700}}
    d.step()
    got = state.read(d.cfg.split_file)["series"][295]
    assert got["approved_files"] == {} and got["state"] != "approved"
    assert "changed since the approval" in state.read(d.cfg.split_file)["log"][0]["line"]


def test_an_approval_is_withdrawn(box):
    d, *_ = box
    _until_idle(d)
    _approve(d, 295)
    state.ask(state.asks_path(d.cfg.split_file), "withdraw", "295", NOW)
    d.step()
    got = state.read(d.cfg.split_file)["series"][295]
    assert (got["approved_files"], got["state"]) == ({}, "to approve")


# ── pictures ─────────────────────────────────────────────────────────────────


def test_pictures_are_made_for_proposed_files_once(box, monkeypatch):
    d, *_ = box
    made = []
    monkeypatch.setattr(pictures, "make",
                        lambda src, fid, cut, folder, run: made.append(fid) or ["before", "after"])
    _until_idle(d)
    assert sorted(made) == [116547, 116548, 195801, 195802]
    f = state.read(d.cfg.split_file)["series"][295]["files"][0]
    assert f["cuts"][0]["pictures"] == ["before", "after"]
    d.step()
    assert len(made) == 4, "made once"


def test_pictures_ffmpeg_cant_make_are_not_tried_every_turn(box, monkeypatch):
    d, *_ = box
    tries = []
    monkeypatch.setattr(pictures, "make", lambda *a: tries.append(1) or [])
    _until_idle(d)
    n = len(tries)
    d.step()
    d.step()
    assert len(tries) == n


# ── a path Sonarr gives ──────────────────────────────────────────────────────


def test_a_library_file_is_inside_a_root_folder_and_a_file(tmp_path):
    root = tmp_path / "tv"
    (root / "Show").mkdir(parents=True)
    good = root / "Show" / "a.mkv"
    good.write_bytes(b"x")
    (tmp_path / "secret").write_bytes(b"x")
    roots = [str(root)]
    assert daemon.library_file(str(good), roots) == os.path.realpath(good)
    assert daemon.library_file(str(root / "Show" / ".." / "Show" / "a.mkv"), roots) is None
    assert daemon.library_file(str(root / ".." / "secret"), roots) is None
    assert daemon.library_file("Show/a.mkv", roots) is None
    assert daemon.library_file(str(root / "Show"), roots) is None
    assert daemon.library_file(str(good), []) is None
    assert daemon.library_file(None, roots) is None
    assert daemon.library_file(str(good) + "\x00", roots) is None


@pytest.mark.skipif(not hasattr(os, "symlink") or os.name == "nt", reason="symlinks")
def test_a_link_out_of_the_root_folder_is_outside_it(tmp_path):
    root = tmp_path / "tv"
    root.mkdir()
    (tmp_path / "secret").write_bytes(b"x")
    os.symlink(tmp_path / "secret", root / "a.mkv")
    assert daemon.library_file(str(root / "a.mkv"), [str(root)]) is None


# ── the health check ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("ago, healthy", [(None, False), (60, True), (16 * 60, False)])
def test_the_splitter_is_healthy_while_it_writes_its_file(tmp_path, monkeypatch, ago, healthy):
    path = tmp_path / ".split.json"
    if ago is not None:
        state.Store(path, clock=lambda: NOW - dt.timedelta(seconds=ago)).state("off")
    monkeypatch.setattr(health, "_SPLIT_FILE", path)
    got, said = health.split(tmp_path / "no-config.yml", now=NOW)
    assert got is healthy
    assert said == ("the splitter is writing its file" if healthy else
                    "the splitter hasn't written its file" if ago is None else
                    "the splitter hasn't written its file for over 15 minutes")


def test_the_health_command_knows_split(capsys, monkeypatch):
    monkeypatch.setattr(health, "split", lambda: (True, "the splitter is writing its file"))
    assert health.main(["split"]) == 0
    assert capsys.readouterr().out.strip() == "the splitter is writing its file"


def test_a_series_part_measured_says_so_and_one_not_begun_says_that(box):
    d, *_ = box
    assert d.step() == "measuring"
    got = state.read(d.cfg.split_file)["series"]
    assert (got[295]["state"], got[300]["state"]) == ("measuring", "not measured")
    assert state.read(d.cfg.split_file)["state"] == "measuring"


def test_a_series_with_a_stopped_file_needs_attention(box):
    d, *_ = box
    _until_idle(d)
    d.store.stop(295, 116547, "5x18-19", "import", "Sonarr said no", ["5x19"], None, None, None)
    d.step()
    assert state.read(d.cfg.split_file)["series"][295]["state"] == "needs attention"
