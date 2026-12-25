"""Saving a series leaves every line that is not that entry's own where it was.

ruamel files the comment lines that follow a block under
the block's deepest last key: the blank line and the comment above the next
series, and the paragraph after `series:` that documents the next top-level key,
all hang off the last key of the entry before them. Assigning a new dict over
the entry takes those with the old node: the first of two series would take the
second's comment with it, and the last the paragraph after `series:`.
update_series_entry and update_provider both hand them on.

The lines that follow an entry are somebody else's, so they are handed on to
whatever comes next in the file: the next entry, else the next top-level key,
else the end of the document. What is inside the entry is its own and is
rewritten with it. The strongest thing to assert is the plain one, that every
byte outside the replaced entry is the byte that was there, so most of this file
asserts exactly that: the file with the old entry's text swapped for the new
one's, and nothing else different.

add_source_to_series and add_series_entry have the same hazard the other way
round. They lose nothing, but appending under the last item of a list would put
the new source or entry *after* the lines hanging there, so the next series'
comment would end up inside the entry above, and the paragraph after `series:`
above the entry that had just been added. They are here because they use the same
primitives, and so are the shapes of last value whose lines are not filed where
a scalar's are: a flow collection or an empty item with no
end-of-line note (whose lines ruamel files on the enclosing block sequence's
`ca.end`), a block scalar (whose token has no first line to skip), and an alias
(whose lines are the anchor's). Clearing a provider whose last key is one would
delete the paragraph after it, and appending to a series whose last key is one
would put the paragraph above the new entry.

Real files, real ruamel, as in test_configwriter.py. What is asserted about the
rest of the file is its comments and, for a file already laid out the way the
writer lays it out, its bytes: ruamel writes the whole file back in one layout,
which is _load and _dump's, and is pinned separately below.
"""

from __future__ import annotations

import os

import pytest
from ruamel.yaml import YAML

from reefarr.configwriter import (add_series_entry, add_source_to_series, get_series_entry,
                                     update_provider, update_series_entry, update_settings,
                                     update_sonarr_web_url)


def _put(tmp_path, text: str, newline: str = "\n"):
    path = tmp_path / "config.yml"
    path.write_bytes(text.replace("\n", newline).encode("utf-8"))
    return path


def _text(path) -> str:
    """What is on disk, exactly: a CRLF file is written back CRLF, so nothing here
    needs its line endings normalised before it is compared, and the tests that run
    on both compare against the expected text in the file's own endings (_as)."""
    return path.read_bytes().decode("utf-8")


def _as(text: str, newline: str) -> str:
    return text.replace("\n", newline)


def _series_ids(path) -> list:
    """The series in the file, read back by a parser that is not configwriter's."""
    doc = YAML(typ="safe").load(_text(path))
    return [entry["tvdb_id"] for entry in doc["series"]]


def _entry(n: int, show: str = "changed") -> dict:
    """What the edit form posts for series `n`: the whole entry, every time."""
    return {"tvdb_id": n, "sources": [{"type": "iview", "show": show}]}


def _block(n: int, show: str = "changed") -> str:
    """That entry as configwriter writes it: block style, four-space sequence."""
    return f"  - tvdb_id: {n}\n    sources:\n      - type: iview\n        show: {show}\n"


NEWLINES = pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])

_FIRST = ("  - tvdb_id: 1   # the id\n"
          "    note: one   # a note\n"
          "    sources:\n"
          "      - type: iview\n"
          "        show: one   # eol one\n")
_SECOND = ("  - tvdb_id: 2\n"
           "    sources:\n"
           "      - type: iview\n"
           "        show: two   # eol two\n")
_THIRD = ("  - tvdb_id: 3\n"
          "    sources:\n"
          "      - type: iview\n"
          "        show: three\n")

# a hand-annotated file of the shape config.example.yml suggests: a comment above
# the first entry, a blank line and a comment between the first two, a comment
# straight under the second with no blank, and a paragraph after `series:` that is
# about the key after it
_CONFIG = ("# copy to config/config.yml and edit.\n"
           "\n"
           "sonarr:\n"
           "  url: http://sonarr:8989\n"
           "\n"
           "# every show that is fetched, one entry each\n"
           "series:\n"
           "  # the first show, which is here because it was asked for\n"
           + _FIRST +
           "\n"
           "  # the second show, which needs a note\n"
           + _SECOND +
           "  # straight under the second, no blank line\n"
           + _THIRD +
           "\n"
           "# the paragraph after series:, which documents queue:\n"
           "queue:\n"
           "  enabled: false\n")


@NEWLINES
@pytest.mark.parametrize("n, old", [(1, _FIRST), (2, _SECOND), (3, _THIRD)],
                         ids=["first", "middle", "last"])
def test_saving_one_entry_changes_that_entry_and_no_other_byte(tmp_path, newline, n, old):
    """The first took the comment above the second with it; the last took the
    paragraph after series:. Every line outside the entry is what was there,
    which includes the comment above the entry itself, the blank lines between
    entries, and the one with no blank line under it."""
    path = _put(tmp_path, _CONFIG, newline)

    update_series_entry(path, n, _entry(n))

    assert _text(path) == _as(_CONFIG.replace(old, _block(n)), newline)
    assert _series_ids(path) == [1, 2, 3]


