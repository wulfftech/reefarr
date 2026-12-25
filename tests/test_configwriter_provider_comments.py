"""What a provider save costs in comments, as the module docstring says it.

A provider save costs a plain block only the end-of-line notes
on the keys the form cleared. A block that is anchored or merges keys in is
replaced whole (configwriter._shared), a list is swapped for the new one, and a block
or a list that becomes another kind of value goes the same way: what is written inside
any of them goes with the old node, the notes on keys that did not change included.
Each of those is pinned here next to the plain block it differs from, so that the
docstring, which says so, has something to be wrong about.

The lines that are not the block's own (the comment above the next provider, the
paragraph after `providers:`) are pinned elsewhere (test_configwriter,
test_configwriter_series_comments) and are in every case here as well, in `_AFTER`,
because a case that lost them would be a worse fault than the one it is showing.
"""

from __future__ import annotations

import pytest

from reefarr import configwriter
from reefarr.configwriter import update_provider, update_settings

# the lines after the last provider, which are the series paragraph's and not the block's
_AFTER = "\n# the series paragraph\nseries: []\n"


def _saved(tmp_path, text: str, name: str, settings: dict, newline: str = "\n") -> str:
    path = tmp_path / "config.yml"
    path.write_bytes(text.replace("\n", newline).encode("utf-8"))
    update_provider(path, name, settings)
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n")


# ── a block edited key by key ───────────────────────────────────────────────

_PLAIN = ("providers:\n  iview:\n    max_per_run: 3   # a\n    gap_minutes: 2   # b\n"
          "    max_concurrent: 1   # c\n" + _AFTER)


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_value_that_changes_keeps_its_note_and_a_key_left_out_takes_only_its_own(
        tmp_path, newline):
    saved = _saved(tmp_path, _PLAIN, "iview", {"max_per_run": 5, "max_concurrent": 1}, newline)

    assert saved == ("providers:\n  iview:\n    max_per_run: 5   # a\n"
                     "    max_concurrent: 1   # c\n" + _AFTER)


def test_a_block_left_out_takes_what_is_written_inside_it_but_for_the_lines_above_its_first_key(
        tmp_path):
    """The lines between a block's key and its first key are handed on with the
    removal (_drop_at), because they are as likely to be about the whole block. The
    rest of what is inside goes: the notes and the lines between its keys."""
    text = ("providers:\n  youtube:\n    max_per_run: 3   # a\n    yt_dlp:\n"
            "      # above the first inner key\n      player_client: android   # b\n"
            "      # between\n      x: 1   # c\n    gap_minutes: 4   # g\n" + _AFTER)

    saved = _saved(tmp_path, text, "youtube", {"max_per_run": 3, "gap_minutes": 4})

    assert saved == ("providers:\n  youtube:\n    max_per_run: 3   # a\n"
                     "      # above the first inner key\n    gap_minutes: 4   # g\n" + _AFTER)


def test_a_block_left_out_whose_key_has_a_note_takes_the_lines_above_its_first_key_too(tmp_path):
    """ruamel files them in the token the note is in, which is the key's own."""
    text = ("providers:\n  youtube:\n    max_per_run: 3   # a\n    yt_dlp:   # on the key\n"
            "      # above the first inner key\n      player_client: android\n"
            "    gap_minutes: 4   # g\n" + _AFTER)

    saved = _saved(tmp_path, text, "youtube", {"max_per_run": 3, "gap_minutes": 4})

    assert saved == "providers:\n  youtube:\n    max_per_run: 3   # a\n" \
                    "    gap_minutes: 4   # g\n" + _AFTER


def test_a_nested_block_is_edited_key_by_key_too(tmp_path):
    text = ("providers:\n  youtube:\n    max_per_run: 3   # a\n    yt_dlp:\n"
            "      # about the client\n      player_client: android   # b\n"
            "      x: 1   # c\n      y: 2   # d\n" + _AFTER)

    saved = _saved(tmp_path, text, "youtube",
                   {"max_per_run": 3, "yt_dlp": {"player_client": "android", "x": 9}})

    assert saved == ("providers:\n  youtube:\n    max_per_run: 3   # a\n    yt_dlp:\n"
                     "      # about the client\n      player_client: android   # b\n"
                     "      x: 9   # c\n" + _AFTER)


# ── what is replaced whole ──────────────────────────────────────────────────

def test_an_anchored_block_nothing_aliases_loses_the_notes_on_the_keys_that_did_not_change(
        tmp_path):
    """An anchored block that nothing aliases: the block is `&slow`, so it
    is replaced with a new node, and the note on gap_minutes goes with the old one
    although gap_minutes is what it was."""
    text = ("providers:\n  iview: &slow\n    max_per_run: 3   # be gentle\n"
            "    gap_minutes: 2   # do not raise\n" + _AFTER)

    saved = _saved(tmp_path, text, "iview", {"max_per_run": 5, "gap_minutes": 2})

    assert saved == "providers:\n  iview:\n    max_per_run: 5\n    gap_minutes: 2\n" + _AFTER


def test_an_anchored_block_that_something_aliases_leaves_its_comments_where_it_is_still_written(
        tmp_path):
    """The old node is not thrown away: youtube is that node, and is now where it
    is written out, notes and all. So nothing is lost, and the notes are on youtube's
    lines instead of iview's."""
    text = ("providers:\n  iview: &slow\n    max_per_run: 3   # be gentle\n"
            "    gap_minutes: 2   # do not raise\n  youtube: *slow\n" + _AFTER)

    saved = _saved(tmp_path, text, "iview", {"max_per_run": 5, "gap_minutes": 2})

    assert saved == ("providers:\n  iview:\n    max_per_run: 5\n    gap_minutes: 2\n"
                     "  youtube:\n    max_per_run: 3   # be gentle\n"
                     "    gap_minutes: 2   # do not raise\n" + _AFTER)


