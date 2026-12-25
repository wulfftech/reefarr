"""The page's script for forms of ticked rows (form.picks): select-all, the count in each action
button, and the buttons kept off while nothing is ticked.

It is read out of base.html and run against a stub of as much browser as it touches. The forms work
without it, which test_split_select_page.py pins: this adds the rest.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from test_split_select_page import _client, _put
from test_settings_sonarr import settings_client  # noqa: F401
from test_web import web_client  # noqa: F401

NODE = shutil.which("node")

_HARNESS = r"""
import { readFileSync } from 'node:fs'
const input = JSON.parse(readFileSync(0, 'utf8'))
const blocks = [...input.html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1])
const marker = 'querySelectorAll("form.picks")'
const block = blocks.find(s => s.includes(marker))
const start = block.lastIndexOf('(function ()', block.indexOf(marker))
const end = block.indexOf('\n})();', start) + 6
const script = block.slice(start, end)
function el (attrs = {}) {
  return { checked: false, indeterminate: false, disabled: false, textContent: '', listeners: {},
    attrs: { ...attrs }, classes: new Set(),
    addEventListener (name, fn) { (this.listeners[name] ??= []).push(fn) },
    fire (name) { (this.listeners[name] || []).forEach(fn => fn({})) },
    hasAttribute (name) { return name in this.attrs },
    getAttribute (name) { return name in this.attrs ? this.attrs[name] : null },
    classList: null }
}
const win = el()
globalThis.window = win
const forms = input.forms.map(spec => {
  const boxes = Array.from({ length: spec.boxes }, (_, i) => { const b = el(); b.name = (spec.names || [])[i] || 'file'; return b })
  const alls = Array.from({ length: spec.alls }, () => el())
  const acts = spec.acts.map(a => { const b = el({ ...(a.off ? { 'data-off': '' } : {}), ...(a.pick ? { 'data-pick': a.pick } : {}) }); b.count = el(); b.querySelector = s => (s === '.pick-n' ? b.count : null); return b })
  const form = el()
  form.classList = { add: c => form.classes.add(c) }
  form.querySelectorAll = sel => ({ 'input.pick-box': boxes, 'input.pick-all': alls, 'button.pick-act': acts }[sel] || [])
  return { form, boxes, alls, acts }
})
globalThis.document = { querySelectorAll: sel => (sel === 'form.picks' ? forms.map(f => f.form) : []) }
new Function(script)()
const look = () => forms.map(f => ({ js: f.form.classes.has('pick-js'),
  boxes: f.boxes.map(b => b.checked), alls: f.alls.map(a => [a.checked, a.indeterminate]),
  acts: f.acts.map(a => [a.disabled, a.count.textContent]) }))
const seen = [look()]
for (const step of input.steps) {
  const f = forms[step.form || 0]
  if ('tick' in step) { f.boxes[step.tick].checked = !f.boxes[step.tick].checked; f.boxes[step.tick].fire('change') }
  if ('all' in step) { f.alls[step.which || 0].checked = step.all; f.alls[step.which || 0].fire('change') }
  if ('kept' in step) { f.boxes[step.kept].checked = true; win.fire('pageshow') }
  seen.push(look())
}
console.log(JSON.stringify(seen))
"""


@pytest.fixture
def pick(settings_client, tmp_path):  # noqa: F811
    if NODE is None:
        pytest.skip("node isn't installed here")
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    page = client.get("/split/295").get_data(as_text=True)
    harness = tmp_path / "picks_harness.mjs"
    harness.write_text(_HARNESS, encoding="utf-8")

    def run(steps, forms=None):
        spec = forms or [{"boxes": 3, "alls": 2, "acts": [{}, {}]}]
        done = subprocess.run([NODE, str(harness)], input=json.dumps({"html": page, "steps": steps,
                                                                      "forms": spec}),
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert done.returncode == 0, done.stderr[-2000:]
        return json.loads(done.stdout)

    return run


def test_the_script_marks_the_form_and_keeps_the_buttons_off_until_a_tick(pick):
    (first,) = pick([])[0]
    assert first["js"] is True
    assert first["acts"] == [[True, ""], [True, ""]]


def test_ticks_are_counted_into_every_button_and_enable_them(pick):
    seen = [s[0] for s in pick([{"tick": 0}, {"tick": 2}, {"tick": 0}])]
    assert [[a[1] for a in s["acts"]] for s in seen[1:]] == [["(1)"] * 2, ["(2)"] * 2, ["(1)"] * 2]
    assert all(a[0] is False for s in seen[1:] for a in s["acts"])
    assert all(s["alls"] == [[False, True]] * 2 for s in seen[1:]), "some ticked is select-all half set"


def test_select_all_ticks_every_row_and_both_boxes_follow(pick):
    seen = [s[0] for s in pick([{"all": True}, {"tick": 1}, {"tick": 1}, {"all": False, "which": 1}])]
    assert seen[1]["boxes"] == [True] * 3 and seen[1]["alls"] == [[True, False]] * 2
    assert seen[2]["alls"] == [[False, True]] * 2
    assert seen[3]["alls"] == [[True, False]] * 2, "every row ticked by hand is all"
    assert seen[4]["boxes"] == [False] * 3 and seen[4]["acts"] == [[True, ""], [True, ""]]


def test_a_button_marked_off_stays_off(pick):
    forms = [{"boxes": 2, "alls": 1, "acts": [{"off": True}, {}]}]
    seen = pick([{"tick": 0}], forms)[1][0]
    assert seen["acts"] == [[True, "(1)"], [False, "(1)"]]


def test_ticks_a_browser_kept_through_back_are_counted(pick):
    seen = pick([{"kept": 1}])[1][0]
    assert seen["acts"] == [[False, "(1)"]] * 2


def test_each_form_counts_its_own_rows(pick):
    forms = [{"boxes": 2, "alls": 1, "acts": [{}]}, {"boxes": 2, "alls": 1, "acts": [{}]}]
    seen = pick([{"form": 1, "tick": 0}], forms)[1]
    assert seen[0]["acts"] == [[True, ""]] and seen[1]["acts"] == [[False, "(1)"]]


def test_a_form_with_no_row_to_tick_is_left_alone(pick):
    seen = pick([], [{"boxes": 0, "alls": 1, "acts": [{}]}])[0][0]
    assert seen["js"] is False and seen["acts"] == [[False, ""]]


def test_the_script_is_not_a_template(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _put(split_file)
    page = client.get("/split/295").get_data(as_text=True)
    block = next(s for s in re.findall(r"<script>([\s\S]*?)</script>", page)
                 if 'querySelectorAll("form.picks")' in s)
    assert "{{" not in block and "{%" not in block


def test_a_button_that_names_its_boxes_counts_and_wakes_for_those_alone(pick):
    """Episode Verification's bar: Reimport Selected counts the "move" boxes, Remove Subtitles the
    "unsub" ones, and each stays off while none of its own are ticked."""
    forms = [{"boxes": 3, "alls": 1, "names": ["move", "unsub", "unsub"],
              "acts": [{"pick": "move"}, {"pick": "unsub"}]}]
    seen = [s[0] for s in pick([{"tick": 1}, {"tick": 2}, {"tick": 0}], forms)]
    assert seen[1]["acts"] == [[True, ""], [False, "(1)"]]
    assert seen[2]["acts"] == [[True, ""], [False, "(2)"]]
    assert seen[3]["acts"] == [[False, "(1)"], [False, "(2)"]]
