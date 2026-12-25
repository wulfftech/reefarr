"""The reefarr-verify container's turn (reefarr/verify/daemon.py), and its
health check.

Sonarr, ffmpeg, the still host and the speech-to-text service are faked. The library is a folder
of real files under tmp, each holding the number of the episode it really is: the fake ffmpeg
reads that number and "decodes" that episode's pictures, and the fake service "hears" that
episode's dialogue. So a file can be misnamed by mapping it to another episode in Sonarr, and a
subtitle file can be another episode's by writing that episode's dialogue into it.
"""

from __future__ import annotations

import datetime as dt
import random
import re
from types import SimpleNamespace

import pytest

import reefarr.config as config_mod
from reefarr import health
from reefarr.verify import daemon, state, stills
from reefarr.verify import verdict as v


NOW = dt.datetime(2026, 11, 7, 3, 0, tzinfo=dt.timezone.utc)
URL = "http://192.0.2.10:8610"

# each episode's description, in words no other episode has, and the dialogue that goes with it
WORDS = {1: "pelican harbour lantern", 2: "volcano meadow trumpet", 3: "glacier biscuit violin",
         4: "cactus tram umbrella", 5: "orchard puppet canoe", 6: "lighthouse walrus kettle",
         7: "comet saddle pretzel", 8: "marble falcon tunnel"}


def _dialogue(number):
    return f"{WORDS[number]} and the {WORDS[number]} again, said by everyone, all of them " \
           f"talking about the {WORDS[number].split()[0]}"


class Clock:
    def __init__(self):
        self.now = NOW

    def __call__(self):
        return self.now


def _grey(seed):
    rng = random.Random(seed)
    return bytes(rng.randrange(256) for _ in range(64 * 36))


class FakeRun:
    """ffprobe and ffmpeg: a 16:9 file; a file's keyframes are the opening titles, its own
    episode's picture and the credits; a still is its episode's picture; a JPEG is made."""

    def __init__(self):
        self.decoded = []
        # the windows of a second look (stills.refine), which seek and are not a decode
        self.windows = []

    def __call__(self, command, timeout, data=None):
        if command[0] == "ffprobe":
            return SimpleNamespace(returncode=0, stderr=b"", stdout=(
                b'{"streams": [{"width": 1920, "height": 1080}], "format": {"start_time": "0"}}'))
        if command[-1].endswith(".jpg"):
            open(command[-1], "wb").write(b"jpeg")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        if "pipe:0" in command:
            seed = int(data.decode().split(":")[1])
            return SimpleNamespace(returncode=0, stdout=_grey(seed), stderr=b"")
        path = command[command.index("-i") + 1]
        (self.decoded if "-skip_frame" in command else self.windows).append(path)
        held = int(open(path, encoding="utf-8").read())
        frames = [_grey(1000), _grey(held), _grey(2000)]
        stderr = "".join(f"pts_time:{t}\n" for t in (5.0, 300.5, 1300.0)).encode()
        return SimpleNamespace(returncode=0, stdout=b"".join(frames), stderr=stderr)


