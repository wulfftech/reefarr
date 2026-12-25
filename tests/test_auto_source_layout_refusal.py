"""auto_source stops asking a config.yml that refuses a whole series to take another.

Whether ruamel can append a series to a config.yml is a fact about the file: over
`series:  # mine` with a one-line series first in it, with a note of its own, every
untracked row is refused the same way (configwriter._reads_back), and a row for a
series config.yml already fetches, which is a source appended and not a series, is
not. A scan that took its first ten rows and asked each would send ten refused rows
to the front of the queue every scan, and the tracked rows behind them would
never be asked. So the first refusal ends the untracked rows for that scan,
costs none of the cap, and the tracked rows go on.

PyYAML is the real one here, as in test_configwriter_unloadable_output: the guard
that refuses is its second half.
"""

from __future__ import annotations

import logging

import pytest

from reefarr import configwriter, manage
from reefarr.config import NotYaml
from reefarr.configwriter import NotWritable

# names, never test functions, or they would be collected twice
from test_configwriter_unloadable_output import _put, _real_pyyaml  # noqa: F401
from test_configwriter import _PYYAML
from test_manage import (_Sonarr, config_for, offer_row, report_with, series, sourcing_cfg,
                         spec)

pytestmark = pytest.mark.skipif(_PYYAML is None, reason="needs the real PyYAML installed")

# `series:  # mine` and a one-line series with a note of its own first in it: the
# file round-trips and a whole series appended to it does not. Two series, so that
# there are two tracked ones, and both one-liners with notes so the file still
# round-trips as it stands.
_REFUSES_A_SERIES = (
    "sonarr:\n  url: http://sonarr.invalid\n"
    "series:  # mine\n"
    "  - {tvdb_id: 10, note: x}  # n0\n"
    "  - {tvdb_id: 11, note: y}  # n1\n"
)


def _untracked(count: int) -> list[dict]:
    """Rows for series Sonarr has and config.yml does not fetch, named to sort first."""
    return [offer_row(f"a{i:02d}", f"A{i:02d} Show", platform="iview", tvdb_id=1000 + i)
            for i in range(count)]


def _tracked() -> list[dict]:
    """Rows for the two series config.yml does fetch (from iview), named to sort last:
    CuriosityStream carries both, and that is a source appended to each."""
    return [offer_row("zed", "Zed", tvdb_id=10), offer_row("yak", "Yak", tvdb_id=11)]


def _library(untracked: int) -> _Sonarr:
    return _Sonarr(existing=[series(f"A{i:02d} Show", tvdb_id=1000 + i)
                             for i in range(untracked)]
                   + [series("Zed", tvdb_id=10), series("Yak", tvdb_id=11)])


@pytest.fixture
def appends(monkeypatch):
    """Each whole-series write asked for, by tvdb id, and each source appended."""
    asked = {"series": [], "source": []}
    real_series, real_source = configwriter.add_series_entry, configwriter.add_source_to_series

    def add_series(path, entry):
        asked["series"].append(entry["tvdb_id"])
        return real_series(path, entry)

    def add_source(path, tvdb_id, source):
        asked["source"].append(tvdb_id)
        return real_source(path, tvdb_id, source)

    monkeypatch.setattr(configwriter, "add_series_entry", add_series)
    monkeypatch.setattr(configwriter, "add_source_to_series", add_source)
    return asked


def _scan(tmp_path, rows, library, path, caplog=None):
    cfg = sourcing_cfg(tmp_path, spec(10, "iview"), spec(11, "iview"))
    report = report_with(candidates=rows)
    if caplog is None:
        return manage.auto_source(cfg, library, report, path)
    with caplog.at_level(logging.INFO, logger="reefarr.manage"):
        return manage.auto_source(cfg, library, report, path)


# ── a layout that refuses a series ──────────────────────────────────────────


def test_eleven_untracked_rows_ahead_of_two_tracked_ones_are_asked_once(
        tmp_path, caplog, appends):
    """The tracked rows would write fine, and must not sit behind ten refused ones."""
    path = tmp_path / "config.yml"
    before = _put(path, _REFUSES_A_SERIES)
    alone = tmp_path / "alone.yml"
    _put(alone, _REFUSES_A_SERIES)
    rows = _untracked(11) + _tracked()

    outcomes = _scan(tmp_path, rows, _library(11), path, caplog)
    only_tracked = _scan(tmp_path, _tracked(), _library(11), alone)

    assert [(o["title"], o["ok"]) for o in outcomes] == [
        ("A00 Show", False), ("Yak", True), ("Zed", True)]
    assert [o["ok"] for o in only_tracked] == [True, True]
    assert appends["series"] == [1000], "one untracked row was asked, the ten behind it were not"
    assert path.read_bytes() != before
    assert path.read_bytes() == alone.read_bytes(), "only the tracked rows' writes are in it"
    assert all(1000 + i not in [s["tvdb_id"] for s in
                                _PYYAML.safe_load(path.read_text(encoding="utf-8"))["series"]]
               for i in range(11))


