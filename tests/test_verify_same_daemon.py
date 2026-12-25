"""The same-video finding in the reefarr-verify container's check, on the series' page, in the
Settings block and in config.yml (verify.same_video).

The container is driven as tests/test_verify_daemon.py drives it, with Sonarr, ffmpeg and the
still host faked, except that a file "decodes" to forty keyframes four seconds apart: four of the
opening, the picture of the episode it holds, thirty of that episode's own and three of the
credits. So two files that hold one episode are the same video, whatever Sonarr calls them.
"""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest
import ruamel.yaml

import reefarr.config as config_mod
from reefarr.verify import same, state
from reefarr.verify import verdict as v
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_daemon import FakeRun, _ask, _episodes, _grey, _until_idle, box  # noqa: F401
from test_verify_page import KIND, _client, _facts, _numbers, _rows, _text
from test_web import web_client  # noqa: F401

STEP = 4.0
LATE = 8.0


class LongRun(FakeRun):
    """FakeRun, with forty keyframes a file instead of three. S01E04's start LATE seconds later:
    it has a longer cold open, say, whose keyframes are lost to the opening's."""

    def __call__(self, command, timeout, data=None):
        if command[0] == "ffmpeg" and "-skip_frame" in command:
            path = command[command.index("-i") + 1]
            self.decoded.append(path)
            held = int(open(path, encoding="utf-8").read())
            frames = ([_grey(1000 + i) for i in range(4)] + [_grey(held)]
                      + [_grey(10_000 * held + i) for i in range(30)]
                      + [_grey(2000 + i) for i in range(3)])
            late = LATE if path.endswith("S01E04.mkv") else 0.0
            stderr = "".join(f"pts_time:{i * STEP + late}\n" for i in range(len(frames))).encode()
            return SimpleNamespace(returncode=0, stdout=b"".join(frames), stderr=stderr)
        return super().__call__(command, timeout, data)


@pytest.fixture
def twin(box):  # noqa: F811
    """The box with forty keyframes a file, and file 4 holding episode 3 again."""
    box.run = LongRun()
    (box.root / "Seinfeld" / "S01E04.mkv").write_text("3", encoding="utf-8")
    box.d = box.make()
    return box


def _on(box, **more):
    box.raw["verify"].update(same_video=True, **more)
    box.d = box.make()


def _season(box):
    return state.read_results(state.results_path(box.d.cfg.verify_file, 77))["seasons"][1]


def _prints_dir(box):
    return state.results_dir(box.d.cfg.verify_file) / "prints"


# ── the check ────────────────────────────────────────────────────────────────


def test_off_by_default_nothing_is_hashed_kept_or_said(twin):
    assert twin.d.cfg.verify.same_video is False
    _ask(twin, "77:1")
    _until_idle(twin.d)
    eps = _episodes(twin)
    assert all(e["same_video"] == [] for e in eps.values())
    assert _season(twin)["same_video"] is False
    assert not _prints_dir(twin).exists()
    assert state.read(twin.d.cfg.verify_file)["series"][77]["same_video"] == 0


def test_two_files_of_one_video_are_each_said_to_be_the_others(twin):
    _on(twin)
    _ask(twin, "77:1")
    _until_idle(twin.d)
    eps = _episodes(twin)
    (three,), (four,) = eps["1x03"]["same_video"], eps["1x04"]["same_video"]
    assert (three["other"], three["other_id"], four["other"], four["other_id"]) == \
        ("1x04", 504, "1x03", 503)
    assert three["share"] >= same.SHARE and four["share"] == three["share"]
    # the opening and credits are the season's, so the run is the episode's own pictures
    assert three["at"] == [4 * STEP, 34 * STEP]
    assert four["at"] == [4 * STEP + LATE, 34 * STEP + LATE]
    assert all(eps[f"1x0{n}"]["same_video"] == [] for n in (1, 2, 5, 6, 7, 8))
    # its still says what file 4 holds, as before: the finding is beside the verdict
    assert (eps["1x04"]["verdict"], eps["1x04"]["other"]) == (v.LOOKS_LIKE, "1x03")
    assert _season(twin)["same_video"] is True
    got = state.read(twin.d.cfg.verify_file)
    assert got["series"][77]["same_video"] == 2
    # matches, misfiled, sub mismatch, unable to determine, then the same video: counts, not words
    assert re.findall(r"\d+", got["log"][0]["line"]) == ["7", "1", "0", "0", "2"]
    kept = state.read_prints(state.prints_path(twin.d.cfg.verify_file, 904, 1004))
    assert len(kept["frames"]) == 38