class FakeSonarr:
    def __init__(self, root, maps=None, no_still=()):
        self.root = root
        # file number -> the episode Sonarr says it is
        self.maps = maps or {n: n for n in range(1, 9)}
        self.no_still = set(no_still)
        self.asked = []
        # a size Sonarr gives for a file, by file number, where it isn't the usual
        self.sizes = {}
        # season 0: one special, on a file of its own that holds episode 1's pictures
        self.specials = False

    def root_folders(self):
        return [{"path": str(self.root)}]

    def all_series(self):
        return [{"id": 77, "title": "Seinfeld", "tvdbId": 79169, "seasons": [
            {"seasonNumber": 0, "statistics": {"episodeFileCount": 0}},
            {"seasonNumber": 1, "statistics": {"episodeFileCount": 8}}]}]

    def episode_rows(self, sid, images=False):
        self.asked.append(("episodes", sid, images))
        on_file = {ep: f for f, ep in self.maps.items()}
        return [{"id": 500 + n, "seasonNumber": 1, "episodeNumber": n, "title": f"The {n}",
                 "overview": f"Jerry and George. {WORDS[n]}.",
                 "episodeFileId": 900 + on_file[n] if n in on_file else 0,
                 "images": [] if n in self.no_still else [
                     {"coverType": "screenshot", "remoteUrl": f"https://artworks.thetvdb.com/{n}.jpg"}]}
                for n in range(1, 9)] + ([{
                    "id": 600, "seasonNumber": 0, "episodeNumber": 1, "title": "The Special",
                    "overview": "A look back.", "episodeFileId": 990, "images": []}]
                    if self.specials else [])

    def episode_files(self, sid):
        rows = [{"id": 900 + f, "path": str(self.root / "Seinfeld" / f"S01E0{f}.mkv"),
                 "size": self.sizes.get(f, 1000 + f)} for f in self.maps]
        if self.specials:
            rows.append({"id": 990, "path": str(self.root / "Seinfeld" / "S00E01.mkv"), "size": 990})
        return rows


def _fetch(url):
    return f"still:{int(url.rsplit('/', 1)[1].split('.')[0])}".encode()


class FakeService:
    def __init__(self, fail=False):
        self.fail = fail
        self.heard = []

    def cut(self, command, timeout):
        path = command[command.index("-i") + 1]
        open(command[-1], "w", encoding="utf-8").write(open(path, encoding="utf-8").read())
        return SimpleNamespace(returncode=0)

    def post(self, url, audio, timeout):
        held = int(audio.read_text(encoding="utf-8"))
        self.heard.append(held)
        if self.fail:
            raise ConnectionError(f"refused by {url}")
        return SimpleNamespace(status_code=200, content=b"x",
                               json=lambda: {"text": _dialogue(held), "language": "en"})


@pytest.fixture
def box(tmp_path, monkeypatch):
    root = tmp_path / "tv"
    (root / "Seinfeld").mkdir(parents=True)
    for n in range(1, 9):
        (root / "Seinfeld" / f"S01E0{n}.mkv").write_text(str(n), encoding="utf-8")
    (root / "Seinfeld" / "S00E01.mkv").write_text("1", encoding="utf-8")
    raw = {"sonarr": {"url": "http://sonarr:8989"}, "series": [],
           "verify_file": str(tmp_path / "config" / ".verify.json"),
           "verify": {"enabled": True, "stt_url": URL}}
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    box = SimpleNamespace(raw=raw, root=root, clock=Clock(), slept=[], run=FakeRun(),
                          service=FakeService(), sonarr=FakeSonarr(root), path=path)

    def make():
        return daemon.Daemon(path, config_mod.Config.load(path), clock=box.clock,
                             sleep=box.slept.append, sonarr_for=lambda c: box.sonarr, run=box.run,
                             stt_run=box.service.cut, fetch=_fetch, post=box.service.post)

    box.make = make
    box.d = make()
    return box


def _ask(box, key):
    assert state.ask(state.asks_path(box.d.cfg.verify_file), "check", key, NOW)


def _until_idle(d, limit=60):
    said = []
    for _ in range(limit):
        said.append(d.step())
        if said[-1] == "idle":
            return said
    raise AssertionError(said)


def _episodes(box, season=1):
    got = state.read_results(state.results_path(box.d.cfg.verify_file, 77))
    return {e["ident"]: e for e in got["seasons"][season]["episodes"]}


def _subtitles(box, file_number, said_by):
    (box.root / "Seinfeld" / f"S01E0{file_number}.en.srt").write_text(
        f"1\n00:00:01,000 --> 00:00:02,000\n{_dialogue(said_by)}\n", encoding="utf-8")


# ── off, idle and the library ────────────────────────────────────────────────


