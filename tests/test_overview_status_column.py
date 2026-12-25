"""The tracked-series page's status column draws every status a row holds.

It lists the known statuses in its own order (index.html's state_order). The
pills it replaced drew every count, so a status off that list (one a later
build adds, or one in a hand-edited file) is drawn after them as the file
spells it, rather than going unsaid.
"""

from __future__ import annotations

import re

from test_overview_figures import _three_series
from test_overview_row_imports import _status_cell
from test_web import _result, web_client  # noqa: F401
from reefarr.statuscache import StatusStore


def test_a_status_the_page_has_no_word_for_is_still_drawn(web_client, tmp_path):  # noqa: F811
    client, status_path = _three_series(web_client, tmp_path)
    store = StatusStore(status_path)
    store.record(1, [_result("rejected", 1, 1), _result("mystery", 1, 2), _result("mystery", 1, 3)])
    store.save()

    cell = _status_cell(client.get("/").get_data(as_text=True), "Alpha")
    drawn = re.findall(r'#i-([\w-]+)"></use></svg>(\d+) ?([^<]*)</span>', cell)

    assert [(icon, n) for icon, n, _ in drawn] == [("x", "1"), ("help", "2")], "the known one first"
    assert drawn[1][2] == "mystery", "as the file spells it"
