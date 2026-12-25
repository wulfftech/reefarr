"""Reimport on a series' page and its route: which rows get a box and a target, what the
route accepts of a hostile form, and what it leaves for the verify container.

The page reads results and writes asks; it asks Sonarr nothing, so the targets it offers and
accepts are the ones the results name: the season's roster, or the episodes its rows name.
"""

from __future__ import annotations

import re

import pytest

from reefarr.verify import state
from reefarr.verify import verdict as v
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import NOW, _asks, _cell, _client, _rows, _text, _write
from test_web import web_client  # noqa: F401

# _write's season 3: 3x19 (file 1419) has another episode's subtitles, 3x06 (file 1406) looks like
# 3x22 and 3x23 matches. Only 3x06 can be reimported


def _page(client):
    return _text(client.get("/verify/77?show=all"))


def _row(page, ident):
    (row,) = _rows(page, f'data-label="Episode"><span class="mono">{ident}</span>')
    return row


def _setup(settings_client, tmp_path):  # noqa: F811
    client, config_path, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    return client, verify_file


def _post(client, data, series=77):
    return client.post(f"/verify/{series}/reimport", data=data)


def _results(verify_file, edit):
    path = state.results_path(verify_file, 77)
    got = state.read_results(path)
    edit(got["seasons"][3])
    state.write_results(path, got)


# ── the page ─────────────────────────────────────────────────────────────────


def test_only_a_row_that_looks_like_another_episode_has_a_box_and_a_target(settings_client, tmp_path):  # noqa: F811
    client, _ = _setup(settings_client, tmp_path)
    page = _page(client)
    looks = _row(page, "3x06")
    assert re.findall(r'<input type="checkbox" class="pick-box" name="move" value="(\d+)"', looks) == ["1406"]
    for ident in ("3x19", "3x23"):
        row = _row(page, ident)
        assert 'name="move"' not in row and "<select" not in row
        assert len(re.findall(r'<td class="pick"[^>]*></td>', row)) == 1, "an empty first cell"
    # the suggested episode is the one chosen, and the row's own is not offered
    (select,) = re.findall(r'<select name="target-1406-506".*?</select>', looks, re.S)
    options = re.findall(r'<option value="(\d+)"( selected)?>', select)
    assert ("522", " selected") in options and [o for o, _ in options if o == "506"] == []
    assert {o for o, sel in options if sel} == {"522"}
    assert {"519", "523"} <= {o for o, _ in options}, "the season's other episodes, to override with"


def test_a_season_has_one_form_one_button_and_a_select_all_box_that_script_shows(settings_client, tmp_path):  # noqa: F811
    client, _ = _setup(settings_client, tmp_path)
    page = _page(client)
    assert len(re.findall(r'<form method="post" action="/verify/77/reimport" class="picks"[^>]*>', page)) == 1
    assert page.count('class="pick-act"') == 1
    assert len(re.findall(r'<th class="pick"><input type="checkbox" class="pick-all"', page)) == 1
    # the form holds the table, so what is ticked and picked is what posts
    form = re.split(r'class="picks"[^>]*>', page, maxsplit=1)[1].split("</form>", 1)[0]
    assert '<table class="verify">' in form and 'name="target-1406-506"' in form


def test_a_season_with_nothing_to_reimport_has_no_form_and_no_extra_column(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)

    def none_look_like(season):
        for e in season["episodes"]:
            if e["verdict"] == v.LOOKS_LIKE:
                e["verdict"], e["other"], e["other_id"] = v.CANT_TELL, None, None
    _results(verify_file, none_look_like)
    page = _page(client)
    assert 'class="pick"' not in page and "/verify/77/reimport" not in page
    table = page.split('<table class="verify">', 1)[1]
    evidence = re.search(r'<tr class="ep-data">(.*?)</tr>', table, re.S).group(1)
    # the Episode cell spans an episode's title row and its evidence row
    assert len(re.findall(r"<th>", table.split("</thead>", 1)[0])) == 1 + len(re.findall(r"<td", evidence)), \
        "a column for each cell of a row, and none for a box"