def test_the_entry_s_own_comments_go_with_it(tmp_path):
    """Its end-of-line notes and the lines between its keys are the entry's, and
    it is rewritten from what the form posted, so they go: `note:` is the way to
    say something about a series that lasts. The docstring says this."""
    text = ("series:\n"
            "  - tvdb_id: 1   # the id\n"
            "    # about the note\n"
            "    note: one   # a note\n"
            "    sources:\n"
            "      # about the source\n"
            "      - type: iview   # the type\n"
            "        show: one\n"
            "\n"
            "  # the next show\n"
            "  - tvdb_id: 2\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: two\n")
    path = _put(tmp_path, text)

    update_series_entry(path, 1, _entry(1))

    assert _text(path) == "series:\n" + _block(1) + "\n  # the next show\n" + _block(2, "two")


def test_a_save_that_changes_nothing_writes_nothing(tmp_path):
    """The same rule as the provider and settings saves, for the same reason:
    config.yml is live shared state, and a form submission is not an edit. It
    also means opening the edit page and pressing Save costs the entry's own
    comments nothing, which is the commonest way to lose them. Checked on the
    mtime, since a rewrite that comes out as the same text still moves it."""
    path = _put(tmp_path, _CONFIG)
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    before = path.read_bytes()

    update_series_entry(path, 1, {"tvdb_id": 1, "note": "one",
                                  "sources": [{"type": "iview", "show": "one"}]})

    assert path.stat().st_mtime_ns == 1_000_000_000
    assert path.read_bytes() == before


def test_a_key_dropped_and_a_key_added_change_nothing_outside_the_entry(tmp_path):
    """Dropping the last key, the one with a comment at its end and the lines
    after it, must not take those lines with it; adding one puts it in the
    entry, in the order the form posted, and nowhere else."""
    text = ("series:\n"
            "  - tvdb_id: 1\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: one\n"
            "    check_air_date: true   # the site lies about dates\n"
            "\n"
            "  # the next show\n"
            "  - tvdb_id: 2\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: two\n"
            "\n"
            "# after series\n"
            "queue:\n"
            "  enabled: false\n")
    path = _put(tmp_path, text)

    update_series_entry(path, 1, _entry(1))
    assert _text(path) == text.replace(
        "        show: one\n    check_air_date: true   # the site lies about dates\n",
        "        show: changed\n")

    update_series_entry(path, 2, {"tvdb_id": 2, "min_duration": 600,
                                  "sources": [{"type": "iview", "show": "two"}]})
    assert _text(path) == text.replace(
        "        show: one\n    check_air_date: true   # the site lies about dates\n",
        "        show: changed\n").replace(
        "  - tvdb_id: 2\n    sources:", "  - tvdb_id: 2\n    min_duration: 600\n    sources:")


@NEWLINES
def test_saving_every_entry_in_turn_keeps_all_the_lines_between_them(tmp_path, newline):
    """After the first write the lines are filed under a different key than the
    one ruamel put them under on the way in, and the next save has to find them
    there. Three saves, one after another, on the same file."""
    path = _put(tmp_path, _CONFIG, newline)

    for n in (1, 2, 3):
        update_series_entry(path, n, _entry(n))
    for n in (3, 1, 2):
        update_series_entry(path, n, _entry(n, "again"))

    expected = _CONFIG
    for n, old in ((1, _FIRST), (2, _SECOND), (3, _THIRD)):
        expected = expected.replace(old, _block(n, "again"))
    assert _text(path) == _as(expected, newline)


_ONLY = ("series:\n"
         "  # the only show\n"
         "  - tvdb_id: 1   # eol\n"
         "    sources:\n"
         "      - type: iview\n"
         "        show: one\n"
         "\n"
         "# what to do next, at the end of the file\n")


@NEWLINES
def test_a_single_entry_with_a_paragraph_at_the_end_of_the_file(tmp_path, newline):
    """Nothing follows series: at all, so the paragraph is end-of-document text,
    which ruamel only writes from a document that has a comment list of its own,
    and this one has nothing written above its first key."""
    path = _put(tmp_path, _ONLY, newline)

    update_series_entry(path, 1, _entry(1))

    assert _text(path) == _as("series:\n  # the only show\n" + _block(1)
                              + "\n# what to do next, at the end of the file\n", newline)


# ── what is and is not promised about the rest of the file ──────────────────

_FOUR = ("sonarr:\n"
         "    url: x\n"
         "\n"
         "# every show\n"
         "series:\n"
         "    - tvdb_id: 1\n"
         "      sources:\n"
         "          - type: iview\n"
         "            show: one\n"
         "\n"
         "    # the second\n"
         "    - tvdb_id: 2\n"
         "      sources:\n"
         "          - type: iview\n"
         "            show: two\n"
         "\n"
         "# after series\n"
         "queue:\n"
         "    enabled: false\n")


def _notes(text: str) -> list:
    """Every comment line and blank line in the file, in order, as written but for
    the indentation: what a save must not lose, move or reorder."""
    return [line.strip() for line in text.splitlines()
            if not line.strip() or line.strip().startswith("#")]


