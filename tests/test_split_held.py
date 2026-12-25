"""Splitting a file Sonarr has on one episode that Episode Verification found to hold another.

The shapes are the library's, from the check of 2026-12-11: The Loud House's 1x35 file plays 1x36
and then 1x35, and 1x36's own file is the same two stories; 5x45's second story is 5x37, whose
current file Sonarr has on nine episodes; SpongeBob's 1x17 is said to hold 1x24 by its audio
alone, with 1x24's still nowhere in it. The first is split in the order its stories run, the other
two are listed with the reason and never cut.

Hey Arnold!'s single-episode file (116549, 5x22) stands in for the held file here, with 5x23 as the
story it also holds. Nothing here pins page wording.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

from reefarr.split import daemon, flow, held, measure, rules, state
from reefarr.verify import state as verified
from reefarr.verify import verdict as v
from reefarr.verify.daemon import Daemon
from reefarr.web import verifypage
from test_settings_sonarr import settings_client  # noqa: F401
from test_split_daemon import NOW, _until_idle, box  # noqa: F401
from test_split_flow import _history, _imports, run  # noqa: F401
from test_split_state import DIGEST, _file, _series
import test_verify_daemon as td
from test_verify_page_files import _page, _row, _season
from test_verify_page_files import _setup as _verify_setup
from test_web import web_client  # noqa: F401

OWN, OTHER = 27666, 27667
verify_box = td.box


def _sonarr(eps, files):
    """Sonarr's two answers: `eps` {id: (season, number, file id)}, `files` {id: name}."""
    return ([{"id": e, "seasonNumber": s, "episodeNumber": n, "episodeFileId": f, "title": f"T{n}"}
             for e, (s, n, f) in eps.items()],
            [{"id": f, "path": f"/tv/{name}", "size": 1000 + f, "mediaInfo": {"runTime": "22:30"}}
             for f, name in files.items()])


def _results(*rows):
    """{file id: (its episode, where its still is, [(story, where)])} as results rows."""
    return {"title": "S", "seasons": {1: {"episodes": [
        {"file_id": fid, "episode_id": eid, "size": 1000 + fid, "found_at": at,
         "holds": [{"episode_id": h, "found_at": hat} for h, hat in holds]}
        for fid, eid, at, holds in rows]}}}


# ── which files ──────────────────────────────────────────────────────────────


def test_a_held_files_stories_go_in_the_order_their_stills_are_in_the_file():
    episodes, files = _sonarr({35: (1, 35, 1), 36: (1, 36, 2)}, {1: "a.mp4", 2: "b.mkv"})
    got = held.candidates(9, episodes, files, _results((1, 35, 1276.3, [(36, 232.3)])), set())
    (c,) = got
    assert [e.ident for e in c.episodes] == ["1x36", "1x35"] and c.at == [232.3, 1276.3]
    assert c.mapped == [35] and c.blocked is None and c.length == 1350
    assert [(r["ident"], r["file_id"], r["file"]) for r in c.replaces] == [("1x36", 2, "b.mkv")]
    assert state._ident(c.ident) == c.ident, "and .split.json's reader takes its name"


@pytest.mark.parametrize("runs, blocked, order", [
    ([36, 35], False, ["1x36", "1x35"]),
    ([], True, ["1x35", "1x36"]),
    ([36, 34], True, ["1x35", "1x36"]),  # two others' order says nothing of these
])
def test_a_story_not_located_goes_where_verification_says_the_stories_run(runs, blocked, order):
    episodes, files = _sonarr({34: (1, 34, 0), 35: (1, 35, 1), 36: (1, 36, 2)}, {1: "a.mp4", 2: "b.mkv"})
    results = _results((1, 35, 1276.3, [(36, None)]))
    results["seasons"][1]["episodes"][0]["stories"] = [{"episode_id": e} for e in runs]
    (c,) = held.candidates(9, episodes, files, results, set())
    assert [e.ident for e in c.episodes] == order and bool(c.blocked) is blocked
    if not blocked:
        assert held.misplaced(c, [(0, 675.0), (675.0, 1350.0)]) is None
        assert held.misplaced(c, [(0, 1300.0), (1300.0, 1350.0)]) is not None


