"""Episode verification's files in the hostile-state-file matrix (hostile.py).

.verify.json is written by the verify process and read by the Episode verification page and by the
process when it starts (Store); each series' results under .verify.d/ are written by the process
and read by the series' page; .verify-cache.json and each file's print under .verify.d/prints/
are the process's own; .verify-asks.json is written by the page and claimed by the process. Whatever a hand edit puts in any of them, the
readers hand on only values of the right kind, keep the parts it didn't touch, and raise nothing.
"""

from __future__ import annotations

import datetime as dt
import types

from hostile import Family, assert_holds, run_matrix
from reefarr.verify import cards, same, state
from reefarr.web import verifypage
from reefarr.verify import verdict as v
from test_hostile_caches import _get_ok
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401

NOW = dt.datetime(2026, 11, 7, 3, 0, tzinfo=dt.timezone.utc)
LATER = NOW + dt.timedelta(minutes=5)


def _write(path):
    store = state.Store(path, clock=lambda: NOW)
    store.data["library"] = [{"id": 77, "title": "Seinfeld", "seasons": [1, 2, 3]},
                             {"id": 78, "title": "Arthur", "seasons": [1]}]
    store.data["library_at"] = NOW.isoformat()
    store.data["queue"] = [{"series_id": 78, "season": None, "asked": NOW.isoformat(),
                            "title": "Arthur"},
                           {"series_id": 79, "season": 2, "asked": NOW.isoformat(), "title": ""}]
    store.data["check"] = {"series_id": 77, "season": 3, "asked": NOW.isoformat(),
                           "title": "Seinfeld", "phase": "speech", "started": NOW.isoformat(),
                           "at_season": 3, "done": 4, "of": 18}
    store.data["series"] = {
        77: {"title": "Seinfeld", "checked": NOW.isoformat(), "seasons": [3],
             "counts": {v.MATCHES: 19, v.LOOKS_LIKE: 0, v.SUBTITLES_ARE: 4, v.CANT_TELL: 0},
             "by_subtitles": 1, "same_video": 2, "overlinked": 1},
        80: {"title": "Bluey", "checked": NOW.isoformat(), "seasons": [1],
             "counts": {v.MATCHES: 1, v.LOOKS_LIKE: 0, v.SUBTITLES_ARE: 0, v.CANT_TELL: 0},
             "by_subtitles": 0, "same_video": 0, "overlinked": 0}}
    store.state("checking", "Seinfeld: season 3, speech-to-text 5 of 18")
    store.say("Seinfeld: checked")


def _contract(got):
    assert got["state"] in state.STATES + (None,)
    assert isinstance(got["progress"], str) and isinstance(got["stt"], str)
    for row in got["library"]:
        assert type(row["id"]) is int and all(type(s) is int for s in row["seasons"])
    for row in got["queue"] + ([got["check"]] if got["check"] else []):
        assert type(row["series_id"]) is int and (row["season"] is None or type(row["season"]) is int)
    if got["check"]:
        assert got["check"]["phase"] in state.PHASES
        assert type(got["check"]["done"]) is int and type(got["check"]["of"]) is int
    for sid, entry in got["series"].items():
        assert type(sid) is int and set(entry["counts"]) == set(v.OVERALL)
        assert all(type(n) is int for n in entry["counts"].values())
        assert type(entry["same_video"]) is int and entry["same_video"] >= 0
        assert type(entry["overlinked"]) is int and entry["overlinked"] >= 0
    for line in got["log"]:
        assert isinstance(line["line"], str) and line["line"]


def _use(got, tmp_path, path):
    """What the process does with the file it reads when it starts: carry on writing it. And
    the rail's count of the files that want a look, which every page draws
    (verifypage.problems): a count, and the page's own."""
    counted = verifypage.problems(types.SimpleNamespace(verify_file=path))
    assert type(counted) is int and counted == sum(
        e["counts"][v.LOOKS_LIKE] + e["counts"][v.SUBTITLES_ARE] + e["same_video"] + e["overlinked"]
        for e in got["series"].values())
    store = state.Store.__new__(state.Store)
    store.path, store.clock, store.data = tmp_path / "use.json", (lambda: LATER), got
    store.say("a line")
    store.state("idle")
    assert state.read(store.path)["log"][0]["line"] == "a line"


def _pages(client) -> None:
    """/verify draws whatever the file says, and so does a series' page, or it is not found once
    an edit has taken the series out of every file: never a 500."""
    _get_ok(client, "/verify")
    for path in ("/verify/77", "/verify/77?show=problems",
                 "/verify/77/picture/519/frame", "/verify/77/picture/520/other"):
        resp = client.get(path)
        assert resp.status_code in (200, 404), f"GET {path} answered {resp.status_code}"
        resp.get_data()


def _pages_reading(settings_client, verify_file):  # noqa: F811
    """A web client whose config.yml names `verify_file` as verification's file, switched on."""
    client, config_path = settings_client
    config_path.write_text(config_path.read_text(encoding="utf-8")
                           + f"\nverify_file: {verify_file.as_posix()}\nverify:\n  enabled: true\n",
                           encoding="utf-8")
    return client


