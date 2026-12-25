"""The comments a save can not keep, because ruamel has dropped them before any
write here has touched anything.

configwriter promises that every comment and blank line
outside what a write replaced is still there afterwards, which holds only for the
ones ruamel itself round-trips. Its docstring and the README list the exceptions.
Each of them is here, so that what the docs list is what is true: a file with the
shape goes through a real writer and comes back without the comment, and what
comes back is what a plain load and dump of the same file gives, so it is
ruamel's doing and no write's.

They are pinned, not skipped, on purpose. requirements.txt takes ruamel.yaml
from 0.18 up to, not including, 0.20 (see tests/test_ruamel_canary.py), and one
in that range that starts keeping a shape it drops today fails its test here.
The same goes for a release past the cap, once the cap is raised and the tests
re-run. Either is the moment to take that shape out of the docs' list. That is not
a regression to fix in configwriter; the docstring and the README are the thing to
edit.

The list is what a search found, and a list of shapes can be missing one:
comments inside a flow collection spread over several lines go too. So the
search is here as well,
in test_a_comment_in_any_place_of_a_typical_config_survives_a_load_and_dump: a
comment in every place a config-shaped file has room for one, each on its own, all
kept. It cannot show that no shape is missing from the list, only that a file
laid out the way config.example.yml and a series form write it has none, and that
a ruamel which starts dropping one of those is caught here and not by a person
whose notes went.
"""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from reefarr import configwriter
from reefarr.configwriter import add_series_entry, update_series_entry, update_sonarr_web_url

_SONARR = "sonarr:\n  url: http://sonarr:8989\n"
_WEB_URL = "  web_url: http://sonarr.lan:8989\n"
_SONARR_WEB = "sonarr:\n" + _WEB_URL + "  url: http://sonarr:8989\n"

# (before, after) for update_sonarr_web_url(path, "http://sonarr.lan:8989"): the
# writer puts web_url first under sonarr:, so `after` is what a load and dump of
# `before` gives with that one line added, and _WEB_URL is taken out of it below to
# ask ruamel the same question with nothing changed.
_LOSSES = {
    # a block list of flow items: the comment (and the blank line above it) between
    # one and a second that has a note after it. Where the first has the note, or
    # neither does, they are kept.
    "comment-before-a-flow-item-with-a-note": (
        _SONARR + "\nseries:\n  - {tvdb_id: 1, sources: []}\n\n  # c\n"
                  "  - {tvdb_id: 2, sources: []}   # eol\n",
        _SONARR_WEB +
        "\nseries:\n  - {tvdb_id: 1, sources: []}\n  - {tvdb_id: 2, sources: []}   # eol\n"),
    # the comment and the marker: `---` is written only where a comment or a
    # directive needs it
    "comment-above-a-document-start": (
        "# above the marker\n---\n" + _SONARR,
        _SONARR_WEB),
    "document-start-marker": (
        "---\n" + _SONARR,
        _SONARR_WEB),
    "document-end-marker-and-what-follows-it": (
        _SONARR + "...\n# after the end\n",
        _SONARR_WEB),
    # an empty line is kept and a line of spaces is not
    "whitespace-only-line-between-comments": (
        _SONARR + "# one\n   \n# two\nqueue:\n  enabled: false\n",
        _SONARR_WEB +
        "# one\n# two\nqueue:\n  enabled: false\n"),
    # a list nested in a list, ending in an empty `-`: the comment after it
    "comment-after-a-nested-list-ending-in-an-empty-item": (
        _SONARR + "series:\n  -\n    - a\n    -\n\n  # after\n  - b\n",
        _SONARR_WEB +
        "series:\n  -   - a\n      - \n  - b\n"),
    # a flow collection spread over several lines: every comment inside it, whichever
    # place it is in. A save of series 2 costs series 1 its notes on `seasons:`
    # for any of these. The note after the
    # closing bracket is not one of them (see the neighbours below).
    "note-after-an-item-of-a-multi-line-flow-list": (
        _SONARR + "\nseries:\n  - tvdb_id: 1\n    seasons: [1,   # first\n      2,   # second\n"
                  "      3]\n    sources: []\n",
        _SONARR_WEB + "\nseries:\n  - tvdb_id: 1\n    seasons: [1, 2, 3]\n    sources: []\n"),
    "note-after-an-item-of-a-multi-line-flow-map": (
        _SONARR + "\nproviders:\n  youtube:\n    yt_dlp: {player_client: android,   # c1\n"
                  "      x: 1}\n",
        _SONARR_WEB + "\nproviders:\n  youtube:\n    yt_dlp: {player_client: android, x: 1}\n"),
    "line-of-its-own-inside-a-multi-line-flow-list": (
        _SONARR + "\nseries:\n  - tvdb_id: 1\n    seasons: [1,\n      # between\n      2]\n"
                  "    sources: []\n",
        _SONARR_WEB + "\nseries:\n  - tvdb_id: 1\n    seasons: [1, 2]\n    sources: []\n"),
    "note-after-the-opening-bracket-of-a-multi-line-flow-list": (
        _SONARR + "\nseries:\n  - tvdb_id: 1\n    seasons: [   # open\n      1, 2]\n"
                  "    sources: []\n",
        _SONARR_WEB + "\nseries:\n  - tvdb_id: 1\n    seasons: [1, 2]\n    sources: []\n"),
}