def test_an_episode_with_no_file_of_its_own_replaces_nothing():
    episodes, files = _sonarr({35: (1, 35, 1), 36: (1, 36, 0)}, {1: "a.mp4"})
    (c,) = held.candidates(9, episodes, files, _results((1, 35, 10.0, [(36, 900.0)])), set())
    assert c.replaces == [] and c.blocked is None


@pytest.mark.parametrize("own, other, named", [(10.0, None, ["1x36"]), (None, 900.0, ["1x35"])])
def test_a_story_whose_still_was_not_found_leaves_the_file_blocked(own, other, named):
    episodes, files = _sonarr({35: (1, 35, 1), 36: (1, 36, 2)}, {1: "a.mp4", 2: "b.mkv"})
    (c,) = held.candidates(9, episodes, files, _results((1, 35, own, [(36, other)])), set())
    assert re.findall(r"\d+x\d+", c.blocked) == named


def test_a_result_from_before_places_were_kept_is_no_candidate():
    episodes, files = _sonarr({35: (1, 35, 1), 36: (1, 36, 2)}, {1: "a.mp4", 2: "b.mkv"})
    assert held.candidates(9, episodes, files, _results((1, 35, None, [(36, None)])), set()) == []


def test_a_story_whose_current_file_is_other_episodes_too_leaves_the_file_blocked():
    episodes, files = _sonarr({45: (5, 45, 1), 37: (5, 37, 2), 36: (5, 36, 2), 38: (5, 38, 2)},
                              {1: "a.mkv", 2: "nine.mkv"})
    (c,) = held.candidates(9, episodes, files, _results((1, 45, 360.0, [(37, 766.0)])), set())
    assert re.findall(r"\d+x\d+", c.blocked) == ["5x37", "5x36", "5x38"]


def _moved(episodes, files, results):
    return held.candidates(9, episodes, files, results, set())


def test_a_result_the_library_has_moved_on_from_is_no_candidate():
    eps = {35: (1, 35, 1), 36: (1, 36, 2)}
    names = {1: "a.mp4", 2: "b.mkv"}
    results = _results((1, 35, 1276.3, [(36, 232.3)]))
    episodes, files = _sonarr(eps, names)
    assert len(_moved(episodes, files, results)) == 1
    assert held.candidates(9, episodes, files, results, {1}) == [], "find.py has it already"
    resized = [{**f, "size": 5} for f in files]
    assert _moved(episodes, resized, results) == []
    assert _moved(episodes, files[1:], results) == []
    assert _moved(*_sonarr({**eps, 34: (1, 34, 1)}, names), results) == []
    assert _moved(*_sonarr({**eps, 35: (1, 35, 2)}, names), results) == []
    assert _moved(*_sonarr({35: (1, 35, 1)}, names), results) == [], "1x36 has left Sonarr"
    assert _moved(episodes, files, _results((1, 35, 1276.3, []))) == []


# ── the splitter's turn ──────────────────────────────────────────────────────


def _hold(d, sonarr, own_at=100.0, other_at=1000.0, size=253835508, other_file=0):
    """116549 runs 23:38, and verification found 5x23 in it as well as 5x22."""
    files = sonarr.series[295]["files"]
    files[2] = (116549, "05x22.mkv", "23:38", [(OWN, 5, 22)])
    files.append((other_file, "05x23.mkv", "11:49", [(OTHER, 5, 23)]))
    row = _row(OWN, "5x22", 116549, found_at=own_at, size=size, holds=[
        {"episode_id": OTHER, "ident": "5x23", "title": "Episode 23", "found_at": other_at}])
    path = verified.results_path(d.cfg.verify_file, 295)
    path.parent.mkdir(parents=True, exist_ok=True)
    verified.write_results(path, {"title": "Hey Arnold!", "seasons": {5: {
        "checked": NOW.isoformat(), "stt": "off", "same_video": False, "roster": [],
        "episodes": [row]}}})