@NEWLINES
@pytest.mark.parametrize("n", [1, 2])
def test_a_file_laid_out_another_way_keeps_every_comment_and_blank_line_in_order(
        tmp_path, newline, n):
    """The README promises the comments, not the bytes. ruamel writes the whole
    file back in the layout this module gives it (two-space mappings, dashes two
    in), so a four-space file is re-indented by any save, and its comments keep the
    column they were written at. That is _load and _dump's, and it costs nothing
    that matters: every comment and every blank line is still there, in the order
    it was, above the thing it was written above."""
    path = _put(tmp_path, _FOUR, newline)

    update_series_entry(path, n, _entry(n))

    out = _text(path)
    assert _notes(out) == _notes(_FOUR)
    assert out.index("# the second") < out.index("tvdb_id: 2")
    assert out.index("# every show") < out.index("series:")
    assert out.index("# after series") < out.index("queue:")
    assert _series_ids(path) == [1, 2]


# ── what the last value of the entry looks like ─────────────────────────────

# Each is series 1 written out whole, ending in one of the shapes its last line
# can have. ruamel files what follows in a different place for each: a scalar's own
# token; a flow collection's key or item, but only when it carries an end-of-line
# note, and otherwise the enclosing block sequence's `ca.end`, which is also where
# the lines after an empty item and after a null value in a block mapping go; and
# after a block scalar, a token of its own with no first line to skip. A table that
# only wrote the note would pass while every one of those lost lines.
_SHAPES = {
    "scalar": "  - tvdb_id: 1\n    note: hi   # eol\n",
    "scalar-no-comment": "  - tvdb_id: 1\n    note: hi\n",
    "block-sources": ("  - tvdb_id: 1\n    sources:\n      - type: iview\n"
                      "        show: one   # eol\n"),
    "block-seq-of-scalars": "  - tvdb_id: 1\n    seasons:\n      - 1\n      - 2   # eol\n",
    "flow-seq": "  - tvdb_id: 1\n    seasons: [1, 2]   # eol\n",
    "flow-seq-no-eol": "  - tvdb_id: 1\n    seasons: [1, 2]\n",
    "flow-sources": "  - tvdb_id: 1\n    sources: [{type: iview, show: one}]   # eol\n",
    "flow-sources-no-eol": "  - tvdb_id: 1\n    sources: [{type: iview, show: one}]\n",
    "flow-map-last-key": ("  - tvdb_id: 1\n    sources:\n      - type: youtube\n"
                          "        url: https://x\n        yt_dlp: {player_client: android}   # eol\n"),
    "flow-map-last-key-no-eol": ("  - tvdb_id: 1\n    sources:\n      - type: youtube\n"
                                 "        url: https://x\n        yt_dlp: {player_client: android}\n"),
    "empty-map": ("  - tvdb_id: 1\n    sources:\n      - type: youtube\n"
                  "        url: https://x\n        yt_dlp: {}   # eol\n"),
    "empty-map-no-eol": ("  - tvdb_id: 1\n    sources:\n      - type: youtube\n"
                         "        url: https://x\n        yt_dlp: {}\n"),
    # an empty list has no flow style to ruamel and no last item to descend to
    "empty-seq": "  - tvdb_id: 1\n    seasons: []   # eol\n",
    "empty-seq-no-eol": "  - tvdb_id: 1\n    seasons: []\n",
    "flow-entry": "  - {tvdb_id: 1, sources: [{type: iview, show: one}]}   # eol\n",
    "flow-entry-no-comment": "  - {tvdb_id: 1, sources: [{type: iview, show: one}]}\n",
    # a block sequence whose last item is written on one line, or not at all
    "block-sources-flow-item": ("  - tvdb_id: 1\n    sources:\n"
                                "      - {type: iview, show: one}\n"),
    "block-seq-of-flow-seqs": "  - tvdb_id: 1\n    seasons:\n      - [1, 2]\n",
    # ruamel writes an empty item as a dash and a space, so that is how it is here
    "block-seq-empty-item": "  - tvdb_id: 1\n    seasons:\n      - \n",
    "null-last-key": ("  - tvdb_id: 1\n    sources:\n      - type: iview\n"
                      "        show: one\n        label:\n"),
    # block scalars: nothing follows the last line of one on its own line, so
    # everything after it is somebody else's
    "literal": "  - tvdb_id: 1\n    note: |\n      multi\n      line\n",
    "literal-strip": "  - tvdb_id: 1\n    note: |-\n      multi\n      line\n",
    "folded": "  - tvdb_id: 1\n    note: >\n      multi\n      line\n",
    "literal-keep": "  - tvdb_id: 1\n    note: |+\n      multi\n      line\n",
    "literal-header-note": "  - tvdb_id: 1\n    note: |   # about this\n      multi\n      line\n",
    "literal-in-source": ("  - tvdb_id: 1\n    sources:\n      - type: iview\n        show: one\n"
                          "        note: |\n          multi\n          line\n"),
    "literal-seq-item": "  - tvdb_id: 1\n    seasons:\n      - |\n        multi\n        line\n",
}
# `|+` keeps the blank lines after its text as part of the value, so they are the
# scalar's own and go with the entry: see test_a_blank_line_under_a_keep_scalar_is_its_own.
# It is only run where the entry is replaced, since ruamel writes one with nothing
# kept as a plain `|` and the shape would not come back as it went in.
_KEPT = {"literal-keep"}
_TAILS = {
    "nothing": "",
    "blank": "\n",
    "comment-under": "  # about what follows\n",
    "blank-and-comment": "\n  # about what follows\n",
    "two-paragraphs": "\n  # about what follows\n\n  # and a second paragraph\n",
}
_FOLLOWS = {
    "another-entry": _block(2, "two"),
    "another-key": "\n# after series\nqueue:\n  enabled: false\n",
    "end-of-file": "",
}
# The tails the two writers that append are run against. The code they run is the
# same for every tail, and what varies is the shape of the token it is in, which
# these three cover: a blank line alone, a comment with no blank line above it (a
# token that starts at the `#`, so its indentation is in the column and not the
# text), and a paragraph after a blank line.
_APPEND_TAILS = ("blank", "comment-under", "two-paragraphs")


