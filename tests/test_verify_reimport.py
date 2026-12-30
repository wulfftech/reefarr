"""Reimport: files verification found on the wrong episode, put on the one each is (reimport.py).

Sonarr is faked as the splitter's trial showed it behaves (test_split_flow): the manual import
preview lists the job's folder, one ManualImport command moves each copy out of staging onto its
episode and recycles the file the episode had, and the original stays where it was unless
something deletes it. The library is a folder of real files that each hold the number of the
episode they really are, as test_verify_daemon has it, but of a size of their own so a wrong file
cannot be taken for the right one by its size. A check is run for real first, so the results the
job reads are the ones the daemon writes.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

import reefarr.config as config_mod
from reefarr.verify import daemon, reimport, state
from reefarr.verify import verdict as v
import test_verify_daemon as td
from test_verify_daemon import NOW, URL, Clock, FakeRun, FakeService, FakeSonarr, _fetch

STAGING = "/downloads/reefarr"
# a quality as Sonarr gives it, to be handed back on the copies
HDTV = {"quality": {"id": 4, "name": "HDTV-720p", "source": "television", "resolution": 720},
        "revision": {"version": 1, "real": 0, "isRepack": False}}


class ReimportSonarr(FakeSonarr):
    """FakeSonarr's series with its own files: which file is on which episode, and what a
    ManualImport and a delete do to that."""

    def __init__(self, root, staging):
        super().__init__(root)
        self.staging = staging
        self.calls = []
        self.posted = []
        self.deleted = []
        self.status = "completed"
        self.result = "successful"
        self.rejections = {}
        self.read_as = {}
        # the episodes the manual import preview reads a staged file as, by name; none, unless set
        self.preview_reads = {}
        self.scene = {}
        self.after_import = None
        self.on = {}
        self.info = {}
        self.next_id = 2000
        # Sonarr's recycle bin setting, or an exception for a Sonarr that doesn't give it
        self.bin = "/tv/.recyclebin"

    def arm(self):
        """Everything of `maps` (file number -> episode number) put on Sonarr's side."""
        self.on = {ep: 900 + f for f, ep in self.maps.items()}
        self.info = {900 + f: {"path": str(self.root / "Seinfeld" / f"S01E0{f}.mkv"),
                               "size": 1 + f + f} for f in self.maps}
        self.sizes = {f: 1 + f + f for f in self.maps}

    def episode_rows(self, sid, images=False):
        rows = super().episode_rows(sid, images)
        for r in rows:
            if r["seasonNumber"] == 1:
                r["episodeFileId"] = self.on.get(r["episodeNumber"]) or 0
        return rows

    def episode_files(self, sid):
        return [{"id": fid, **self.info[fid]} for fid in sorted(set(self.on.values()))]

    def episode_file(self, fid):
        if fid not in self.info:
            return {}
        return {"id": fid, **self.info[fid], "quality": HDTV, "languages": [{"id": 1, "name": "English"}],
                "releaseGroup": "GRP", "sceneName": self.scene.get(fid), "indexerFlags": 0}

    def parse(self, name):
        if name in self.read_as:
            return self.read_as[name]
        # S01E03, S01E03-E04 (a range) and S01E03E05 (two, not next to each other)
        m = re.search(r"S(\d+)E(\d+)(?:-E(\d+)|E(\d+))?", name)
        if not m or int(m.group(1)) != 1:
            return {}
        first = int(m.group(2))
        if m.group(3):
            numbers = list(range(first, int(m.group(3)) + 1))
        else:
            numbers = [first] + ([int(m.group(4))] if m.group(4) else [])
        return {"series": {"id": 77}, "episodes": [{"id": 500 + n} for n in numbers]}

    def delete_episode_file(self, fid):
        self.calls.append("delete")
        self.deleted.append(fid)
        for ep in [e for e, f in self.on.items() if f == fid]:
            del self.on[ep]

    def _local(self, folder):
        return self.staging / folder.removeprefix(STAGING + "/")

    def _get(self, path, **params):
        if path == "config/mediamanagement":
            if isinstance(self.bin, Exception):
                raise self.bin
            return {"recycleBin": self.bin}
        assert path == "manualimport"
        self.calls.append("preview")
        local = self._local(params["folder"])
        return [{"path": f"{params['folder']}/{p.name}",
                 "rejections": [{"reason": "Not an upgrade for existing episode file(s). Existing"}]
                 + ([{"reason": self.rejections[p.name]}] if p.name in self.rejections else []),
                 **({"episodes": [{"id": i} for i in self.preview_reads[p.name]]}
                    if p.name in self.preview_reads else {})}
                for p in sorted(local.iterdir()) if p.suffix == ".mkv"]

    def _post(self, path, payload):
        assert path == "command"
        self.calls.append("import")
        self.posted.append(payload)
        return {"id": len(self.posted)}

    def wait_for_command(self, command_id, timeout, poll=2.0, **kw):
        payload = self.posted[command_id - 1]
        if self.status == "completed" and self.result == "successful":
            # both copies are in staging when the import starts: a swap needs that
            self.at_import = sorted(p.name for item in payload["files"]
                                    for p in [self._local(item["path"])] if p.exists())
            for item in payload["files"]:
                local = self._local(item["path"])
                self.info[self.next_id] = {"path": str(self.root / "Seinfeld" / f"Imported {self.next_id}.mkv"),
                                           "size": local.stat().st_size}
                # one file, on every episode it was imported onto
                for eid in item["episodeIds"]:
                    self.on[eid - 500] = self.next_id
                self.next_id += 1
                # moved into the library, where the next check reads it
                (self.root / "Seinfeld" / f"Imported {self.next_id - 1}.mkv").write_bytes(local.read_bytes())
                local.unlink()
            if self.after_import:
                self.after_import(self)
        return {"status": self.status, "result": self.result, "message": "Manually imported 1 file"}