def test_a_file_the_same_video_as_a_two_story_file_names_both_its_episodes(twin):
    """Sonarr has 1x03 and 1x04 on file 3, and file 6 holds what file 3 does."""
    rows, files = twin.sonarr.episode_rows, twin.sonarr.episode_files
    twin.sonarr.episode_rows = lambda sid, images=False: [
        {**r, "episodeFileId": 903} if r["episodeNumber"] == 4 else r for r in rows(sid, images)]
    twin.sonarr.episode_files = lambda sid: [f for f in files(sid) if f["id"] != 904]
    (twin.root / "Seinfeld" / "S01E06.mkv").write_text("3", encoding="utf-8")
    _on(twin)
    _ask(twin, "77:1")
    _until_idle(twin.d)
    eps = _episodes(twin)
    assert [t["other"] for t in eps["1x06"]["same_video"]] == ["1x03", "1x04"]
    assert [t["other"] for t in eps["1x03"]["same_video"]] == ["1x06"]
    assert [t["other"] for t in eps["1x04"]["same_video"]] == ["1x06"]


def test_a_season_with_no_stills_is_decoded_for_its_prints_and_the_twin_found(twin):
    twin.sonarr.no_still = set(range(1, 9))
    twin.raw["verify"].pop("stt_url")
    twin.d = twin.make()
    _ask(twin, "77:1")
    _until_idle(twin.d)
    # off, a season with no stills decodes nothing
    assert twin.run.decoded == []
    _on(twin)
    _ask(twin, "77:1")
    _until_idle(twin.d)
    assert len(twin.run.decoded) == 8
    eps = _episodes(twin)
    assert eps["1x03"]["verdict"] == v.CANT_TELL and eps["1x03"]["same_video"][0]["other"] == "1x04"
    assert eps["1x04"]["same_video"][0]["other"] == "1x03"


def test_switched_on_after_a_check_each_file_is_decoded_once_more_and_then_never(twin):
    _ask(twin, "77:1")
    _until_idle(twin.d)
    assert len(twin.run.decoded) == 8
    _on(twin)
    twin.run.decoded.clear()
    _ask(twin, "77:1")
    _until_idle(twin.d)
    # the cache had every file's scores, but not its print
    assert len(twin.run.decoded) == 8
    twin.run.decoded.clear()
    _ask(twin, "77:1")
    _until_idle(twin.d)
    assert twin.run.decoded == []
    assert _episodes(twin)["1x03"]["same_video"][0]["other"] == "1x04"


def test_a_kept_print_that_isnt_one_is_decoded_again_and_no_other(twin):
    _on(twin)
    _ask(twin, "77:1")
    _until_idle(twin.d)
    state.prints_path(twin.d.cfg.verify_file, 903, 1003).write_text('{"frames": [[0, -1]]}',
                                                                    encoding="utf-8")
    twin.run.decoded.clear()
    _ask(twin, "77:1")
    _until_idle(twin.d)
    assert [p.rsplit("S01E0", 1)[1] for p in twin.run.decoded] == ["3.mkv"]
    assert _episodes(twin)["1x04"]["same_video"][0]["other"] == "1x03"


def test_a_file_whose_size_changed_has_its_print_made_again(twin):
    _on(twin)
    _ask(twin, "77:1")
    _until_idle(twin.d)
    twin.sonarr.sizes = {5: 5005}
    twin.run.decoded.clear()
    _ask(twin, "77:1")
    _until_idle(twin.d)
    assert [p.rsplit("S01E0", 1)[1] for p in twin.run.decoded] == ["5.mkv"]
    assert state.prints_path(twin.d.cfg.verify_file, 905, 5005).is_file()


def test_with_it_on_a_season_of_different_files_says_none(box):  # noqa: F811
    box.run = LongRun()
    _on(box)
    _ask(box, "77:1")
    _until_idle(box.d)
    assert all(e["same_video"] == [] for e in _episodes(box).values())
    assert _season(box)["same_video"] is True
    assert re.findall(r"\d+", state.read(box.d.cfg.verify_file)["log"][0]["line"]) == ["8", "0", "0", "0"]