def test_one_line_says_how_many_were_not_asked_and_why(tmp_path, caplog, appends):
    path = tmp_path / "config.yml"
    _put(path, _REFUSES_A_SERIES)

    _scan(tmp_path, _untracked(11) + _tracked(), _library(11), path, caplog)

    said = [r.getMessage() for r in caplog.records if "not attempted" in r.getMessage()]
    assert said == ["scan: 10 rows not attempted: config.yml is laid out in a way this writer "
                    "cannot append a series to; edit it by hand or restructure series:"]
    # the one that was asked is still said by name, and what ends it is in the log
    assert "scan: not sourcing 'A00 Show' from iview/a00" in caplog.text
    assert caplog.text.count("not sourcing") == 1


def test_a_row_the_layout_refuses_is_asked_again_by_every_scan_but_only_one(
        tmp_path, appends):
    """Nothing is remembered about a refusal, so it is one question a scan and no
    more, not ten, until the file is edited or the rows go."""
    path = tmp_path / "config.yml"
    before = _put(path, _REFUSES_A_SERIES)

    for _scan_number in range(3):
        outcomes = _scan(tmp_path, _untracked(11), _library(11), path)
        assert [o["ok"] for o in outcomes] == [False]
        assert path.read_bytes() == before

    assert appends["series"] == [1000, 1000, 1000]


def test_a_lone_refused_row_has_nothing_behind_it_to_report(tmp_path, caplog):
    path = tmp_path / "config.yml"
    _put(path, _REFUSES_A_SERIES)

    _scan(tmp_path, _untracked(1), _library(1), path, caplog)

    assert "not attempted" not in caplog.text


def test_the_refused_attempt_does_not_use_up_the_cap(tmp_path, monkeypatch, appends):
    """A refusal writes nothing, so it is not one of the writes the cap is for: with a
    cap of two, the two tracked rows behind it both go."""
    monkeypatch.setattr(manage, "MAX_AUTO_SOURCES", 2)
    path = tmp_path / "config.yml"
    _put(path, _REFUSES_A_SERIES)

    outcomes = _scan(tmp_path, _untracked(11) + _tracked(), _library(11), path)

    assert [(o["title"], o["ok"]) for o in outcomes] == [
        ("A00 Show", False), ("Yak", True), ("Zed", True)]


def test_the_cap_still_ends_the_tracked_rows(tmp_path, monkeypatch, appends):
    monkeypatch.setattr(manage, "MAX_AUTO_SOURCES", 1)
    path = tmp_path / "config.yml"
    _put(path, _REFUSES_A_SERIES)

    outcomes = _scan(tmp_path, _untracked(11) + _tracked(), _library(11), path)

    assert [(o["title"], o["ok"]) for o in outcomes] == [("A00 Show", False), ("Yak", True)]


# ── the refusal comes part-way through ──────────────────────────────────────


def test_a_refusal_part_way_through_leaves_what_was_written_and_the_rest_asked_for_nothing(
        tmp_path, caplog, monkeypatch, appends):
    """Two series go in, the third is refused (what the layout does once an earlier
    write has changed it), and the untracked rows after it are not asked."""
    path = config_for(tmp_path)
    real = configwriter.add_series_entry
    calls = []

    def refuses_the_third(path, entry):
        calls.append(entry["tvdb_id"])
        if len(calls) == 3:
            raise NotWritable("config.yml can't take another series in the layout it has: "
                              "it would come out as invalid YAML (line 9 of what it would write)",
                              True)
        return real(path, entry)

    monkeypatch.setattr(configwriter, "add_series_entry", refuses_the_third)
    library = _Sonarr(existing=[series(f"A{i:02d} Show", tvdb_id=1000 + i) for i in range(6)]
                      + [series("Zed", tvdb_id=12)])
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    rows = _untracked(6) + [offer_row("zed", "Zed", tvdb_id=12)]

    with caplog.at_level(logging.INFO, logger="reefarr.manage"):
        outcomes = manage.auto_source(cfg, library, report_with(candidates=rows), path)

    assert [(o["title"], o["ok"]) for o in outcomes] == [
        ("A00 Show", True), ("A01 Show", True), ("A02 Show", False), ("Zed", True)]
    assert calls == [1000, 1001, 1002]
    assert "scan: 3 rows not attempted:" in caplog.text
    ids = [s["tvdb_id"] for s in _PYYAML.safe_load(path.read_text(encoding="utf-8"))["series"]]
    assert ids == [12, 1000, 1001]