@pytest.fixture
def rbox(tmp_path, monkeypatch):
    root, staging = tmp_path / "tv", tmp_path / "staging"
    (root / "Seinfeld").mkdir(parents=True)
    staging.mkdir()
    for n in range(1, 9):
        (root / "Seinfeld" / f"S01E0{n}.mkv").write_bytes((str(n) + "\n" * (n + n)).encode())
    raw = {"sonarr": {"url": "http://sonarr:8989"}, "series": [], "staging_dir": str(staging),
           "verify_file": str(tmp_path / "config" / ".verify.json"),
           "verify": {"enabled": True, "stt_url": URL}}
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    box = SimpleNamespace(raw=raw, root=root, staging=staging, clock=Clock(), slept=[],
                          sonarr=ReimportSonarr(root, staging), path=path)
    service = FakeService()

    def make():
        return daemon.Daemon(path, config_mod.Config.load(path), clock=box.clock,
                             sleep=box.slept.append, sonarr_for=lambda c: box.sonarr, run=FakeRun(),
                             stt_run=service.cut, fetch=_fetch, post=service.post)

    box.make = make
    return box


def _checked(box, maps):
    """The check run for real on a library Sonarr has filed as `maps` says."""
    box.sonarr.maps = maps
    box.sonarr.arm()
    box.d = box.make()
    assert state.ask(state.asks_path(box.d.cfg.verify_file), "check", "77:1", NOW)
    for _ in range(80):
        if box.d.step() == "idle":
            return
    raise AssertionError("the check did not finish")


def _reimport(box, *pairs):
    assert state.ask(state.asks_path(box.d.cfg.verify_file), "reimport",
                     state.reimport_key(77, list(pairs)), NOW)
    return box.d.step()


def _log(box):
    return [x["line"] for x in state.read(box.d.cfg.verify_file)["log"]]


