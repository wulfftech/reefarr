"""Manual grab's Finished table does not claim an import Sonarr has not confirmed.

The queue files a download under "grabbed" whether or not Sonarr took it
(pump.classify), so the pill has to differ between the two. What either pill
says is not pinned."""

from __future__ import annotations

import re

import pytest

from reefarr.pump import PENDING_DETAIL
from test_queue_web import _entry, _event, _page, _write_queue, queue  # noqa: F401 - fixtures
from test_web import web_client  # noqa: F401 - what `queue` is built on


def _pill(queue, detail):
    _write_queue(queue, recent=[_event(_entry(), "grabbed", detail)])
    return re.search(r'<span class="pill pill-grabbed">.*?</span>',
                     _page(queue.client, "/grab"), re.S).group(0)


@pytest.mark.parametrize("unconfirmed", [PENDING_DETAIL, "downloaded; not confirmed imported yet"])
def test_an_unconfirmed_download_is_marked_apart_from_an_imported_one(queue, unconfirmed):
    assert _pill(queue, unconfirmed) != _pill(queue, "imported")


def test_an_import_confirmed_on_a_later_scan_is_marked_as_imported(queue):
    assert _pill(queue, "imported on scan 3") == _pill(queue, "imported")
