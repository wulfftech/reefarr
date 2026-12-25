"""Carrying out an approved file through Sonarr, putting one back, and carrying on.

Sonarr is faked the way the trial on Hey Arnold! 5x18-19 (2026-11-06) showed it behaves: every
piece's preview carries the one expected rejection ("Episode file on disk contains more episodes
than this file contains"), one ManualImport command recycles the original and puts each piece on
its own episode, and the original's record is gone after. A failure before the import changes
nothing in Sonarr and the series carries on; one at or after it stops the file, and the series
waits for Put it back or Carry on. The cut itself is faked here (test_split_cut cuts real files).
"""

from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path

import pytest

import reefarr.config as config_mod
from reefarr.split import cut as cutting
from reefarr.split import daemon, flow, state
from test_split_daemon import Clock, FakeSonarr
from test_split_measure import FakeRun

NOW = dt.datetime(2026, 11, 6, 11, 0, tzinfo=dt.timezone.utc)
# the trial file's quality, as Sonarr gave it
SDTV = {"quality": {"id": 1, "name": "SDTV", "source": "television", "resolution": 480},
        "revision": {"version": 1, "real": 0, "isRepack": False}}


class FlowSonarr(FakeSonarr):
    """FakeSonarr's library, and the endpoints the flow uses, behaving as the trial showed."""

    def __init__(self, root, staging):
        super().__init__(root)
        self.staging = staging
        self.posted = []
        self.moved = {}            # episode id -> new file id, once imported
        self.next_id = 197561
        self.scene = None
        self.size_now = 253835508
        self.rejections = {}       # piece name -> extra rejection
        self.status = ["completed"]
        self.result = "successful"
        self.lose = set()          # episode ids the import leaves without a file
        self.running = []          # what Sonarr lists as its commands
        self.unlinked = set()      # the original's episodes, once Sonarr has recycled it

    def episode_rows(self, sid):
        rows = super().episode_rows(sid)
        for r in rows:
            if r["id"] in self.moved:
                r["episodeFileId"] = self.moved[r["id"]]
            elif r["id"] in self.unlinked:
                r["episodeFileId"] = 0
        return rows

    def episode_file(self, fid):
        for sid, s in self.series.items():
            for file_id, name, run, eps in s["files"]:
                if file_id == fid and not any(e[0] in self.moved for e in eps):
                    return {"id": fid, "path": str(self.root / s["title"] / name),
                            "size": self.size_now, "sceneName": self.scene,
                            "quality": SDTV, "languages": [{"id": 1, "name": "English"}],
                            "releaseGroup": None,
                            "customFormatScore": 0, "mediaInfo": {"runTime": run}}
        return {"id": fid, "mediaInfo": {"runTime": "11:49"}, "customFormatScore": 0}

    def parse(self, name):
        m = re.search(r"S(\d+)E(\d+)", name)
        season, number = int(m.group(1)), int(m.group(2))
        for sid, s in self.series.items():
            for _, _, _, eps in s["files"]:
                for eid, se, nu in eps:
                    if (se, nu) == (season, number):
                        return {"series": {"id": sid}, "episodes": [{"id": eid}]}
        return {}

    def _get(self, path, **params):
        if path == "manualimport":
            local = self.staging / params["folder"].removeprefix("/downloads/reefarr/")
            return [{"path": f"{params['folder']}/{p.name}",
                     "rejections": [{"reason": flow.EXPECTED}]
                     + ([{"reason": self.rejections[p.name]}] if p.name in self.rejections else [])}
                    for p in sorted(local.iterdir()) if p.suffix == ".mkv"]
        if path == "config/mediamanagement":
            return {"recycleBin": "/tv/.recyclebin", "recycleBinCleanupDays": 7}
        raise AssertionError(path)

    def _post(self, path, payload):
        assert path == "command"
        self.posted.append(payload)
        return {"id": len(self.posted)}

    def command(self, command_id):
        status = self.status.pop(0) if len(self.status) > 1 else self.status[0]
        if status == "completed":
            files = self.posted[command_id - 1]["files"]
            for item in files:
                ids = item["episodeIds"]
                if len(ids) > 1:          # put back: the whole file on its episodes again
                    for eid in ids:
                        self.moved.pop(eid, None)
                        self.unlinked.discard(eid)
                    continue
                # the first piece in recycles the original, off every episode it was on
                self.unlinked |= {eid for _, _, _, eps in self.series[item["seriesId"]]["files"]
                                  if any(e[0] == ids[0] for e in eps) for eid, _, _ in eps}
                if ids[0] not in self.lose:
                    self.moved[ids[0]] = self.next_id
                    self.next_id += 1
        return {"status": status, "result": self.result, "message": "Manually imported 2 files"}

    def commands(self):
        return self.running

    def wait_for_command(self, command_id, timeout, poll=2.0, **kw):
        return self.command(command_id)