def _idents(box):
    got = state.read_results(state.results_path(box.d.cfg.verify_file, 77))
    return sorted(e["ident"] for e in got["seasons"][1]["episodes"])


def _row(box, ident):
    got = state.read_results(state.results_path(box.d.cfg.verify_file, 77))
    return {e["ident"]: e for e in got["seasons"][1]["episodes"]}[ident]


def _left(box):
    return [p for p in (box.staging / ".reimport").rglob("*") if p.is_file()] \
        if (box.staging / ".reimport").exists() else []


# file 3 holds episode 3 and file 4 holds episode 4, and Sonarr has them the other way about
SWAPPED = {1: 1, 2: 2, 3: 4, 4: 3, 5: 5, 6: 6, 7: 7, 8: 8}
# file 3 is on episode 4 and episode 3 has no file
ONE_WAY = {1: 1, 2: 2, 3: 4, 5: 5, 6: 6, 7: 7, 8: 8}


# ── what the results carry for it ────────────────────────────────────────────


def test_a_check_keeps_each_files_size_and_the_seasons_episodes_with_a_file_or_without(rbox):
    _checked(rbox, ONE_WAY)
    row = _row(rbox, "1x04")
    assert (row["verdict"], row["other_id"], row["size"]) == (v.LOOKS_LIKE, 503, 1 + 3 + 3)
    season = state.read_results(state.results_path(rbox.d.cfg.verify_file, 77))["seasons"][1]
    assert [r["episode_id"] for r in season["roster"]] == list(range(501, 509)), "1x03 has no file"


# ── a file moved, a pair swapped ─────────────────────────────────────────────


def test_a_file_goes_onto_the_episode_it_is_and_its_original_is_released(rbox):
    _checked(rbox, ONE_WAY)
    assert _reimport(rbox, (903, 503)) == "reimporting"
    (posted,) = rbox.sonarr.posted
    assert posted["name"] == "ManualImport" and posted["importMode"] == "move"
    (item,) = posted["files"]
    assert item["episodeIds"] == [503] and item["seriesId"] == 77
    assert (item["quality"], item["releaseGroup"], item["releaseType"]) == (HDTV, "GRP", "singleEpisode")
    assert re.fullmatch(rf"{STAGING}/\.reimport/77-\d+/Seinfeld - S01E03 - The 3\.mkv", item["path"])
    # imported before the original is let go; and the original goes because it is on no target
    assert rbox.sonarr.calls == ["preview", "import", "delete"] and rbox.sonarr.deleted == [903]
    assert rbox.sonarr.on[3] >= 2000 and 4 not in rbox.sonarr.on
    assert _left(rbox) == [] and not any((rbox.staging / ".reimport").glob("*"))
    assert _idents(rbox) == ["1x01", "1x02", "1x05", "1x06", "1x07", "1x08"], \
        "nothing is left of the file that moved, nor of what was found on the episode it went to"
    got = state.read(rbox.d.cfg.verify_file)
    assert got["reimport"] is None
    assert sum(got["series"][77]["counts"].values()) == 6, "the counts are of the rows there are"
    assert [(q["series_id"], q["season"]) for q in got["queue"]] == [(77, 1)]
    assert _log(rbox)[0] == "Seinfeld: reimported 1x04 as 1x03"


def test_the_episode_a_file_was_reimported_onto_is_judged_like_any_other(rbox):
    _checked(rbox, ONE_WAY)
    _reimport(rbox, (903, 503))
    td._until_idle(rbox.d)
    row = _row(rbox, "1x03")
    assert row["verdict"] == "matches" and row["file_id"] == rbox.sonarr.on[3]
    assert state.read(rbox.d.cfg.verify_file)["queue"] == []


