"""A smart cut on the series' page: read back from .split.json, said, and put among the files that
want a look first.

The cut's kind is "smart" and its `opens` is how many seconds of the piece's start are re-encoded.
A reader that didn't know the kind would drop the cut and with it the file's proposal, so the page
would say nothing of a file the splitter is about to cut.
"""

from __future__ import annotations

import re

from reefarr.split import state
from test_settings_sonarr import settings_client  # noqa: F401
from test_split_page import _client, _facts, _row, _text, _write
from test_split_state import _file, _series
from test_web import web_client  # noqa: F401


def _smart_file():
    f = _file(116550)
    f["ident"] = "5x24-25"
    f["cuts"][0].update(kind="smart", opens=2.48, start=709.375, end=709.375)
    f["pieces"][1][0] = 709.375
    return f


def test_a_smart_cut_reads_back(tmp_path):
    path = tmp_path / ".split.json"
    store = state.Store(path)
    store.series(295, _series(files=[_smart_file()]))
    (f,) = state.read(path)["series"][295]["files"]
    assert f["proposed"] and f["cuts"][0]["kind"] == "smart" and f["cuts"][0]["opens"] == 2.48


def test_the_page_says_how_much_is_re_encoded_and_puts_it_first(settings_client, tmp_path):  # noqa: F811
    client, _, split_file = _client(settings_client, tmp_path)
    _write(split_file, series=_series(files=[_file(116547), _smart_file()]))
    page = _text(client.get("/split/295"))
    assert re.search(r"\b2\.5\b", _row(page, "5x24-25")), "the seconds re-encoded"
    assert page.index("5x24-25") < page.index("5x18-19")


def test_the_splitters_page_says_whether_smart_cuts_are_on(settings_client, tmp_path):  # noqa: F811
    client, config_path, _ = _client(settings_client, tmp_path)
    off = _facts(_text(client.get("/split")))[2]
    config_path.write_text(config_path.read_text(encoding="utf-8").replace(
        "split:\n  enabled: true", "split:\n  enabled: true\n  smart_cut: true"), encoding="utf-8")
    on = _facts(_text(client.get("/split")))[2]
    assert on != off