# The comments each of those loses, the ones the docs say do not come back. Every
# case that loses one has an entry; the marker cases lose no comment of their own
# and the whitespace-only line is not a comment.
_LOST = {
    "comment-before-a-flow-item-with-a-note": ["# c"],
    "comment-above-a-document-start": ["# above the marker"],
    "document-end-marker-and-what-follows-it": ["# after the end"],
    "comment-after-a-nested-list-ending-in-an-empty-item": ["# after"],
    "note-after-an-item-of-a-multi-line-flow-list": ["# first", "# second"],
    "note-after-an-item-of-a-multi-line-flow-map": ["# c1"],
    "line-of-its-own-inside-a-multi-line-flow-list": ["# between"],
    "note-after-the-opening-bracket-of-a-multi-line-flow-list": ["# open"],
}

# (before, after) for the same save, of the notes ruamel does not drop but moves: a
# note at the end of the line of an alias, a merge, an anchor on a block or an empty
# `-` item comes back on a line of its own, and so reads as being about what comes
# after it. It is a `# note` in each, so that the text is found either way.
_MOVED = {
    "note-after-an-alias": (
        _SONARR + "a: &x\n  k: 1\nc: *x   # note\nd: 1\n",
        _SONARR_WEB + "a: &x\n  k: 1\nc: *x\n        # note\nd: 1\n"),
    "note-after-a-merge": (
        _SONARR + "a: &x\n  k: 1\nm:\n  <<: *x   # note\n  n: 1\n",
        _SONARR_WEB + "a: &x\n  k: 1\nm:\n  <<: *x\n           # note\n  n: 1\n"),
    "note-after-an-anchor-on-a-block": (
        _SONARR + "a: &x   # note\n  k: 1\nc: *x\n",
        _SONARR_WEB + "a: &x\n        # note\n  k: 1\nc: *x\n"),
    "note-after-an-anchor-on-a-list-item": (
        _SONARR + "s:\n  - &x   # note\n    k: 1\n  - *x\n",
        _SONARR_WEB + "s:\n         # note\n  - &x\n    k: 1\n  - *x\n"),
    "note-after-an-empty-list-item": (
        _SONARR + "j:\n  - a\n  -   # note\n  - x\n",
        _SONARR_WEB + "j:\n  - a\n  - \n      # note\n  - x\n"),
}


def _plain(text: str) -> str:
    """`text` through ruamel with nothing changed, as configwriter's own _new_yaml."""
    out = io.StringIO()
    rt = configwriter._new_yaml()
    rt.dump(rt.load(text), out)
    return out.getvalue()