def _matrix(tails=tuple(_TAILS), follows=tuple(_FOLLOWS), replaced=True):
    """(shape, tail, follows) for every combination that has one right answer.
    `replaced` is whether the writer rewrites the shape, as opposed to leaving it
    where it is and adding after it."""
    return [pytest.param(shape, tail, follow, id=f"{shape}-{tail}-{follow}")
            for shape in _SHAPES for tail in tails for follow in follows
            if not (shape in _KEPT and (not replaced
                                        or (_TAILS[tail] + _FOLLOWS[follow]).startswith("\n")))]


@pytest.mark.parametrize("shape, tail, follows", _matrix())
def test_the_lines_after_an_entry_stay_whatever_its_last_value_looks_like(
        tmp_path, shape, tail, follows):
    """The whole matrix, because the lines are hung somewhere different for each
    shape and are handed on to somewhere different for each thing that follows.
    The last two rows of the follows column are end-of-document text and a
    top-level key's paragraph."""
    before = "series:\n" + _SHAPES[shape] + _TAILS[tail] + _FOLLOWS[follows]
    path = _put(tmp_path, before)

    update_series_entry(path, 1, _entry(1))

    assert _text(path) == "series:\n" + _block(1) + _TAILS[tail] + _FOLLOWS[follows]


def test_a_blank_line_under_a_keep_scalar_is_its_own(tmp_path):
    """`|+` keeps every blank line after its text as part of the value, so the
    blank line below it went into the scalar and goes with the entry, and the
    comment under that is what follows the entry. Kept out of the matrix, where a
    blank line is always the next thing's."""
    path = _put(tmp_path, "series:\n" + _SHAPES["literal-keep"] + "\n  # about what follows\n"
                          + _block(2, "two"))

    update_series_entry(path, 1, _entry(1))

    assert _text(path) == "series:\n" + _block(1) + "  # about what follows\n" + _block(2, "two")


_FLOW = ("series:\n"
         "  - {tvdb_id: 1, sources: [{type: iview, show: one}]}   # flow one\n"
         "\n"
         "  # above two\n"
         "  - {tvdb_id: 2, sources: [{type: iview, show: two}]}\n"
         "  - {tvdb_id: 3, sources: [{type: iview, show: three}]}   # flow three\n"
         "\n"
         "# after series\n"
         "queue:\n"
         "  enabled: false\n")


@pytest.mark.parametrize("n, old", [
    (1, "  - {tvdb_id: 1, sources: [{type: iview, show: one}]}   # flow one\n"),
    (2, "  - {tvdb_id: 2, sources: [{type: iview, show: two}]}\n"),
    (3, "  - {tvdb_id: 3, sources: [{type: iview, show: three}]}   # flow three\n"),
], ids=["first", "middle", "last"])
def test_a_flow_style_entry_is_written_as_a_block_and_its_neighbours_are_untouched(
        tmp_path, n, old):
    """A flow entry's own end-of-line note and the lines after it share one
    token, on the sequence item rather than in the entry. Left where it is it
    is written after the new entry's dash, so a comment lands inside the
    entry and the line under it is indented into it. The entry comes out in
    block style whatever it went in as, which is how the form writes."""
    path = _put(tmp_path, _FLOW)

    update_series_entry(path, n, _entry(n))

    assert _text(path) == _FLOW.replace(old, _block(n))
    assert _series_ids(path) == [1, 2, 3]


# ── an alias is not the entry's ─────────────────────────────────────────────

# `sources: *s` is the very same object as the list `shared:` defines, so what
# ruamel filed on that list, the paragraph after it, is on the alias too. It is
# not after the series that only mentions it. The list ends in a block item, whose
# lines are on its last key, or in a flow one, whose lines are on the list's
# `ca.end`: both are on the alias.
_ITEMS = {"block": "- type: iview\n  show: s1\n", "flow": "- {type: iview, show: s1}\n"}
_KINDS = pytest.mark.parametrize("kind", list(_ITEMS))


def _indent(text: str, by: int) -> str:
    return "".join(" " * by + line + "\n" for line in text.splitlines())


def _shared(kind: str) -> str:
    """The list is defined at the top of the file and aliased by series 1."""
    return ("shared: &s\n" + _indent(_ITEMS[kind], 2) +
            "\n"
            "# about the queue key\n"
            "queue:\n"
            "  enabled: false\n"
            "series:\n"
            "  - tvdb_id: 1\n"
            "    sources: *s\n"
            "\n"
            "  # above the second series\n"
            "  - tvdb_id: 2\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: two\n")


