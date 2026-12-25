"""One series' rule under split.series, written by the Episode splitter page.

update_provider's contract one level down: the form submits the series' whole entry, so a key it
left out is removed, a key there is set in place with its notes, an empty entry is removed (a series
with no rule is cut by middle), and a save that changes nothing writes nothing. The id is written as
a number, and one a hand edit quoted is edited where it is rather than given a twin. The lines that
aren't the entry's own (the paragraph of the next block) stay where they were.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from reefarr.configwriter import update_split_series

ROOT = Path(__file__).resolve().parent.parent
AFTER = "\n# the next block's paragraph\nyt_dlp:\n  format: b\n"
ARTHUR = {"rule": "two_cuts", "at": 757.2, "gap_min": 60, "gap_max": 150, "stretch": "first"}


def _saved(tmp_path, text: str, tvdb: int, settings: dict, newline: str = "\n") -> str:
    path = tmp_path / "config.yml"
    path.write_bytes(text.replace("\n", newline).encode("utf-8"))
    update_split_series(path, tvdb, settings)
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


def test_the_first_rule_goes_into_the_examples_empty_series_as_a_block(tmp_path):
    text = (ROOT / "config.example.yml").read_text(encoding="utf-8").replace("\r\n", "\n")
    saved = _saved(tmp_path, text, 79327, ARTHUR)
    assert "  series:\n    79327:\n      rule: two_cuts\n      at: 757.2\n" in saved
    assert "series: {}" not in saved
    # everything else in the example is as it was
    assert saved.replace("  series:\n    79327:\n      rule: two_cuts\n      at: 757.2\n"
                         "      gap_min: 60\n      gap_max: 150\n      stretch: first\n",
                         "  series: {}\n") == text


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_rule_changed_keeps_its_notes_and_a_key_left_out_takes_only_its_own(tmp_path, newline):
    text = ("split:\n  enabled: true\n  series:\n    79327:\n      rule: two_cuts   # Arthur\n"
            "      at: 757.2   # where story 1 ends\n      gap_max: 150   # g\n" + AFTER)
    saved = _saved(tmp_path, text, 79327, {"rule": "two_cuts", "at": 758.0}, newline)
    assert saved == ("split:\n  enabled: true\n  series:\n    79327:\n      rule: two_cuts   # Arthur\n"
                     "      at: 758.0   # where story 1 ends\n" + AFTER)


def test_no_rule_at_all_removes_the_entry_and_nothing_else(tmp_path):
    text = ("split:\n  series:\n    79327:\n      rule: fixed\n    295:\n      rule: middle\n" + AFTER)
    assert _saved(tmp_path, text, 79327, {}) == ("split:\n  series:\n    295:\n      rule: middle\n"
                                                 + AFTER)
    assert _saved(tmp_path, AFTER, 79327, {}) == AFTER, "nothing there, nothing written"


def test_a_quoted_id_is_edited_where_it_is(tmp_path):
    text = 'split:\n  series:\n    "79327":\n      rule: middle\n' + AFTER
    saved = _saved(tmp_path, text, 79327, {"rule": "fixed", "at": 675})
    # a key that wasn't there goes first in the block, as in every block this writer edits
    assert saved == 'split:\n  series:\n    "79327":\n      at: 675\n      rule: fixed\n' + AFTER


def test_a_file_with_no_split_block_gets_one(tmp_path):
    saved = _saved(tmp_path, AFTER, 295, {"rule": "fixed", "at": 675, "leave_out": [195884]})
    assert "split:\n  series:\n    295:\n      rule: fixed\n      at: 675\n" in saved
    assert "      leave_out:\n        - 195884\n" in saved
    # appended after what was there; the file's blank first line is ruamel's to drop
    assert saved.startswith(AFTER.lstrip("\n"))


def test_a_split_block_with_no_series_gets_it_first(tmp_path):
    text = "split:\n  enabled: true   # on\n  lead_seconds: 2\n" + AFTER
    saved = _saved(tmp_path, text, 295, {"rule": "fixed"})
    assert saved == ("split:\n  series:\n    295:\n      rule: fixed\n  enabled: true   # on\n"
                     "  lead_seconds: 2\n" + AFTER)


def test_a_save_that_changes_nothing_writes_nothing(tmp_path):
    text = "split:\n  series:\n    295:\n      rule: fixed   # note\n      at: 675\n" + AFTER
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf-8")
    before = path.stat().st_mtime_ns, path.read_bytes()
    update_split_series(path, 295, {"rule": "fixed", "at": 675})
    assert (path.stat().st_mtime_ns, path.read_bytes()) == before


@pytest.mark.parametrize("text, said", [
    ("split:\n  series: [295]\n", r"split\.series: has to be a block"),
    ("split:\n  series:\n    295: middle\n", r"split\.series\.295: has to be a block"),
    ("split: true\n", r"split: has to be a block"),
])
def test_a_shape_the_loader_refuses_is_refused_before_writing(tmp_path, text, said):
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=said):
        update_split_series(path, 295, {"rule": "fixed"})
    assert path.read_text(encoding="utf-8") == text