# ── a layout that does not refuse ───────────────────────────────────────────


def test_the_cap_counts_writes_exactly_as_it_did_where_nothing_is_refused(
        tmp_path, caplog, appends):
    flood = [offer_row(f"cs-{i}", f"Show {i:02d}", tvdb_id=1000 + i)
             for i in range(manage.MAX_AUTO_SOURCES + 4)]
    library = _Sonarr(existing=[series(f"Show {i:02d}", tvdb_id=1000 + i)
                                for i in range(len(flood))])
    cfg = sourcing_cfg(tmp_path)
    path = config_for(tmp_path)

    outcomes = _scan_with(cfg, library, flood, path, caplog)

    assert len(outcomes) == manage.MAX_AUTO_SOURCES
    assert all(o["ok"] for o in outcomes)
    assert appends["series"] == [1000 + i for i in range(manage.MAX_AUTO_SOURCES)]
    assert "the rest next" in caplog.text
    assert "not attempted" not in caplog.text


@pytest.mark.parametrize("refusal", [
    ValueError("tvdb_id 1000 is already in config.yml"),
    NotYaml("config.yml has a mistake in it at line 3"),
    OSError("disk full"),
], ids=["already-there", "unparsable", "unwritable"])
def test_a_refusal_that_is_not_the_layout_still_counts_toward_the_cap_and_ends_nothing(
        tmp_path, caplog, monkeypatch, refusal):
    """Something already there, a config.yml that doesn't parse right now, a full disk:
    each is about this write and not about the append the layout refuses, and each
    keeps its place in the queue and counts toward the cap. The rows behind are asked."""
    real = configwriter.add_series_entry

    def refuses_the_first_three(path, entry):
        if entry["tvdb_id"] < 1003:
            raise refusal
        return real(path, entry)

    monkeypatch.setattr(configwriter, "add_series_entry", refuses_the_first_three)
    flood = [offer_row(f"cs-{i}", f"Show {i:02d}", tvdb_id=1000 + i)
             for i in range(manage.MAX_AUTO_SOURCES + 4)]
    library = _Sonarr(existing=[series(f"Show {i:02d}", tvdb_id=1000 + i)
                                for i in range(len(flood))])
    cfg = sourcing_cfg(tmp_path)
    path = config_for(tmp_path)

    outcomes = _scan_with(cfg, library, flood, path, caplog)

    assert [o["ok"] for o in outcomes] == [False] * 3 + [True] * (manage.MAX_AUTO_SOURCES - 3)
    assert "not attempted" not in caplog.text


def test_a_tracked_row_the_layout_refuses_does_not_end_the_untracked_ones(
        tmp_path, caplog, monkeypatch):
    """The two appends are refused by different layouts, so a refused source says
    nothing about whether a series would go in."""
    def refuses(path, tvdb_id, source):
        raise NotWritable("config.yml can't be written back in the layout it has: it would "
                          "come out as invalid YAML (line 9 of what it would write)")

    monkeypatch.setattr(configwriter, "add_source_to_series", refuses)
    library = _Sonarr(existing=[series("Show 00", tvdb_id=1000), series("Show 01", tvdb_id=1001),
                                series("Gruen", tvdb_id=12)])
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    path = config_for(tmp_path)
    rows = [offer_row("gruen", "Gruen", tvdb_id=12),
            offer_row("cs-0", "Show 00", tvdb_id=1000),
            offer_row("cs-1", "Show 01", tvdb_id=1001)]

    outcomes = _scan_with(cfg, library, rows, path, caplog)

    assert [(o["title"], o["ok"]) for o in outcomes] == [
        ("Gruen", False), ("Show 00", True), ("Show 01", True)]
    assert "not attempted" not in caplog.text


def _scan_with(cfg, library, rows, path, caplog):
    with caplog.at_level(logging.INFO, logger="reefarr.manage"):
        return manage.auto_source(cfg, library, report_with(candidates=rows), path)


# ── what wire() says ────────────────────────────────────────────────────────


def test_wire_still_unpacks_as_wired_and_detail_and_says_when_it_was_the_layout(tmp_path):
    path = tmp_path / "config.yml"
    _put(path, _REFUSES_A_SERIES)
    untracked = _untracked(1)[0]
    tracked = _tracked()[0]

    wired, detail = manage.wire(path, untracked, tracked=False)
    assert wired is False and detail.startswith("config.yml can't be written back")
    assert manage.wire(path, untracked, tracked=False).layout_refused is True

    result = manage.wire(path, tracked, tracked=True)
    assert tuple(result) == (True, "curiositystream zed")
    assert result.layout_refused is False
