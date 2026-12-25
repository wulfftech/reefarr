"""Per-source yt-dlp options: the closed vocabulary, and why it's closed.

The security-shaped tests here are the ones that matter most. The web UI that
writes these has no auth in front of it by design, so "the form can only write
keys that can't execute anything" is a property of the system, not an
implementation detail — it belongs in a test that fails loudly if someone
widens KEYS without thinking about it.
"""

from __future__ import annotations

import pytest

from reefarr import ytdlopts


# ── the vocabulary is closed ───────────────────────────────────────────────


def test_an_unknown_key_is_refused():
    with pytest.raises(ytdlopts.BadOption):
        ytdlopts.clean({"quiet": False})


@pytest.mark.parametrize("key", ["exec_cmd", "postprocessor_args", "external_downloader",
                                 "paths", "cookiefile", "exec"])
def test_the_keys_that_reach_a_subprocess_are_not_in_the_vocabulary(key):
    """Not a style rule. These end up as a command line, and the form that
    writes this mapping is served without authentication."""
    assert key not in ytdlopts.KEYS
    with pytest.raises(ytdlopts.BadOption):
        ytdlopts.clean({key: "anything"})


# ── player_client ──────────────────────────────────────────────────────────


def test_a_player_client_becomes_a_youtube_extractor_arg():
    assert ytdlopts.resolve({"player_client": "android"}) == {
        "extractor_args": {"youtube": {"player_client": ["android"]}}
    }


def test_several_clients_keep_their_order():
    resolved = ytdlopts.resolve({"player_client": "android, ios ,tv"})
    assert resolved["extractor_args"]["youtube"]["player_client"] == ["android", "ios", "tv"]


def test_an_exclusion_is_a_client_name_too():
    assert ytdlopts.clean({"player_client": "default,-web"})["player_client"] == "default,-web"


@pytest.mark.parametrize("bad", ["and roid", "android;rm -rf /", "ANDROID!", "an/droid"])
def test_something_that_is_not_a_client_name_is_refused(bad):
    with pytest.raises(ytdlopts.BadOption):
        ytdlopts.clean({"player_client": bad})


# ── format ─────────────────────────────────────────────────────────────────


def test_a_format_selector_passes_through_untouched():
    selector = "bv*[height<=720]+ba/b"
    assert ytdlopts.resolve({"format": selector}) == {"format": selector}


def test_a_pasted_block_is_not_a_format_selector():
    with pytest.raises(ytdlopts.BadOption):
        ytdlopts.clean({"format": "bv*+ba\nsomething else"})


# ── blank means "not set", so the form can clear a field ───────────────────


def test_blank_values_are_dropped_rather_than_stored():
    assert ytdlopts.clean({"player_client": "  ", "format": ""}) == {}


def test_a_missing_block_resolves_to_nothing():
    assert ytdlopts.resolve(None) == {}


# ── merge ──────────────────────────────────────────────────────────────────


def test_a_later_layer_wins():
    merged = ytdlopts.merge({"format": "a", "quiet": True}, {"format": "b"})
    assert merged == {"format": "b", "quiet": True}


def test_extractor_args_merge_instead_of_replacing():
    """A source setting a YouTube player client must not discard a global
    setting for some other extractor — that namespace is keyed by extractor."""
    merged = ytdlopts.merge(
        {"extractor_args": {"generic": {"impersonate": ["chrome"]}}},
        {"extractor_args": {"youtube": {"player_client": ["android"]}}},
    )
    assert merged["extractor_args"] == {
        "generic": {"impersonate": ["chrome"]},
        "youtube": {"player_client": ["android"]},
    }


def test_the_same_extractor_twice_still_takes_the_later_value():
    merged = ytdlopts.merge(
        {"extractor_args": {"youtube": {"player_client": ["web"], "lang": ["en"]}}},
        {"extractor_args": {"youtube": {"player_client": ["android"]}}},
    )
    assert merged["extractor_args"]["youtube"] == {"player_client": ["android"], "lang": ["en"]}


def test_merge_ignores_a_missing_layer():
    assert ytdlopts.merge({"format": "a"}, None, {}) == {"format": "a"}


# ── fingerprint ────────────────────────────────────────────────────────────


def test_no_options_fingerprints_to_nothing():
    """The one that stops this feature costing a full re-probe of the library
    on the day it ships: a source with no options keeps its existing cache key.
    """
    assert ytdlopts.fingerprint({}) == ""
    assert ytdlopts.fingerprint(None) == ""


def test_different_options_fingerprint_differently():
    a = ytdlopts.fingerprint(ytdlopts.resolve({"player_client": "android"}))
    b = ytdlopts.fingerprint(ytdlopts.resolve({"player_client": "ios"}))
    assert a and b and a != b


def test_the_same_options_fingerprint_the_same_whatever_the_key_order():
    assert (ytdlopts.fingerprint({"format": "a", "quiet": True})
            == ytdlopts.fingerprint({"quiet": True, "format": "a"}))


def test_changing_a_password_does_not_change_the_fingerprint():
    """A probe result depends on *whether* you were logged in and as whom, not
    on what the password was — and a short hash of a blob whose other fields
    are guessable is a password oracle sitting in a cache file.
    """
    one = ytdlopts.fingerprint({"username": "a@b.c", "password": "hunter2"})
    two = ytdlopts.fingerprint({"username": "a@b.c", "password": "correct horse"})
    assert one == two


def test_having_a_login_at_all_does_change_the_fingerprint():
    assert (ytdlopts.fingerprint({"username": "a@b.c", "password": "x"})
            != ytdlopts.fingerprint({"username": "a@b.c"}))