@pytest.mark.parametrize("case", list(_LOSSES))
def test_a_save_loses_what_a_plain_load_and_dump_loses_and_nothing_else(tmp_path, case):
    before, after = _LOSSES[case]
    path = tmp_path / "config.yml"
    path.write_bytes(before.encode("utf-8"))

    update_sonarr_web_url(path, "http://sonarr.lan:8989")

    saved = path.read_bytes().decode("utf-8")
    assert saved == after, f"{case}: the docs list this as lost, and it comes back different"
    assert saved.replace(_WEB_URL, "", 1) == _plain(before), (
        f"{case}: a plain load and dump is not what the save is, so it is the write's loss")
    # and it is a loss: the file the docs say is not kept, is not
    assert saved.replace(_WEB_URL, "", 1) != before
    for note in _LOST.get(case, []):
        assert note in before and note not in saved, f"{case}: {note!r} is meant to be lost"


@pytest.mark.parametrize("case", list(_MOVED))
def test_a_note_ruamel_moves_comes_back_on_a_line_of_its_own_by_a_plain_load_and_dump(
        tmp_path, case):
    """Not a loss, so it is not in the list of what is dropped, and not in the
    same place either: what the docs say is that it moves. It is on a line of
    nothing else afterwards, which is what makes it read as being about the line
    below."""
    before, after = _MOVED[case]
    path = tmp_path / "config.yml"
    path.write_bytes(before.encode("utf-8"))

    update_sonarr_web_url(path, "http://sonarr.lan:8989")

    saved = path.read_bytes().decode("utf-8")
    assert saved == after
    assert saved.replace(_WEB_URL, "", 1) == _plain(before), (
        f"{case}: a plain load and dump is not what the save is, so it is the write's move")
    assert not any(line.strip() == "# note" for line in before.splitlines())
    assert any(line.strip() == "# note" for line in saved.splitlines())


# How docs/config-yml.md and the module docstring each say every shape pinned above, as the
# words they share. A shape can be pinned above and missing from the docs with
# every pin still passing, so that is what fails here, and so does a case that
# has no entry.
_SAID = {
    "comment-before-a-flow-item-with-a-note": "when the second has",
    "comment-above-a-document-start": "above an explicit `---`",
    "document-start-marker": "above an explicit `---`",
    "document-end-marker-and-what-follows-it": "follows a `...`",
    "whitespace-only-line-between-comments": "nothing but spaces",
    "comment-after-a-nested-list-ending-in-an-empty-item": "ends in an empty `-`",
    "note-after-an-item-of-a-multi-line-flow-list": "note after the closing bracket",
    "note-after-an-item-of-a-multi-line-flow-map": "note after the closing bracket",
    "line-of-its-own-inside-a-multi-line-flow-list": "note after the closing bracket",
    "note-after-the-opening-bracket-of-a-multi-line-flow-list": "note after the closing bracket",
    "note-after-an-alias": "alias (`c: *x`)",
    "note-after-a-merge": "merge (`<<: *x`)",
    "note-after-an-anchor-on-a-block": "anchor on a block (`a: &x`)",
    "note-after-an-anchor-on-a-list-item": "anchor on a block (`a: &x`)",
    "note-after-an-empty-list-item": "empty `-` item",
}


def test_the_docs_and_the_module_docstring_say_every_shape_pinned_here():
    root = Path(__file__).resolve().parent.parent
    docs = {"docs/config-yml.md": (root / "docs" / "config-yml.md").read_bytes().decode("utf-8"),
            "configwriter.py's docstring": configwriter.__doc__}
    said = {name: " ".join(text.split()) for name, text in docs.items()}

    unsaid = [case for case in [*_LOSSES, *_MOVED] if case not in _SAID]
    assert unsaid == [], f"pinned here and not said which words the docs say them in: {unsaid}"
    missing = [(name, case) for case in _SAID for name in said if _SAID[case] not in said[name]]
    assert missing == []