def test_off_writes_its_heartbeat_clears_what_was_asked_and_drops_the_queue(box):
    box.raw["verify"]["enabled"] = False
    _ask(box, "77")
    box.d.store.data["queue"] = [{"series_id": 77, "season": None, "asked": NOW.isoformat(),
                                  "title": ""}]
    assert box.d.step() == "off"
    got = state.read(box.d.cfg.verify_file)
    assert got["state"] == "off" and got["queue"] == [] and got["check"] is None
    assert not any(state.pending_asks(state.asks_path(box.d.cfg.verify_file)).values())
    assert box.slept == [daemon.RELOAD]
    assert box.sonarr.asked == []


def test_idle_it_lists_sonarrs_series_and_their_seasons_with_files_for_the_picker(box):
    assert box.d.step() == "idle"
    got = state.read(box.d.cfg.verify_file)
    assert got["library"] == [{"id": 77, "title": "Seinfeld", "tvdb": 79169, "seasons": [1],
                               "files": {1: 8}}], "with its TVDB id, for Plex, and its files"
    assert got["state"] == "idle" and got["library_at"] is not None


# ── a check ──────────────────────────────────────────────────────────────────


def test_a_season_as_named_matches_on_its_stills_alone(box):
    _ask(box, "77:1")
    said = _until_idle(box.d)
    assert said[0] == "checking" and said[-1] == "idle"
    eps = _episodes(box)
    assert set(eps) == {f"1x0{n}" for n in range(1, 9)}
    assert {e["verdict"] for e in eps.values()} == {v.MATCHES}
    assert all(e["basis"] == ["still"] and e["still"]["sure"] for e in eps.values())
    assert eps["1x03"]["pictures"] == ["still", "frame"]
    assert eps["1x03"]["found"] == ["biscuit", "glacier", "violin"] or eps["1x03"]["found"] == []
    # the stills were sure, so nothing went to speech-to-text
    assert box.service.heard == []
    got = state.read(box.d.cfg.verify_file)
    assert got["series"][77]["counts"] == {v.MATCHES: 8, v.LOOKS_LIKE: 0, v.SUBTITLES_ARE: 0,
                                          v.CANT_TELL: 0}
    assert got["check"] is None and got["queue"] == []
    # matches, misfiled, sub mismatch, unable to determine: the counts, not the words
    assert re.findall(r"\d+", got["log"][0]["line"]) == ["8", "0", "0", "0"]
    assert ("episodes", 77, True) in box.sonarr.asked
    folder = state.pictures_dir(box.d.cfg.verify_file)
    assert (folder / "503-still.jpg").is_file() and (folder / "503-frame.jpg").is_file()


def test_a_file_filed_as_another_episode_looks_like_the_one_it_is(box):
    # file 3 holds episode 3, but Sonarr has it as 4, and file 4 as 3
    box.sonarr.maps = {1: 1, 2: 2, 3: 4, 4: 3, 5: 5, 6: 6, 7: 7, 8: 8}
    _ask(box, "77")
    _until_idle(box.d)
    eps = _episodes(box)
    assert (eps["1x04"]["verdict"], eps["1x04"]["other"]) == (v.LOOKS_LIKE, "1x03")
    assert (eps["1x03"]["verdict"], eps["1x03"]["other"]) == (v.LOOKS_LIKE, "1x04")
    assert eps["1x04"]["other_title"] == "The 3" and eps["1x04"]["other_id"] == 503
    assert eps["1x04"]["pictures"] == ["still", "frame", "xframe"]


def test_another_episodes_subtitles_beside_a_right_video_are_said_to_be_its(box):
    for n in range(1, 9):
        _subtitles(box, n, n)
    _subtitles(box, 5, 6)
    _ask(box, "77:1")
    _until_idle(box.d)
    eps = _episodes(box)
    assert (eps["1x05"]["verdict"], eps["1x05"]["other"]) == (v.SUBTITLES_ARE, "1x06")
    assert eps["1x05"]["subtitles"]["verdict"] == v.LOOKS_LIKE
    assert eps["1x01"]["found"] == ["harbour", "lantern", "pelican"]