def _defined(kind: str) -> str:
    """The other way round: the anchor is written in series 1, an alias of it in
    series 2, so the lines after the list are after the entry that defines it."""
    return ("series:\n"
            "  - tvdb_id: 1\n"
            "    sources: &s\n" + _indent(_ITEMS[kind], 6) +
            "\n"
            "  # above the second series\n"
            "  - tvdb_id: 2\n"
            "    sources: *s\n"
            "\n"
            "# after series\n"
            "queue:\n"
            "  enabled: false\n")


def test_an_alias_in_the_entry_that_defines_the_anchor_is_not_the_definition(tmp_path):
    """`other: *s` is the last key, and it is the same object as `sources: &s`,
    so a finder that only asks whether the node is anchored takes the list's lines
    for its own: the comment above `other:`, which is between the entry's keys
    and goes with it, would be handed on to sit above the next series as well."""
    text = ("series:\n"
            "  - tvdb_id: 1\n"
            "    sources: &s\n"
            "      - type: iview\n"
            "        show: one\n"
            "    # about the copy\n"
            "    other: *s\n"
            "\n"
            "  # about two\n"
            "  - tvdb_id: 2\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: two\n")
    path = _put(tmp_path, text)

    update_series_entry(path, 1, _entry(1))

    assert _text(path) == "series:\n" + _block(1) + "\n  # about two\n" + _block(2, "two")


def test_the_list_a_source_goes_into_is_the_one_the_entry_holds_and_not_an_equal_one(tmp_path):
    """Two series with the same sources: the list is found by being that object,
    not by being equal to it, or the lines are taken from one series and handed on
    to sit above the other."""
    text = ("series:\n"
            "  - tvdb_id: 1\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: same\n"
            "\n"
            "  # about two\n"
            "  - tvdb_id: 2\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: same\n"
            "\n"
            "# after series\n"
            "queue:\n"
            "  enabled: false\n")
    path = _put(tmp_path, text)

    add_source_to_series(path, 2, _SOURCE)

    assert _text(path) == text.replace("        show: same\n\n# after", "        show: same\n" + _ADDED
                                       + "\n# after")


def test_a_shared_value_nested_in_a_provider_is_replaced_without_the_lines_after_it(tmp_path):
    """The block is edited key by key, but `yt_dlp: &opts` is replaced whole, and
    the old node lives on in the alias below it: it must not take the comment for
    the next provider with it, or write it again there."""
    path = _put(tmp_path, "providers:\n"
                          "  iview:\n"
                          "    yt_dlp: &opts\n"
                          "      player_client: android\n"
                          "  # about youtube\n"
                          "  youtube:\n"
                          "    yt_dlp: *opts\n"
                          "\n"
                          "# the series paragraph\n"
                          "series: []\n")

    update_provider(path, "iview", {"yt_dlp": {"player_client": "ios"}})

    assert _text(path) == ("providers:\n"
                           "  iview:\n"
                           "    yt_dlp:\n"
                           "      player_client: ios\n"
                           "  # about youtube\n"
                           "  youtube:\n"
                           "    yt_dlp:\n"
                           "      player_client: android\n"
                           "\n"
                           "# the series paragraph\n"
                           "series: []\n")


@_KINDS
def test_replacing_an_entry_that_aliases_a_list_does_not_write_the_lists_lines_again(
        tmp_path, kind):
    """Descended into, the alias would give up the anchor's paragraph as the lines
    after the series, and replacing series 1 would write it a second time above
    series 2 while it stayed where it is, above queue:."""
    path = _put(tmp_path, _shared(kind))

    update_series_entry(path, 1, _entry(1))

    # the anchor is no longer used twice, so ruamel stops writing the `&s`
    assert _text(path) == (_shared(kind).replace("  - tvdb_id: 1\n    sources: *s\n", _block(1))
                           .replace("shared: &s\n", "shared:\n"))


@_KINDS
def test_appending_a_source_through_an_alias_does_not_move_the_lists_lines(tmp_path, kind):
    """A finder that took the anchor's own paragraph would move it out from above
    queue: to above series 2. The source is appended to the shared list, and the
    list's paragraph stays under it."""
    path = _put(tmp_path, _shared(kind))

    add_source_to_series(path, 1, _SOURCE)

    assert _text(path) == _shared(kind).replace(
        _indent(_ITEMS[kind], 2), _indent(_ITEMS[kind], 2) + "  - type: youtube\n    url: https://x\n")


@_KINDS
def test_replacing_the_entry_that_defines_an_anchor_leaves_the_lines_after_it_once(
        tmp_path, kind):
    """Its own lines are after the entry, as any entry's are, and go above the next
    series. The anchor lives on in the alias, and must not carry them there a
    second time."""
    path = _put(tmp_path, _defined(kind))

    update_series_entry(path, 1, _entry(1))

    assert _text(path) == (
        _defined(kind).replace("  - tvdb_id: 1\n    sources: &s\n" + _indent(_ITEMS[kind], 6), _block(1))
        .replace("sources: *s\n", "sources:\n" + _indent(_ITEMS[kind], 6)))


@_KINDS
def test_replacing_the_entry_that_only_aliases_the_anchor_leaves_the_lines_where_they_are(
        tmp_path, kind):
    path = _put(tmp_path, _defined(kind))

    update_series_entry(path, 2, _entry(2))

    assert _text(path) == _defined(kind).replace(
        "  - tvdb_id: 2\n    sources: *s\n", _block(2)).replace("sources: &s\n", "sources:\n")


