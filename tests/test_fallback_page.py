"""The Quality fallback page, its Run now button, and its card on the Settings page.

The page reads config.yml and .fallback.json and asks Sonarr nothing. Whether the fallback is on
is config.yml's to say; what it is doing within that is the file's; and the file's age says
whether anybody is there to do it, because the container writes it at least once a minute.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import re

import pytest
import ruamel.yaml

import reefarr.config as config_mod
from reefarr import fallback
from reefarr import web as web_module
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401

NOW = dt.datetime.now(dt.timezone.utc)


def _iso(when):
    return when.isoformat(timespec="seconds")


def _client(settings_client, tmp_path, block="enabled: true"):  # noqa: F811
    client, config_path = settings_client
    state = tmp_path / "fallback.json"
    text = config_path.read_text(encoding="utf-8")
    config_path.write_text(text + f"\nfallback_file: {state.as_posix()}\nfallback:\n  {block}\n",
                           encoding="utf-8")
    return client, config_path, state


def _state(path, **fields):
    doc = {"state": "idle", "updated": _iso(NOW), "next_run": _iso(NOW + dt.timedelta(hours=5)),
           "progress": "", "run": None, "grabs": [], "episodes": [], "log": []}
    doc.update(fields)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _markup(resp) -> str:
    return resp.get_data(as_text=True)


def _facts(page: str) -> list[str]:
    """The value cells of the facts table, in order: Now, Settings, Stuck magnets, Stalled
    downloads, Left-behind torrents."""
    table = page.split('<table class="facts">', 1)[1].split("</table>", 1)[0]
    return re.findall(r'<td data-label="[^"]*">(.*?)</td></tr>', table, re.S)


def _sections(page: str) -> list[str]:
    """The page from each <h2> to the next, in order (after the <h1>: base.html's style sheet
    names an <h2> in a comment)."""
    return page.split("<h1>", 1)[1].split("<h2")[1:]


def _row(page: str, *having: str) -> str:
    """The one table row holding every one of `having`."""
    (row,) = [r for r in re.findall(r"<tr>(.*?)</tr>", page, re.S) if all(h in r for h in having)]
    return row


def _pill(markup: str) -> tuple[str, str]:
    """The (class, mark) of the first pill in `markup`."""
    return re.search(r'<span class="pill ?([^"]*)"><svg class="i"><use href="#i-([^"]+)">',
                     markup).groups()


def _boxes(page: str, kind: str) -> list[str]:
    """What each <p class="banner|note|error"> on the page holds."""
    return re.findall(rf'<p class="{kind}">(.*?)</p>', page, re.S)


# ── what it says it's doing ──────────────────────────────────────────────────


def test_never_started_offers_nothing(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _client(settings_client, tmp_path)
    page = _markup(client.get("/fallback"))
    now = _facts(page)[0]
    assert 'class="pill' not in now and "<time" not in now, "no state, and no time to give"
    assert "<button" not in page.split("<h1>", 1)[1]


def test_waiting_names_the_next_run_and_offers_run_now(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path)
    _state(state)
    page = _markup(client.get("/fallback"))
    now = _facts(page)[0]
    assert f'datetime="{_iso(NOW + dt.timedelta(hours=5))}" data-dir="future"' in now
    assert 'class="pill' not in now
    assert re.search(r'<button type="submit" >', page)


def test_off_is_config_ymls_to_say_whatever_the_file_last_said(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path, block="enabled: false")
    _state(state)
    now = _facts(_markup(client.get("/fallback")))[0]
    assert _pill(now) == ("", "minus") and 'href="/settings#fallback"' in now
    assert 'data-dir="future"' not in now, "no next run while it is off"


def test_a_file_gone_quiet_is_a_container_not_answering(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path)
    updated = _iso(NOW - dt.timedelta(hours=1))
    _state(state, updated=updated)
    now = _facts(_markup(client.get("/fallback")))[0]
    assert _pill(now) == ("pill-failed", "x") and f'datetime="{updated}"' in now, \
        "not answering, since the file's last write"


def test_a_run_going_shows_its_progress_and_reloads_itself(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path)
    _state(state, state="running", progress="searching 3 of 46: Bookish S02E03")
    page = client.get("/fallback").get_data(as_text=True)
    assert "searching 3 of 46: Bookish S02E03" in html.unescape(page)
    assert '<meta http-equiv="refresh" content="30">' in page
    _state(state)
    assert "http-equiv" not in client.get("/fallback").get_data(as_text=True)


def test_grabs_say_where_they_have_got_to(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path)
    grab = {"at": _iso(NOW), "episode_id": 11, "kind": "x264", "release": "Show.S07E01.h264",
            "series": "All Creatures", "code": "S07E01", "quality": "WEBDL-1080p",
            "size": 2_050_000_000, "indexer": "Indexer A", "dry_run": False}
    _state(state, grabs=[
        {**grab, "imported": None, "x265": None},
        {**grab, "episode_id": 12, "code": "S07E03", "imported": _iso(NOW), "x265": None},
        {**grab, "episode_id": 13, "code": "S07E04", "imported": _iso(NOW), "x265": _iso(NOW)},
        {**grab, "episode_id": 14, "code": "S07E05", "dry_run": True, "imported": None, "x265": None},
    ])
    page = _markup(client.get("/fallback"))
    pills = {}
    for code in ("S07E01", "S07E03", "S07E04", "S07E05"):
        row = _row(page, f'<span class="mono">{code}</span>')
        assert all(f in row for f in ("All Creatures", "Show.S07E01.h264", "WEBDL-1080p", "2.05"))
        pills[code] = _pill(row)
    assert pills == {"S07E01": ("", "down"), "S07E03": ("pill-x264", "clock"),
                     "S07E04": ("pill-x265", "check"), "S07E05": ("", "minus")}


def test_whats_still_missing_and_whats_waiting_are_listed_apart(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path)
    _state(state, episodes=[
        {"episode_id": 1, "outcome": "nothing", "series": "Loud House", "code": "S08E01",
         "title": "", "aired": _iso(NOW - dt.timedelta(days=9)), "detail": "no release of this "
         "episode on its own (14 results, all other episodes, packs or other shows)"},
        {"episode_id": 2, "outcome": "grace", "series": "Harbour", "code": "S10E02",
         "title": "Part Two", "aired": _iso(NOW - dt.timedelta(days=1)),
         "allowed": _iso(NOW + dt.timedelta(days=2))},
    ])
    sections = _sections(_markup(client.get("/fallback")))
    (stuck,) = [s for s in sections if "Loud House" in s]
    (waiting,) = [s for s in sections if "Harbour" in s]
    assert sections.index(stuck) < sections.index(waiting)
    row = _row(stuck, "Loud House")
    assert '<span class="mono">S08E01</span>' in row and "14 results" in row
    assert _pill(row) == ("pill-failed", "x"), "nothing usable"
    row = _row(waiting, "Harbour")
    assert '<span class="mono">S10E02</span>' in row and "Part Two" in row
    assert f'datetime="{_iso(NOW + dt.timedelta(days=2))}" data-dir="future"' in row, \
        "when an x264 is allowed"


def test_whatever_the_file_holds_is_escaped(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path)
    _state(state, state="running", progress="<script>alert(1)</script>",
           log=[{"at": _iso(NOW), "line": "<img src=x onerror=alert(1)>"}])
    page = client.get("/fallback").get_data(as_text=True)
    assert "<script>alert(1)" not in page and "<img src=x" not in page


# ── Run now ──────────────────────────────────────────────────────────────────


def test_run_now_leaves_the_note_and_says_so(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path)
    _state(state)
    resp = client.post("/fallback/run")
    assert resp.status_code == 303 and resp.headers["Location"].endswith("/fallback?asked=1")
    assert fallback.asked(state) is not None
    assert len(_boxes(_markup(client.get("/fallback?asked=1")), "banner")) == 1


def test_run_now_while_off_leaves_nothing_and_says_why(settings_client, tmp_path):  # noqa: F811
    client, _, state = _client(settings_client, tmp_path, block="enabled: false")
    resp = client.post("/fallback/run")
    assert resp.headers["Location"].endswith("/fallback?off=1")
    assert fallback.asked(state) is None
    (note,) = _boxes(_markup(client.get("/fallback?off=1")), "note")
    assert 'href="/settings#fallback"' in note, "where to switch it on"
    assert not _boxes(_markup(client.get("/fallback")), "note")


def test_asked_says_nothing_once_the_note_has_been_taken(settings_client, tmp_path):  # noqa: F811
    """?asked= survives every reload of that address, so it is checked against the file."""
    client, _, state = _client(settings_client, tmp_path)
    _state(state)
    assert not _boxes(_markup(client.get("/fallback?asked=1")), "banner")


# ── the Settings card ────────────────────────────────────────────────────────


def _stored(config_path) -> dict:
    return ruamel.yaml.YAML(typ="safe").load(config_path.read_text(encoding="utf-8")).get("fallback") or {}


def test_the_card_saves_the_block_and_the_loader_reads_it_back(settings_client):  # noqa: F811
    client, config_path = settings_client
    resp = client.post("/settings/fallback", data={"fallback_enabled": "1", "grace_days": "2",
                                                   "window_days": "45", "max_grabs": "10",
                                                   "run_at": "4:15"})
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/settings?block=fallback")
    assert _stored(config_path) == {"enabled": True, "grace_days": 2, "window_days": 45,
                                    "max_grabs": 10, "run_at": "04:15"}
    loaded = config_mod.Config.load(config_path).fallback
    assert (loaded.enabled, loaded.grace_days, loaded.run_at) == (True, 2.0, "04:15")


def test_a_card_nobody_changed_writes_nothing(settings_client):  # noqa: F811
    client, config_path = settings_client
    before = config_path.read_bytes()
    resp = client.post("/settings/fallback", data={"grace_days": "3", "window_days": "60",
                                                   "max_grabs": "25", "run_at": "03:30"})
    assert resp.status_code == 302
    assert config_path.read_bytes() == before


@pytest.mark.parametrize("field, value, said", [
    ("grace_days", "-1", "fallback.grace_days has to be a number from 0 to 365"),
    ("max_grabs", "2.5", "fallback.max_grabs has to be a whole number from 1 to 200"),
    ("run_at", "25:00", "fallback.run_at has to be a time of day as HH:MM"),
    ("window_days", "2", "fallback.window_days has to be more than fallback.grace_days"),
])
def test_what_the_loader_would_refuse_is_refused_and_nothing_written(settings_client, field, value, said):  # noqa: F811
    client, config_path = settings_client
    before = config_path.read_bytes()
    data = {"fallback_enabled": "1", "grace_days": "3", "window_days": "60", "max_grabs": "25",
            "run_at": "03:30", field: value}
    resp = client.post("/settings/fallback", data=data)
    assert resp.status_code == 400
    (error,) = _boxes(_markup(resp), "error")
    if field == "window_days":  # the page words this one itself: the two keys it names
        assert "fallback.window_days" in error and "fallback.grace_days" in error
    else:
        assert said in error, "the loader's own reason"
    assert config_path.read_bytes() == before


def test_the_card_draws_what_config_yml_says(settings_client):  # noqa: F811
    client, config_path = settings_client
    config_path.write_text(config_path.read_text(encoding="utf-8")
                           + "\nfallback:\n  enabled: true\n  grace_days: 1.5\n  run_at: '05:00'\n",
                           encoding="utf-8")
    page = client.get("/settings").get_data(as_text=True)
    card = page.split('id="fallback"')[1].split("</form>")[0]
    assert 'name="fallback_enabled" value="1"\n      checked' in card
    assert 'name="grace_days" step="any"\n           value="1.5"' in card
    assert 'value="05:00"' in card


def test_the_rail_offers_the_page_from_everywhere(web_client):  # noqa: F811
    client, _, _ = web_client
    assert 'href="/fallback"' in client.get("/settings").get_data(as_text=True)


def test_the_page_draws_with_the_fixtures_stand_in_config(web_client):  # noqa: F811
    """test_web's frozen config, which carries FallbackSpec() as it ships: off, no file."""
    client, _, _ = web_client
    assert client.get("/fallback").status_code == 200