def test_a_swap_is_one_job_with_both_copies_held_before_either_is_imported_and_deletes_nothing(rbox):
    _checked(rbox, SWAPPED)
    _reimport(rbox, (903, 503), (904, 504))
    (posted,) = rbox.sonarr.posted
    assert {f["episodeIds"][0] for f in posted["files"]} == {503, 504}
    assert len(rbox.sonarr.at_import) == 2
    assert rbox.sonarr.deleted == [], "each original was recycled by the copy that replaced it"
    assert rbox.sonarr.info[rbox.sonarr.on[3]]["size"] == 1 + 3 + 3, "episode 3 has file 3's bytes"
    assert rbox.sonarr.info[rbox.sonarr.on[4]]["size"] == 1 + 4 + 4
    assert not {"1x03", "1x04"} & set(_idents(rbox))
    assert _left(rbox) == []


def test_a_scene_names_episode_tag_is_the_targets_so_its_custom_formats_score_the_same(rbox):
    _checked(rbox, ONE_WAY)
    rbox.sonarr.scene[903] = "Seinfeld.S01E04.720p.HDTV.x264-GRP"
    _reimport(rbox, (903, 503))
    (item,) = rbox.sonarr.posted[0]["files"]
    assert item["path"].endswith("/Seinfeld.S01E03.720p.HDTV.x264-GRP.mkv")


def test_the_original_is_deleted_only_while_its_file_id_is_still_the_one_on_the_episode(rbox):
    _checked(rbox, ONE_WAY)
    # something put another file on episode 4 while the import ran
    rbox.sonarr.after_import = lambda s: s.on.__setitem__(4, 4242)
    _reimport(rbox, (903, 503))
    assert rbox.sonarr.deleted == [] and rbox.sonarr.on[4] == 4242


def test_the_original_of_a_file_that_is_a_target_of_the_job_is_never_deleted(rbox):
    # three files in a ring: 3 is on 4, 4 is on 5, 5 is on 3. Every source is also a target
    _checked(rbox, {1: 1, 2: 2, 3: 4, 4: 5, 5: 3, 6: 6, 7: 7, 8: 8})
    _reimport(rbox, (903, 503), (904, 504), (905, 505))
    assert rbox.sonarr.deleted == []
    assert [rbox.sonarr.info[rbox.sonarr.on[n]]["size"] for n in (3, 4, 5)] == [7, 9, 11]


# ── a job that changes nothing ───────────────────────────────────────────────


def _skipped(box, step):
    assert box.sonarr.posted == [] and box.sonarr.deleted == []
    assert _left(box) == []
    line = _log(box)[0]
    assert f"at the {step}" in line and line.endswith("nothing in Sonarr changed"), line
    assert state.read(box.d.cfg.verify_file)["reimport"] is None


def test_a_file_on_more_episodes_than_the_check_saw_it_on_is_refused(rbox):
    _checked(rbox, ONE_WAY)
    rbox.sonarr.on[5] = 903
    _reimport(rbox, (903, 503))
    _skipped(rbox, "check")


def test_a_file_that_has_changed_since_it_was_checked_is_refused(rbox):
    _checked(rbox, ONE_WAY)
    rbox.sonarr.info[903]["size"] += 5
    _reimport(rbox, (903, 503))
    _skipped(rbox, "check")


def test_a_file_sonarr_no_longer_has_is_refused(rbox):
    _checked(rbox, ONE_WAY)
    del rbox.sonarr.info[903]
    _reimport(rbox, (903, 503))
    _skipped(rbox, "check")


def test_a_target_that_is_not_in_the_series_is_refused(rbox):
    _checked(rbox, ONE_WAY)
    _reimport(rbox, (903, 777))
    _skipped(rbox, "check")


def test_a_file_the_results_do_not_list_as_looking_like_another_is_refused(rbox):
    _checked(rbox, ONE_WAY)
    _reimport(rbox, (901, 503))
    _skipped(rbox, "check")


def test_no_staging_to_write_to_is_refused_before_any_copy(rbox):
    _checked(rbox, ONE_WAY)
    rbox.staging.rmdir()
    _reimport(rbox, (903, 503))
    assert rbox.sonarr.posted == [] and "staging" in _log(rbox)[0]