@_KINDS
@pytest.mark.parametrize("n", [1, 2])
def test_appending_a_source_to_either_end_of_an_anchor_leaves_the_lines_between_the_series(
        tmp_path, kind, n):
    path = _put(tmp_path, _defined(kind))

    add_source_to_series(path, n, _SOURCE)

    assert _text(path) == _defined(kind).replace(
        _indent(_ITEMS[kind], 6), _indent(_ITEMS[kind], 6) + _ADDED)


@_KINDS
def test_an_entry_added_after_an_aliasing_one_keeps_the_lines_after_series(tmp_path, kind):
    path = _put(tmp_path, _defined(kind))

    add_series_entry(path, _entry(9, "nine"))

    assert _text(path) == _defined(kind).replace(
        "\n# after series\n", _block(9, "nine") + "\n# after series\n")


# ── the two writers that append ─────────────────────────────────────────────

_SOURCE = {"type": "youtube", "url": "https://x"}
_ADDED = "      - type: youtube\n        url: https://x\n"


@pytest.mark.parametrize("n, old, new", [
    (1, _FIRST, _FIRST + _ADDED),
    (2, _SECOND, _SECOND + _ADDED),
    (3, _THIRD, _THIRD + _ADDED),
], ids=["first", "middle", "last"])
def test_a_source_appended_lands_in_its_entry_and_the_lines_after_stay_after(
        tmp_path, n, old, new):
    """Appended with nothing done about them, the source goes in below the lines
    ruamel hangs under the entry's last key: the next series' comment inside
    this entry for the first two, and the paragraph after series: for the last.
    Nothing is lost, and every one of them is in the wrong place. The scan's
    auto_source does this with nobody watching."""
    path = _put(tmp_path, _CONFIG)

    add_source_to_series(path, n, _SOURCE)

    assert _text(path) == _CONFIG.replace(old, new)
    assert _series_ids(path) == [1, 2, 3]
    assert len(get_series_entry(path, n)["sources"]) == 2


@pytest.mark.parametrize("shape, tail, follows", _matrix(tails=_APPEND_TAILS, replaced=False))
def test_a_source_appended_stays_above_the_lines_after_the_entry_whatever_it_ends_in(
        tmp_path, shape, tail, follows):
    """The same matrix as the replacement's. A shape with no sources: at all gets
    one, written last, which is a new last key and would have been written after
    the lines too."""
    path = _put(tmp_path, "series:\n" + _SHAPES[shape] + _TAILS[tail] + _FOLLOWS[follows])

    # not _SOURCE: one of the shapes is that very address, which is refused
    add_source_to_series(path, 1, {"type": "curiositystream", "series": "1234"})

    assert _text(path).endswith(_TAILS[tail] + _FOLLOWS[follows])
    assert get_series_entry(path, 1)["sources"][-1]["series"] == "1234"
    assert _series_ids(path) == ([1, 2] if follows == "another-entry" else [1])


def test_a_source_appended_to_the_last_entry_of_a_file_that_ends_there(tmp_path):
    path = _put(tmp_path, _ONLY)

    add_source_to_series(path, 1, _SOURCE)

    assert _text(path) == _ONLY.replace("        show: one\n", "        show: one\n" + _ADDED)


def test_a_source_appended_when_sources_is_not_the_last_key_moves_nothing(tmp_path):
    text = ("series:\n"
            "  - tvdb_id: 1\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: one   # eol\n"
            "    note: after the sources   # last\n"
            "\n"
            "  # the next show\n"
            "  - tvdb_id: 2\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: two\n")
    path = _put(tmp_path, text)

    add_source_to_series(path, 1, _SOURCE)

    assert _text(path) == text.replace("        show: one   # eol\n",
                                       "        show: one   # eol\n" + _ADDED)


@pytest.mark.parametrize("item", [
    "      - type: iview\n        show: one   # eol\n",
    "      - {type: iview, show: one}\n",
    "      - type: iview\n        note: |\n          multi\n          line\n",
], ids=["scalar", "flow-item", "block-scalar"])
def test_a_source_appended_goes_above_the_comment_for_the_next_key_of_its_entry(tmp_path, item):
    """The lines that follow the list are not always the entry's: with a key after
    `sources:` they are the comment above that key, filed on the list's last item
    all the same. The source went in below it, so the comment about `note:` sat
    above the new source, inside the list."""
    text = ("series:\n"
            "  - tvdb_id: 1\n"
            "    sources:\n"
            + item +
            "\n"
            "    # the note, which is about the note\n"
            "    note: after the sources   # last\n"
            "\n"
            "  # the next show\n"
            "  - tvdb_id: 2\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: two\n")
    path = _put(tmp_path, text)

    add_source_to_series(path, 1, _SOURCE)

    assert _text(path) == text.replace(
        "\n    # the note, which is", _ADDED + "\n    # the note, which is")


def test_a_source_appended_to_a_flow_entry_keeps_the_lines_after_it(tmp_path):
    path = _put(tmp_path, _FLOW)

    add_source_to_series(path, 1, _SOURCE)

    # the note is one space out from the bracket because the line outgrew the
    # column it was written at: ruamel keeps the column and can't go below one
    assert _text(path) == _FLOW.replace(
        "[{type: iview, show: one}]}   # flow one\n",
        "[{type: iview, show: one}, {type: youtube, url: https://x}]} # flow one\n")
    assert len(get_series_entry(path, 1)["sources"]) == 2


