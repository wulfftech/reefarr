"""A row the pages leave out is said once in the log, by count.

rows_in refuses a row that cannot be addressed and a row that is no mapping,
and a hand edit that left a stray space on a key made the row vanish from
/manage and /discover with nothing in the log. read_state says so, once per
state of the file: a page that renders again reads the same file and stays
quiet. What the file holds is never written to the log, since it is the one
thing here somebody else can edit.
"""
from __future__ import annotations

import json
import logging

import pytest

from reefarr import manage

from test_web import _addable, _drawn, _in_sonarr, _manage_state, web_client  # noqa: F401

MARKER = "PLANTED-MARKER-9f3a"


def _row(key="gruen", **kw):
    return {"key": key, "platform": "iview", "title": "Gruen", **kw}


def _write(path, **groups):
    path.write_text(json.dumps(groups), encoding="utf-8")
    return path


def _said(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == manage.log.name and r.levelno == logging.WARNING]


@pytest.fixture(autouse=True)
def _forget_what_was_examined():
    manage._examined.clear()
    yield
    manage._examined.clear()


@pytest.fixture
def caplog_manage(caplog):
    caplog.set_level(logging.DEBUG, logger=manage.log.name)
    return caplog


def test_a_padded_key_is_said_once_with_its_group_and_count(tmp_path, caplog_manage):
    path = _write(tmp_path / "s.json", absent=[_row("gruen "), _row("bluey"), _row(" hard-quiz")])

    manage.read_state(path)

    said = _said(caplog_manage)
    assert len(said) == 1
    assert "absent: 2 not addressable" in said[0]


def test_each_group_and_reason_is_named_in_the_one_line(tmp_path, caplog_manage):
    path = _write(tmp_path / "s.json",
                  arrivals=[_row(platform=None), "text", 5],
                  candidates=[_row("bluey"), None],
                  absent="not a list")

    manage.read_state(path)

    said = _said(caplog_manage)
    assert len(said) == 1
    assert "arrivals: 2 not a mapping" in said[0]
    assert "arrivals: 1 not addressable" in said[0]
    assert "candidates: 1 not a mapping" in said[0]
    assert "candidates: 0" not in said[0]
    assert "absent: the group is not a list" in said[0]


def test_a_clean_file_says_nothing(tmp_path, caplog_manage):
    path = _write(tmp_path / "s.json", arrivals=[_row()], candidates=[], absent=[_row("bluey")])

    manage.read_state(path)

    assert _said(caplog_manage) == []


@pytest.mark.parametrize("content", ["", "{", "[]", "5"])
def test_a_file_that_is_not_a_scan_says_nothing_here(tmp_path, caplog_manage, content):
    path = tmp_path / "s.json"
    path.write_text(content, encoding="utf-8")

    assert manage.read_state(path) == {}
    assert _said(caplog_manage) == []


def test_a_group_a_scan_never_wrote_is_no_refusal(tmp_path, caplog_manage):
    manage.read_state(_write(tmp_path / "s.json", counts={"iview": 3}))

    assert _said(caplog_manage) == []


@pytest.mark.parametrize("group", ["arrivals", "candidates", "absent"])
def test_a_group_that_is_null_is_no_refusal(tmp_path, caplog_manage, group):
    manage.read_state(_write(tmp_path / "s.json", **{group: None}))

    assert _said(caplog_manage) == []


@pytest.mark.parametrize("not_a_list", ["text", {}, 0, "", False, 5, {"key": "gruen"}])
def test_a_group_present_and_not_a_list_is_said_however_empty(tmp_path, caplog_manage, not_a_list):
    # falsy or not, rows_in drops the whole group, so the log has to say so
    path = _write(tmp_path / "s.json", absent=not_a_list)

    report = manage.read_state(path)

    assert manage.rows_in(report, "absent") == []
    said = _said(caplog_manage)
    assert len(said) == 1
    assert "absent: the group is not a list" in said[0]


def test_nothing_the_file_holds_is_in_the_log(tmp_path, caplog_manage):
    hostile = {
        "key": f"{MARKER} ", "platform": f"{MARKER}\n", "url": f"http://{MARKER}.invalid/",
        "title": MARKER, "tvdb_id": [MARKER],
    }
    path = _write(tmp_path / "s.json",
                  arrivals=[hostile, f"{MARKER} row as text"],
                  candidates=[{MARKER: MARKER}],
                  absent=f"{MARKER} where the list goes")
    _write(tmp_path / "t.json", **{MARKER: [hostile]})

    manage.read_state(path)
    manage.read_state(tmp_path / "t.json")

    assert _said(caplog_manage)
    assert MARKER not in caplog_manage.text
    assert MARKER not in " ".join(str(r.args) for r in caplog_manage.records)


def test_a_second_read_of_the_same_file_is_quiet(tmp_path, caplog_manage):
    path = _write(tmp_path / "s.json", absent=[_row("gruen ")])

    for _ in range(3):
        manage.read_state(path)

    assert len(_said(caplog_manage)) == 1


def test_a_file_that_changed_is_said_again(tmp_path, caplog_manage):
    path = _write(tmp_path / "s.json", absent=[_row("gruen ")])
    manage.read_state(path)
    _write(path, absent=[_row("gruen "), _row("bluey ")])

    manage.read_state(path)

    said = _said(caplog_manage)
    assert len(said) == 2
    assert "absent: 2 not addressable" in said[1]