def test_a_series_save_costs_the_other_series_nothing_a_plain_load_and_dump_would_not(tmp_path):
    """Saving series 2 drops the notes inside series 1's
    multi-line `seasons:`. That is not the series save's doing, every save of anything
    does it, and it is all the save costs: every other line is where it was,
    including the comment above series 2 and the paragraph after `series:`."""
    before = (_SONARR +
              "\nseries:\n  - tvdb_id: 1\n    seasons: [1,   # first\n      2,   # second\n"
              "      3]\n    sources: []\n\n  # about the second\n  - tvdb_id: 2\n    sources:\n"
              "      - type: iview\n        show: two\n\n# about queue:\nqueue:\n  enabled: false\n")
    path = tmp_path / "config.yml"
    path.write_bytes(before.encode("utf-8"))

    update_series_entry(path, 2, {"tvdb_id": 2, "sources": [{"type": "iview", "show": "new"}]})

    assert path.read_bytes().decode("utf-8") == (
        _SONARR +
        "\nseries:\n  - tvdb_id: 1\n    seasons: [1, 2, 3]\n    sources: []\n\n"
        "  # about the second\n  - tvdb_id: 2\n    sources:\n      - type: iview\n"
        "        show: new\n\n# about queue:\nqueue:\n  enabled: false\n")


def test_a_file_that_is_nothing_but_comments_loses_them_on_its_first_write(tmp_path):
    """There is no document for ruamel to hang them on, so it hands back nothing
    for a file that is all comments and _load starts an empty one. A new install
    starts from config.example.yml, which has a document, so this is a file
    somebody emptied out; and _load_for_writing already refuses one that is not
    there at all."""
    path = tmp_path / "config.yml"
    path.write_bytes(b"# one\n# two\n")

    add_series_entry(path, {"tvdb_id": 9, "sources": [{"type": "iview", "show": "x"}]})

    assert path.read_bytes().decode("utf-8") == ("series:\n  - tvdb_id: 9\n    sources:\n"
                                                 "      - type: iview\n        show: x\n")
    assert configwriter._new_yaml().load("# one\n# two\n") is None


@pytest.mark.parametrize("kept", [
    # where the first flow item has the note, or neither has, ruamel keeps it
    "\nseries:\n  - {tvdb_id: 1, sources: []}   # eol\n\n  # c\n  - {tvdb_id: 2, sources: []}\n",
    "\nseries:\n  - {tvdb_id: 1, sources: []}\n\n  # c\n  - {tvdb_id: 2, sources: []}\n",
    # a line with nothing on it is an empty line and is kept
    "# one\n\n# two\nqueue:\n  enabled: false\n",
    # a flow collection on one line keeps the note after it and the lines below it
    "\nseries:\n  - tvdb_id: 1\n    seasons: [1, 2, 3]   # eol\n    sources: []\n    # below\n",
    "\nproviders:\n  youtube:\n    yt_dlp: {player_client: android}   # eol\n# below\nq: 1\n",
], ids=["note-on-the-first", "no-notes", "empty-line-between-comments",
        "one-line-flow-list-with-a-note", "one-line-flow-map-with-a-note"])
def test_the_neighbouring_shapes_are_kept(tmp_path, kept):
    """So the list in the docs is as narrow as it says: the shape next to each
    loss, one thing different, comes back with every comment."""
    path = tmp_path / "config.yml"
    path.write_bytes((_SONARR + kept).encode("utf-8"))

    update_sonarr_web_url(path, "http://sonarr.lan:8989")

    assert path.read_bytes().decode("utf-8") == _SONARR_WEB + kept


def test_the_note_after_the_closing_bracket_of_a_multi_line_flow_list_is_kept(tmp_path):
    """The one comment of a flow collection spread over several lines that is not
    dropped, and the reason the docs say "inside": it is joined onto one line, and
    the note is written after the bracket with a single space (a layout change, and
    ruamel's). The line below it is kept as well."""
    before = _SONARR + "\nseasons: [1,\n  2]   # eol\n# below\nb: 1\n"
    path = tmp_path / "config.yml"
    path.write_bytes(before.encode("utf-8"))

    update_sonarr_web_url(path, "http://sonarr.lan:8989")

    saved = path.read_bytes().decode("utf-8")
    assert saved == _SONARR_WEB + "\nseasons: [1, 2] # eol\n# below\nb: 1\n"
    assert saved.replace(_WEB_URL, "", 1) == _plain(before)


