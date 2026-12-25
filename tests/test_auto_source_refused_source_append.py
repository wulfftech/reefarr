"""What a refused source append costs an auto_source scan.

A source appended to a series the file already fetches is refused by the same layouts
as a whole series, when that series' own `sources:` list has the shape. Unlike a refused
whole series it counts toward the ten a scan may attempt, and it is tried, and logged,
on its own.
"""

from __future__ import annotations

import logging

import pytest

from reefarr import manage

from test_configwriter import _PYYAML
from test_configwriter_unloadable_output import _put, _real_pyyaml  # noqa: F401
from test_manage import _Sonarr, offer_row, report_with, series, sourcing_cfg, spec


# `sources:  # order` and a one-line first item with a note of its own: the file
# round-trips as it is and a source appended to that list does not. Two series, both
# with the shape.
_REFUSES_A_SOURCE = (
    "sonarr:\n  url: http://sonarr.invalid\n"
    "series:\n"
    "  - tvdb_id: 10\n    sources:  # order\n      - {type: iview, show: a}  # canonical\n"
    "  - tvdb_id: 11\n    sources:  # order\n      - {type: iview, show: b}  # canonical\n"
)


def _tracked_rows() -> list[dict]:
    return [offer_row("yak", "Yak", tvdb_id=11), offer_row("zed", "Zed", tvdb_id=10)]


def _scan(tmp_path, caplog, path):
    cfg = sourcing_cfg(tmp_path, spec(10, "iview"), spec(11, "iview"))
    library = _Sonarr(existing=[series("Zed", tvdb_id=10), series("Yak", tvdb_id=11)])
    with caplog.at_level(logging.INFO, logger="reefarr.manage"):
        return manage.auto_source(cfg, library, report_with(candidates=_tracked_rows()), path)


# ── the behaviour the sentences describe ────────────────────────────────────


@pytest.mark.skipif(_PYYAML is None, reason="needs the real PyYAML installed")
def test_a_refused_source_append_is_tried_and_logged_on_its_own(tmp_path, caplog):
    path = tmp_path / "config.yml"
    before = _put(path, _REFUSES_A_SOURCE)

    outcomes = _scan(tmp_path, caplog, path)

    assert [(o["title"], o["ok"]) for o in outcomes] == [("Yak", False), ("Zed", False)]
    assert path.read_bytes() == before
    assert caplog.text.count("scan: not sourcing") == 2
    assert "not attempted" not in caplog.text


@pytest.mark.skipif(_PYYAML is None, reason="needs the real PyYAML installed")
def test_a_refused_source_append_counts_toward_the_ten(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(manage, "MAX_AUTO_SOURCES", 1)
    path = tmp_path / "config.yml"
    _put(path, _REFUSES_A_SOURCE)

    outcomes = _scan(tmp_path, caplog, path)

    assert [(o["title"], o["ok"]) for o in outcomes] == [("Yak", False)]
