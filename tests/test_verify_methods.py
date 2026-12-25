"""The ways a check looks at an episode: offered and ticked by Settings (verify.still, title_cards,
subtitles, audio, same_video), picked on Check Series' dialog, carried in the check's ask, used by
the daemon, kept on each season and series, and timed for the dialog's estimate."""

from __future__ import annotations

import re
from types import SimpleNamespace

import pytest

import reefarr.config as config_mod
from reefarr.verify import daemon, state
from reefarr.verify import verdict as v
from reefarr.web import verifypage
from test_verify_daemon import NOW, URL, _episodes, _subtitles, _until_idle, box  # noqa: F401


def _cfg(**verify):
    methods = dict(config_mod.METHOD_DEFAULTS, **verify.pop("methods", {}))
    return SimpleNamespace(verify=SimpleNamespace(stt_url=verify.get("stt_url", URL), methods=methods))


# ── config.yml ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value, mode", [(None, "default"), (True, "default"), (False, "off"),
                                         ("off", "off"), ("available", "available"),
                                         ("default", "default"), ("yes", "off"), (1, "off"),
                                         ("Default", "off")])
def test_a_mode_is_one_of_three_a_switch_reads_as_it_did_and_a_typo_is_off(value, mode):
    assert config_mod._mode(value, "default") == mode


def test_absent_keys_offer_stills_subtitles_and_audio_ticked_and_nothing_else(box):  # noqa: F811
    assert box.d.cfg.verify.methods == {"still": "default", "card": "off", "subtitles": "default",
                                        "audio": "default", "same": "off"}
    box.raw["verify"].update(title_cards=True, same_video="available", still="off")
    got = config_mod.Config.load(box.path).verify
    assert got.methods["card"] == "default" and got.title_cards is True
    assert got.methods["same"] == "available" and got.same_video is True
    assert got.methods["still"] == "off"


# ── what is offered and what a check uses ────────────────────────────────────


def test_offered_leaves_out_what_is_off_and_audio_with_no_service():
    cfg = _cfg(methods={"card": "available", "same": "off"})
    assert daemon.offered(cfg) == {"still": "default", "card": "available",
                                   "subtitles": "default", "audio": "default"}
    assert "audio" not in daemon.offered(_cfg(stt_url=None))


def test_a_check_uses_what_it_asked_for_that_is_offered_else_the_defaults():
    cfg = _cfg(methods={"card": "available", "same": "off"})
    assert daemon.usable(cfg, None) == ["still", "subtitles", "audio"]
    assert daemon.usable(cfg, ["card", "still"]) == ["still", "card"], "in METHODS' order"
    assert daemon.usable(cfg, ["same"]) == [], "turned off since it was asked for"
    assert daemon.usable(_cfg(stt_url=None), ["audio", "subtitles"]) == ["subtitles"]


# ── the ask ──────────────────────────────────────────────────────────────────


def test_a_checks_ask_carries_its_ways_as_letters_and_reads_back():
    key = state.check_key(77, 3, ["still", "card", "audio"])
    assert key == "77:3/sca"
    assert state.ask_ok("check", key)
    assert state.parse_check(key) == (77, 3, ["still", "card", "audio"])
    assert state.parse_check(state.check_key(77, None, None)) == (77, None, None)
    assert state.parse_check("77/ts") == (77, None, ["still", "subtitles"])


@pytest.mark.parametrize("key", ["77/", "77/x", "77/ss", "77/sctadx", "77:3/S", "77/s c"])
def test_an_ask_naming_a_way_that_is_not_one_or_twice_is_refused(key):
    assert not state.ask_ok("check", key)


def test_a_stop_names_no_ways():
    assert state.ask_ok("stop", "77") and not state.ask_ok("stop", "77/s")


# ── the daemon ───────────────────────────────────────────────────────────────


def _ask(box, methods, season=1):  # noqa: F811
    assert state.ask(state.asks_path(box.d.cfg.verify_file), "check",
                     state.check_key(77, season, methods), NOW)


def test_subtitles_alone_fetch_no_still_decode_nothing_and_listen_to_nothing(box):  # noqa: F811
    for n in range(1, 9):
        _subtitles(box, n, n)
    fetched = []
    box.d.fetch = lambda url: fetched.append(url) or b"x"
    _ask(box, ["subtitles"])
    _until_idle(box.d)
    eps = _episodes(box)
    assert fetched == [] and box.run.decoded == [] and box.service.heard == []
    assert {e["verdict"] for e in eps.values()} == {v.MATCHES}
    assert all(e["basis"] == ["subtitles"] and e["still"] is None for e in eps.values())
    results = state.read_results(state.results_path(box.d.cfg.verify_file, 77))
    assert results["seasons"][1]["methods"] == ["subtitles"]
    assert state.read(box.d.cfg.verify_file)["series"][77]["methods"] == ["subtitles"]


def test_without_subtitles_a_subtitle_file_is_not_read(box):  # noqa: F811
    for n in range(1, 9):
        _subtitles(box, n, n)
    _subtitles(box, 5, 6)
    _ask(box, ["still"])
    _until_idle(box.d)
    eps = _episodes(box)
    assert eps["1x05"]["verdict"] == v.MATCHES and eps["1x05"]["subtitles"] is None
    assert box.service.heard == [], "audio not asked for"