@pytest.fixture
def holding(box):  # noqa: F811
    d, raw, sonarr, _, _, tmp_path = box
    raw["verify_file"] = str(tmp_path / "config" / ".verify.json")
    d._reload()
    return d, sonarr


def _entry(d, fid=116549):
    return next(f for f in state.read(d.cfg.split_file)["series"][295]["files"] if f["file_id"] == fid)


def test_a_held_file_is_measured_and_proposed_like_any_other(holding):
    d, sonarr = holding
    _hold(d, sonarr)
    _until_idle(d)
    f = _entry(d)
    assert f["held"] and f["proposed"] and f["digest"]
    assert [e["ident"] for e in f["episodes"]] == ["5x22", "5x23"]
    assert not _entry(d, 116547)["held"]
    assert d.proposals[295][116549].onto == [OWN, OTHER], "what its approval is bound to"


def test_a_blocked_file_is_listed_and_never_measured(holding):
    d, sonarr = holding
    _hold(d, sonarr, other_at=None)
    _until_idle(d)
    f = _entry(d)
    assert f["held"] and f["blocked"] and not f["proposed"] and f["digest"] is None
    assert "5x23" in f["reason"], "why, and not that it waits to be measured"
    assert 116549 not in measure.read_cache(d.cache_path)


@pytest.mark.parametrize("own_at, other_at, proposed", [(100.0, 1000.0, True), (100.0, 300.0, False),
                                                        (900.0, 1000.0, False)])
def test_a_cut_that_puts_a_story_in_the_wrong_piece_is_not_proposed(holding, own_at, other_at, proposed):
    d, sonarr = holding
    _hold(d, sonarr, own_at, other_at)
    _until_idle(d)
    assert _entry(d)["proposed"] is proposed


def test_an_approval_is_bound_to_which_story_goes_where():
    cut = [rules.Cut(1, 10.0, 10.0, "clean")]
    one = rules.Proposal(1, cut, None, [[0, 10], [10, 20]], onto=[35, 36])
    two = rules.Proposal(1, cut, None, [[0, 10], [10, 20]], onto=[36, 35])
    assert daemon.file_digest(one) != daemon.file_digest(two)


# ── carried out ──────────────────────────────────────────────────────────────


@pytest.fixture
def going(run):  # noqa: F811
    """The flow's box with the held file approved and nothing else."""
    d, sonarr, raw, staging, _ = run
    raw["verify_file"] = str(staging.parent / "config" / ".verify.json")
    raw["verify"] = {"enabled": True}

    def start(**kw):
        state.take_asks(state.asks_path(d.cfg.split_file))
        d._reload()
        _hold(d, sonarr, size=10, **kw)
        (sonarr.root / "Hey Arnold!" / "05x22.mkv").write_bytes(b"x" * 10)
        d.found_at = None
        _until_idle(d)
        state.ask(state.asks_path(d.cfg.split_file), "approve_files",
                  f"295:116549:{_entry(d)['digest']}", NOW)
        return d, sonarr
    return start


def test_each_story_is_imported_onto_its_own_episode_in_the_files_order(going):
    d, sonarr = going(own_at=1000.0, other_at=100.0)
    assert d.step() == "splitting"
    (sent,) = _imports(sonarr)
    assert [f["episodeIds"] for f in sent["files"]] == [[OTHER], [OWN]]
    (h,) = _history(d)
    assert h["result"] == "split" and [p["ident"] for p in h["pieces"]] == ["5x23", "5x22"]


def test_a_file_split_has_its_season_checked_again_and_sonarr_read_again(going):
    d, _ = going()
    d.step()
    asks = verified.take_asks(verified.asks_path(d.cfg.verify_file))
    assert [key for key, _ in asks["check"]] == ["295:5"]
    assert d.found_at is None