def test_a_name_sonarr_does_not_read_back_as_the_target_is_refused_and_the_copies_cleared(rbox):
    _checked(rbox, ONE_WAY)
    rbox.sonarr.read_as["Seinfeld - S01E03 - The 3.mkv"] = {"series": {"id": 77},
                                                            "episodes": [{"id": 504}]}
    _reimport(rbox, (903, 503))
    _skipped(rbox, "name")


@pytest.mark.parametrize("reason", [
    # as Sonarr's UpgradeSpecification and SameEpisodesImportSpecification write them
    "Not an upgrade for existing episode file(s). Existing quality: WEBDL-1080p. New Quality HDTV-720p.",
    "Not a quality revision upgrade for existing episode file(s)",
    "Not a Custom Format upgrade for existing episode file(s). New: [] (0) do not improve on "
    "Existing: [x265] (50)",
    "Not a Custom Format upgrade for existing episode file(s). AfterRename: [] (0) do not improve on "
    "Existing: [x265] (50) even though BeforeRename: [x265 HDR] (60) did.",
    "Episode file on disk contains more episodes than this file contains",
])
def test_what_sonarr_says_of_the_file_a_target_has_does_not_stop_the_job(rbox, reason):
    _checked(rbox, ONE_WAY)
    rbox.sonarr.rejections["Seinfeld - S01E03 - The 3.mkv"] = reason
    assert _reimport(rbox, (903, 503)) == "reimporting"
    assert rbox.sonarr.calls == ["preview", "import", "delete"]


def test_two_files_replace_a_double_sonarr_says_has_more_episodes(rbox):
    """1x01's and 1x02's files are 1x03's and 1x04's, which are on one file: the one job gives each
    of its episodes a file, so what Sonarr says of it at the preview is no reason to stop."""
    _checked(rbox, {3: 1, 4: 2, 5: 3, 6: 6, 7: 7, 8: 8})
    rbox.sonarr.on[4] = rbox.sonarr.on[3]
    td._ask(rbox, "77:1")
    td._until_idle(rbox.d)
    assert (_row(rbox, "1x01")["other"], _row(rbox, "1x02")["other"]) == ("1x03", "1x04")
    for name in ("Seinfeld - S01E03 - The 3.mkv", "Seinfeld - S01E04 - The 4.mkv"):
        rbox.sonarr.rejections[name] = "Episode file on disk contains more episodes than this file contains"
    rbox.sonarr.bin = "/bin"
    assert _reimport(rbox, (903, 503), (904, 504)) == "reimporting", _log(rbox)[0]
    assert "import" in rbox.sonarr.calls and rbox.sonarr.on[3] != rbox.sonarr.on[4]


def test_a_rejection_that_is_not_the_upgrade_rule_is_refused_at_the_preview(rbox):
    _checked(rbox, ONE_WAY)
    rbox.sonarr.rejections["Seinfeld - S01E03 - The 3.mkv"] = "Unable to parse file"
    _reimport(rbox, (903, 503))
    _skipped(rbox, "preview")
    assert "Unable to parse file" in _log(rbox)[0]
    assert rbox.sonarr.calls == ["preview"]


# ── a job that stops ─────────────────────────────────────────────────────────


def test_an_import_that_fails_stops_the_job_keeps_the_copies_and_says_where_everything_is(rbox):
    _checked(rbox, SWAPPED)
    rbox.sonarr.status, rbox.sonarr.result = "completed", "failed"
    _reimport(rbox, (903, 503), (904, 504))
    assert rbox.sonarr.deleted == []
    copies = sorted(p.name for p in _left(rbox))
    assert len(copies) == 3 and "job.json" in copies, copies
    block = state.read(rbox.d.cfg.verify_file)["reimport"]
    assert (block["state"], block["step"]) == ("stopped", "import")
    assert any("1x03 has file 904" in line for line in block["report"]), block["report"]
    assert any("1x04 has file 903" in line for line in block["report"])
    assert any(".reimport" in line for line in block["report"])
    assert "stopped at the import" in _log(rbox)[0]
    # nothing is carried on by itself, and nothing is marked done
    assert _row(rbox, "1x03")["verdict"] == "looks like"


