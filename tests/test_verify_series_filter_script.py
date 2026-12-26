"""Episode verification's series picker: one box, and the series that hold what is typed under it.

The script is read out of the page as the app draws it and run against a stub of as much browser as
it touches. The select stays the form's field (test_verify_page.py pins its name), so what matters
is that the series left selected in it is always the one the box shows, or none.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from reefarr.verify import state
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import NOW, _client, _text
from test_web import web_client  # noqa: F401

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node isn't installed here")

TITLES = ["Cold Harbour", "Dockside", "Harbour Vet", "Paper Boats"]

_HARNESS = r"""
import { readFileSync } from 'node:fs'
const input = JSON.parse(readFileSync(0, 'utf8'))
const script = [...input.html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1])
  .find(s => s.includes('verify-filter'))
function el () {
  const e = { attrs: {}, children: [], listeners: {}, own: '', value: '', hidden: false, disabled: false,
    addEventListener (n, f) { (this.listeners[n] ??= []).push(f) },
    fire (n, more = {}) { const ev = { prevented: false, preventDefault () { this.prevented = true }, ...more }
      ;(this.listeners[n] || []).forEach(f => f(ev)); return ev.prevented },
    setAttribute (n, v) { this.attrs[n] = String(v) }, removeAttribute (n) { delete this.attrs[n] },
    getAttribute (n) { return n in this.attrs ? this.attrs[n] : null },
    append (...kids) { this.children.push(...kids) }, scrollIntoView () {} }
  Object.defineProperty(e, 'textContent', {
    get () { return this.own + this.children.map(c => typeof c === 'string' ? c : c.textContent).join('') },
    set (v) { this.children = []; this.own = v } })
  return e
}
const ids = { 'verify-filter': el(), 'verify-series': el(), 'verify-list': el(), 'verify-count': el(), 'check-form': el() }
const [box, select, list, count, form] = Object.values(ids)
const buttons = [el(), el()]
form.querySelectorAll = () => buttons
select.options = input.titles.map((t, i) => { const o = el(); o.text = t; o.attrs['data-files'] = String(i); return o })
select.selectedIndex = input.restored ?? -1
select.required = true
globalThis.document = { getElementById: id => ids[id], createElement: el }
new Function(script)()
const look = () => ({ rows: list.children.map(r => r.children.map(c => c.textContent)),
  bold: list.children.map(r => r.children[0].children.filter(c => typeof c !== 'string').map(b => b.textContent).join()),
  at: list.children.findIndex(r => r.attrs['aria-selected'] === 'true'), active: box.attrs['aria-activedescendant'] ?? null,
  expanded: box.attrs['aria-expanded'], listHidden: list.hidden, count: count.textContent, box: box.value,
  picked: select.selectedIndex, off: buttons.map(b => b.disabled), select: [select.hidden, select.required] })
const seen = [look()]
for (const [what, value] of input.steps) {
  let prevented = null
  if (what === 'type') { box.value = value; box.fire('input') }
  else if (what === 'key') prevented = box.fire('keydown', { key: value })
  else if (what === 'click') prevented = list.children[value].fire('mousedown')
  else box.fire(what)
  seen.push({ ...look(), prevented })
}
console.log(JSON.stringify(seen))
"""


@pytest.fixture
def run(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _client(settings_client, tmp_path)
    store = state.Store(verify_file, clock=lambda: NOW)
    store.data["library"] = [{"id": n, "title": t, "seasons": [1]} for n, t in enumerate(TITLES, 1)]
    store.save()
    page = _text(client.get("/verify"))
    assert re.search(r'<ul id="verify-list" role="listbox" aria-labelledby="verify-series-label">', page)
    assert re.search(rf'id="verify-count" role="status">{len(TITLES)}<', page)

    def go(*steps, titles=TITLES, restored=None):
        script = tmp_path / "harness.mjs"
        script.write_text(_HARNESS, encoding="utf-8")
        asked = {"html": page, "titles": titles, "steps": steps, "restored": restored}
        done = subprocess.run([NODE, str(script)], input=json.dumps(asked), capture_output=True,
                              encoding="utf-8", timeout=60)
        assert done.returncode == 0, done.stderr[-2000:]
        return json.loads(done.stdout)
    return go


def test_at_first_there_is_a_box_and_nothing_to_press(run):
    [first] = run()
    assert first["select"] == [True, False], "a field out of sight can't be one the browser insists on"
    assert first["listHidden"] and first["expanded"] == "false"
    assert first["off"] == [True, True] and first["picked"] == -1


def test_typing_lists_what_holds_it_with_its_files_and_the_match_in_bold(run):
    got = run(["type", "HARB"])[-1]
    assert got["rows"] == [["Cold Harbour", "0 files"], ["Harbour Vet", "2 files"]]
    assert got["bold"] == ["Harb", "Harb"]
    assert got["count"] == "2 of 4" and got["at"] == 0 and got["active"] == "verify-row-0"
    assert got["off"] == [True, True], "nothing is picked yet"


def test_one_file_is_one(run):
    assert run(["type", "dock"])[-1]["rows"] == [["Dockside", "1 file"]]


def test_the_arrows_and_enter_pick_and_stay_inside_the_list(run):
    steps = run(["type", "harb"], ["key", "ArrowDown"], ["key", "ArrowDown"], ["key", "ArrowUp"],
                ["key", "ArrowDown"], ["key", "Enter"])
    assert [s["at"] for s in steps[1:-1]] == [0, 1, 1, 0, 1]
    last = steps[-1]
    assert last["picked"] == 2 and last["box"] == "Harbour Vet"
    assert last["prevented"] is True, "or Enter posts the form"
    assert last["off"] == [False, False] and last["listHidden"] and last["count"] == "4"


def test_a_press_picks_before_the_box_loses_the_reader(run):
    *_, pressed, last = run(["focus", None], ["click", 3], ["blur", None])
    assert pressed["prevented"] is True, "or the box blurs and shuts the list under the press"
    assert last["picked"] == 3 and last["box"] == "Paper Boats" and last["off"] == [False, False]


def test_typing_again_forgets_what_was_picked(run):
    """Or Check Series would check the series before, under a box that says something else."""
    last = run(["type", "dock"], ["key", "Enter"], ["type", "docks"])[-1]
    assert last["picked"] == -1 and last["off"] == [True, True]


def test_nothing_that_holds_it_is_no_list(run):
    got = run(["type", "zebra"], ["key", "ArrowDown"], ["key", "Enter"])
    assert got[1]["listHidden"] and got[1]["count"] == "0 of 4" and got[1]["active"] is None
    assert got[-1]["picked"] == -1


def test_the_box_with_nothing_typed_lists_every_series(run):
    got = run(["focus", None], ["key", "Escape"])
    assert [r[0] for r in got[1]["rows"]] == TITLES and got[1]["at"] == -1
    assert got[2]["listHidden"] and got[2]["prevented"] is True


def test_what_the_browser_put_back_is_what_the_box_says(run):
    [first] = run(restored=1)
    assert first["box"] == "Dockside" and first["off"] == [False, False]


def test_a_title_is_never_read_as_markup(run):
    got = run(["type", "b>x"], titles=["<b>x</b>"])[-1]
    assert got["rows"][0][0] == "<b>x</b>" and got["bold"] == ["b>x"]
