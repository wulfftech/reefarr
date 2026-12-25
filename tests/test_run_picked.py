"""Rows ticked on the tracked-series page, run together.

The ticks post to /run/selected (web.run_picked), which writes a note per
series in one write (runrequest.request_many): the same note each row's Run
now leaves, so the loop runs them in its wait one after another and the
schedule doesn't move. Every tick is a form field and held to a configured
series' tvdb id, once each. The page's script adds the select-all box and the
count; the form works without it.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from test_web import _FakeSonarr, _rendered, web_client  # noqa: F401
from reefarr import runrequest
from reefarr import web as web_module
from reefarr.config import SeriesSpec, SourceSpec

NODE = shutil.which("node")


def _three(web_client):  # noqa: F811
    """Three configured series, two of them in Sonarr."""
    client, _, _ = web_client
    web_module.Config.load("config.yml").series = [
        SeriesSpec(tvdb_id=n, sources=[SourceSpec(type="iview", options={"show": f"s{n}"})])
        for n in (1, 2, 3)]
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Alpha", "id": 101, "monitored": True},
                          {"tvdbId": 2, "title": "Bravo", "id": 102, "monitored": True}]
    return client


def _asked(tmp_path) -> dict:
    return {r["tvdb_id"]: r["title"] for r in runrequest.pending(tmp_path / "requests.json")}


def _banners(body: str) -> list[tuple[str, list[str]]]:
    """The banners and notes over the page: each one's kind ("banner" for
    something queued, "note" for nothing) and the numbers it says."""
    found = re.findall(r'<p class="(banner|note)">(.*?)</p>', _rendered(body), re.S)
    return [(kind, re.findall(r"-?\d+", re.sub(r"<[^>]+>", "", text))) for kind, text in found]


# ── the note ─────────────────────────────────────────────────────────────────


def test_each_ticked_series_gets_the_note_its_own_button_leaves(tmp_path):
    path = tmp_path / "requests.json"
    runrequest.request(path, 1, "Alpha", episode=(1, 4))
    runrequest.request_every(path)

    runrequest.request_many(path, [(1, "Alpha"), (2, "Bravo")])

    taken = {r["tvdb_id"]: r for r in runrequest.take(path)}
    assert set(taken) == {1, 2}
    assert taken[1]["episodes"] is None, "a run of the series covers the episode asked for"
    assert runrequest.every_asked(path) is not None, "a run of every series beside them stays"


def test_nothing_ticked_writes_nothing(tmp_path):
    path = tmp_path / "requests.json"

    runrequest.request_many(path, [])

    assert not path.exists()


# ── the route ────────────────────────────────────────────────────────────────


def test_the_ticked_series_are_queued_once_each_by_their_titles(web_client, tmp_path):  # noqa: F811
    client = _three(web_client)

    resp = client.post("/run/selected", data={"tvdb_id": ["2", "1", "2"]})

    assert resp.status_code == 302 and resp.headers["Location"].endswith("/?picked=2")
    assert _asked(tmp_path) == {1: "Alpha", 2: "Bravo"}


@pytest.mark.parametrize("value", ["99", "0", "-1", " 1", "01", "1_0", "١", "1.0", "x", "", "9" * 400])
def test_a_tick_that_isnt_a_configured_series_is_no_tick(web_client, tmp_path, value):  # noqa: F811
    client = _three(web_client)

    resp = client.post("/run/selected", data={"tvdb_id": [value, "2"]})

    assert resp.headers["Location"].endswith("/?picked=1")
    assert _asked(tmp_path) == {2: "Bravo"}


def test_a_series_sonarr_has_no_record_of_is_left_out_and_said(web_client, tmp_path):  # noqa: F811
    client = _three(web_client)

    resp = client.post("/run/selected", data={"tvdb_id": ["1", "3"]})

    assert resp.headers["Location"].endswith("/?picked=1&unknown=1")
    assert _asked(tmp_path) == {1: "Alpha"}
    body = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert _banners(body) == [("banner", ["1", "1"])], "1 queued, and 1 more that wasn't"


def test_an_empty_press_says_what_to_do(web_client, tmp_path):  # noqa: F811
    client = _three(web_client)

    resp = client.post("/run/selected", data={})

    assert resp.headers["Location"].endswith("/?picked=0")
    assert not (tmp_path / "requests.json").exists()
    assert _banners(client.get("/?picked=0").get_data(as_text=True)) == [("note", [])]


def test_sonarr_not_answering_writes_nothing(web_client, tmp_path, monkeypatch):  # noqa: F811
    client = _three(web_client)

    def refused(self):
        raise ConnectionError("[Errno 111] Connection refused")

    monkeypatch.setattr(_FakeSonarr, "all_series", refused)

    resp = client.post("/run/selected", data={"tvdb_id": ["1"]})

    assert resp.status_code == 502
    assert not (tmp_path / "requests.json").exists()


def test_the_banner_is_said_while_a_note_waits(web_client, tmp_path):  # noqa: F811
    client = _three(web_client)
    client.post("/run/selected", data={"tvdb_id": ["1", "2"]})

    assert _banners(client.get("/?picked=2").get_data(as_text=True)) == [("banner", ["2"])]
    runrequest.take(tmp_path / "requests.json")
    assert _banners(client.get("/?picked=2").get_data(as_text=True)) == []


@pytest.mark.parametrize("query", ["?picked=-3", "?picked=4", "?picked=x", "?picked=2&unknown=9"])
def test_a_count_the_page_has_no_rows_for_isnt_drawn(web_client, tmp_path, query):  # noqa: F811
    client = _three(web_client)
    runrequest.request(tmp_path / "requests.json", 1, "Alpha")

    banners = _banners(client.get("/" + query).get_data(as_text=True))

    said = [n for _, numbers in banners for n in numbers]
    assert not {"-3", "3", "4", "9"} & set(said), "no count the address made up"
    assert all(kind == "banner" for kind, _ in banners), "and no note that nothing was queued"


# ── the page ─────────────────────────────────────────────────────────────────


def test_a_row_can_be_ticked_where_its_run_now_can_be_pressed(web_client, tmp_path):  # noqa: F811
    client = _three(web_client)
    _FakeSonarr.series.append({"tvdbId": 3, "title": "Charlie", "id": 103, "monitored": True})
    runrequest.request(tmp_path / "requests.json", 2, "Bravo")
    _FakeSonarr.series = [s for s in _FakeSonarr.series]

    body = _rendered(client.get("/").get_data(as_text=True))

    ticks = re.findall(r'<input type="checkbox" name="tvdb_id" value="(\d+)" form="pick"', body)
    assert sorted(ticks) == ["1", "3"], "queued already (2): its row says so instead"
    assert '<form id="pick" method="post" action="/run/selected" hidden></form>' in body
    head = body.split("<thead>")[1].split("</thead>")[0]
    assert 'id="pick-all" hidden' in head, "select-all waits for the script that makes it work"
    assert 'id="pick-run" form="pick"' in head


def test_with_no_row_to_tick_there_is_no_form(web_client):  # noqa: F811
    client = _three(web_client)
    _FakeSonarr.series = []

    body = _rendered(client.get("/").get_data(as_text=True))

    assert 'id="pick"' not in body and 'form="pick"' not in body and 'id="pick-all"' not in body


# ── the script ───────────────────────────────────────────────────────────────

_HARNESS = r"""
import { readFileSync } from 'node:fs'
const input = JSON.parse(readFileSync(0, 'utf8'))
const blocks = [...input.html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1])
const marker = 'getElementById("pick-all")'
const block = blocks.find(s => s.includes(marker))
const start = block.lastIndexOf('(function ()', block.indexOf(marker))
const end = block.indexOf('})();', start) + 5
const script = block.slice(start, end)
function el (attrs = {}) {
  const node = { checked: false, hidden: false, indeterminate: false, listeners: {}, attrs: { ...attrs },
    textContent: 'selected',
    addEventListener (name, fn) { (this.listeners[name] ??= []).push(fn) },
    fire (name) { (this.listeners[name] || []).forEach(fn => fn({})) },
    setAttribute (name, value) { this.attrs[name] = value } }
  return node
}
const all = el(); all.hidden = true
const count = el()
const run = el(); run.querySelector = sel => (sel === '.pick-n' ? count : null)
const boxes = Array.from({ length: input.boxes }, () => el())
const win = el()
globalThis.window = win
globalThis.document = {
  getElementById: id => ({ 'pick-all': all, 'pick-run': run }[id] || null),
  querySelectorAll: () => boxes
}
new Function(script)()
const seen = []
const look = () => seen.push({ all: all.checked, some: all.indeterminate, allHidden: all.hidden,
  runHidden: run.hidden, count: count.textContent, label: run.attrs['aria-label'] || null,
  boxes: boxes.map(b => b.checked) })