def test_an_import_that_did_not_give_the_episodes_their_files_stops_at_the_confirm(rbox):
    _checked(rbox, ONE_WAY)
    rbox.sonarr.after_import = lambda s: s.on.pop(3)
    _reimport(rbox, (903, 503))
    block = state.read(rbox.d.cfg.verify_file)["reimport"]
    assert (block["state"], block["step"]) == ("stopped", "confirm")
    assert rbox.sonarr.deleted == [], "the original stays until the copy is seen to have taken"
    assert [p.name for p in _left(rbox)] == ["job.json"], "the job folder is kept for the operator"


def test_a_job_the_container_was_part_way_through_is_stopped_on_restart_with_its_copies_kept(rbox):
    _checked(rbox, ONE_WAY)
    rbox.d.store.reimport(series_id=77, title="Seinfeld", state="running", step="import",
                          said="", started=NOW.isoformat(), moves=[], report=[])
    again = rbox.make()
    block = again.store.data["reimport"]
    assert block["state"] == "stopped" and "restarted" in block["said"]


# ── when a job runs ──────────────────────────────────────────────────────────


def test_a_job_waits_while_a_check_of_its_series_is_in_hand_and_then_runs(rbox):
    _checked(rbox, ONE_WAY)
    rbox.d.jobs.append((77, [(903, 503)]))
    rbox.d.store.data["check"] = {"series_id": 77, "season": 1, "asked": NOW.isoformat(),
                                  "title": "Seinfeld", "phase": "stills", "started": None,
                                  "at_season": 1, "done": 0, "of": 1}
    assert rbox.d._next_job() is None and rbox.d.jobs
    rbox.d.store.data["check"] = None
    assert rbox.d._next_job() == (77, [(903, 503)])


def test_a_job_runs_before_the_next_check_and_one_job_a_turn(rbox):
    _checked(rbox, ONE_WAY)
    state.ask(state.asks_path(rbox.d.cfg.verify_file), "check", "77:1", NOW)
    state.ask(state.asks_path(rbox.d.cfg.verify_file), "reimport",
              state.reimport_key(77, [(903, 503)]), NOW)
    assert rbox.d.step() == "reimporting"
    assert rbox.d.step() == "checking", "the check asked for goes on the next turn"


def test_switched_off_the_waiting_jobs_are_dropped_and_nothing_runs(rbox):
    _checked(rbox, ONE_WAY)
    rbox.raw["verify"]["enabled"] = False
    state.ask(state.asks_path(rbox.d.cfg.verify_file), "reimport",
              state.reimport_key(77, [(903, 503)]), NOW)
    rbox.d.jobs.append((77, [(903, 503)]))
    assert rbox.d.step() == "off"
    assert rbox.d.jobs == [] and rbox.sonarr.posted == []


def test_the_copy_name_keeps_a_scene_names_tags_and_swaps_only_the_episode():
    assert reimport.copy_name("Show.S06E01E02.1080p.WEB-DL", "Show", 6, 3, "T") == "Show.S06E03.1080p.WEB-DL"
    assert reimport.copy_name("Show.S01E04.1080p", "Show", 1, 12, "T") == "Show.S01E12.1080p"
    assert reimport.copy_name(None, "Show", 1, 3, "A: B?") == "Show - S01E03 - A B"
    assert reimport.copy_name("no tag here", "Show", 1, 3, "T") == "Show - S01E03 - T"


# ── more ways a job stops or is refused ──────────────────────────────────────