# A file of the shapes a config.yml has: the series of config.example.yml and what
# the series form writes (a block entry, a flow entry, block and flow lists, a flow
# map), and a providers block. It is its own text and not config.example.yml,
# which is covered whole further down, because every line of it is asked below and
# 369 of them, four ways each, would be slow.
_TYPICAL = """\
sonarr:
  url: http://sonarr:8989
series:
  - tvdb_id: 1
    note: one
    sources:
      - type: iview
        show: one
        season: 1
        title_strip: ["a", "b"]
      - type: youtube
        url: https://example.com/playlist
        yt_dlp:
          player_client:
            - android
            - web
          extractor_args: {youtube: {player_client: [android]}}
  - tvdb_id: 2
    sources: []
  - {tvdb_id: 3, sources: [{type: iview, show: three}]}
providers:
  youtube:
    max_per_run: 3
    gap_minutes: 2
    yt_dlp: {player_client: android, x: 1}
"""


def test_a_comment_in_any_place_of_a_typical_config_survives_a_load_and_dump():
    """The search the list of losses came from, kept: one comment at a time in
    every place each line offers (at the end of it, above it at its own indent,
    above it in the first column, and after a blank line), and one at the end of
    the file. Each has to come back in the same place: a note on the line it was
    written on, and a comment above the line it was above. Only one at a time, which
    is the difference from the losses above, every one of which needs a second
    comment or a shape of its own beside it. What is asked is that a config with a
    note anywhere in it and nothing else out of the ordinary loses none, which is
    what the README says a save of it is safe for."""
    assert _plain(_TYPICAL) == _TYPICAL
    lines = _TYPICAL.rstrip("\n").split("\n")
    safe = YAML(typ="safe")
    data = safe.load(_TYPICAL)
    wrong = []

    def check(kind, i, variant):
        assert safe.load(variant) == data, f"{kind} {i}: not a comment at all"
        out = _plain(variant).split("\n")
        at = [n for n, text in enumerate(out) if "# T" in text]
        if len(at) != 1:
            wrong.append(f"{kind} before line {i + 1}: the comment is gone")
            return
        n = at[0]
        if kind == "eol":
            if out[n].split("#")[0].strip() != lines[i].strip():
                wrong.append(f"{kind} on line {i + 1}: it is not on that line now: {out[n]!r}")
        elif kind != "end" and out[n + 1].strip() != lines[i].strip():
            wrong.append(f"{kind} before line {i + 1}: it is above {out[n + 1]!r} now")

    for i, line in enumerate(lines):
        indent = line[: len(line) - len(line.lstrip())]
        check("eol", i, "\n".join(lines[:i] + [line + "   # T"] + lines[i + 1:]) + "\n")
        check("own-indent", i, "\n".join(lines[:i] + [indent + "# T"] + lines[i:]) + "\n")
        check("own-column-0", i, "\n".join(lines[:i] + ["# T"] + lines[i:]) + "\n")
        check("after-a-blank", i, "\n".join(lines[:i] + ["", indent + "# T"] + lines[i:]) + "\n")
    check("end", len(lines), _TYPICAL + "# T\n")

    assert wrong == []


def test_the_shipped_example_config_loses_nothing_on_a_load_and_dump():
    """The README says none of the shapes above is in config.example.yml, which is
    what a config.yml is started from and annotated in. The one file whose every
    comment the list has to have been checked against: it comes back byte for byte,
    so a save of it costs only what was asked."""
    root = Path(__file__).resolve().parent.parent
    text = (root / "config.example.yml").read_bytes().decode("utf-8").replace("\r\n", "\n")

    assert _plain(text) == text
