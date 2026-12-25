"""Canary for the ruamel.yaml release configwriter was written against.

configwriter keeps comments by moving ruamel's private comment tokens about
(`ca.items` slots, `ca.end`, `ca.comment`, CommentToken, CommentMark) and by
reading a token's `start_mark.column`. None of that is API. A release that files
comments differently would not fail a save: the write guard refuses text that
isn't YAML, but a comment that has moved to the next entry is still YAML. So the
range below is the one tests/test_configwriter*.py were run against, and
requirements.txt is capped at its top.

When this fails, do what its message says: re-run the configwriter tests on the
new ruamel, then move the range here and in requirements.txt together.
"""

from __future__ import annotations

import io
import re
from importlib import metadata
from pathlib import Path

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedBase, CommentedMap, CommentedSeq
from ruamel.yaml.error import CommentMark
from ruamel.yaml.tokens import CommentToken

# the versions the configwriter tests have passed on: 0.18.0, 0.18.17 and 0.19.1
TESTED_FROM = (0, 18)
TESTED_BELOW = (0, 20)
# the same range, as requirements.txt writes it
REQUIREMENT = (f"ruamel.yaml>={TESTED_FROM[0]}.{TESTED_FROM[1]},"
               f"<{TESTED_BELOW[0]}.{TESTED_BELOW[1]}")

REQUIREMENTS = Path(__file__).resolve().parent.parent / "requirements.txt"

REDO = ("re-run tests/test_configwriter*.py against this ruamel.yaml; if they pass, "
        "raise TESTED_BELOW here and the upper bound in requirements.txt together, "
        "and if they don't, configwriter's comment handling needs to follow ruamel")

# a file with the places configwriter looks for a comment that _layout_problems
# reads back: above and after a key, end of line, between and after list items,
# under a key that holds a block, after a block scalar at the root and one indented,
# after a flow map or an empty item that ends a block list (a `ca.end`), after a
# flow map that is a key's value, end of file. A shape that isn't here is only
# covered by tests/test_configwriter*.py.
DOC = """\
# head
sonarr:
  url: http://s   # eol note
  key: k
  # below the block

series:
  - title: a  # note a
    tvdb_id: 1
  # between the items
  - title: b
    tvdb_id: 2
outer:
  # under outer
  text: |
    body
  # end of outer
tags:
  - x  # note x
  - y
flow:
  - {tvdb_id: 3}  # note flow
lastflow:
  - a: 1
  - {tvdb_id: 4}
# after a flow item
gaps:
  - x
  -
# after an empty item
inline: {a: 1}  # note inline
notes: |
  block
  # not a comment
# end of file
"""


def _version_tuple(version: str) -> tuple:
    """The leading numbers of a version string: `0.19.1` is (0, 19, 1), and
    `0.20.0rc1` is (0, 20, 0)."""
    return tuple(int(n) for n in re.findall(r"\d+", version.split("+")[0])[:3])


def _range_problem(version: str) -> str | None:
    """Why `version` is not one the configwriter tests passed on, or None."""
    got = _version_tuple(version)
    if TESTED_FROM <= got[:2] < TESTED_BELOW:
        return None
    return (f"ruamel.yaml {version} is outside >={TESTED_FROM[0]}.{TESTED_FROM[1]},"
            f"<{TESTED_BELOW[0]}.{TESTED_BELOW[1]}, the range configwriter's comment "
            f"handling was tested on: {REDO}")


def _column(token) -> object:
    return getattr(getattr(token, "start_mark", None), "column", None)