def test_without_audio_an_unsure_still_is_not_listened_to(box):  # noqa: F811
    box.sonarr.no_still = {2}
    _ask(box, ["still", "subtitles"])
    _until_idle(box.d)
    assert box.service.heard == []
    assert _episodes(box)["1x02"]["verdict"] == v.CANT_TELL
    _ask(box, ["still", "subtitles", "audio"])
    _until_idle(box.d)
    assert 2 in box.service.heard


def test_an_ask_with_no_ways_takes_settings_defaults_and_none_usable_checks_nothing(box):  # noqa: F811
    _ask(box, None)
    _until_idle(box.d)
    results = state.read_results(state.results_path(box.d.cfg.verify_file, 77))
    assert results["seasons"][1]["methods"] == ["still", "subtitles", "audio"]
    box.raw["verify"].update(still="off", subtitles="off", audio="off")
    box.d.store.data["series"].clear()
    _ask(box, ["still"])
    _until_idle(box.d)
    assert 77 not in state.read(box.d.cfg.verify_file)["series"]


def test_the_series_keeps_every_way_its_seasons_were_checked(box):  # noqa: F811
    _ask(box, ["still"])
    _until_idle(box.d)
    _ask(box, None, season=None)
    _until_idle(box.d)
    assert state.read(box.d.cfg.verify_file)["series"][77]["methods"] == \
        ["still", "subtitles", "audio"]


def test_each_way_is_timed_over_its_files(box, monkeypatch):  # noqa: F811
    ticks = iter(range(0, 10 ** 6, 5))
    monkeypatch.setattr(daemon.time, "monotonic", lambda: next(ticks))
    _ask(box, ["still", "subtitles"])
    _until_idle(box.d)
    rates = state.read(box.d.cfg.verify_file)["rates"]
    assert set(rates) == {"still", "subtitles", "base"}, "only what the check did"
    assert all(files == 8 for _, files in rates.values())
    assert all(secs > 0 for secs, _ in rates.values()), rates


def test_a_summary_written_before_ways_were_kept_gets_them_from_its_results(box):  # noqa: F811
    _ask(box, ["still"])
    _until_idle(box.d)
    store = state.Store(box.d.cfg.verify_file)
    del store.data["series"][77]["methods"]
    store.save()
    results = state.read_results(state.results_path(box.d.cfg.verify_file, 77))
    for season in results["seasons"].values():
        season.pop("methods")
        season["stt"] = "used"
    state.write_results(state.results_path(box.d.cfg.verify_file, 77), results)
    box.make()
    assert state.read(box.d.cfg.verify_file)["series"][77]["methods"] == \
        ["still", "subtitles", "audio"], "a season from before had stills and subtitles"


# ── the state file ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("raw, kept", [({"still": [90, 2]}, {"still": [90.0, 2.0]}),
                                        ({"still": [90, 0]}, {}), ({"still": [-1, 2]}, {}),
                                        ({"still": [True, 2]}, {}), ({"bogus": [1, 1]}, {}),
                                        ({"base": [1, 2, 3]}, {}), ([1], {})])
def test_rates_are_read_only_as_two_counts_for_a_known_way(raw, kept):
    assert state._rates(raw) == kept


# ── the pages ────────────────────────────────────────────────────────────────


def test_correct_is_the_share_that_matches_graded():
    def entry(matches, total):
        return {"counts": {v.MATCHES: matches, v.LOOKS_LIKE: total - matches, v.SUBTITLES_ARE: 0,
                           v.CANT_TELL: 0}}
    assert verifypage.correct(entry(95, 100)) == {"percent": 95, "grade": "good"}
    assert verifypage.correct(entry(94, 100))["grade"] == "fair"
    assert verifypage.correct(entry(80, 100))["grade"] == "fair"
    assert verifypage.correct(entry(79, 100))["grade"] == "bad"
    assert verifypage.correct(entry(199, 200))["percent"] == 99, "never rounded up to 100"
    assert verifypage.correct(entry(0, 0)) is None


def test_rates_are_what_checks_took_else_the_guesses():
    got = verifypage.rates({"rates": {"still": [100.0, 4]}})
    assert got["still"] == 25.0 and got["card"] == verifypage.RATE_GUESS["card"]


class _Form(dict):
    def getlist(self, name):
        value = self.get(name)
        return value if isinstance(value, list) else []


def test_the_dialogs_ways_are_taken_only_as_offered():
    cfg = _cfg(methods={"card": "available"})
    assert verifypage.methods_asked(cfg, _Form()) is None, "no dialog: Settings' defaults"
    assert verifypage.methods_asked(cfg, _Form(picked="1", method=["card", "still"])) == \
        ["still", "card"]
    assert verifypage.methods_asked(cfg, _Form(picked="1", method=[])) is False
    assert verifypage.methods_asked(cfg, _Form(picked="1", method=["same"])) is False
    assert verifypage.methods_asked(cfg, _Form(picked="1", method=["still"] * 9)) is False