def test_saving_the_alias_leaves_the_anchors_comments_alone(tmp_path):
    text = ("providers:\n  iview: &slow\n    max_per_run: 3   # be gentle\n"
            "    gap_minutes: 2   # do not raise\n  youtube: *slow\n" + _AFTER)

    saved = _saved(tmp_path, text, "youtube", {"max_per_run": 5, "gap_minutes": 2})

    assert saved == ("providers:\n  iview:\n    max_per_run: 3   # be gentle\n"
                     "    gap_minutes: 2   # do not raise\n"
                     "  youtube:\n    max_per_run: 5\n    gap_minutes: 2\n" + _AFTER)


def test_a_merging_block_loses_its_own_notes_and_the_anchor_keeps_its_own(tmp_path):
    text = ("base: &b\n  max_per_run: 3   # base note\n\nproviders:\n  iview:\n    <<: *b\n"
            "    gap_minutes: 2   # mine\n" + _AFTER)

    saved = _saved(tmp_path, text, "iview", {"max_per_run": 4, "gap_minutes": 2})

    assert saved == ("base:\n  max_per_run: 3   # base note\n\nproviders:\n  iview:\n"
                     "    max_per_run: 4\n    gap_minutes: 2\n" + _AFTER)


_LISTED = ("providers:\n  youtube:\n    max_per_run: 3   # a\n    yt_dlp:\n"
           "      player_client:\n        - android   # keep\n        - web\n" + _AFTER)


def test_a_list_that_changes_loses_the_notes_on_its_items_and_the_keys_beside_it_keep_theirs(
        tmp_path):
    saved = _saved(tmp_path, _LISTED, "youtube",
                   {"max_per_run": 3, "yt_dlp": {"player_client": ["android", "ios"]}})

    assert saved == ("providers:\n  youtube:\n    max_per_run: 3   # a\n    yt_dlp:\n"
                     "      player_client:\n        - android\n        - ios\n" + _AFTER)


def test_a_list_that_does_not_change_keeps_its_notes_when_another_key_does(tmp_path):
    saved = _saved(tmp_path, _LISTED, "youtube",
                   {"max_per_run": 4, "yt_dlp": {"player_client": ["android", "web"]}})

    assert saved == _LISTED.replace("max_per_run: 3", "max_per_run: 4")


def test_a_block_that_becomes_a_scalar_loses_what_was_inside_it(tmp_path):
    text = ("providers:\n  youtube:\n    max_per_run: 3   # a\n    yt_dlp:\n"
            "      player_client: android   # b\n" + _AFTER)

    saved = _saved(tmp_path, text, "youtube", {"max_per_run": 3, "yt_dlp": "x"})

    # a key that is new to the block goes first: see _insert_first
    assert saved == "providers:\n  youtube:\n    yt_dlp: x\n    max_per_run: 3   # a\n" + _AFTER


def test_a_scalar_that_becomes_a_block_keeps_its_note(tmp_path):
    """Nothing was written inside a scalar, so there is nothing to lose: the note
    after it stays on its key."""
    text = "providers:\n  youtube:\n    max_per_run: 3   # a\n    gap_minutes: 1\n" + _AFTER

    saved = _saved(tmp_path, text, "youtube", {"max_per_run": {"a": 1}, "gap_minutes": 1})

    assert saved == ("providers:\n  youtube:\n    max_per_run:     # a\n      a: 1\n"
                     "    gap_minutes: 1\n" + _AFTER)


# ── update_settings, which the docstring names in the same breath ───────────

def _settings_saved(tmp_path, text: str, values: dict) -> str:
    path = tmp_path / "config.yml"
    path.write_bytes(text.encode("utf-8"))
    update_settings(path, "manage", values)
    return path.read_bytes().decode("utf-8")


def test_a_setting_that_changes_keeps_its_note(tmp_path):
    before = "manage:\n  monitor: all   # keep\n  other: 1   # too\n" + _AFTER

    saved = _settings_saved(tmp_path, before, {"monitor": "new"})

    assert saved == before.replace("monitor: all", "monitor: new")


def test_a_block_a_hand_edit_put_where_a_setting_belongs_loses_what_is_inside_it(tmp_path):
    before = ("manage:\n  monitor:\n    a: 1   # inside\n    # between\n    b: 2\n"
              "  other: 1   # kept\n" + _AFTER)

    saved = _settings_saved(tmp_path, before, {"monitor": "all"})

    assert saved == "manage:\n  monitor: all\n  other: 1   # kept\n" + _AFTER


# ── the docstring says all of the above ─────────────────────────────────────

@pytest.mark.parametrize("words", [
    "a value that changes keeps the note beside it",
    "a key it left out goes with its end-of-line note",
    "which are handed on (see _drop_at) unless the key has a note of its own",
    "a list (an item's note goes when any item changes)",
    "a block that is anchored or merges keys in",
    "an anchored one's comments go on being written wherever another place still aliases it",
    "a block or a list that becomes another kind of value",
    "a block a hand edit put where a scalar belongs is replaced whole",
], ids=["changed-value", "left-out-key", "lines-above-the-first-key", "list", "anchored-or-merged",
        "still-aliased", "another-kind", "update-settings"])
def test_the_module_docstring_says_what_a_provider_save_costs(words):
    """A save costs a plain block only the notes on the keys the form cleared, and
    nothing else costs so little. One phrase for each thing pinned above, so that
    an edit to the docstring that drops one is noticed."""
    assert words in " ".join(configwriter.__doc__.split())