@pytest.fixture
def run(tmp_path, monkeypatch):
    """A Daemon with the flow wired in, Hey Arnold!'s two files measured, proposed and approved."""
    root, staging = tmp_path / "tv", tmp_path / "staging"
    sonarr = FlowSonarr(root, staging)
    for s in sonarr.series.values():
        (root / s["title"]).mkdir(parents=True)
        for _, name, _, _ in s["files"]:
            (root / s["title"] / name).write_bytes(b"x" * 10)
    sonarr.size_now = 10
    for s in sonarr.series.values():
        pass
    raw = {"sonarr": {"url": "http://sonarr:8989"}, "series": [], "staging_dir": str(staging),
           "split_file": str(tmp_path / "config" / ".split.json"), "split": {"enabled": True}}
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("stubbed", encoding="utf-8")

    def fake_cut(src, proposal, measurement, out, run=None):
        out.mkdir(parents=True, exist_ok=True)
        pieces = []
        for n, (start, end) in enumerate(proposal.pieces):
            p = out / f"piece{n + 1}.mkv"
            p.write_bytes(b"p")
            pieces.append(cutting.Piece(p, start, end, end - start, measurement["streams"]))
        return pieces

    monkeypatch.setattr(flow.cutting, "cut", fake_cut)
    monkeypatch.setattr(sonarr, "episode_files", lambda sid: [
        {**f, "size": 10} for f in FakeSonarr.episode_files(sonarr, sid)])
    clock = Clock()
    slept = []
    d = daemon.Daemon(path, config_mod.Config.load(path), clock=clock, sleep=slept.append,
                      sonarr_for=lambda c: sonarr, run=FakeRun())
    for _ in range(10):
        if d.step() == "idle":
            break
    entry = state.read(d.cfg.split_file)["series"][295]
    state.ask(state.asks_path(d.cfg.split_file), "approve", f"295:{entry['digest']}", NOW)
    d.flow = flow.Flow(clock=clock, sleep=slept.append)
    return d, sonarr, raw, staging, slept


def _history(d):
    return state.read_history(state.history_path(d.cfg.split_file))


def _imports(sonarr):
    return [p for p in sonarr.posted if p["name"] == "ManualImport"]


# ── a file split ─────────────────────────────────────────────────────────────


def test_an_approved_file_is_split_through_one_manual_import(run):
    d, sonarr, _, staging, _ = run
    assert d.step() == "splitting"
    (imported,) = _imports(sonarr)
    assert imported["importMode"] == "move"
    assert [f["episodeIds"] for f in imported["files"]] == [[27662], [27663]]
    assert {f["releaseType"] for f in imported["files"]} == {"singleEpisode"}
    assert imported["files"][0]["quality"] == SDTV
    assert imported["files"][0]["path"] == (
        "/downloads/reefarr/.split/116547/pieces/Hey Arnold! - S05E18 - Episode 18.mkv")
    (h,) = _history(d)
    assert (h["result"], h["file_id"], [p["ident"] for p in h["pieces"]]) == (
        "split", 116547, ["5x18", "5x19"])
    entry = state.read(d.cfg.split_file)["series"][295]
    assert list(entry["approved_files"]) == [116548], "done, and out of the approval"
    assert not (staging / ".split" / "116547").exists(), "staging cleared, held copy and all"
    assert state.read(d.cfg.split_file)["flight"] is None


def test_the_next_turn_takes_the_next_approved_file_and_then_none(run):
    d, sonarr, *_ = run
    d.step()
    d.step()
    assert [h["file_id"] for h in _history(d)] == [116548, 116547]
    assert len(_imports(sonarr)) == 2
    assert d.step() in ("idle", "pictures")


