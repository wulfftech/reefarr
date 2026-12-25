"""The Episode verification page, a series' page, what each button leaves, and the Settings block.

Both pages read config.yml and verification's files and ask Sonarr nothing. Every button leaves
an ask for the verify container, refuses while it is switched off, and asks only about a series
(or a season with files) the container listed from Sonarr. A picture is served only when the
series' results list it, from a name built of an episode id and one word.
"""

from __future__ import annotations

import datetime as dt
import re

import pytest
import ruamel.yaml

import reefarr.config as config_mod
from reefarr.verify import state
from reefarr.verify import verdict as v
from reefarr.web import verifypage
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401

NOW = dt.datetime.now(dt.timezone.utc)


def _client(settings_client, tmp_path, block="enabled: true"):  # noqa: F811
    client, config_path = settings_client
    verify_file = tmp_path / "state" / ".verify.json"
    text = config_path.read_text(encoding="utf-8")
    config_path.write_text(text + f"\nverify_file: {verify_file.as_posix()}\nverify:\n  {block}\n",
                           encoding="utf-8")
    return client, config_path, verify_file


KIND = {"verdict": v.MATCHES, "other": None, "own": 9.2, "best": 1.1, "sure": True}


def _episode(eid, ident, verdict=v.MATCHES, other=None, other_id=None, basis=("still",),
             pictures=("still", "frame")):
    return {"episode_id": eid, "ident": ident, "title": f"Title {ident}", "file_id": 900 + eid,
            "verdict": verdict, "basis": list(basis), "other": other, "other_id": other_id,
            "other_title": "The Good Samaritan" if other else "",
            "still": KIND, "subtitles": None, "audio": None, "audio_said": "", "frames_said": "",
            "description": "Jerry and George rent a limo at the airport.",
            "found": ["limo", "airport"], "pictures": list(pictures),
            "subtitle_file": {"name": f"{ident}.en.srt", "size": 40, "mtime": 5}}


def _write(verify_file, st="idle", check=False, subtitles_alone=True):
    store = state.Store(verify_file, clock=lambda: NOW)
    store.data["library"] = [{"id": 77, "title": "Seinfeld", "seasons": [1, 3]},
                             {"id": 78, "title": "Arthur", "seasons": [1]}]
    store.data["library_at"] = NOW.isoformat()
    store.data["series"][77] = {"title": "Seinfeld", "checked": NOW.isoformat(), "seasons": [3],
                                "counts": {v.MATCHES: 1, v.LOOKS_LIKE: 1, v.SUBTITLES_ARE: 1,
                                           v.CANT_TELL: 0}, "by_subtitles": 1}
    if check:
        store.data["check"] = {"series_id": 77, "season": 3, "asked": NOW.isoformat(),
                               "title": "Seinfeld", "phase": "speech", "started": NOW.isoformat(),
                               "at_season": 3, "done": 4, "of": 18}
    store.state(st, "Seinfeld: season 3, speech-to-text 5 of 18" if check else "")
    store.say("Seinfeld: checked; 1 match, 2 to look at, 0 can't tell")
    state.write_results(state.results_path(verify_file, 77), {"title": "Seinfeld", "seasons": {
        3: {"checked": NOW.isoformat(), "stt": "used", "episodes": [
            _episode(519, "3x19", v.SUBTITLES_ARE, "3x20", 520, basis=("audio",)),
            _episode(506, "3x06", v.LOOKS_LIKE, "3x22", 522, pictures=("still", "frame", "xframe")),
            _episode(523, "3x23", basis=("subtitles",) if subtitles_alone else ("still",))]}}})
    folder = state.pictures_dir(verify_file)
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("519-still", "519-frame", "506-still", "506-frame", "506-xframe", "522-still",
                 "523-still", "523-frame"):
        (folder / f"{name}.jpg").write_bytes(b"\xff\xd8jpeg")


def _text(resp):
    return resp.get_data(as_text=True)


def _facts(page):
    """The value cells of the page's facts table, in order: on /verify, Now and Speech-to-text."""
    table = page.split('<table class="facts">', 1)[1].split("</table>", 1)[0]
    return re.findall(r'<td data-label="[^"]*">(.*?)</td></tr>', table, re.S)