def test_the_verify_file_survives_the_matrix(settings_client, tmp_path):  # noqa: F811
    path = tmp_path / "state" / ".verify.json"
    client = _pages_reading(settings_client, path)
    fam = Family(name="verify", path=path, write=lambda: _write(path), read=state.read,
                 check=_contract, use=lambda got: _use(got, tmp_path, path),
                 pages=lambda: _pages(client),
                 parts=lambda got: dict(got),
                 keyed=lambda parent: parent == ("series",),
                 deep=lambda p: not (len(p) > 2 and p[0] in ("library", "queue") and p[1] == 1))
    result = run_matrix(fam)
    assert_holds(result)
    assert result.variants > 200 and result.pages_rendered > 20, result


def _episode(eid, ident, verdict=v.MATCHES, other=None):
    kind = {"verdict": v.MATCHES, "other": None, "own": 9.2, "best": 1.1, "sure": True}
    return {"episode_id": eid, "ident": ident, "title": "The Limo", "file_id": 900 + eid,
            "verdict": verdict, "basis": ["audio"], "other": other,
            "other_id": 520 if other else None, "other_title": "The Good Samaritan" if other else "",
            "still": kind, "subtitles": {**kind, "verdict": v.LOOKS_LIKE, "other": "3x20"},
            "audio": kind, "audio_said": "", "frames_said": "",
            "card": {**kind, "own": 0.97, "best": 0.31, "text": "The Limo", "at": 61.5},
            "card_said": "no title cards", "file": "Seinfeld - 3x19 - The Limo.mkv",
            "seconds": 1380.0, "runtime": 22, "overlinked": {"on": 4, "fits": 2},
            "description": "Jerry and George take a limo.",
            "found": ["limo", "george"], "pictures": ["still", "frame"],
            "subtitle_file": {"name": "03x19.en.srt", "size": 31000, "mtime": 1766500000123456789},
            "same_video": [{"other": "3x21", "other_id": 521, "share": 0.912, "at": [42.0, 1270.5]},
                           {"other": "3x22", "other_id": 522, "share": 0.8, "at": None}]}


def test_a_series_results_survive_the_matrix(settings_client, tmp_path):  # noqa: F811
    verify_file = tmp_path / "state" / ".verify.json"
    path = state.results_path(verify_file, 77)
    client = _pages_reading(settings_client, verify_file)
    folder = state.pictures_dir(verify_file)
    folder.mkdir(parents=True)
    for name in ("519-frame", "520-still"):
        (folder / f"{name}.jpg").write_bytes(b"jpeg")

    def write():
        state.write_results(path, {"title": "Seinfeld", "seasons": {
            3: {"checked": NOW.isoformat(), "stt": "used", "same_video": True, "cards": "read",
                "episodes": [_episode(519, "3x19", v.SUBTITLES_ARE, "3x20"),
                             _episode(523, "3x23")]},
            4: {"checked": NOW.isoformat(), "stt": "off", "same_video": False,
                "episodes": [_episode(524, "4x01")]}}})

    def check(got):
        for number, season in got["seasons"].items():
            assert type(number) is int and season["stt"] in ("used", "off", "failed")
            assert type(season["same_video"]) is bool and season["cards"] in ("read", "none", "off")
            for e in season["episodes"]:
                assert type(e["episode_id"]) is int and e["verdict"] in v.OVERALL
                assert (e["other"] is not None) == (e["verdict"] in (v.LOOKS_LIKE, v.SUBTITLES_ARE))
                assert set(e["pictures"]) <= set(state.PICTURES)
                assert all(isinstance(w, str) for w in e["found"])
                assert isinstance(e["file"], str) and len(e["file"]) <= 300
                assert isinstance(e["card_said"], str)
                over = e["overlinked"]
                assert over is None or (type(over["on"]) is int and type(over["fits"]) is int
                                        and 1 <= over["fits"] < over["on"])
                card = e["card"]
                assert card is None or (card["verdict"] in state.VERDICTS
                                        and isinstance(card["text"], str)
                                        and len(card["text"]) <= state.CARD_CHARS
                                        and (card["at"] is None or type(card["at"]) is float))
                srt = e["subtitle_file"]
                assert srt is None or (isinstance(srt["name"], str) and type(srt["size"]) is int
                                       and type(srt["mtime"]) is int)
                for t in e["same_video"]:
                    assert isinstance(t["other"], str) and type(t["other_id"]) is int
                    assert type(t["share"]) is float and 0 <= t["share"] <= 1
                    assert t["at"] is None or (len(t["at"]) == 2 and all(
                        type(x) is float for x in t["at"]) and t["at"][0] <= t["at"][1])
                for kind in state.KINDS:
                    k = e[kind]
                    assert k is None or (k["verdict"] in state.VERDICTS
                                         and (k["own"] is None or type(k["own"]) is float))

    fam = Family(name="verify-results", path=path, write=write, read=state.read_results,
                 check=check, parts=lambda got: dict(got), pages=lambda: _pages(client),
                 keyed=lambda parent: parent == ("seasons",),
                 deep=lambda p: not (len(p) > 3 and p[2] == "episodes" and p[3] == 1))
    result = run_matrix(fam)
    assert_holds(result)