def test_sonarrs_upgrade_rules_are_let_by_for_a_held_file_and_no_other(going, monkeypatch):
    d, sonarr = going()
    real = sonarr._get

    def refusing(path, **params):
        got = real(path, **params)
        if path == "manualimport":
            got = [{**i, "rejections": [{"reason": flow.UPGRADE[0] + "(s). Existing: SDTV"}]} for i in got]
        return got

    monkeypatch.setattr(sonarr, "_get", refusing)
    d.step()
    assert [h["result"] for h in _history(d)] == ["split"]
    entry = state.read(d.cfg.split_file)["series"][295]
    ordinary = next(f for f in entry["files"] if f["file_id"] == 116547)
    state.ask(state.asks_path(d.cfg.split_file), "approve_files", f"295:116547:{ordinary['digest']}", NOW)
    d.step()
    assert _history(d)[0]["result"] == "stopped" and len(_imports(sonarr)) == 1


def _replacing(sonarr):
    """5x23 gets a file of its own after the proposal was made without one."""
    sonarr.series[295]["files"][3] = (116550, "05x23.mkv", "11:49", [(OTHER, 5, 23)])


def test_a_file_that_turned_up_since_the_proposal_is_not_replaced(going):
    d, sonarr = going()
    _replacing(sonarr)
    d.step()
    assert _imports(sonarr) == [] and [h["result"] for h in _history(d)] == ["stopped"]


def test_a_file_on_another_episode_as_well_is_not_replaced(going):
    d, sonarr = going(other_file=116550)
    sonarr.series[295]["files"][3] = (116550, "05x23.mkv", "11:49", [(OTHER, 5, 23), (27668, 5, 24)])
    d.step()
    assert _imports(sonarr) == [] and [h["result"] for h in _history(d)] == ["stopped"]


@pytest.mark.parametrize("bin_path, imports", [("/tv/.recyclebin", 1), ("", 0)])
def test_a_file_is_replaced_only_into_a_recycle_bin(going, monkeypatch, bin_path, imports):
    d, sonarr = going(other_file=116550)
    real = sonarr._get
    monkeypatch.setattr(sonarr, "_get", lambda path, **kw: (
        {"recycleBin": bin_path} if path == "config/mediamanagement" else real(path, **kw)))
    d.step()
    assert len(_imports(sonarr)) == imports


def test_an_episode_still_on_the_file_it_had_stops_the_split(going):
    d, sonarr = going(other_file=116550)
    real = sonarr.episode_rows

    def stuck(sid):
        return [{**r, "episodeFileId": 116550} if r["id"] == OTHER else r for r in real(sid)]

    sonarr.episode_rows = stuck
    d.step()
    (row,) = state.read(d.cfg.split_file)["stopped"]
    assert row["step"] == "confirm" and row["episode_ids"] == [OWN], "put back on its one episode"


def test_a_held_file_is_put_back_on_the_one_episode_it_was_on(going):
    d, sonarr = going()
    sonarr.lose = {OTHER}
    d.step()
    state.ask(state.asks_path(d.cfg.split_file), "put_back", "116549", NOW)
    d.step()
    back = _imports(sonarr)[-1]["files"]
    assert [(f["episodeIds"], f["releaseType"]) for f in back] == [([OWN], "singleEpisode")]


def test_a_single_episodes_scene_name_is_kept_for_a_held_files_pieces():
    scene = "The.Loud.House.S01E35.Come.Sale.Away.1080p.WEB"
    assert flow.piece_name(scene, "S", 1, 36, "T", flow.EPTAG) == scene.replace("E35", "E36")
    assert flow.piece_name(scene, "S", 1, 36, "T") == "S - S01E36 - T"


# ── the verify page ──────────────────────────────────────────────────────────