def _rows(page, *having):
    """The table rows holding every one of `having`. A verification episode is two rows, its
    title and synopsis (tr.ep-title) and its evidence under it, and counts as one."""
    rows, merged = re.findall(r"<tr(?: class=\"([^\"]*)\")?>(.*?)</tr>", page, re.S), []
    for i, (cls, body) in enumerate(rows):
        if "ep-data" in cls.split():
            continue
        if "ep-title" in cls.split() and i + 1 < len(rows):
            body += rows[i + 1][1]
        merged.append(body)
    return [r for r in merged if all(h in r for h in having)]


def _numbers(markup):
    """The numbers in a piece of the page, leaving out its relative times ("3 weeks ago")."""
    markup = re.sub(r"<time[^>]*>.*?</time>", " ", markup, flags=re.S)
    return re.findall(r"\d+", re.sub(r"<[^>]+>", " ", markup))


def _cells(row):
    return re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)


def _cell(row, label):
    """A row's cell by the header it is under, for a table whose first column is the box to tick
    only when a row of the season can be reimported."""
    return re.search(rf'<td[^>]*data-label="{label}"[^>]*>(.*?)</td>', row, re.S).group(1)


def _tip(markup):
    """The hover of every title-bearing piece of `markup`, a line a list entry, unescaped."""
    import html
    return [line for t in re.findall(r'title="([^"]*)"', markup) for line in html.unescape(t).split("\n")]


def _asks(verify_file):
    return state.pending_asks(state.asks_path(verify_file))


# ── /verify ──────────────────────────────────────────────────────────────────


def test_the_page_says_what_it_is_doing_and_lists_what_it_checked(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file, st="checking", check=True)
    page = _text(client.get("/verify"))
    assert "Seinfeld: season 3, speech-to-text 5 of 18" in page
    assert 'http-equiv="refresh"' in page
    assert re.search(r'<option value="77"[^>]*>Seinfeld</option>', page)
    assert re.search(r'<option value="78"[^>]*>Arthur</option>', page)
    (checked,) = _rows(page, ">Seinfeld</a>", 'class="num"')
    assert _numbers(_cell(checked, "Episodes")) == ["3"], "every episode judged, matches and the rest"
    matches = _cell(checked, "Matches")
    assert _numbers(matches.split('<span class="hint">', 1)[1]) == ["1"], "1 by subtitles alone"
    (going,) = _rows(page, ">Seinfeld</a>", "pill-new")
    now = _cells(going)[-1]
    assert "speech" in now and _numbers(now) == ["3", "4", "18"], "its season, phase and how far"


def test_the_checked_table_carries_the_counts_with_no_line_repeating_them(settings_client, tmp_path):  # noqa: F811
    """A line above the table totalled what its rows say."""
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    page = _text(client.get("/verify"))
    checked = page.split("<h2>Checked</h2>", 1)[1].split("<table", 1)[0]
    assert "<p" not in checked, "nothing between the heading and its table"
    series = _text(client.get("/verify/77?show=all"))
    assert _numbers(re.search(r'data-label="Found">(.*?)</td>', series, re.S).group(1))[0] == "3"


def test_the_speech_to_text_line_follows_the_address(settings_client, tmp_path):  # noqa: F811
    client, config_path, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    off = _facts(_text(client.get("/verify")))[1]
    config_path.write_text(config_path.read_text(encoding="utf-8").replace(
        "verify:\n  enabled: true", "verify:\n  enabled: true\n  stt_url: http://192.0.2.10:8610"),
        encoding="utf-8")
    assert _facts(_text(client.get("/verify")))[1] != off