def _layout_problems(doc) -> list[str]:
    """What configwriter reads off a loaded `DOC` that isn't there, one line each."""
    problems = []

    def need(ok: bool, what: str) -> None:
        if not ok:
            problems.append(what)

    ca = getattr(doc, "ca", None)
    need(ca is not None, "CommentedMap.ca")
    if ca is None:
        return problems
    need(isinstance(getattr(ca, "items", None), dict), "ca.items is a dict")
    need(isinstance(getattr(ca, "end", None), list), "ca.end is a list")
    need(hasattr(ca, "comment"), "ca.comment on a document")
    if problems:
        return problems

    # _tail_cells reads slot 2 of a mapping key and slot 0 of a list item, and
    # _hang_above writes slot 1, so a slot is a list of at least four
    eol = doc["sonarr"].ca.items.get("url")
    need(isinstance(eol, list) and len(eol) >= 4, "a ca.items slot is a list of four")
    if isinstance(eol, list) and len(eol) >= 3:
        token = eol[2]
        need(isinstance(token, CommentToken), "an end-of-line note is a CommentToken")
        need(isinstance(getattr(token, "value", None), str), "CommentToken.value")
        need(getattr(token, "value", "").startswith("# eol note"),
             "an end-of-line note is slot 2 of the key it follows")
        # _line_text indents from the column, so a token that reports another one
        # would write its lines back at the wrong depth
        need(_column(token) == 18, "CommentToken.start_mark.column is the token's own")

    # the lines between two entries are the first one's, on its deepest last key
    last = doc["series"][0].ca.items.get("tvdb_id")
    need(isinstance(last, list) and len(last) > 2 and isinstance(last[2], CommentToken)
         and "# between the items" in last[2].value,
         "the comment between two entries is filed on the first's last key")
    if isinstance(last, list) and len(last) > 2:
        need(_column(last[2]) == 2, "the column of a token between two entries")

    # a list item's own note is slot 0 of the list's ca.items[index]
    for name in ("tags", "flow"):
        item = doc[name].ca.items.get(0)
        need(isinstance(item, list) and item and isinstance(item[0], CommentToken),
             f"a note on a {name} item is slot 0 of ca.items[index]")

    # the lines after a block scalar are the scalar's own token, in the parent's
    # slot 2 and nowhere else (_tail_cells reads [2] and _drop_at reads [1] and [3])
    for owner, key, text, column in ((doc, "notes", "# end of file", 0),
                                     (doc["outer"], "text", "# end of outer", 2)):
        slot = owner.ca.items.get(key)
        ok = isinstance(slot, list) and len(slot) >= 4
        need(ok, f"ca.items for the block scalar {key}")
        if ok:
            need(isinstance(slot[2], CommentToken) and text in slot[2].value,
                 f"the lines after the block scalar {key} are slot 2 of its key")
            need(slot[0] is None and slot[1] is None and slot[3] is None,
                 f"nothing else is filed with the block scalar {key}")
            need(isinstance(slot[2], CommentToken) and _column(slot[2]) == column,
                 f"the column of the token after the block scalar {key}")

    # the lines under a key that holds a block, before its first key, are slot 3 of
    # that key: _insert_first moves them down and _drop_at takes them along
    header = doc.ca.items.get("outer")
    ok = isinstance(header, list) and len(header) >= 4 and isinstance(header[3], list)
    need(ok and any("# under outer" in t.value for t in header[3]),
         "the comment under a key that holds a block is slot 3 of that key")
    if ok:
        need(header[0] is None and header[1] is None and header[2] is None,
             "the comment under a key that holds a block is filed nowhere else")

    # a flow map or an empty item that ends a block list has no token of its own to
    # carry the lines after it, so ruamel files them on the list's `ca.end`: that is
    # what _inside_cells and _take_cells read, and _tail_cells needs both places
    for name, text in (("lastflow", "# after a flow item"),
                       ("gaps", "# after an empty item")):
        end = getattr(doc[name].ca, "end", None)
        ok = isinstance(end, list) and len(end) == 1 and isinstance(end[0], CommentToken)
        need(ok, f"the lines after the last item of {name} are its ca.end")
        if ok:
            need(end[0].value.startswith(text),
                 f"the lines after the last item of {name} are its ca.end")
            need(_column(end[0]) == 0, f"the column of the ca.end token of {name}")
        item = doc[name].ca.items.get(len(doc[name]) - 1)
        need(item is None or item[0] is None,
             f"the lines after the last item of {name} are not on the item itself")

    # a flow map that is a key's value keeps its note in slot 2 of that key
    inline = doc.ca.items.get("inline")
    need(isinstance(inline, list) and len(inline) >= 3
         and isinstance(inline[2], CommentToken) and "# note inline" in inline[2].value,
         "a note after a flow map value is slot 2 of its key")

    need(isinstance(doc["series"], CommentedSeq) and isinstance(doc["sonarr"], CommentedMap),
         "the round-trip collections CommentedMap and CommentedSeq")
    anchor = getattr(doc["sonarr"], "anchor", None)
    need(hasattr(anchor, "value"), "node.anchor.value")
    # _is_flow says `is True`, so a flow node has to answer with True itself
    nodes = (doc["flow"][0], doc["sonarr"], doc["series"], doc["outer"])
    need(all(hasattr(getattr(node, "fa", None), "flow_style") for node in nodes),
         "node.fa.flow_style()")
    if not problems:
        need(doc["flow"][0].fa.flow_style() is True, "a flow node's fa.flow_style() is True")
        need(all(node.fa.flow_style() is not True for node in nodes[1:]),
             "a block node's fa.flow_style() is not True")
    return problems