look()
for (const step of input.steps) {
  if ('tick' in step) { boxes[step.tick].checked = !boxes[step.tick].checked; boxes[step.tick].fire('change') }
  if ('all' in step) { all.checked = step.all; all.fire('change') }
  if ('kept' in step) { boxes[step.kept].checked = true; win.fire('pageshow') }
  look()
}
console.log(JSON.stringify(seen))
"""


@pytest.fixture
def pick(web_client, tmp_path):  # noqa: F811
    """Run the page's own selection script; the page's state after each step."""
    if NODE is None:
        pytest.skip("node isn't installed here")
    client = _three(web_client)
    page = client.get("/").get_data(as_text=True)
    harness = tmp_path / "pick_harness.mjs"
    harness.write_text(_HARNESS, encoding="utf-8")

    def run(steps, boxes=3):
        done = subprocess.run([NODE, str(harness)], input=json.dumps({"html": page, "steps": steps,
                                                                      "boxes": boxes}),
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert done.returncode == 0, done.stderr[-2000:]
        return json.loads(done.stdout)

    return run


def test_the_script_shows_select_all_and_keeps_the_button_back_until_a_tick(pick):
    first = pick([])[0]

    assert first["allHidden"] is False
    assert first["runHidden"] is True and first["count"] == "0"


def test_ticks_are_counted_into_the_button(pick):
    seen = pick([{"tick": 0}, {"tick": 2}, {"tick": 0}])

    assert [s["count"] for s in seen[1:]] == ["1", "2", "1"]
    assert [s["runHidden"] for s in seen[1:]] == [False, False, False]
    assert re.findall(r"\d+", seen[2]["label"]) == ["2"], "the button's name counts the ticks too"
    assert [s["some"] for s in seen[1:]] == [True, True, True], "some ticked is select-all half set"


def test_select_all_ticks_and_unticks_every_row(pick):
    seen = pick([{"all": True}, {"tick": 1}, {"tick": 1}, {"all": False}])

    assert seen[1]["boxes"] == [True, True, True] and seen[1]["count"] == "3" and seen[1]["all"] is True
    assert seen[2]["all"] is False and seen[2]["some"] is True, "one unticked by hand"
    assert seen[3]["all"] is True and seen[3]["some"] is False, "every row ticked by hand is all"
    assert seen[4]["boxes"] == [False, False, False] and seen[4]["runHidden"] is True


def test_ticks_a_browser_kept_through_back_are_counted(pick):
    seen = pick([{"kept": 1}])

    assert seen[1]["count"] == "1" and seen[1]["runHidden"] is False


def test_the_buttons_words_are_one_piece(web_client):  # noqa: F811
    """The button is a flex row with a gap between its items, so words left
    loose beside the count were spaced as three items: "Run  2  now"."""
    client = _three(web_client)

    head = _rendered(client.get("/").get_data(as_text=True)).split("<thead>")[1].split("</thead>")[0]

    button = re.search(r'<button[^>]*id="pick-run".*?</button>', head, re.S).group(0)
    assert re.search(r'</svg><span>[^<]*<span class="pick-n">[^<]*</span>[^<]*</span></button>$', button), \
        "the words and the count are one span after the mark"