def test_an_episode_with_no_still_is_settled_by_speech_to_text_and_its_transcript_kept(box):
    box.sonarr.no_still = {2}
    _ask(box, "77:1")
    _until_idle(box.d)
    eps = _episodes(box)
    assert eps["1x02"]["still"] is None
    assert (eps["1x02"]["verdict"], eps["1x02"]["basis"]) == (v.MATCHES, ["audio"])
    # 1x02 first; then, with no subtitle files, the rest for the dialogue's baseline
    assert box.service.heard == [2, 1, 3, 4, 5, 6, 7, 8]
    assert eps["1x01"]["basis"] == ["still", "audio"]
    kept = state.transcript_path(box.d.cfg.verify_file, 902, 1002)
    assert kept.read_text(encoding="utf-8") == _dialogue(2)
    results = state.read_results(state.results_path(box.d.cfg.verify_file, 77))
    assert results["seasons"][1]["stt"] == "used"

    # checked again: the cache has every file's scores, and the transcript is kept
    box.run.decoded.clear()
    _ask(box, "77:1")
    _until_idle(box.d)
    assert box.run.decoded == [] and box.service.heard == [2, 1, 3, 4, 5, 6, 7, 8]
    assert _episodes(box)["1x02"]["basis"] == ["audio"]


def test_with_no_service_an_episode_with_no_still_and_its_own_subtitles_matches_by_them(box):
    box.raw["verify"].pop("stt_url")
    box.d = box.make()
    box.sonarr.no_still = {2}
    for n in range(1, 9):
        _subtitles(box, n, n)
    _ask(box, "77:1")
    _until_idle(box.d)
    eps = _episodes(box)
    assert (eps["1x02"]["verdict"], eps["1x02"]["basis"]) == (v.MATCHES, ["subtitles"])
    assert state.read(box.d.cfg.verify_file)["series"][77]["by_subtitles"] == 1
    assert state.read_results(state.results_path(box.d.cfg.verify_file, 77))["seasons"][1]["stt"] == "off"


def test_speech_to_text_that_fails_twice_is_not_asked_again_that_season(box):
    box.sonarr.no_still = {1, 2, 3}
    box.service.fail = True
    _ask(box, "77:1")
    _until_idle(box.d)
    assert box.service.heard == [1, 2]
    eps = _episodes(box)
    assert eps["1x01"]["audio_said"] == "the speech-to-text service didn't answer (ConnectionError)"
    assert eps["1x03"]["audio_said"].startswith("speech-to-text wasn't asked")
    assert eps["1x03"]["verdict"] == v.CANT_TELL
    assert URL not in str(state.read(box.d.cfg.verify_file))
    assert state.read_results(state.results_path(box.d.cfg.verify_file, 77))["seasons"][1]["stt"] == "failed"


def test_a_whole_series_leaves_out_the_specials_and_a_season_with_no_files_is_said(box):
    _ask(box, "77:4")
    _until_idle(box.d)
    got = state.read(box.d.cfg.verify_file)
    assert got["log"][0]["line"] == "Seinfeld: no files in season 4 to check"
    assert 77 not in got["series"]


def test_a_whole_series_is_its_seasons_from_1_and_the_specials_only_by_themselves(box):
    box.sonarr.specials = True
    _ask(box, "77")
    _until_idle(box.d)
    results = state.read_results(state.results_path(box.d.cfg.verify_file, 77))
    assert set(results["seasons"]) == {1}
    _ask(box, "77:0")
    _until_idle(box.d)
    results = state.read_results(state.results_path(box.d.cfg.verify_file, 77))
    assert set(results["seasons"]) == {0, 1}
    assert [e["ident"] for e in results["seasons"][0]["episodes"]] == ["0x01"]


def test_a_file_whose_size_changed_is_decoded_again_and_no_other(box):
    _ask(box, "77:1")
    _until_idle(box.d)
    box.run.decoded.clear()
    box.sonarr.sizes = {3: 5003}
    _ask(box, "77:1")
    _until_idle(box.d)
    assert [p.rsplit("S01E0", 1)[1] for p in box.run.decoded] == ["3.mkv"]