def _held_file(**kw):
    return {**_file(1000), "ident": "6x15+6x14", "held": True,
            "episodes": [{"id": 615, "ident": "6x15", "title": "Title 6x15"},
                         {"id": 614, "ident": "6x14", "title": "Title 6x14"}],
            "replaces": [{"id": 615, "ident": "6x15", "file_id": 1001, "file": "old-6x15.mkv"}], **kw}


@pytest.fixture
def page(settings_client, tmp_path):  # noqa: F811
    def build(verify_file):
        _season(verify_file, [
            _row(614, "6x14", 1000, holds=[{"episode_id": 615, "ident": "6x15", "title": "Title 6x15"}]),
            _row(615, "6x15", 1001, v.LOOKS_LIKE, "6x16", 616)])
    client, config_path, _ = _verify_setup(settings_client, tmp_path, build)
    split_file = tmp_path / "state" / ".split.json"
    text = config_path.read_text(encoding="utf-8")
    config_path.write_text(text + f"\nsplit_file: {split_file.as_posix()}\nsplit:\n  enabled: true\n",
                           encoding="utf-8")

    def put(files=None, **series):
        store = state.Store(split_file)
        store.series(77, _series(files=files if files is not None else [_held_file()], **series))
        store.state("idle")
        return store
    return client, config_path, split_file, put


def _asked(split_file):
    return state.pending_asks(state.asks_path(split_file))["approve_files"]


def _dialog(html):
    got = re.search(r'<dialog id="split-1000".*?</dialog>', html, re.S)
    return got.group(0) if got else None


def test_the_row_offers_the_split_and_asks_in_a_dialog_that_posts_it(page):
    client, _, split_file, put = page
    put()
    html = _page(client)
    assert 'data-dialog="split-1000"' in html
    dialog = _dialog(html)
    assert f'value="1000:{DIGEST}"' in dialog and 'action="/verify/77/split"' in dialog
    idents = re.findall(r'<span class="mono">(\d+x\d+)</span>', dialog)
    assert idents == ["6x15", "6x16", "6x14"], "in piece order, with what the replaced file really is"
    assert "old-6x15.mkv" in dialog and 'method="dialog"' in dialog
    assert not re.search(r'<form[^>]*class="picks"(?:(?!</form>).)*<dialog', html, re.S), "no form in a form"

    got = client.post("/verify/77/split", data={"file": f"1000:{DIGEST}"})
    assert got.status_code == 303 and _asked(split_file) == [f"77:1000:{DIGEST}"]
    assert _dialog(_page(client)) is None, "asked for, so not offered twice"


@pytest.mark.parametrize("value", [None, "", "1000", f"1000:{'c' * 64}", f"1001:{DIGEST}", f"x:{DIGEST}",
                                   f"1000:{DIGEST}:1"])
def test_anything_but_the_cut_the_page_offers_is_not_asked_for(page, value):
    client, _, split_file, put = page
    put()
    got = client.post("/verify/77/split", data={} if value is None else {"file": value})
    assert got.status_code == 303 and _asked(split_file) == []


def test_a_file_sonarr_has_on_both_episodes_is_not_split_from_here(page):
    client, _, split_file, put = page
    put([_held_file(held=False)])
    client.post("/verify/77/split", data={"file": f"1000:{DIGEST}"})
    assert _dialog(_page(client)) is None and _asked(split_file) == []


def test_with_the_splitter_off_there_is_no_button_and_nothing_is_asked(page):
    client, config_path, split_file, put = page
    put()
    config_path.write_text(config_path.read_text(encoding="utf-8").replace(
        "split:\n  enabled: true", "split:\n  enabled: false"), encoding="utf-8")
    assert _dialog(_page(client)) is None
    client.post("/verify/77/split", data={"file": f"1000:{DIGEST}"})
    assert _asked(split_file) == []


