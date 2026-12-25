"""Check Series' dialog, the Checked table's Correct and Methods, a series page opening on what is
to fix, and Settings' rows for each way of checking and each sign-in."""

from __future__ import annotations

import json
import re

import ruamel.yaml

from reefarr.verify import state
from reefarr.verify import verdict as v
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401
from test_verify_page import NOW, _client, _rows, _text, _write


def _write_files(verify_file):
    _write(verify_file)
    store = state.Store(verify_file, clock=lambda: NOW)
    store.data["library"] = [{"id": 77, "title": "Seinfeld", "seasons": [0, 1, 3],
                              "files": {0: 4, 1: 20, 3: 22}},
                             {"id": 78, "title": "Arthur", "seasons": [1], "files": {1: 30}}]
    store.data["rates"] = {"still": [100.0, 4]}
    store.data["series"][77]["methods"] = ["still", "card"]
    store.save()


def _dialog(page):
    (got,) = re.findall(r'<dialog id="check-methods".*?</dialog>', page, re.S)
    return got


def _ticked(dialog):
    return {m: bool(c) for m, c in re.findall(
        r'<input type="checkbox" name="method" value="(\w+)" form="check-form"( checked)?>', dialog)}


def test_the_dialog_offers_what_settings_does_with_its_defaults_ticked(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path,
                                      block="enabled: true\n  title_cards: available\n  audio: off")
    _write_files(verify_file)
    page = _text(client.get("/verify"))
    dialog = _dialog(page)
    assert _ticked(dialog) == {"still": True, "card": False, "subtitles": True}
    rates = json.loads(re.search(r"data-rates='([^']*)'", dialog).group(1))
    assert rates["still"] == 25.0, "what checks took over their files"
    assert re.search(r'<option value="77" data-files="42">Seinfeld</option>', page), \
        "every season's files but the specials'"


def test_a_series_pages_season_options_carry_their_files(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write_files(verify_file)
    season = _text(client.get("/verify/77?show=all")).split('name="season"', 1)[1].split("</select>", 1)[0]
    assert re.findall(r'value="(\d*)"[^>]*data-files="(\d+)"', season) == [("", "42"), ("0", "4"),
                                                                           ("1", "20"), ("3", "22")]
    assert 'id="check-methods"' in _text(client.get("/verify/77"))


def _asked(verify_file):
    return state.pending_asks(state.asks_path(verify_file))["check"]


def test_the_ways_ticked_go_in_the_ask_and_none_ticked_asks_nothing(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write_files(verify_file)
    got = client.post("/verify/77/check", data={"season": "3", "picked": "1",
                                                "method": ["subtitles", "still"]})
    assert got.status_code == 303 and _asked(verify_file) == ["77:3/st"]
    got = client.post("/verify/check", data={"series_id": "78", "picked": "1"})
    assert "done=nomethods" in got.headers["Location"] and _asked(verify_file) == ["77:3/st"]
    got = client.post("/verify/check", data={"series_id": "78", "picked": "1", "method": ["same"]})
    assert "done=nomethods" in got.headers["Location"], "not offered"
    client.post("/verify/check", data={"series_id": "78"})
    assert _asked(verify_file) == ["77:3/st", "78"], "no dialog: Settings' defaults"


def test_the_checked_table_grades_correct_and_names_the_ways(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write_files(verify_file)
    (row,) = _rows(_text(client.get("/verify")), ">Seinfeld</a>")
    correct = re.search(r'data-label="Correct"><span class="score (\w+)">(\d+)%</span>', row)
    assert correct.groups() == ("bad", "33"), "1 of 3 matches"
    methods = re.search(r'data-label="Methods">(.*?)</td>', row).group(1)
    assert "Still" in methods and "Title Card" in methods


def test_a_series_with_something_to_fix_opens_on_it_and_one_without_on_all(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write_files(verify_file)
    page = _text(client.get("/verify/77"))
    row = 'data-label="Episode"><span class="mono">3x23</span>'
    assert row not in page, "the match is left out"
    assert re.search(r'<details class="region season-region" id="season-3" open>', page)
    store = state.Store(verify_file, clock=lambda: NOW)
    store.data["series"][77]["counts"] = {v.MATCHES: 3, v.LOOKS_LIKE: 0, v.SUBTITLES_ARE: 0,
                                          v.CANT_TELL: 0}
    store.save()
    assert row in _text(client.get("/verify/77"))


def test_in_all_a_season_with_nothing_to_fix_ships_closed_unless_it_is_the_only_one(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    results = state.read_results(state.results_path(verify_file, 77))
    results["seasons"][1] = {**results["seasons"][3], "episodes": [
        e for e in results["seasons"][3]["episodes"] if e["verdict"] == v.MATCHES]}
    state.write_results(state.results_path(verify_file, 77), results)
    page = _text(client.get("/verify/77?show=all"))
    assert re.search(r'id="season-1">', page) and re.search(r'id="season-3" open>', page)
    results["seasons"].pop(3)
    state.write_results(state.results_path(verify_file, 77), results)
    assert re.search(r'id="season-1" open>', _text(client.get("/verify/77?show=all")))


# ── Settings ─────────────────────────────────────────────────────────────────


def _stored(config_path):
    return ruamel.yaml.YAML(typ="safe").load(config_path.read_text(encoding="utf-8")).get("verify") or {}


def test_each_ways_mode_is_saved_and_one_not_a_mode_saves_nothing(settings_client):  # noqa: F811
    client, config_path = settings_client
    client.post("/settings/verify", data={"verify_enabled": "1", "method_still": "available",
                                          "method_audio": "off"})
    assert _stored(config_path) == {"enabled": True, "still": "available", "audio": "off"}
    before = config_path.read_bytes()
    got = client.post("/settings/verify", data={"verify_enabled": "1", "method_card": "on"})
    assert got.status_code == 400 and config_path.read_bytes() == before


def test_plex_sign_out_is_in_the_row_with_its_status(settings_client, tmp_path, monkeypatch):  # noqa: F811
    from reefarr import plexauth
    client, _ = settings_client
    monkeypatch.setattr(plexauth, "status", lambda path, env=None: {
        "from_env": False, "signed_in": True, "server": "PlexServer"})
    page = _text(client.get("/settings"))
    (row,) = re.findall(r'<form method="post" action="/settings/plex/sign-out" class="status-row">(.*?)</form>',
                        page, re.S)
    assert "PlexServer" in row and "Sign Out</button>" in row
