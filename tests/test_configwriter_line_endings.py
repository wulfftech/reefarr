"""A save writes config.yml back with the line endings it had.

The series writer promises that every byte outside the
entry it replaced is the byte that was there. For a file with CRLF line endings
that holds only if _dump writes the ending the file has: _load reads through
universal newlines, so ruamel never sees a CR, and a _dump that writes what it
is given turns one series saved from a Windows-edited config.yml into a change
of every line ending in the file. That is a whole-file diff for a one-entry
edit, which is what the `newline=""` in _dump is there to stop
(test_configwriter's test_a_save_keeps_the_file_s_line_endings has only an LF
file to try it on, and passes wherever that bug could not happen).

The file's first line ending is the one written back: a CRLF file is written
CRLF and an LF one LF, and a file that has both is made uniform to its first,
which is all that can be done for it. The strongest assertion is the plain one,
so most of what is here
puts a CRLF file through a writer and compares bytes.
"""

from __future__ import annotations

import pytest
from ruamel.yaml.comments import CommentedMap

from reefarr.configwriter import (_dump, add_series_entry, add_source_to_series, get_series_entry,
                                     update_provider, update_series_entry, update_settings,
                                     update_sonarr_web_url)

_LF = ("# copy to config/config.yml and edit. the api key does NOT go in here.\n"
       "\n"
       "sonarr:\n"
       "  url: http://sonarr:8989\n"
       "\n"
       "# a hand-written comment the owner will be annoyed to lose\n"
       "staging_dir: /staging\n"
       "\n"
       "series:\n"
       "  - tvdb_id: 256949\n"
       "    note: \"Planet America — zero scene interest\"\n"
       "    seasons: [2026]\n"
       "    sources:\n"
       "      - type: iview\n"
       "        show: planet-america\n"
       "\n"
       "  # the second show\n"
       "  - tvdb_id: 2\n"
       "    sources:\n"
       "      - type: iview\n"
       "        show: two\n"
       "\n"
       "# the paragraph after series:\n"
       "queue:\n"
       "  enabled: false\n")


def _put(tmp_path, text: str, newline: str):
    path = tmp_path / "config.yml"
    path.write_bytes(text.replace("\n", newline).encode("utf-8"))
    return path


def _endings(data: bytes) -> tuple[int, int, int]:
    """(CRLF count, LF with no CR before it, CR with no LF after it)."""
    crlf = data.count(b"\r\n")
    return crlf, data.count(b"\n") - crlf, data.count(b"\r") - crlf


_WRITERS = [
    lambda path: add_series_entry(path, {"tvdb_id": 9, "sources": [{"type": "iview", "show": "x"}]}),
    lambda path: add_source_to_series(path, 2, {"type": "iview", "show": "x"}),
    lambda path: update_series_entry(path, 2, {"tvdb_id": 2, "sources": [{"type": "iview", "show": "x"}]}),
    lambda path: update_provider(path, "youtube", {"max_per_run": 3}),
    lambda path: update_sonarr_web_url(path, "http://10.0.0.5:8989"),
    lambda path: update_settings(path, "manage", {"enabled": False}, {"enabled": True}),
]
_WRITER_IDS = ["add_series_entry", "add_source_to_series", "update_series_entry",
               "update_provider", "update_sonarr_web_url", "update_settings"]


@pytest.mark.parametrize("write", _WRITERS, ids=_WRITER_IDS)
def test_a_crlf_file_is_written_back_with_crlf_and_only_crlf(tmp_path, write):
    """Every writer goes through _dump, so every writer is asked. A CR that has no
    LF after it, or an LF with no CR before it, is a line ending that isn't the
    file's: the first is a stray from a bad conversion, the second is what
    newline="" alone gives a CRLF file."""
    path = _put(tmp_path, _LF, "\r\n")
    before = path.read_bytes()

    write(path)

    after = path.read_bytes()
    assert after != before
    crlf, bare_lf, bare_cr = _endings(after)
    assert (bare_lf, bare_cr) == (0, 0)
    assert crlf == after.decode("utf-8").count("\n")


@pytest.mark.parametrize("write", _WRITERS, ids=_WRITER_IDS)
def test_an_lf_file_is_still_written_back_with_lf(tmp_path, write):
    """The other side of the same rule, and the one the deploy target lives on."""
    path = _put(tmp_path, _LF, "\n")

    write(path)

    assert b"\r" not in path.read_bytes()