def test_a_scene_name_is_kept_with_the_episode_range_replaced(run):
    d, sonarr, *_ = run
    sonarr.scene = "Hey.Arnold.S05E18E19.SDTV.x264-GRP"
    d.step()
    assert [Path(f["path"]).name for f in _imports(sonarr)[0]["files"]] == [
        "Hey.Arnold.S05E18.SDTV.x264-GRP.mkv", "Hey.Arnold.S05E19.SDTV.x264-GRP.mkv"]


@pytest.mark.parametrize("scene, name", [
    ("The.Loud.House.S03E03-04-Selfie.Improvement.1080p.x265-CAIRN",
     "The.Loud.House.S03E03-Selfie.Improvement.1080p.x265-CAIRN"),
    ("Show.S01E05-1080p", "Show - S03E03 - A Title"),
    ("a/b\\c:S03E03E04", "abcS03E03"),
    (None, "Show - S03E03 - A Title"),
])
def test_a_piece_name_has_one_episode_and_nothing_a_path_could_take(scene, name):
    assert flow.piece_name(scene, "Show", 3, 3, "A Title") == name


def test_the_import_is_followed_and_the_heartbeat_written_while_it_runs(run):
    d, sonarr, _, _, slept = run
    sonarr.status = ["started", "started", "completed"]
    d.step()
    assert slept.count(flow.POLL) == 2
    assert _history(d)[0]["result"] == "split"


# ── before the import: nothing in Sonarr changes, and the series goes on ─────


@pytest.mark.parametrize("break_it, step, why", [
    (lambda s: setattr(s, "size_now", 11), "check", "Sonarr's file has changed since it was measured"),
    (lambda s: s.rejections.update({"Hey Arnold! - S05E18 - Episode 18.mkv": "Not enough free space"}),
     "preview", "Sonarr turns 5x18 down: Not enough free space"),
    (lambda s: setattr(s, "parse", lambda name: {"series": {"id": 295}, "episodes": [{"id": 1}]}),
     "name", "Sonarr doesn't read Hey Arnold! - S05E18 - Episode 18.mkv as 5x18"),
])
def test_a_failure_before_the_import_leaves_sonarr_alone_and_the_series_goes_on(run, break_it, step, why):
    d, sonarr, _, staging, _ = run
    break_it(sonarr)
    d.step()
    assert _imports(sonarr) == []
    (h,) = _history(d)
    assert (h["result"], h["why"]) == ("stopped", f"at the {step}: {why}; nothing in Sonarr changed")
    got = state.read(d.cfg.split_file)
    assert got["stopped"] == [] and got["series"][295]["state"] != "needs attention"
    assert 116547 not in got["series"][295]["approved_files"]
    assert not (staging / ".split" / "116547").exists()


def test_a_cut_that_fails_is_a_failure_before_the_import(run, monkeypatch):
    d, sonarr, *_ = run

    def broken(*a, **k):
        raise cutting.CutError("no seek lands on the keyframe at 710.01 s")

    monkeypatch.setattr(flow.cutting, "cut", broken)
    d.step()
    assert _imports(sonarr) == [] and _history(d)[0]["why"].startswith(
        "at the cut: no seek lands on the keyframe")


# ── at the import or after: the file stops, and the series waits ─────────────


def test_an_import_sonarr_fails_stops_the_file_with_its_held_copy(run):
    d, sonarr, _, staging, _ = run
    sonarr.result = "failed"
    sonarr.status = ["failed"]
    d.step()
    got = state.read(d.cfg.split_file)
    (row,) = got["stopped"]
    assert (row["file_id"], row["step"]) == (116547, "import")
    assert row["held"].endswith("original.mkv") and Path(row["held"]).exists()
    assert row["episode_ids"] == [27662, 27663]
    assert row["recycled"] == "/tv/.recyclebin" and row["empties"]
    d.step()
    assert state.read(d.cfg.split_file)["series"][295]["state"] == "needs attention"
    assert len(_imports(sonarr)) == 1, "nothing more of the series starts while it waits"


def test_an_episode_left_without_a_file_stops_the_file_and_says_which(run):
    d, sonarr, *_ = run
    sonarr.lose = {27663}
    d.step()
    (row,) = state.read(d.cfg.split_file)["stopped"]
    assert (row["step"], row["why"]) == ("confirm", "5x19 has no file after the import")