def test_the_cache_survives_the_matrix(tmp_path):
    path = tmp_path / "state" / ".verify-cache.json"
    key = "a" * 64

    def write():
        state.write_cache(path, {901: {"size": 1001, "stills": key,
                                       "scores": {501: [0.91, 300.5], 502: [0.1, None]},
                                       "near": {501: [300.5, 5.0]}, "refine": 1,
                                       "refined": {501: [0.99, 299.0]}},
                                 902: {"size": 1002, "stills": key, "scores": {501: [0.2, 5.0]}}})

    def check(got):
        for fid, entry in got.items():
            assert type(fid) is int and type(entry["size"]) is int
            assert all(type(c) is float and (t is None or type(t) is float)
                       for c, t in entry["scores"].values())
            assert all(type(t) is float for times in entry.get("near", {}).values() for t in times)
            assert all(type(c) is float and type(t) is float
                       for c, t in entry.get("refined", {}).values())
            assert ("refined" in entry) == ("refine" in entry) and type(entry.get("refine", 0)) is int

    fam = Family(name="verify-cache", path=path, write=write, read=state.read_cache, check=check,
                 parts=lambda got: dict(got), keyed=lambda parent: len(parent) in (0, 2),
                 touches=lambda doc, p: {int(p[0])} if p and p[0].isdigit() else set())
    result = run_matrix(fam)
    assert_holds(result)


def test_a_files_print_survives_the_matrix(tmp_path):
    """A print is a cache, as a cached score is: one with anything wrong in it is no print, and
    costs one more decode."""
    path = state.prints_path(tmp_path / "state" / ".verify.json", 903, 1003)

    def write():
        state.write_prints(path, {"frames": [(0.0, 5), (None, 2 ** 62), (9.0, same.HASH_MAX)]})

    def check(got):
        if got is None:
            return
        for at, h in got["frames"]:
            assert at is None or type(at) is float
            assert type(h) is int and 0 <= h <= same.HASH_MAX

    fam = Family(name="verify-prints", path=path, write=write, read=state.read_prints,
                 check=check, cap=state.PRINTS_BYTES,
                 use=lambda got: same.compare({1: got, 2: got} if got else {}))
    result = run_matrix(fam)
    assert_holds(result)
    assert state.read_prints(path) is not None


def test_a_files_cards_survive_the_matrix(tmp_path):
    """The text read off a file's frames is a cache a frame at a time: a frame with something wrong
    in it is read again, and the others stay."""
    path = state.cards_path(tmp_path / "state" / ".verify.json", 903, 1003)

    def write():
        state.write_cards(path, "vision2", [
            {"t": 42.0, "lines": [["The Limo", 96.0, 310, 200], ["Jerry", 80.0, 5, 5]]},
            {"t": 44.0, "lines": []},
            {"t": 1270.5, "lines": [["The Good Samaritan", 100.0, 0, 0]]}])

    def read(p):
        return state.read_cards(p, "vision2")

    def check(got):
        for frame in got or []:
            assert type(frame["t"]) is float and frame["t"] >= 0
            for text, conf, x, y in frame["lines"]:
                assert text.strip() and len(text) <= state.CARD_CHARS
                assert type(conf) is float and 0 <= conf <= 100 and type(x) is int and type(y) is int

    def use(got):
        forms = cards.title_forms({519: "The Limo", 520: "The Good Samaritan"})
        cards.reads(got or [], forms)
        cards.neighbours(got or [], 1300.0, set())
        cards.agreed(got or [])
        cards.common({1: got or [], 2: got or []})
        state.write_cards(path, "vision2", got or [])

    fam = Family(name="verify-cards", path=path, write=write, read=read, check=check, use=use,
                 parts=lambda got: {n: f for n, f in ((f["t"], f) for f in got or [])},
                 touches=lambda doc, p: ({f["t"] for f in doc["frames"]} if len(p) < 2 else
                                         {doc["frames"][p[1]]["t"]}))
    result = run_matrix(fam)
    assert_holds(result)
    assert len(read(path)) == 3 and state.read_cards(path, "tesseract") is None


def test_the_asks_survive_the_matrix(tmp_path):
    path = tmp_path / "state" / ".verify-asks.json"

    def write():
        for kind, key in (("check", "77"), ("check", "78:3"), ("stop", "79"),
                          ("reimport", "77:901:503,902:504"), ("unsub", "77:901"),
                          ("dismiss", "77:1766500000")):
            state.ask(path, kind, key, NOW)

    def check(got):
        assert set(got) == set(state.ASK_KINDS)
        for kind, keys in got.items():
            assert all(state.ask_ok(kind, k) for k in keys)

    fam = Family(name="verify-asks", path=path, write=write, read=state.pending_asks, check=check,
                 parts=lambda got: dict(got), cap=state.MAX_ASKS_BYTES,
                 keyed=lambda parent: len(parent) == 1)
    result = run_matrix(fam)
    assert_holds(result)
    assert all(state.pending_asks(path).values())
