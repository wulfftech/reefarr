"""What was once too small to hit or too narrow to read on one line.

- T2: the tracked table's tick boxes were the global 15px box, where a ticked list's are 24px.
- T4: a disclosure's summary ("Show 14 More", "12 Still Missing") was 20px tall.
- M1, G1: a short value broke onto two lines in a column with room beside it ("ABC / iview",
  "3d / ago")."""

from __future__ import annotations

import re

from test_manage_shows import _one_of_each
from test_queue_web import _entry, _event, _page, _write_queue, queue  # noqa: F401 - fixtures
from test_web import web_client  # noqa: F401


def _style(client) -> str:
    style = client.get("/").get_data(as_text=True).split("<style>")[1].split("</style>")[0]
    return re.sub(r"/\*.*?\*/", "", style, flags=re.S)


def _rem(block: str, prop: str) -> float:
    m = re.search(rf"(?<![-\w]){prop}:\s*([\d.]+)rem", block)
    assert m, prop
    return float(m.group(1))


def test_the_tracked_tables_tick_boxes_are_24px(web_client):  # noqa: F811
    client, _, _ = web_client
    style = _style(client)
    (block,) = re.findall(r'\.tracked th\.pick input\[type="checkbox"\], \.tracked td\.pick '
                          r'input\[type="checkbox"\] \{([^}]*)\}', style)
    assert _rem(block, "width") * 16 >= 24 and _rem(block, "height") * 16 >= 24


def test_a_disclosure_is_24px_to_hit(web_client):  # noqa: F811
    client, _, _ = web_client
    (block,) = re.findall(r"\nsummary \{([^}]*)\}", _style(client))
    assert _rem(block, "min-height") * 16 >= 24


def test_manage_shows_source_cells_stay_on_one_line(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    _one_of_each(tmp_path)
    body = client.get("/manage").get_data(as_text=True)
    cells = re.findall(r'<td[^>]*data-label="Source"[^>]*>', body)
    assert cells and all('class="nowrap"' in c for c in cells)


def test_manual_grabs_when_cells_stay_on_one_line(queue):  # noqa: F811
    _write_queue(queue, recent=[_event(_entry(), "grabbed", "imported")])
    cells = re.findall(r'<td[^>]*data-label="When"[^>]*>', _page(queue.client, "/grab"))
    assert cells and all('class="nowrap"' in c for c in cells)