def test_a_target_that_keeps_the_file_it_had_stops_at_the_confirm(rbox):
    _checked(rbox, SWAPPED)
    # the import "succeeds" and changes nothing: every episode has the file it had
    rbox.sonarr.after_import = lambda s: s.on.update({3: 904, 4: 903})
    _reimport(rbox, (903, 503), (904, 504))
    block = state.read(rbox.d.cfg.verify_file)["reimport"]
    assert (block["state"], block["step"]) == ("stopped", "confirm")
    assert rbox.sonarr.deleted == []


def test_a_file_of_another_size_than_the_copy_stops_at_the_confirm(rbox):
    _checked(rbox, ONE_WAY)
    rbox.sonarr.after_import = lambda s: s.info[s.on[3]].update(size=999)
    _reimport(rbox, (903, 503))
    block = state.read(rbox.d.cfg.verify_file)["reimport"]
    assert (block["state"], block["step"]) == ("stopped", "confirm")
    assert rbox.sonarr.deleted == []
    assert _row(rbox, "1x04")["verdict"] == "looks like", "not done until it is confirmed"


def test_sonarr_failing_after_the_import_started_stops_the_job_and_keeps_the_copies(rbox):
    _checked(rbox, ONE_WAY)

    def broken(path, payload):
        raise ConnectionError("Sonarr went away")
    rbox.sonarr._post = broken
    _reimport(rbox, (903, 503))
    block = state.read(rbox.d.cfg.verify_file)["reimport"]
    assert (block["state"], block["step"]) == ("stopped", "import")
    assert [p.name for p in _left(rbox) if p.suffix == ".mkv"] == ["Seinfeld - S01E03 - The 3.mkv"]


def test_sonarr_failing_before_the_import_leaves_nothing_changed(rbox):
    _checked(rbox, ONE_WAY)

    def broken(path, **params):
        raise ConnectionError("Sonarr went away")
    rbox.sonarr._get = broken
    _reimport(rbox, (903, 503))
    _skipped(rbox, "preview")


def test_a_file_onto_the_episode_it_is_on_is_refused(rbox):
    _checked(rbox, ONE_WAY)
    _reimport(rbox, (903, 504))
    _skipped(rbox, "check")


def test_a_row_an_earlier_version_marked_reimported_is_not_read_or_reimported_again(rbox):
    _checked(rbox, ONE_WAY)
    path = state.results_path(rbox.d.cfg.verify_file, 77)
    got = state.read_results(path)
    for e in got["seasons"][1]["episodes"]:
        if e["ident"] == "1x04":
            e["reimported"] = {"to": "1x03", "at": NOW.isoformat()}
    state.write_results(path, got)
    _reimport(rbox, (903, 503))
    _skipped(rbox, "check")


def test_a_changed_size_in_sonarr_and_on_disk_alike_is_still_refused_against_what_the_check_saw(rbox):
    _checked(rbox, ONE_WAY)
    rbox.sonarr.info[903]["size"] += 5
    (rbox.root / "Seinfeld" / "S01E03.mkv").write_bytes(b"3" + b"x" * 11)
    _reimport(rbox, (903, 503))
    _skipped(rbox, "check")


def test_a_target_still_on_the_file_it_had_stops_at_the_confirm_even_at_the_same_size(rbox):
    # file 5 is on episode 3 (it looks like 1x05); only file 3 is moved, onto episode 3
    _checked(rbox, {1: 1, 2: 2, 3: 4, 5: 3, 6: 6, 7: 7, 8: 8})
    rbox.sonarr.info[905]["size"] = rbox.sonarr.info[903]["size"]
    rbox.sonarr.after_import = lambda s: s.on.__setitem__(3, 905)
    _reimport(rbox, (903, 503))
    block = state.read(rbox.d.cfg.verify_file)["reimport"]
    assert (block["state"], block["step"]) == ("stopped", "confirm")