def test_every_byte_of_a_crlf_file_outside_the_replaced_entry_is_unchanged(tmp_path):
    """The strongest assertion for a series save, on a CRLF file: the bytes of
    config.yml with the old entry's replaced by the new one's, and nothing else
    different, line endings included."""
    path = _put(tmp_path, _LF, "\r\n")

    update_series_entry(path, 2, {"tvdb_id": 2, "sources": [{"type": "iview", "show": "changed"}]})

    old = "  - tvdb_id: 2\n    sources:\n      - type: iview\n        show: two\n"
    new = "  - tvdb_id: 2\n    sources:\n      - type: iview\n        show: changed\n"
    assert path.read_bytes() == _LF.replace(old, new).replace("\n", "\r\n").encode("utf-8")


def test_the_first_line_ending_is_the_one_a_mixed_file_is_made_to(tmp_path):
    """A file that has both can't be round-tripped as it is, since ruamel never
    sees which was which. Made uniform to whichever it starts with, so the file
    doesn't flip from CRLF to LF, or back, because somebody appended a line in an
    editor that used the other."""
    crlf_first = _put(tmp_path, "a: 1\nb: 2\n", "\r\n")
    crlf_first.write_bytes(crlf_first.read_bytes() + b"queue: 1\n")   # one LF line, at the end
    lf_first = tmp_path / "lf.yml"
    lf_first.write_bytes(b"a: 1\nb: 2\r\nqueue: 1\r\n")

    update_settings(crlf_first, None, {"a": 5})
    update_settings(lf_first, None, {"a": 5})

    assert crlf_first.read_bytes() == b"a: 5\r\nb: 2\r\nqueue: 1\r\n"
    assert lf_first.read_bytes() == b"a: 5\nb: 2\nqueue: 1\n"


def test_a_crlf_file_s_block_scalar_reads_back_without_a_carriage_return(tmp_path):
    """The lines of a `|` note are written with the file's line endings like any
    others, and read through universal newlines, so the value that comes back is
    the same one with the same LFs. Nothing here writes a CR into a value."""
    text = ("series:\n"
            "  - tvdb_id: 1\n"
            "    note: |\n"
            "      multi\n"
            "      line\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: one\n")
    path = _put(tmp_path, text, "\r\n")

    add_series_entry(path, {"tvdb_id": 9, "sources": [{"type": "iview", "show": "x"}]})

    assert get_series_entry(path, 1)["note"] == "multi\nline\n"
    assert path.read_bytes().startswith(text.replace("\n", "\r\n").encode("utf-8"))


def test_a_long_note_folded_across_lines_is_folded_with_the_files_line_endings(tmp_path):
    """ruamel breaks a long plain scalar at its width, and those breaks are made
    of the same LFs, so they need the same treatment as the ones between keys."""
    note = " ".join(["word"] * 40)
    text = ("series:\n"
            "  - tvdb_id: 1\n"
            "    sources:\n"
            "      - type: iview\n"
            "        show: one\n")
    path = _put(tmp_path, text, "\r\n")

    update_series_entry(path, 1, {"tvdb_id": 1, "note": note,
                                  "sources": [{"type": "iview", "show": "one"}]})

    assert _endings(path.read_bytes())[1:] == (0, 0)
    assert get_series_entry(path, 1)["note"] == note


def test_a_file_that_is_gone_by_the_time_it_is_written_is_written_as_lf(tmp_path):
    """The file's ending is asked of the file, and the file can be replaced between
    the read and the write (an editor saving over it, a deploy). Nothing to ask is
    LF, and not a FileNotFoundError out of a save that had already done its work."""
    path = tmp_path / "config.yml"

    _dump(path, CommentedMap([("a", 1), ("b", 2)]))

    assert path.read_bytes() == b"a: 1\nb: 2\n"


def test_a_file_that_ends_its_lines_with_a_bare_cr_is_written_back_lf(tmp_path):
    """Universal newlines reads a lone CR as a line end, and it is not the CRLF
    this module gives back: only that pair is kept."""
    path = tmp_path / "config.yml"
    path.write_bytes(b"a: 1\rb: 2\r")

    update_settings(path, None, {"a": 5})

    assert path.read_bytes() == b"a: 5\nb: 2\n"