@NEWLINES
def test_an_entry_added_goes_above_the_paragraph_after_series_not_below_it(tmp_path, newline):
    """Appended, the paragraph that documents queue: sat between the last series
    and the one just added, and read as though it were about the new one. README
    says the rest of the file, comments included, is left alone."""
    path = _put(tmp_path, _CONFIG, newline)

    add_series_entry(path, _entry(4, "four"))

    assert _text(path) == _as(_CONFIG.replace(
        "        show: three\n\n# the paragraph",
        "        show: three\n" + _block(4, "four") + "\n# the paragraph"), newline)
    assert _series_ids(path) == [1, 2, 3, 4]


@pytest.mark.parametrize("shape, tail, follows", _matrix(
    tails=_APPEND_TAILS, follows=("another-key", "end-of-file"), replaced=False))
def test_an_entry_added_goes_above_the_lines_after_series_whatever_the_last_one_ends_in(
        tmp_path, shape, tail, follows):
    path = _put(tmp_path, "series:\n" + _SHAPES[shape] + _TAILS[tail] + _FOLLOWS[follows])

    add_series_entry(path, _entry(9, "nine"))

    assert _text(path) == ("series:\n" + _SHAPES[shape] + _block(9, "nine")
                           + _TAILS[tail] + _FOLLOWS[follows])
    assert _series_ids(path) == [1, 9]


def test_an_entry_added_to_a_file_that_ends_with_series_goes_above_its_trailer(tmp_path):
    path = _put(tmp_path, _ONLY)

    add_series_entry(path, _entry(2, "two"))

    assert _text(path) == _ONLY.replace(
        "        show: one\n", "        show: one\n" + _block(2, "two"))


def test_an_entry_added_after_a_flow_entry_keeps_the_lines_after_it(tmp_path):
    path = _put(tmp_path, _FLOW)

    add_series_entry(path, _entry(4, "four"))

    assert _text(path) == _FLOW.replace(
        "# flow three\n", "# flow three\n" + _block(4, "four"))
    assert _series_ids(path) == [1, 2, 3, 4]


# ── the same seam, under a provider ─────────────────────────────────────────

_PROVIDER_LASTS = {
    "flow-map": "    yt_dlp: {player_client: android}   # eol\n",
    "flow-map-no-eol": "    yt_dlp: {player_client: android}\n",
    "flow-seq": "    yt_dlp: {player_client: [android, web]}   # eol\n",
    "block-seq": "    yt_dlp:\n      player_client:\n        - android\n        - web\n",
    "block-seq-of-maps": "    sources:\n      - a: 1\n        b: 2   # eol\n",
    "block-seq-of-flow-maps": "    sources:\n      - {a: 1}\n",
    "block-of-maps-of-flow-items": "    sources:\n      - a: 1\n        b: {x: 1}\n",
    "empty-item": "    sources:\n      - \n",
    "literal": "    note: |\n      multi\n      line\n",
    "folded": "    note: >\n      multi\n      line\n",
}


@pytest.mark.parametrize("last", list(_PROVIDER_LASTS))
def test_clearing_a_provider_keeps_the_paragraph_whatever_its_last_value_looks_like(
        tmp_path, last):
    """The tail finder follows a block mapping to its deepest last key and has to
    go on through anything else. A provider whose last value is a flow map, or a
    block sequence, would lose the paragraph after providers: with it, the same
    loss as the scalar case. And the same for a block sequence ending in
    a flow collection or an empty item, whose lines are on the sequence's `ca.end`,
    and for a block scalar, which has no first line to skip."""
    text = ("providers:\n"
            "  iview:\n"
            "    max_per_run: 2\n"
            "  youtube:\n"
            "    max_per_run: 3\n"
            + _PROVIDER_LASTS[last] +
            "\n"
            "# the series paragraph\n"
            "series: []\n")
    path = _put(tmp_path, text)

    update_provider(path, "youtube", {})

    assert _text(path) == ("providers:\n  iview:\n    max_per_run: 2\n"
                           "\n# the series paragraph\nseries: []\n")


@pytest.mark.parametrize("last", list(_PROVIDER_LASTS))
def test_dropping_a_providers_last_key_keeps_the_paragraph_whatever_its_value_looks_like(
        tmp_path, last):
    """The same seam by the other door: the form leaves the key out, so it is
    removed on its own with the block left standing."""
    text = ("providers:\n"
            "  youtube:\n"
            "    max_per_run: 3\n"
            + _PROVIDER_LASTS[last] +
            "  # about the next provider\n"
            "  iview:\n"
            "    max_per_run: 2\n")
    path = _put(tmp_path, text)

    update_provider(path, "youtube", {"max_per_run": 3})

    assert _text(path) == ("providers:\n  youtube:\n    max_per_run: 3\n"
                           "  # about the next provider\n  iview:\n    max_per_run: 2\n")


