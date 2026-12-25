"""The fade on the edge of a sideways-scrolling table that has more past it.

Below 1100px a table that doesn't fit scrolls in its own box (.scroll), and
nothing showed that a column was off to the side. A script in base.html marks
each box with the edge or edges that have more table past them (data-more), as
the page loads, as the box scrolls and as the window changes, and the 1100px
rules fade that edge with a mask. Run against a stub of as much browser as the
script touches; the CSS is checked to be where the script's marks are read.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from test_web import _FakeSonarr, web_client  # noqa: F401

NODE = shutil.which("node")

_HARNESS = r"""
import { readFileSync } from 'node:fs'
const input = JSON.parse(readFileSync(0, 'utf8'))
const blocks = [...input.html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1])
const marker = 'querySelectorAll(".scroll")'
const block = blocks.find(s => s.includes(marker))
const start = block.lastIndexOf('(function ()', block.indexOf(marker))
const end = block.indexOf('})();', start) + 5
const script = block.slice(start, end)
let writes = 0
function box ([left, client, width]) {
  return { scrollLeft: left, clientWidth: client, scrollWidth: width, attrs: {}, listeners: {},
    getAttribute (n) { return n in this.attrs ? this.attrs[n] : null },
    setAttribute (n, v) { writes++; this.attrs[n] = v },
    removeAttribute (n) { writes++; delete this.attrs[n] },
    addEventListener (n, fn) { (this.listeners[n] ??= []).push(fn) } }
}
const boxes = input.boxes.map(box)
const win = { listeners: {}, addEventListener (n, fn) { (this.listeners[n] ??= []).push(fn) } }
globalThis.window = win
globalThis.document = { querySelectorAll: sel => (sel === '.scroll' ? boxes : []) }
new Function(script)()
const seen = [boxes.map(b => b.attrs['data-more'] ?? null)]
for (const step of input.steps) {
  const b = boxes[step.box ?? 0]
  if ('left' in step) b.scrollLeft = step.left
  if ('client' in step) b.clientWidth = step.client
  if (step.event === 'scroll') b.listeners.scroll.forEach(fn => fn({ currentTarget: b }))
  if (step.event === 'resize') win.listeners.resize.forEach(fn => fn({}))
  seen.push(boxes.map(b => b.attrs['data-more'] ?? null))
}
console.log(JSON.stringify({ seen, writes, passive: boxes[0].listeners.scroll !== undefined }))
"""


@pytest.fixture
def fade(web_client, tmp_path):  # noqa: F811
    if NODE is None:
        pytest.skip("node isn't installed here")
    client, _, _ = web_client
    _FakeSonarr.series = [{"tvdbId": 1, "title": "Already Configured", "id": 7, "monitored": True}]
    page = client.get("/").get_data(as_text=True)
    harness = tmp_path / "fade_harness.mjs"
    harness.write_text(_HARNESS, encoding="utf-8")

    def run(boxes, steps=()):
        done = subprocess.run([NODE, str(harness)],
                              input=json.dumps({"html": page, "boxes": boxes, "steps": list(steps)}),
                              capture_output=True, text=True, encoding="utf-8", timeout=60)
        assert done.returncode == 0, done.stderr[-2000:]
        return json.loads(done.stdout)

    return run


def test_a_table_that_fits_has_no_fade(fade):
    assert fade([[0, 800, 800], [0, 800, 800.5]])["seen"][0] == [None, None]


def test_at_rest_the_far_edge_has_more(fade):
    assert fade([[0, 600, 900]])["seen"][0] == ["right"]


def test_scrolling_moves_the_fade_to_the_edges_with_more_past_them(fade):
    seen = fade([[0, 600, 900]], [{"left": 150, "event": "scroll"}, {"left": 300, "event": "scroll"},
                                  {"left": 299.5, "event": "scroll"}, {"left": 0, "event": "scroll"}])["seen"]

    assert [s[0] for s in seen] == ["right", "both", "left", "left", "right"]


def test_each_box_is_its_own(fade):
    seen = fade([[0, 600, 900], [0, 600, 900]], [{"box": 1, "left": 300, "event": "scroll"}])["seen"]

    assert seen[-1] == ["right", "left"]


def test_a_window_made_wider_takes_the_fade_off(fade):
    """The same box scrolls at 900px and fits at 1200."""
    seen = fade([[0, 600, 900]], [{"client": 900, "event": "resize"}, {"client": 700, "event": "resize"}])["seen"]

    assert [s[0] for s in seen] == ["right", None, "right"]


def test_a_scroll_that_changes_nothing_writes_nothing(fade):
    """A scroll event comes every frame, and each write costs the box its styles."""
    out = fade([[0, 600, 900]], [{"left": 100, "event": "scroll"}, {"left": 120, "event": "scroll"},
                                 {"left": 140, "event": "scroll"}])

    assert out["writes"] == 2, "once at load, once when the near edge got more past it"


def test_the_fade_is_drawn_on_the_edge_the_script_names(web_client):  # noqa: F811
    """At any width: the script names an edge only while the box is scrolling,
    which is below 1100px for every table and below 1280px for the tracked one."""
    client, _, _ = web_client
    body = client.get("/").get_data(as_text=True)
    style = body.split("<style>")[1].split("</style>")[0]

    for edge in ("right", "left", "both"):
        rule = re.search(r'\n\.scroll\[data-more="%s"\] \{(.*?)\}' % edge, style, re.S)
        assert rule and "mask-image: linear-gradient(" in rule.group(1), edge
        assert "box-shadow" not in rule.group(1), "the sticky head owns the one shadow"


def test_the_tracked_table_scrolls_sooner_and_nothing_in_a_table_scrolls_the_page(web_client):  # noqa: F811
    """Its box to tick and its fortnight left the Series column three words wide
    under 1280px. And a .vh word is absolute: placed by the page and not by the
    box, one in a cell scrolled off to the right gave the page a sideways bar."""
    client, _, _ = web_client
    body = client.get("/").get_data(as_text=True)
    style = body.split("<style>")[1].split("</style>")[0]

    assert '<div class="scroll tracked-scroll">' in body
    band = style.split("@media (max-width: 1280px) {")[1].split("\n}")[0]
    assert ".scroll.tracked-scroll { overflow-x: auto; }" in band
    assert ".scroll { margin: 0 0 1rem; position: relative; }" in style


def _top_level(style: str, rule: str) -> bool:
    """Whether `rule` is in the stylesheet outside every @media block."""
    at = style.index(rule)
    before = re.sub(r"/\*.*?\*/", "", style[:at], flags=re.S)
    return before.count("{") == before.count("}")


def test_a_verification_table_scrolls_in_its_own_box_at_every_width(web_client):  # noqa: F811
    """Its pictures and three evidence columns are about 1,700px at their
    narrowest: above 1100px, with no box of its own, it scrolled the page."""
    client, _, _ = web_client
    style = client.get("/").get_data(as_text=True).split("<style>")[1].split("</style>")[0]
    rule = ".scroll:has(> table.verify) { overflow-x: auto; }"
    assert rule in style and _top_level(style, rule)


def test_the_tracked_tables_least_width_fits_beside_the_rail_at_1280(web_client):  # noqa: F811
    """A 1280px window leaves a 966px box beside the rail (measured 2026-12-20):
    a table wider than that put its action column under the fade."""
    client, _, _ = web_client
    style = client.get("/").get_data(as_text=True).split("<style>")[1].split("</style>")[0]
    band = style.split("@media (max-width: 1280px) {")[1].split("\n}")[0]
    (least,) = re.findall(r"\.scroll\.tracked-scroll > table \{ min-width: ([\d.]+)rem; \}", band)
    assert float(least) * 16 <= 966