def test_a_path_outside_sonarrs_root_folders_is_not_read(box, tmp_path, caplog):
    caplog.set_level("INFO")
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "S01E03.mkv").write_text("3", encoding="utf-8")
    files = box.sonarr.episode_files

    def episode_files(sid):
        rows = files(sid)
        rows[2]["path"] = str(outside / "S01E03.mkv")
        return rows

    box.sonarr.episode_files = episode_files
    box.raw["verify"].pop("stt_url")
    box.d = box.make()
    _ask(box, "77:1")
    _until_idle(box.d)
    assert str(outside / "S01E03.mkv") not in box.run.decoded
    eps = _episodes(box)
    assert eps["1x03"]["verdict"] == v.CANT_TELL
    assert eps["1x03"]["frames_said"] == "not a file this container can read inside Sonarr's root folders"
    logged = [r.getMessage() for r in caplog.records if eps["1x03"]["frames_said"] in r.getMessage()]
    assert len(logged) == 1, "the page leaves the reason out, so the log has it"
    assert eps["1x03"]["audio_said"] == ""


def test_sonarr_not_listing_its_series_keeps_the_check_and_the_last_list(box):
    _ask(box, "77:1")
    box.d.step()
    calls = []

    def down():
        calls.append(1)
        raise ConnectionError("refused")

    box.sonarr.all_series = down
    box.clock.now += daemon.LIBRARY_EVERY
    _until_idle(box.d)
    assert len(_episodes(box)) == 8
    assert state.read(box.d.cfg.verify_file)["library"][0]["title"] == "Seinfeld"
    # asked again ten minutes on, not every turn
    asked = len(calls)
    box.d.step()
    assert len(calls) == asked
    box.clock.now += daemon.LIBRARY_RETRY
    box.d.step()
    assert len(calls) == asked + 1


# ── the asks ─────────────────────────────────────────────────────────────────


def test_a_stop_drops_the_check_and_the_same_ask_twice_is_one(box):
    _ask(box, "77:1")
    box.d.step()
    _ask(box, "77:1")
    box.d.step()
    assert state.read(box.d.cfg.verify_file)["queue"] == []
    assert state.ask(state.asks_path(box.d.cfg.verify_file), "stop", "77", NOW)
    box.d.step()
    got = state.read(box.d.cfg.verify_file)
    assert got["check"] is None and got["log"][0]["line"] == "Seinfeld: check stopped"
    assert box.d.step() == "idle"


def test_a_check_asked_again_while_it_waits_is_queued_once(box):
    _ask(box, "77:1")
    box.d.step()
    _ask(box, "77")
    box.d.step()
    _ask(box, "77")
    box.d.step()
    queue = state.read(box.d.cfg.verify_file)["queue"]
    assert [(q["series_id"], q["season"]) for q in queue] == [(77, None)]


def test_a_restart_part_way_starts_the_check_again(box):
    _ask(box, "77:1")
    box.d.step()
    box.d.step()
    assert state.read(box.d.cfg.verify_file)["check"]["phase"] == "keyframes"
    again = box.make()
    assert again.store.data["check"] is None
    assert [(q["series_id"], q["season"]) for q in again.store.data["queue"]] == [(77, 1)]
    _until_idle(again)
    assert len(_episodes(box)) == 8


def test_a_turn_that_fails_drops_the_check_and_carries_on(box, monkeypatch):
    _ask(box, "77:1")
    box.d.step()
    monkeypatch.setattr(daemon.Daemon, "piece", lambda self: 1 / 0)
    box.d.sleep = lambda s: (_ for _ in ()).throw(KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        box.d.forever()
    got = state.read(box.d.cfg.verify_file)
    assert got["check"] is None
    assert got["log"][0]["line"].startswith("a turn failed (ZeroDivisionError)")


# ── the container ────────────────────────────────────────────────────────────


def test_health_is_the_file_written_within_quiet(box, monkeypatch):
    path = box.path
    assert health.verify(path, NOW) == (False, "verification hasn't written its file")
    box.d.step()
    assert health.verify(path, NOW)[0] is True
    later = NOW + daemon.QUIET + dt.timedelta(minutes=1)
    assert health.verify(path, later) == (False, "verification hasn't written its file for over "
                                                 "45 minutes")