@pytest.mark.parametrize("files, series, want", [
    ([_held_file()], {}, "ready"),
    ([_held_file()], {"approved_files": {1000: DIGEST}}, "queued"),
    ([_held_file(left_out=True)], {}, "ignored"),
    ([_held_file(proposed=False, digest=None, cuts=[], pieces=[], reason=daemon.NOT_MEASURED)], {}, "waiting"),
    ([_held_file(proposed=False, digest=None, cuts=[], pieces=[], reason="no moment")], {}, "no cut"),
    ([_held_file(proposed=False, digest=None, cuts=[], pieces=[], reason="SECRETWHY", blocked=True)], {}, "blocked"),
])
def test_where_a_files_split_has_got_to(page, files, series, want):
    client, config_path, split_file, put = page
    put(files, **series)
    cfg = type("C", (), {"split_file": str(split_file)})
    assert verifypage.splits(cfg, 77)[1000]["state"] == want
    html = _page(client)
    assert (_dialog(html) is not None) is (want == "ready")
    # what the operator can do nothing about from here adds nothing to the row
    put([])
    assert (html == _page(client)) is (want in ("ignored", "waiting", "blocked"))
    assert "SECRETWHY" not in html


def test_a_file_stopped_going_or_done_says_so(page):
    client, _, split_file, put = page
    cfg = type("C", (), {"split_file": str(split_file)})
    store = put()
    store.flight(77, 1000, "6x15+6x14")
    assert verifypage.splits(cfg, 77)[1000]["state"] == "splitting"
    assert 'http-equiv="refresh"' in _page(client)
    store.landed()
    assert 'http-equiv="refresh"' not in _page(client)
    store.stop(77, 1000, "6x15+6x14", "import", "no", [], None, None, None, episode_ids=[614])
    assert verifypage.splits(cfg, 77)[1000]["state"] == "stopped"
    store.unstop(1000)
    state.record(state.history_path(split_file), {
        "at": NOW.isoformat(), "series_id": 77, "series": "S", "file_id": 1000, "ident": "6x15+6x14",
        "result": "split", "pieces": [], "score": None, "took": 1.0, "why": ""})
    assert verifypage.splits(cfg, 77)[1000]["state"] == "split"


# ── where verification found each story ──────────────────────────────────────


def test_a_stories_place_is_kept_only_where_its_still_is_plainly_in_the_file():
    s = SimpleNamespace(times={1: {5: 12.3456, 6: 99.0}}, stills_raw={1: {5: 0.95, 6: 0.89}})
    assert Daemon._found_at(s, 1, 5) == 12.346
    assert Daemon._found_at(s, 1, 6) is None and Daemon._found_at(s, 2, 5) is None


def test_a_results_row_reads_back_where_its_stories_are(tmp_path):
    verify_file = tmp_path / ".verify.json"
    _season(verify_file, [_row(614, "6x14", 1000, found_at=0, holds=[
        {"episode_id": 615, "ident": "6x15", "title": "T", "found_at": 700.5},
        {"episode_id": 616, "ident": "6x16", "title": "T", "found_at": "soon"}])])
    (row,) = verified.read_results(verified.results_path(verify_file, 77))["seasons"][6]["episodes"]
    assert row["found_at"] == 0.0 and [h["found_at"] for h in row["holds"]] == [700.5, None]


@pytest.mark.parametrize("holds, on, asked", [(True, True, ["77"]), (False, True, []), (True, False, [])])
def test_a_check_that_finds_a_held_story_has_the_splitter_look(tmp_path, monkeypatch, verify_box,  # noqa: F811
                                                               holds, on, asked):
    b = verify_box
    split_file = tmp_path / "config" / ".split.json"
    b.raw.update(split_file=str(split_file), split={"enabled": on})
    real = v.judge_season

    def judge_season(*a, **k):
        got = real(*a, **k)
        for r in got.values():
            r["holds"] = [504] if holds and r["file"] == 903 else []
        return got

    monkeypatch.setattr(v, "judge_season", judge_season)
    b.d = b.make()
    td._ask(b, "77:1")
    td._until_idle(b.d)
    assert state.pending_asks(state.asks_path(split_file))["propose"] == asked