def test_clearing_the_last_block_of_a_file_that_ends_there_keeps_the_lines_in_order(tmp_path):
    """Two lines go to the end of the document from two removals in one save: the
    trailer under the provider, and then the comment on providers: itself when
    that goes too. The second comes from earlier in the file, so it is written
    first — put behind the trailer it would read as though it were the
    trailer's afterword."""
    path = _put(tmp_path, "sonarr:\n  url: x\n\nproviders:\n  # the paid one\n"
                          "  curiositystream:\n    max_per_run: 2\n\n# the end of the file\n")

    update_provider(path, "curiositystream", {})

    assert _text(path) == "sonarr:\n  url: x\n\n  # the paid one\n\n# the end of the file\n"


def test_an_entry_added_to_a_series_with_nothing_under_it_keeps_the_paragraph_after(tmp_path):
    path = _put(tmp_path, "sonarr:\n  url: x\n\nseries:\n\n# about queue\nqueue:\n  enabled: false\n")

    add_series_entry(path, _entry(9, "nine"))

    assert _text(path) == ("sonarr:\n  url: x\n\nseries:\n" + _block(9, "nine")
                           + "\n# about queue\nqueue:\n  enabled: false\n")


# ── every other write that swaps a node ─────────────────────────────────────

# update_provider replaces a block whole where it is anchored or merges keys in
# (config._shared), and replaces a value that is a list rather than editing it. A
# swap is a swap wherever it happens: the lines after the old node hang inside it.
_SHARED_PROVIDERS = {
    "anchored-last": (
        "providers:\n  iview: &slow\n    max_per_run: 3\n\n# the series paragraph\nseries: []\n",
        "providers:\n  iview:\n    max_per_run: 9\n\n# the series paragraph\nseries: []\n"),
    "merging-last": (
        "base: &b\n  max_per_run: 1\nproviders:\n  iview:\n    <<: *b\n    gap_minutes: 2\n"
        "\n# the series paragraph\nseries: []\n",
        "base:\n  max_per_run: 1\nproviders:\n  iview:\n    max_per_run: 9\n"
        "\n# the series paragraph\nseries: []\n"),
    "anchored-then-aliased": (
        "providers:\n  iview: &slow\n    max_per_run: 3\n  # about youtube\n  youtube: *slow\n"
        "\n# the series paragraph\nseries: []\n",
        "providers:\n  iview:\n    max_per_run: 9\n  # about youtube\n  youtube:\n    max_per_run: 3\n"
        "\n# the series paragraph\nseries: []\n"),
}


@pytest.mark.parametrize("case", list(_SHARED_PROVIDERS))
def test_replacing_a_shared_provider_whole_keeps_the_lines_after_it(tmp_path, case):
    """A whole replacement throws the old node away with the paragraph after
    `providers:` hung inside it, and the aliased one keeps the comment above the
    next provider, which then comes out below it."""
    before, after = _SHARED_PROVIDERS[case]
    path = _put(tmp_path, before)

    update_provider(path, "iview", {"max_per_run": 9})

    assert _text(path) == after


@pytest.mark.parametrize("after_it", ["\n# the series paragraph\nseries: []\n",
                                      "      # about the next key\n      other: 1\n"],
                         ids=["last-key-in-the-file", "key-after-it"])
def test_changing_a_list_value_keeps_the_lines_after_it(tmp_path, after_it):
    """A block list is swapped for the new one whole, and the lines after it are
    filed on its last item. `_set_block` edits mappings in place and lists are
    not."""
    text = ("providers:\n  youtube:\n    yt_dlp:\n      player_client:\n        - android\n"
            "        - web\n" + after_it)
    path = _put(tmp_path, text)
    settings = {"yt_dlp": {"player_client": ["ios"]}}
    if "other" in after_it:
        settings["yt_dlp"]["other"] = 1

    update_provider(path, "youtube", settings)

    assert _text(path) == text.replace("        - android\n        - web\n", "        - ios\n")


def test_a_scalar_that_becomes_a_block_is_written_above_the_lines_after_it(tmp_path):
    """If the lines hung on the scalar's key stayed there and the new block were
    written under them, the paragraph after `providers:` would end up between the
    key and its own value."""
    path = _put(tmp_path, "providers:\n  youtube:\n    max_per_run: 3\n\n"
                          "# the series paragraph\nseries: []\n")

    update_provider(path, "youtube", {"max_per_run": {"a": 1}})

    assert _text(path) == ("providers:\n  youtube:\n    max_per_run:\n      a: 1\n\n"
                           "# the series paragraph\nseries: []\n")


def test_a_setting_that_is_a_block_in_the_file_is_replaced_without_the_lines_after_it(tmp_path):
    """A hand edit that put a block where a scalar belongs. Saving the setting is
    how it is put right, and it took the paragraph after it along."""
    path = _put(tmp_path, "manage:\n  monitor:\n    a: 1\n\n# after\nq: 1\n")

    update_settings(path, "manage", {"monitor": "all"})

    assert _text(path) == "manage:\n  monitor: all\n\n# after\nq: 1\n"


def test_a_web_url_that_is_a_block_in_the_file_is_replaced_without_the_lines_after_it(tmp_path):
    path = _put(tmp_path, "sonarr:\n  url: x\n  web_url:\n    a: 1\n\n# after\nq: 1\n")

    update_sonarr_web_url(path, "http://sonarr.lan:8989")

    assert _text(path) == "sonarr:\n  url: x\n  web_url: http://sonarr.lan:8989\n\n# after\nq: 1\n"