# ── put back, carry on ───────────────────────────────────────────────────────


def test_a_stopped_file_is_put_back_on_all_its_episodes(run):
    d, sonarr, _, staging, _ = run
    sonarr.lose = {27663}
    d.step()
    state.ask(state.asks_path(d.cfg.split_file), "put_back", "116547", NOW)
    d.step()
    # the one import for every episode of the file; the series then goes on to its next file
    back = next(p for p in _imports(sonarr) if len(p["files"][0]["episodeIds"]) > 1)["files"]
    assert [f["episodeIds"] for f in back] == [[27662, 27663]]
    assert back[0]["quality"] == SDTV, "the original's, kept beside the copy"
    assert back[0]["languages"] == [{"id": 1, "name": "English"}]
    assert back[0]["path"] == "/downloads/reefarr/.split/116547/hold/original.mkv"
    # a file stopped at the import has no row until it is put back
    assert [h["result"] for h in _history(d) if h["file_id"] == 116547] == ["put back"]
    got = state.read(d.cfg.split_file)
    assert got["stopped"] == [] and 116547 not in got["series"][295]["approved_files"], \
        "put back is out of the approval: it isn't split again on it"
    assert not (staging / ".split" / "116547").exists()


def test_a_file_with_no_held_copy_cant_be_put_back(run):
    d, sonarr, raw, _, _ = run
    raw["split"]["hold_original"] = False
    sonarr.lose = {27663}
    d.step()
    state.ask(state.asks_path(d.cfg.split_file), "put_back", "116547", NOW)
    d.step()
    assert len(_imports(sonarr)) == 1
    assert "can't be put back" in " ".join(line["line"] for line in state.read(d.cfg.split_file)["log"])


def test_carrying_on_waits_for_every_episode_to_have_a_file(run):
    d, sonarr, *_ = run
    sonarr.lose = {27663}
    d.step()
    asks = state.asks_path(d.cfg.split_file)
    state.ask(asks, "carry_on", "116547", NOW)
    d.step()
    assert state.read(d.cfg.split_file)["stopped"], "5x19 still has no file"
    sonarr.moved[27663] = 199999
    state.ask(asks, "carry_on", "116547", NOW)
    d.step()
    got = state.read(d.cfg.split_file)
    assert got["stopped"] == [] and 116547 not in got["series"][295]["approved_files"]


def test_a_file_whose_cuts_moved_since_its_approval_isnt_cut(run):
    """The daemon takes such a file out of the approval first; the flow checks again itself."""
    d, sonarr, *_ = run
    d.step()     # takes the approval in, and splits 116547
    store = d.store
    entry = store.data["series"][295]
    store.series(295, {**entry, "approved_files": {116548: "c" * 64}})
    d.flow.split(d, sonarr, 295, next(f for f in entry["files"] if f["file_id"] == 116548))
    assert len(_imports(sonarr)) == 1
    assert _history(d)[0]["why"] == ("at the check: its cuts moved since it was approved; "
                                     "nothing in Sonarr changed")


def test_an_import_sonarr_calls_completed_but_not_successful_stops_the_file(run):
    d, sonarr, *_ = run
    sonarr.result = "unsuccessful"
    d.step()
    (row,) = state.read(d.cfg.split_file)["stopped"]
    assert (row["step"], row["why"]) == ("import", "Sonarr's import completed: Manually imported 2 files")


@pytest.mark.parametrize("record", [None, "{", '{"quality": "SDTV"}'])
def test_a_held_copy_without_the_originals_record_isnt_imported_blind(run, record):
    """Sonarr has no record of the original by then: without its quality, nothing is imported."""
    d, sonarr, _, staging, _ = run
    sonarr.lose = {27663}
    d.step()
    kept = staging / ".split" / "116547" / "hold" / flow.ORIGINAL
    if record is None:
        kept.unlink()
    else:
        kept.write_text(record, encoding="utf-8")
    state.ask(state.asks_path(d.cfg.split_file), "put_back", "116547", NOW)
    d.step()
    assert not any(len(p["files"][0]["episodeIds"]) > 1 for p in _imports(sonarr))
    assert state.read(d.cfg.split_file)["stopped"], "still waiting, with its held copy"