def test_a_file_mended_and_broken_again_is_said_again(tmp_path, caplog_manage):
    broken = {"absent": [_row("gruen ")]}
    path = _write(tmp_path / "s.json", **broken)
    manage.read_state(path)
    _write(path, absent=[_row("gruen")])
    manage.read_state(path)

    _write(path, **broken)
    manage.read_state(path)

    assert len(_said(caplog_manage)) == 2


def test_two_files_are_remembered_apart(tmp_path, caplog_manage):
    one = _write(tmp_path / "one.json", absent=[_row("gruen ")])
    two = _write(tmp_path / "two.json", absent=[_row("gruen ")])

    manage.read_state(one)
    manage.read_state(two)

    assert len(_said(caplog_manage)) == 2


def test_the_rows_kept_are_the_same_with_the_log_on(tmp_path, caplog_manage):
    path = _write(tmp_path / "s.json", absent=[_row("gruen "), _row("bluey")])

    report = manage.read_state(path)

    assert [r["key"] for r in manage.rows_in(report, "absent")] == ["bluey"]


def test_the_page_rendering_again_does_not_say_it_again(web_client, tmp_path, caplog_manage):  # noqa: F811
    client, _, _ = web_client
    _in_sonarr(1, 777)
    _manage_state(tmp_path / "manage.json",
                  absent=[{**_addable("gruen ", "Padded"), "platform": "iview"}, _addable("bluey", "Bluey")])

    first = _drawn(client)
    _drawn(client)
    _drawn(client)

    assert "Padded" not in first
    said = _said(caplog_manage)
    assert len(said) == 1
    assert "absent: 1 not addressable" in said[0]


def test_an_edit_that_leaves_the_file_the_same_length_is_said_again(tmp_path, caplog_manage):
    path = _write(tmp_path / "s.json", absent=[_row("gruen ")])
    manage.read_state(path)
    before = path.stat().st_size
    _write(path, absent=[_row("bluey ")])
    assert path.stat().st_size == before

    manage.read_state(path)

    assert len(_said(caplog_manage)) == 2


@pytest.mark.parametrize("odd", [
    _row("k" * (manage.MAX_KEY + 1)),
    _row(platform="p" * (manage.MAX_KEY + 1)),
    _row(tvdb_id=[1]),
    _row(tvdb_id={"a": 1}),
    _row(tvdb_id="9" * (manage.MAX_KEY + 1)),
    _row(""),
    _row("   "),
    _row("gruen\n"),
    _row(platform=""),
    _row(platform="iview\t"),
])
def test_the_hint_names_every_refusal_not_only_padding(tmp_path, caplog_manage, odd):
    manage.read_state(_write(tmp_path / "s.json", candidates=[odd]))

    said = _said(caplog_manage)
    assert len(said) == 1
    assert "candidates: 1 not addressable" in said[0]
    assert f"not over {manage.MAX_KEY} characters" in said[0]
    assert "tvdb_id" in said[0]
    assert "something in it" in said[0]
    assert "no whitespace either side" in said[0]


# every way rows_in leaves a row out, plus rows it keeps, in one list
_MATRIX = [
    _row("ok"), _row("padded "), _row(" padded"), _row("tab\t"), _row("nl\n"),
    _row(""), _row("   "), _row(platform=" iview"), _row(platform=""), _row(platform=None),
    _row("long" * 100), _row(platform="p" * 201), _row("k" * 200),
    _row("a", tvdb_id=[1]), _row("b", tvdb_id={"x": 1}), _row("c", tvdb_id=123),
    _row("d", tvdb_id="9" * 201), _row("e", tvdb_id=None),
    {"platform": "iview", "title": "no key"}, {"key": "nokey-platform"},
    "text", 5, None, ["a"], [],
]


def _counted(line, group):
    """The refusals `line` states for `group`, summed, without naming a reason."""
    total = 0
    for part in line.split("(", 1)[1].rsplit(")", 1)[0].split("; "):
        head, _, rest = part.partition(": ")
        if head == group and rest[:1].isdigit():
            total += int(rest.split(" ", 1)[0])
    return total


@pytest.mark.parametrize("group", ["arrivals", "candidates", "absent"])
def test_the_log_counts_exactly_the_rows_rows_in_leaves_out(tmp_path, caplog_manage, group):
    path = _write(tmp_path / "s.json", **{group: _MATRIX})
    report = manage.read_state(path)

    left_out = len(_MATRIX) - len(manage.rows_in(report, group))

    assert left_out > 0
    said = _said(caplog_manage)
    assert len(said) == 1
    assert _counted(said[0], group) == left_out


def test_a_group_holding_only_good_rows_says_nothing_next_to_one_that_does(tmp_path, caplog_manage):
    good = [_row("ok"), _row("e", tvdb_id=None)]
    path = _write(tmp_path / "s.json", arrivals=good, candidates=_MATRIX, absent=good)
    report = manage.read_state(path)

    said = _said(caplog_manage)
    assert _counted(said[0], "arrivals") == len(good) - len(manage.rows_in(report, "arrivals")) == 0
    assert _counted(said[0], "absent") == 0
    assert _counted(said[0], "candidates") == len(_MATRIX) - len(manage.rows_in(report, "candidates"))