def test_a_row_an_earlier_version_marked_reimported_is_not_drawn(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    _results(verify_file, lambda s: s["episodes"][1].update(
        reimported={"to": "3x22", "at": NOW.isoformat()}))
    page = _page(client)
    assert _rows(page, 'data-label="Episode"><span class="mono">3x06</span>') == []
    assert "/verify/77/reimport" not in page, "nothing left to select, so no form"


def test_a_running_job_is_the_nows_pill_and_step_and_the_page_refreshes(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    store = state.Store(verify_file, clock=lambda: NOW)
    store.reimport(series_id=77, title="Seinfeld", state="running", step="hold",
                   said="copying 1 of 2 to staging", started=NOW.isoformat(), moves=[], report=[])
    page = _page(client)
    assert 'http-equiv="refresh"' in page
    now = re.search(r'<td data-label="Now">(.*?)</td>', page, re.S).group(1)
    assert "pill-new" in now and "copying 1 of 2" in now
    # another series' page does not show it
    assert 'http-equiv="refresh"' not in _text(client.get("/verify/78"))


def test_a_stopped_job_says_which_episode_has_which_file_and_where_the_copies_are(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    store = state.Store(verify_file, clock=lambda: NOW)
    store.reimport(series_id=77, title="Seinfeld", state="stopped", step="import",
                   said="Sonarr's import failed", started=NOW.isoformat(), moves=[],
                   report=["3x06 has file 4001", "the copies are in /staging/.reimport/77-9"])
    page = _page(client)
    cell = re.search(r'<td data-label="Reimport">(.*?)</td>', page, re.S).group(1)
    assert "pill-failed" in cell and "3x06 has file 4001" in cell and "/staging/.reimport/77-9" in cell
    assert 'http-equiv="refresh"' not in page


# ── the route ────────────────────────────────────────────────────────────────


def _no_ask(verify_file):
    assert _asks(verify_file)["reimport"] == []


def test_a_ticked_row_leaves_one_ask_with_its_suggested_target(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    resp = _post(client, {"move": "1406", "target-1406": "522"})
    assert resp.status_code == 303 and resp.headers["Location"].endswith("/verify/77?done=reimport")
    assert _asks(verify_file)["reimport"] == ["77:1406:522"]
    assert state.parse_reimport("77:1406:522") == (77, [(1406, [522])])


def test_the_target_may_be_another_episode_of_the_season_and_defaults_to_the_suggested(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    _post(client, {"move": "1406", "target-1406": "523"})
    assert _asks(verify_file)["reimport"] == ["77:1406:523"]
    _post(client, {"move": "1406"})
    assert _asks(verify_file)["reimport"][-1] == "77:1406:522"


def test_nothing_ticked_leaves_no_ask_and_says_so(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    resp = _post(client, {"target-1406": "522"})
    assert resp.headers["Location"].endswith("?done=none")
    _no_ask(verify_file)


def test_switched_off_it_leaves_nothing_and_says_so(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path, block="enabled: false")
    _write(verify_file)
    resp = _post(client, {"move": "1406", "target-1406": "522"})
    assert resp.headers["Location"].endswith("?done=off")
    _no_ask(verify_file)


@pytest.mark.parametrize("form", [
    {"move": "1406x"}, {"move": "-1406"}, {"move": "01406"}, {"move": " 1406"}, {"move": "1406 "},
    {"move": "\u0669\u0660\u0666"}, {"move": "9" * 40}, {"move": ""}, {"move": "1406:522"},
    {"move": "1406,907"}, {"move": "../1406"},
    # a file that is not on a row that looks like another episode: a match, subtitles, unknown
    {"move": "1423"}, {"move": "1419"}, {"move": "999999"},
    # a target that is not offered, is the row's own episode, or is not an id
    {"move": "1406", "target-1406": "999"}, {"move": "1406", "target-1406": "506"},
    {"move": "1406", "target-1406": "5x"}, {"move": "1406", "target-1406": ""},
    {"move": "1406", "target-1406": "0522"}, {"move": "1406", "target-1406": "522,523"},
    {"move": "1406", "target-1406": "-1"},
])
def test_a_hostile_form_leaves_nothing(settings_client, tmp_path, form):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    resp = _post(client, form)
    assert resp.status_code == 303 and re.search(r"\?done=(invalid|none)$", resp.headers["Location"])
    _no_ask(verify_file)


def test_a_file_twice_or_two_files_for_one_episode_leave_nothing(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    assert _post(client, {"move": ["1406", "1406"], "target-1406": "523"}).headers["Location"].endswith("invalid")
    # a second looks-like row onto the same target
    _results(verify_file, lambda s: s["episodes"][0].update(
        verdict=v.LOOKS_LIKE, other="3x22", other_id=522))
    assert _post(client, {"move": ["1406", "1419"], "target-1406": "522",
                          "target-1419": "522"}).headers["Location"].endswith("invalid")
    _no_ask(verify_file)


def test_a_swap_is_one_ask_with_both_pairs(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    _results(verify_file, lambda s: s["episodes"].__setitem__(0, {
        **s["episodes"][0], "verdict": v.LOOKS_LIKE, "other": "3x06", "other_id": 506}))
    _post(client, {"move": ["1406", "1419"], "target-1406": "519", "target-1419": "506"})
    assert _asks(verify_file)["reimport"] == ["77:1406:519,1419:506"]


def test_more_than_the_cap_leaves_nothing(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    resp = _post(client, {"move": [str(1000 + n) for n in range(state.MAX_MOVES + 1)]})
    assert resp.headers["Location"].endswith("?done=invalid")
    _no_ask(verify_file)


def test_a_season_with_no_roster_offers_the_episodes_its_rows_name_and_one_with_it_offers_those(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    _results(verify_file, lambda s: s.update(roster=[
        {"episode_id": 506, "ident": "3x06", "title": "A"}, {"episode_id": 522, "ident": "3x22", "title": "B"},
        {"episode_id": 530, "ident": "3x30", "title": "A Missing One"}]))
    page = _page(client)
    assert 'value="530"' in page, "an episode with no file is a target"
    _post(client, {"move": "1406", "target-1406": "530"})
    assert _asks(verify_file)["reimport"] == ["77:1406:530"]
    _post(client, {"move": "1406", "target-1406": "519"})
    assert _asks(verify_file)["reimport"] == ["77:1406:530"], "519 is not in the roster any more"


# ── the ask kind ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("key", [
    "77", "77:5", "77:1406", "77:1406:", "77::522", "77:1406:522,", "77:1406:522,1406:523",
    "77:1406:522,907:522", "0077:1406:522", "77:01406:522", "77:1406:522:1", " 77:1406:522", "77:1406:522\n",
    "77:1406:522," * 3, "77:" + ",".join(f"{900 + n}:{500 + n}" for n in range(state.MAX_MOVES + 1)),
    "99999999999:1406:522", "77:1406:99999999999", "-77:1406:522", None, 77, ["77:1406:522"],
])
def test_a_reimport_ask_that_is_not_what_the_page_writes_is_not_an_ask(tmp_path, key):
    path = tmp_path / ".verify-asks.json"
    assert state.ask_ok("reimport", key) is False
    assert state.ask(path, "reimport", key, NOW) is False and not path.exists()


def test_a_reimport_ask_at_the_cap_is_one_ask_and_one_too_many_is_refused(tmp_path):
    path = tmp_path / ".verify-asks.json"
    key = state.reimport_key(77, [(900 + n, 500 + n) for n in range(state.MAX_MOVES)])
    assert state.ask_ok("reimport", key) and len(key) < 2600
    for n in range(state.MAX_REIMPORT_ASKS):
        assert state.ask(path, "reimport", f"77:{n + 1}:{n + 2}", NOW)
    with pytest.raises(state.Full):
        state.ask(path, "reimport", key, NOW)
    assert len(state.pending_asks(path)["reimport"]) == state.MAX_REIMPORT_ASKS
    taken = state.take_asks(path)["reimport"]
    assert [k for k, _ in taken][0] == "77:1:2" and state.pending_asks(path)["reimport"] == []


def test_a_hundred_files_may_be_reimported_at_once_and_a_hundred_and_one_may_not(settings_client, tmp_path):  # noqa: F811
    client, verify_file = _setup(settings_client, tmp_path)
    rows = [{**_row_of(n)} for n in range(state.MAX_MOVES + 1)]
    state.write_results(state.results_path(verify_file, 77), {"title": "Seinfeld", "seasons": {
        3: {"checked": NOW.isoformat(), "stt": "off", "same_video": False,
            "roster": [{"episode_id": 5000 + n, "ident": "3x01", "title": ""}
                       for n in range(state.MAX_MOVES + 1)],
            "episodes": rows}}})
    asked = {"move": [str(4000 + n) for n in range(state.MAX_MOVES + 1)]}
    assert _post(client, asked).headers["Location"].endswith("?done=invalid")
    _no_ask(verify_file)
    asked["move"] = asked["move"][:state.MAX_MOVES]
    assert _post(client, asked).headers["Location"].endswith("?done=reimport")
    (key,) = _asks(verify_file)["reimport"]
    assert len(state.parse_reimport(key)[1]) == state.MAX_MOVES


def _row_of(n):
    from test_verify_page import _episode
    return {**_episode(3000 + n, "3x01", v.LOOKS_LIKE, "3x02", 5000 + n), "file_id": 4000 + n}