@pytest.mark.parametrize("said, read", [(True, True), (False, False), ("true", False), (1, False),
                                         ([True], False), (None, False)])
def test_a_season_was_compared_only_when_its_results_say_so_in_a_json_true(tmp_path, said, read):
    path = tmp_path / "77.json"
    state.write_results(path, {"title": "Seinfeld", "seasons": {1: {
        "checked": "2026-11-22T03:00:00+00:00", "stt": "off", "same_video": said, "episodes": []}}})
    assert state.read_results(path)["seasons"][1]["same_video"] is read


def test_a_print_is_kept_and_read_back_as_it_was(tmp_path):
    printed = {"frames": [(0.0, same.HASH_MAX), (None, 5), (9.0, 2 ** 62)]}
    path = tmp_path / "prints" / "903-1003.json"
    state.write_prints(path, printed)
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["frames"][0] == [0.0, 2 ** 63 - 1]
    assert state.read_prints(path) == printed
    # past the cap it isn't read, though what is in it is a print
    path.write_bytes(path.read_bytes() + b" " * state.PRINTS_BYTES)
    assert state.read_prints(path) is None
    assert state.read_prints(tmp_path / "missing.json") is None


# ── the page ─────────────────────────────────────────────────────────────────


def _row(eid, ident, verdict=v.MATCHES, twins=()):
    return {"episode_id": eid, "ident": ident, "title": f"Title {ident}", "file_id": 900 + eid,
            "verdict": verdict, "basis": ["still"], "other": None, "other_id": None,
            "other_title": "", "still": KIND, "subtitles": None, "audio": None,
            "audio_said": "", "frames_said": "", "description": "Jerry and George.",
            "found": [], "pictures": [], "same_video": list(twins)}


def _write(verify_file, rows, on=True, twice=1):
    store = state.Store(verify_file)
    store.data["library"] = [{"id": 77, "title": "Seinfeld", "seasons": [1]}]
    store.data["series"][77] = {"title": "Seinfeld", "checked": "2026-11-22T03:00:00+00:00",
                                "seasons": [1], "counts": {v.MATCHES: len(rows), v.LOOKS_LIKE: 0,
                                                           v.SUBTITLES_ARE: 0, v.CANT_TELL: 0},
                                "by_subtitles": 0, "same_video": twice}
    store.state("idle")
    state.write_results(state.results_path(verify_file, 77), {"title": "Seinfeld", "seasons": {
        1: {"checked": "2026-11-22T03:00:00+00:00", "stt": "off", "same_video": on,
            "episodes": rows}}})


TWIN = {"other": "1x07", "other_id": 507, "share": 0.912, "at": [42.0, 1270.5]}


def _season_line(page):
    """The line under the one season's heading."""
    (line,) = re.findall(r'</h2></summary>\s*<p class="hint">(.*?)</p>', page, re.S)
    return line


def test_a_row_says_which_file_it_is_the_same_video_as_and_where(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file, [_row(501, "1x01"), _row(502, "1x02", twins=[TWIN]),
                         _row(503, "1x03", v.CANT_TELL)])
    page = _text(client.get("/verify/77?show=all"))
    (twin,) = _rows(page, '<span class="mono">1x02</span>')
    (named,) = re.findall(r'<span class="mono"[^>]*>1x07</span>', twin)
    assert all(said in named for said in ("91%", "0:42", "21:10")), "how much matched, and where, on hover"
    # a match with the finding is something to fix: before can't tell and the plain matches
    order = [page.index(f'data-label="Episode"><span class="mono">{i}</span>') for i in ("1x02", "1x03", "1x01")]
    assert order == sorted(order)
    fixing = _text(client.get("/verify/77?show=problems"))
    assert "1x02</span>" in fixing and "1x01</span>" not in fixing and "1x03</span>" not in fixing
    # the season's line and the series' counts both count it: one number more than without it
    _write(verify_file, [_row(501, "1x01"), _row(502, "1x02"), _row(503, "1x03", v.CANT_TELL)],
           twice=0)
    without = _text(client.get("/verify/77?show=all"))
    assert _numbers(_season_line(page)) == _numbers(_season_line(without)) + ["1"]
    assert _numbers(_facts(page)[1]) == _numbers(_facts(without)[1]) + ["1"]