def test_the_speech_to_text_state_is_a_pill_and_a_link_to_change_it(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    cell = _facts(_text(client.get("/verify")))[1]

    assert 'class="pill' in cell
    assert "settings#verify" in cell or "#verify" in cell, "and the link to change it"
    assert len(re.sub(r"<[^>]+>", "", cell).split()) <= 3, "nothing but the state and the link in the cell"


def test_the_page_draws_with_nothing_written(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    page = _text(client.get("/verify"))
    never = _facts(page)[0]
    assert 'class="pill' not in never and 'http-equiv="refresh"' not in page
    assert 'id="verify-series"' not in page, "no picker with nothing listed to pick"
    _write(verify_file)
    page = _text(client.get("/verify"))
    assert _facts(page)[0] != never and 'id="verify-series"' in page


def test_the_page_says_when_it_is_switched_off(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path, block="enabled: false")
    _write(verify_file, st="off")
    now = _facts(_text(client.get("/verify")))[0]
    assert '<use href="#i-minus">' in now and 'href="/settings#verify"' in now, \
        "off, and where it is switched on"


# ── a series' page ───────────────────────────────────────────────────────────


def test_a_series_page_puts_what_to_fix_first_with_its_evidence(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    page = _text(client.get("/verify/77?show=all"))
    assert "<h1>Seinfeld</h1>" in page
    order = [page.index(i) for i in ("3x06", "3x19", "3x23")]
    assert order == sorted(order), "looks like first, then subtitles, then matches"
    assert "/verify/77/picture/506/xframe" in page and "/verify/77/picture/522/other" in page
    season = page.split('name="season"', 1)[1].split("</select>", 1)[0]
    assert re.findall(r'<option value="(\d+)"', season) == ["1", "3"], "the seasons Sonarr listed"
    assert re.findall(r'<option value="([^"]*)"', season)[0] == "", "the whole series first"
    assert re.findall(r'<option value="([^"]*)"[^>]*\bselected', season) == [""], "and chosen"


def test_with_mismatches_alone_shown_the_season_select_has_only_their_seasons(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    season = _text(client.get("/verify/77?show=problems")).split('name="season"', 1)[1].split("</select>", 1)[0]
    assert re.findall(r'<option value="([^"]*)"', season) == ["", "3"]


def test_a_match_by_its_subtitle_file_alone_is_marked_apart(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)

    def method(subtitles_alone):
        _write(verify_file, subtitles_alone=subtitles_alone)
        (row,) = _rows(_text(client.get("/verify/77?show=all")), '<span class="mono">3x23</span>')
        return _cell(row, "Method")

    # the Method column says what a match rests on; the subtitle file alone is not the still
    assert method(True) != method(False)


def test_only_what_to_fix_leaves_out_the_matches(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    page = _text(client.get("/verify/77?show=problems"))
    assert "3x06" in page and "3x19" in page
    assert not _rows(page, '<span class="mono">3x23</span>')
    assert _text(client.get("/verify/77?show=<script>")).count("<script>") == \
        _text(client.get("/verify/77?show=all")).count("<script>")


def test_a_series_nothing_knows_is_not_found(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    assert client.get("/verify/99").status_code == 404
    assert client.get("/verify/78").status_code == 200


def test_the_synopsis_is_drawn_as_written_with_nothing_marked_and_its_markup_escaped(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    path = state.results_path(verify_file, 77)
    got = state.read_results(path)
    for e in got["seasons"][3]["episodes"]:
        e.update(description="Jerry's limo, the <b>LIMO</b> and a limousine.", found=["limo", "jerry"])
    state.write_results(path, got)
    page = _text(client.get("/verify/77?show=all"))
    assert "<mark" not in page
    assert "Jerry&#39;s limo, the &lt;b&gt;LIMO&lt;/b&gt; and a limousine." in page


# ── the buttons ──────────────────────────────────────────────────────────────


def test_checking_a_picked_series_leaves_an_ask(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    resp = client.post("/verify/check", data={"series_id": "78"})
    assert resp.status_code == 303 and resp.headers["Location"].endswith("/verify?done=check")
    assert _asks(verify_file)["check"] == ["78"]


@pytest.mark.parametrize("series_id", ["99", "007", " 78", "78.0", "", "x"])
def test_a_series_it_hasnt_listed_is_not_asked_about(settings_client, tmp_path, series_id):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    resp = client.post("/verify/check", data={"series_id": series_id})
    assert resp.headers["Location"].endswith("/verify?done=unknown")
    assert _asks(verify_file)["check"] == []


def test_a_season_is_asked_only_when_it_was_listed_with_files(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    assert client.post("/verify/77/check", data={"season": "3"}).headers["Location"].endswith(
        "/verify/77?done=check")
    for bad in ("2", "03", "-1", "3x", "99999"):
        assert client.post("/verify/77/check", data={"season": bad}).headers["Location"].endswith(
            "/verify/77?done=unknown")
    assert client.post("/verify/77/check").headers["Location"].endswith("/verify/77?done=check")
    assert sorted(_asks(verify_file)["check"]) == ["77", "77:3"]


def test_the_season_selects_all_asks_for_the_whole_series(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    assert client.post("/verify/77/check", data={"season": ""}).headers["Location"].endswith(
        "/verify/77?done=check")
    assert _asks(verify_file)["check"] == ["77"]


def test_nothing_is_asked_while_it_is_switched_off(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path, block="enabled: false")
    _write(verify_file)
    assert client.post("/verify/check", data={"series_id": "78"}).headers["Location"].endswith(
        "/verify?done=off")
    assert client.post("/verify/77/stop").headers["Location"].endswith("/verify/77?done=off")
    assert not any(_asks(verify_file).values())


def test_stop_leaves_an_ask(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file, check=True)
    assert client.post("/verify/77/stop").headers["Location"].endswith("/verify/77?done=stop")
    assert _asks(verify_file)["stop"] == ["77"]


def test_open_goes_to_the_series_page_and_nowhere_else(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _client(settings_client, tmp_path)
    resp = client.get("/verify/open?series_id=77")
    assert resp.status_code == 303 and resp.headers["Location"].endswith("/verify/77")
    assert client.get("/verify/open?series_id=//evil.example").status_code == 404


# ── the pictures ─────────────────────────────────────────────────────────────


def test_a_picture_is_served_only_when_the_results_list_it(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    ok = client.get("/verify/77/picture/506/xframe")
    assert ok.status_code == 200 and ok.mimetype == "image/jpeg"
    # a picture on disk that the results don't list for that episode is not served either
    (state.pictures_dir(verify_file) / "519-xframe.jpg").write_bytes(b"\xff\xd8jpeg")
    assert client.get("/verify/77/picture/519/xframe").status_code == 404
    assert client.get("/verify/77/picture/506/..").status_code == 404
    assert client.get("/verify/77/picture/506/still.jpg").status_code == 404
    assert client.get("/verify/78/picture/506/still").status_code == 404
    # another episode's still, only when some episode's verdict names it
    assert client.get("/verify/77/picture/522/other").status_code == 200
    assert client.get("/verify/77/picture/506/other").status_code == 404


def test_a_listed_picture_that_isnt_there_is_not_found(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    (state.pictures_dir(verify_file) / "523-frame.jpg").unlink()
    assert client.get("/verify/77/picture/523/frame").status_code == 404


# ── the Settings block ───────────────────────────────────────────────────────


def _stored(config_path):
    return ruamel.yaml.YAML(typ="safe").load(config_path.read_text(encoding="utf-8")).get("verify") or {}


def test_the_block_is_saved_and_the_loader_reads_it_back(settings_client):  # noqa: F811
    client, config_path = settings_client
    resp = client.post("/settings/verify", data={"verify_enabled": "1",
                                                 "stt_url": "http://192.0.2.10:8610/"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/settings?block=verify")
    assert _stored(config_path) == {"enabled": True, "stt_url": "http://192.0.2.10:8610"}
    loaded = config_mod.Config.load(config_path).verify
    assert (loaded.enabled, loaded.stt_url) == (True, "http://192.0.2.10:8610")
    assert 'value="http://192.0.2.10:8610"' in _text(client.get("/settings"))


def test_a_form_nobody_filled_in_writes_nothing(settings_client):  # noqa: F811
    client, config_path = settings_client
    before = config_path.read_bytes()
    client.post("/settings/verify", data={"stt_url": ""})
    assert config_path.read_bytes() == before


@pytest.mark.parametrize("url, said", [
    ("http://me:secret@192.0.2.10:8610", "verify.stt_url has a login in it"),
    ("javascript:alert(1)", "verify.stt_url isn't an http:// or https:// address"),
])
def test_an_address_the_loader_would_refuse_writes_nothing(settings_client, url, said):  # noqa: F811
    client, config_path = settings_client
    before = config_path.read_bytes()
    resp = client.post("/settings/verify", data={"verify_enabled": "1", "stt_url": url})
    assert resp.status_code == 400
    page = _text(resp)
    assert said.replace("'", "&#39;") in page and "secret" not in page
    assert config_path.read_bytes() == before


# ── title cards ──────────────────────────────────────────────────────────────


def test_a_title_card_is_drawn_with_what_it_read_and_its_picture(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    results = state.read_results(state.results_path(verify_file, 77))
    results["seasons"][3]["cards"] = "read"
    row = results["seasons"][3]["episodes"][2]
    row["card"] = {"verdict": v.MATCHES, "other": None, "own": 0.94, "best": 0.31, "sure": False,
                   "text": "Tomato Time", "at": 62.0}
    row["pictures"] = [*row["pictures"], "card"]
    row["basis"] = ["still", "card"]
    state.write_results(state.results_path(verify_file, 77), results)
    (state.pictures_dir(verify_file) / "523-card.jpg").write_bytes(b"\xff\xd8jpeg")
    page = _text(client.get("/verify/77?show=all"))
    (shown,) = _rows(page, '<span class="mono">3x23</span>')
    tip = " ".join(_tip(_cell(shown, "Title Card")))
    assert "Tomato Time" in tip and "1:02" in tip, "what it read, and where"
    assert {"94", "31"} <= set(re.findall(r"\d+", tip)), "the own title's share and the best other's"
    assert "/picture/523/card" in shown
    assert client.get("/verify/77/picture/523/card").status_code == 200


def test_the_name_a_card_gives_is_set_beside_the_name_the_library_has(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    results = state.read_results(state.results_path(verify_file, 77))
    row = results["seasons"][3]["episodes"][2]
    row["file"] = "Show - S03E23 - Tomato Time.mkv"
    row["card"] = {"verdict": v.MATCHES, "other": None, "own": 0.94, "best": 0.31, "sure": False,
                   "text": "Tomato Tyme", "at": 62.0}
    state.write_results(state.results_path(verify_file, 77), results)
    page = _text(client.get("/verify/77?show=all"))
    (cell,) = _rows(page, '<span class="mono">3x23</span>')
    assert "Show - S03E23 - Tomato Time.mkv" in cell and "Tomato Tyme" in cell


def test_a_card_that_disagrees_with_the_rest_still_says_what_it_read(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    results = state.read_results(state.results_path(verify_file, 77))
    row = results["seasons"][3]["episodes"][2]
    row["verdict"], row["other"], row["other_title"] = v.CANT_TELL, None, ""
    row["card"] = {"verdict": v.LOOKS_LIKE, "other": "3x07", "own": 0.2, "best": 0.97, "sure": True,
                   "text": "Tomato Tyme", "at": 62.0}
    state.write_results(state.results_path(verify_file, 77), results)
    page = _text(client.get("/verify/77?show=all"))
    (cell,) = _rows(page, '<span class="mono">3x23</span>')
    episode = _cell(cell, "Episode")
    assert "Tomato Tyme" in episode and "3x07" in episode


def test_a_card_that_is_in_the_results_but_not_listed_is_not_served(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    (state.pictures_dir(verify_file) / "523-card.jpg").write_bytes(b"\xff\xd8jpeg")
    assert client.get("/verify/77/picture/523/card").status_code == 404


def test_the_title_card_setting_is_saved_and_loaded(settings_client):  # noqa: F811
    client, config_path = settings_client
    client.post("/settings/verify", data={"verify_enabled": "1", "method_card": "default"})
    assert _stored(config_path) == {"enabled": True, "title_cards": "default"}
    assert config_mod.Config.load(config_path).verify.methods["card"] == "default"
    assert re.search(r'<option value="default" selected>', _text(client.get("/settings")).split(
        'name="method_card"', 1)[1].split("</select>", 1)[0])
    client.post("/settings/verify", data={"verify_enabled": "1", "method_card": "off"})
    assert config_mod.Config.load(config_path).verify.title_cards is False


def test_the_openrouter_gap_is_saved_and_loaded_and_blank_is_the_default(settings_client):  # noqa: F811
    client, config_path = settings_client
    client.post("/settings/verify", data={"verify_enabled": "1", "openrouter_gap": "2.5"})
    assert _stored(config_path)["openrouter_gap"] == 2.5
    assert config_mod.Config.load(config_path).verify.openrouter_gap == 2.5
    assert 'value="2.5"' in _text(client.get("/settings"))
    client.post("/settings/verify", data={"verify_enabled": "1", "openrouter_gap": "4"})
    assert _stored(config_path)["openrouter_gap"] == 4
    client.post("/settings/verify", data={"verify_enabled": "1", "openrouter_gap": ""})
    assert _stored(config_path).get("openrouter_gap", 0) == 0
    assert config_mod.Config.load(config_path).verify.openrouter_gap == 0


@pytest.mark.parametrize("typed", ["-1", "61", "nan", "soon"])
def test_an_openrouter_gap_out_of_range_saves_nothing(settings_client, typed):  # noqa: F811
    client, config_path = settings_client
    client.post("/settings/verify", data={"verify_enabled": "1", "openrouter_gap": "3"})
    resp = client.post("/settings/verify", data={"verify_enabled": "1", "openrouter_gap": typed,
                                                 "verify_title_cards": "1"})
    assert resp.status_code == 400
    assert _stored(config_path) == {"enabled": True, "openrouter_gap": 3}


def test_an_openrouter_gap_the_loader_will_not_take_is_refused_by_name():
    with pytest.raises(SystemExit, match="openrouter_gap"):
        config_mod._verify_block({"openrouter_gap": 99})
    with pytest.raises(SystemExit, match="openrouter_gap"):
        config_mod._verify_block({"openrouter_gap": "3"})
    assert config_mod._verify_block({}).openrouter_gap == 0
    assert config_mod._verify_block({"openrouter_gap": 0.5}).openrouter_gap == 0.5


def test_the_series_list_box_is_named_by_the_label_above_it(settings_client, tmp_path):  # noqa: F811
    """The label is the filter box's; the list box beside it had no name for a screen reader."""
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    page = _text(client.get("/verify"))
    (select,) = re.findall(r'<select name="series_id" id="verify-series"[^>]*>', page)
    (named,) = re.findall(r'aria-labelledby="([^"]+)"', select)
    assert re.search(rf'<label [^>]*id="{named}"[^>]*>', page)


# ── the log, a page at a time ────────────────────────────────────────────────


def _logged(verify_file, n):
    """The store's log as n lines, "line 0" the newest."""
    store = state.Store(verify_file, clock=lambda: NOW)
    store.data["log"] = [{"at": NOW.isoformat(), "line": f"line {i}"} for i in range(n)]
    store.save()


def _log_lines(page):
    log = page.split('<h2 id="log">Log</h2>', 1)[1].split("</table>", 1)[0]
    return [int(n) for n in re.findall(r'data-label="What">line (\d+)<', log)]


def _pager(page):
    nav = re.search(r'<nav class="pages" aria-label="Log Pages">(.*?)</nav>', page, re.S)
    return dict((label, int(n)) for n, label in re.findall(r'href="/verify\?page=(\d+)#log">(\w+)<', nav.group(1))) if nav else None


def test_the_log_is_drawn_a_page_at_a_time_newest_first(settings_client, tmp_path):  # noqa: F811
    from reefarr.web import verifypage
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    _logged(verify_file, 60)
    size = verifypage.LOG_PAGE
    first = _text(client.get("/verify"))
    assert _log_lines(first) == list(range(size))
    assert _pager(first) == {"Next": 2, "Last": 3}
    second = _text(client.get("/verify?page=2"))
    assert _log_lines(second) == list(range(size, 2 * size))
    assert _pager(second) == {"Previous": 1, "Next": 3}
    last = _text(client.get("/verify?page=3"))
    assert _log_lines(last) == list(range(2 * size, 60))
    assert _pager(last) == {"First": 1, "Previous": 2}


@pytest.mark.parametrize("asked", ["99", "0", "-1", "x", "1e3", ""])
def test_a_page_past_either_end_or_not_a_number_is_the_nearest_page(settings_client, tmp_path, asked):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    _logged(verify_file, 60)
    lines = _log_lines(_text(client.get(f"/verify?page={asked}")))
    assert lines in (list(range(25)), list(range(50, 60)))


def test_one_page_of_log_has_no_pager(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    _write(verify_file)
    _logged(verify_file, 10)
    page = _text(client.get("/verify"))
    assert _log_lines(page) == list(range(10)) and _pager(page) is None


def test_the_store_keeps_more_log_than_one_page(tmp_path):
    from reefarr.web import verifypage
    store = state.Store(tmp_path / ".verify.json", clock=lambda: NOW)
    for i in range(state.LOG_KEPT + 5):
        store.data["log"].insert(0, {"at": NOW.isoformat(), "line": f"x{i}"})
    store.say("newest")
    got = state.read(tmp_path / ".verify.json")["log"]
    assert len(got) == state.LOG_KEPT and got[0]["line"] == "newest"
    assert state.LOG_KEPT >= 10 * verifypage.LOG_PAGE