def _yaml() -> YAML:
    y = YAML()
    y.preserve_quotes = True
    y.width = 100
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def _dump(doc) -> str:
    out = io.StringIO()
    _yaml().dump(doc, out)
    return out.getvalue()


def _installed_problem() -> str | None:
    """`_range_problem` of the ruamel.yaml that is installed here."""
    return _range_problem(metadata.version("ruamel.yaml"))


def test_installed_ruamel_is_the_tested_one():
    problem = _installed_problem()
    assert problem is None, problem


def test_an_installed_ruamel_outside_the_range_fails_the_installed_check(monkeypatch):
    """The check that guards the cap, fed a release past it. It has to ask for
    ruamel.yaml by name and take the answer as it is."""
    asked = []

    def fake(name):
        asked.append(name)
        return "0.20.0"

    monkeypatch.setattr(metadata, "version", fake)
    problem = _installed_problem()
    assert asked == ["ruamel.yaml"]
    assert problem is not None and "0.20.0" in problem
    assert "tests/test_configwriter*.py" in problem
    monkeypatch.setattr(metadata, "version", lambda name: "0.19.1")
    assert _installed_problem() is None


def test_the_range_check_says_what_to_re_run():
    for version in ("0.17.40", "0.20.0", "0.20.0rc1", "1.0.0", "0.100.0"):
        problem = _range_problem(version)
        assert problem is not None, version
        assert "tests/test_configwriter*.py" in problem and "requirements.txt" in problem
    for version in ("0.18.0", "0.18.17", "0.19.1", "0.19.99"):
        assert _range_problem(version) is None, version


def test_requirements_pins_the_range_this_file_tests():
    lines = [ln.split("#")[0].strip() for ln in REQUIREMENTS.read_text("utf-8").splitlines()]
    assert REQUIREMENT in lines, (
        f"requirements.txt must say {REQUIREMENT}, the range TESTED_FROM and TESTED_BELOW "
        f"in this file spell: {REDO}")


def test_the_comment_layout_configwriter_reads_is_there():
    doc = _yaml().load(DOC)
    problems = _layout_problems(doc)
    assert not problems, (
        "ruamel.yaml no longer lays comments out the way configwriter reads them "
        f"({'; '.join(problems)}): {REDO}")


def test_a_token_configwriter_builds_is_written_where_it_is_hung():
    """The other half of the layout: what configwriter makes, ruamel has to write.
    _hang_above puts a CommentToken in slot 1 of a key or item, _hand_on one in
    `ca.end` of a document, and both are written as the comment lines they hold."""
    doc = _yaml().load(DOC)
    above_key = CommentToken("# above key\n", CommentMark(0))
    doc["sonarr"].ca.items.setdefault("key", [None, None, None, None])
    doc["sonarr"].ca.items["key"][1] = [above_key]
    above_item = CommentToken("# above item\n", CommentMark(0))
    doc["series"].ca.items.setdefault(1, [None, None, None, None])
    doc["series"].ca.items[1][1] = [above_item]
    doc.ca.end = [CommentToken("# tail\n", CommentMark(0))] + list(doc.ca.end)
    lines = _dump(doc).splitlines()
    assert lines[lines.index("  key: k") - 1] == "# above key"
    assert lines[lines.index("  - title: b") - 1] == "# above item"
    assert lines[-1] == "# tail"


def test_end_of_file_lines_are_written_off_a_document_with_no_comment_list():
    """_hand_on gives a document `ca.comment = [None, None]` before it sets `ca.end`,
    because ruamel writes `ca.end` only off a document that has a comment list, and
    one with nothing above its first key has none. DOC has a head comment, so it
    never takes this path."""
    bare = _yaml().load("a: 1\n")
    assert bare.ca.comment is None
    bare.ca.end = [CommentToken("# tail\n", CommentMark(0))]
    assert _dump(bare) == "a: 1\n"
    bare.ca.comment = [None, None]
    assert _dump(bare).splitlines() == ["a: 1", "# tail"]