def test_a_season_compared_and_finding_nothing_says_nothing_of_it(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file, [_row(501, "1x01")], twice=0)
    compared = _season_line(_text(client.get("/verify/77?show=all")))
    _write(verify_file, [_row(501, "1x01")], on=False, twice=0)
    assert _season_line(_text(client.get("/verify/77?show=all"))) == compared, "nothing found is not a finding"


def test_the_list_of_checked_series_counts_them_with_what_to_fix(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file, [_row(502, "1x02", twins=[TWIN]), _row(507, "1x07", twins=[TWIN])],
           twice=2)
    store = state.Store(verify_file)
    store.data["series"][78] = {"title": "Arthur", "checked": "2026-11-22T03:00:00+00:00",
                                "seasons": [1], "counts": {v.MATCHES: 4, v.LOOKS_LIKE: 1,
                                                           v.SUBTITLES_ARE: 0, v.CANT_TELL: 0},
                                "by_subtitles": 0, "same_video": 0}
    store.save()
    page = _text(client.get("/verify"))
    (seinfeld,) = _rows(page, ">Seinfeld</a>")
    said = [h for h in re.findall(r'<span class="hint">(.*?)</span>', seinfeld) if h != "&mdash;"]
    assert [_numbers(h) for h in said] == [["2"]]
    (arthur,) = _rows(page, ">Arthur</a>")
    assert not [h for h in re.findall(r'<span class="hint">(.*?)</span>', arthur) if h != "&mdash;"], \
        "nothing the same video, nothing said"
    # two to fix before one: the series with the twins is listed first
    assert page.index(">Seinfeld</a>") < page.index(">Arthur</a>")


def test_a_time_on_the_page_is_minutes_and_seconds_or_hours_past_an_hour():
    from reefarr.web import verifypage
    assert [verifypage.clock(t) for t in (0, 42.9, 1270.5, 3725)] == ["0:00", "0:42", "21:10",
                                                                        "1:02:05"]


# ── the Settings block and config.yml ────────────────────────────────────────


def _stored(config_path):
    return ruamel.yaml.YAML(typ="safe").load(config_path.read_text(encoding="utf-8")).get("verify") or {}


def test_the_switch_is_saved_from_settings_and_read_back(settings_client):  # noqa: F811
    client, config_path = settings_client
    assert 'name="method_same"' in _text(client.get("/settings"))
    client.post("/settings/verify", data={"verify_enabled": "1", "method_same": "available"})
    assert _stored(config_path) == {"enabled": True, "same_video": "available"}
    assert config_mod.Config.load(config_path).verify.same_video is True
    picked = _text(client.get("/settings")).split('name="method_same"', 1)[1].split("</select>", 1)[0]
    assert '<option value="available" selected>' in picked
    client.post("/settings/verify", data={"verify_enabled": "1", "method_same": "off"})
    assert _stored(config_path) == {"enabled": True, "same_video": "off"}
    client.post("/settings/verify", data={"verify_enabled": "1"})
    assert _stored(config_path) == {"enabled": True, "same_video": "off"}, "not posted, kept"


def test_unticked_on_a_form_nobody_changed_it_writes_nothing(settings_client):  # noqa: F811
    client, config_path = settings_client
    before = config_path.read_bytes()
    client.post("/settings/verify", data={})
    assert config_path.read_bytes() == before


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


@pytest.mark.parametrize("value", ["true", "yes", 1, [True], None])
def test_only_a_yaml_true_turns_it_on(tmp_path, monkeypatch, value):
    base = {"sonarr": {"url": "http://sonarr:8989"}, "series": []}
    assert _load({**base, "verify": {"same_video": value}}, tmp_path, monkeypatch).verify.same_video is False
    assert _load({**base, "verify": {"same_video": True}}, tmp_path, monkeypatch).verify.same_video is True
    assert _load(dict(base), tmp_path, monkeypatch).verify.same_video is False


def test_the_daemon_reads_the_switch_every_turn(twin):
    assert twin.d.cfg.verify.same_video is False
    twin.raw["verify"]["same_video"] = True
    twin.d.step()
    assert twin.d.cfg.verify.same_video is True