def test_the_layout_check_names_what_is_missing():
    """The canary has to be able to fail: a document with no `ca`, and one whose
    slots are the wrong shape, are both named."""

    class Bare:
        pass

    assert _layout_problems(Bare()) == ["CommentedMap.ca"]
    doc = _yaml().load(DOC)
    doc.ca.items["sonarr"] = "not a slot"
    doc["sonarr"].ca.items["url"] = [None, None]
    problems = _layout_problems(doc)
    assert "a ca.items slot is a list of four" in problems


def test_the_layout_check_names_a_token_that_has_moved(monkeypatch):
    """Each thing configwriter reads by position, value or shape is checked for
    that, not for being present."""
    # the Format class every node's `fa` is an instance of
    format_class = type(_yaml().load("a: [1]\n")["a"].fa)

    def move_notes_token(doc, m):
        slot = doc.ca.items["notes"]
        slot[3], slot[2] = slot[2], None

    def column_zero(doc, m):
        doc["sonarr"].ca.items["url"][2].start_mark.column = 0

    def between_column(doc, m):
        doc["series"][0].ca.items["tvdb_id"][2].start_mark.column = 0

    def nested_scalar_column(doc, m):
        doc["outer"].ca.items["text"][2].start_mark.column = 0

    def header_moved(doc, m):
        slot = doc.ca.items["outer"]
        slot[1], slot[3] = slot[3], None

    def header_reworded(doc, m):
        doc.ca.items["outer"][3][0].value = "# another\n"

    def end_moved(doc, m):
        doc["lastflow"].ca.end = []

    def end_reworded(doc, m):
        doc["gaps"].ca.end[0].value = "# another\n"

    def end_column(doc, m):
        doc["gaps"].ca.end[0].start_mark.column = 2

    def end_on_the_item(doc, m):
        doc["lastflow"].ca.items[1] = [doc["lastflow"].ca.end[0], None, None, None]

    def inline_moved(doc, m):
        slot = doc.ca.items["inline"]
        slot[3], slot[2] = slot[2], None

    def flow_truthy(doc, m):
        m.setattr(format_class, "flow_style", lambda self: 1)

    def block_says_flow(doc, m):
        m.setattr(format_class, "flow_style", lambda self: True)

    assert _layout_problems(_yaml().load(DOC)) == []
    for change, what in (
            (move_notes_token, "the lines after the block scalar notes"),
            (column_zero, "CommentToken.start_mark.column"),
            (between_column, "the column of a token between two entries"),
            (nested_scalar_column, "the column of the token after the block scalar text"),
            (header_moved, "slot 3 of that key"),
            (header_reworded, "slot 3 of that key"),
            (end_moved, "the lines after the last item of lastflow are its ca.end"),
            (end_reworded, "the lines after the last item of gaps are its ca.end"),
            (end_column, "the column of the ca.end token of gaps"),
            (end_on_the_item, "of lastflow are not on the item itself"),
            (inline_moved, "slot 2 of its key"),
            (flow_truthy, "a flow node's fa.flow_style() is True"),
            (block_says_flow, "a block node's fa.flow_style() is not True")):
        with monkeypatch.context() as m:
            doc = _yaml().load(DOC)
            change(doc, m)
            found = _layout_problems(doc)
        assert any(what in p for p in found), (change.__name__, found)


def test_a_ruamel_that_stops_filing_the_lines_after_a_last_flow_item_fails_the_canary(monkeypatch):
    """The failure the canary exists for, made for real instead of by editing a loaded
    document: yaml_end_comment_extend is what puts the lines after a flow-map or empty
    last item on the list's `ca.end`, and with it gone the loader drops them, so the
    layout check has to name both lists. A canary that only asked for `ca.end` to be
    a list passed on this."""
    monkeypatch.setattr(CommentedBase, "yaml_end_comment_extend", lambda self, *a, **k: None)
    found = _layout_problems(_yaml().load(DOC))
    for name in ("lastflow", "gaps"):
        assert f"the lines after the last item of {name} are its ca.end" in found, found
