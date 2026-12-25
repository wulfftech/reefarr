"""The only thing in this project that writes config.yml instead of just
reading it. Real files, real ruamel.yaml — no stubbing here, unlike the rest of
tests/ (see conftest.py's docstring): this module's whole job is round-tripping
the exact bytes of a hand-annotated YAML file, so a fake yaml module would test
nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from helpers import real_pyyaml

from reefarr.config import web_url
from reefarr.configwriter import (MAX_SOURCES, add_series_entry, add_source_to_series,
                                     get_series_entry, update_provider, update_series_entry,
                                     update_settings, update_sonarr_web_url)

ROOT = Path(__file__).resolve().parent.parent

_EXISTING = """\
# copy to config/config.yml and edit. the api key does NOT go in here.

sonarr:
  url: http://sonarr:8989

# a hand-written comment the owner will be annoyed to lose
staging_dir: /staging
sonarr_staging_dir: /downloads/reefarr

series:
  - tvdb_id: 256949
    note: "Planet America — zero scene interest"
    seasons: [2026]
    sources:
      - type: iview
        show: planet-america
"""


def _write(tmp_path, text=_EXISTING):
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf-8")
    return path


# the real PyYAML, past conftest's stub, or None where it isn't installed:
# helpers.real_pyyaml says why. Imported by name by the configwriter tests that
# need it too.
_PYYAML = real_pyyaml()


def test_appends_new_entry_without_disturbing_existing_ones(tmp_path):
    path = _write(tmp_path)

    add_series_entry(path, {
        "tvdb_id": 111,
        "sources": [{"type": "youtube", "url": "https://youtube.example/playlist"}],
    })

    text = path.read_text(encoding="utf-8")
    assert "tvdb_id: 256949" in text  # original entry survived
    assert "tvdb_id: 111" in text  # new entry landed
    assert "https://youtube.example/playlist" in text


def test_preserves_hand_written_comments(tmp_path):
    path = _write(tmp_path)

    add_series_entry(path, {
        "tvdb_id": 111,
        "sources": [{"type": "iview", "show": "some-show"}],
    })

    text = path.read_text(encoding="utf-8")
    assert "# copy to config/config.yml and edit" in text
    assert "# a hand-written comment the owner will be annoyed to lose" in text


def test_new_entry_keeps_field_order_and_nested_source_fields(tmp_path):
    path = _write(tmp_path)

    add_series_entry(path, {
        "tvdb_id": 222,
        "note": "a note",
        "seasons": [2025, 2026],
        "min_duration": 300,
        "sources": [
            {"type": "iview", "show": "some-show"},
            {"type": "youtube", "label": "channel-search", "url": "https://youtube.example/c",
             "title_strip": " | Some Show", "catalogue_limit": 500, "catalogue_ttl_hours": 24},
        ],
    })

    import ruamel.yaml
    doc = ruamel.yaml.YAML().load(path.read_text(encoding="utf-8"))
    new_entry = next(s for s in doc["series"] if s["tvdb_id"] == 222)

    assert new_entry["note"] == "a note"
    assert new_entry["seasons"] == [2025, 2026]
    assert new_entry["min_duration"] == 300
    assert len(new_entry["sources"]) == 2
    assert new_entry["sources"][1]["catalogue_limit"] == 500
    assert new_entry["sources"][1]["catalogue_ttl_hours"] == 24


def test_rejects_duplicate_tvdb_id(tmp_path):
    path = _write(tmp_path)

    with pytest.raises(ValueError, match="256949"):
        add_series_entry(path, {
            "tvdb_id": 256949,
            "sources": [{"type": "iview", "show": "dupe"}],
        })

    # rejected before any write — file untouched
    assert path.read_text(encoding="utf-8") == _EXISTING


def test_creates_series_list_when_config_has_none_yet(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("sonarr:\n  url: http://sonarr:8989\n", encoding="utf-8")

    add_series_entry(path, {
        "tvdb_id": 1,
        "sources": [{"type": "iview", "show": "some-show"}],
    })

    import ruamel.yaml
    doc = ruamel.yaml.YAML().load(path.read_text(encoding="utf-8"))
    assert doc["series"][0]["tvdb_id"] == 1


def test_write_is_atomic_no_leftover_tmp_file(tmp_path):
    path = _write(tmp_path)

    add_series_entry(path, {
        "tvdb_id": 111,
        "sources": [{"type": "iview", "show": "some-show"}],
    })

    # every write has a temp file of its own name (configwriter._tmp_name), so what is
    # left beside config.yml is found by listing the directory
    assert [p.name for p in path.parent.iterdir()] == [path.name]


# ── add_source_to_series: a second place to fetch one series ───────────────


def _sources(path, tvdb_id):
    import ruamel.yaml
    doc = ruamel.yaml.YAML().load(path.read_text(encoding="utf-8"))
    entry = next(s for s in doc["series"] if s["tvdb_id"] == tvdb_id)
    return [dict(s) for s in entry["sources"]]


def test_a_second_source_goes_after_the_first(tmp_path):
    """Order is the priority: runner._plan walks these in turn and each only
    looks at what the ones before it missed."""
    path = _write(tmp_path)

    add_source_to_series(path, 256949, {"type": "curiositystream", "series": "4242"})

    assert _sources(path, 256949) == [
        {"type": "iview", "show": "planet-america"},
        {"type": "curiositystream", "series": "4242"},
    ]


def test_appending_a_source_keeps_everything_else_in_the_entry(tmp_path):
    """The gentlest of the writes in here: it appends to a list inside one
    entry rather than swapping the entry out, so even that entry's own
    `note:` and `seasons:` are untouched — which update_series_entry can't
    promise, because ruamel takes a node's comments with it."""
    path = _write(tmp_path)

    add_source_to_series(path, 256949, {"type": "youtube", "url": "https://y.example/p"})

    text = path.read_text(encoding="utf-8")
    assert "# a hand-written comment the owner will be annoyed to lose" in text
    assert "# copy to config/config.yml and edit" in text
    import ruamel.yaml
    entry = next(s for s in ruamel.yaml.YAML().load(text)["series"] if s["tvdb_id"] == 256949)
    assert entry["note"] == "Planet America — zero scene interest"
    assert entry["seasons"] == [2026]


def test_the_same_source_twice_is_refused(tmp_path):
    """Pressing the button twice should be the second press doing nothing. A
    duplicate entry would make every listing and every probe happen twice."""
    path = _write(tmp_path)

    with pytest.raises(ValueError, match="already fetches from iview"):
        add_source_to_series(path, 256949, {"type": "iview", "show": "planet-america"})

    assert path.read_text(encoding="utf-8") == _EXISTING, "refused before any write"


def test_a_second_source_of_the_same_type_elsewhere_is_allowed(tmp_path):
    """Planet America really has two YouTube sources — the official playlist
    and a channel search for the strays. "A source of this type exists" is the
    wrong question; "this exact source exists" is the right one."""
    path = _write(tmp_path)
    add_source_to_series(path, 256949, {"type": "youtube", "url": "https://y.example/one"})

    add_source_to_series(path, 256949, {"type": "youtube", "url": "https://y.example/two"})

    assert [s["type"] for s in _sources(path, 256949)] == ["iview", "youtube", "youtube"]


def _with_sources(tmp_path, n: int):
    """A config.yml whose one series already has n sources."""
    rows = "\n".join(f"      - type: youtube\n        url: https://y.example/{i}"
                     for i in range(n))
    return _write(tmp_path, "sonarr:\n  url: http://sonarr:8989\n\n"
                            f"series:\n  - tvdb_id: 256949\n    sources:\n{rows}\n")


def test_a_source_past_what_the_form_can_edit_is_refused(tmp_path):
    """Nobody should be able to land a series in the state the form refuses.

    The series form draws MAX_SOURCES rows and refuses to save a series with
    more, because the save rewrites `sources:` from what was posted and a row
    it never drew would go without a word. Nothing had to be hand-edited to
    get there: Manage shows' "Also fetch from X" and auto_source both append through
    here, and auto_source does it with nobody watching. The result was a
    series whose edit page refused every save, for a source the app added by
    itself, with hand-editing live shared state as the only way back.
    """
    path = _with_sources(tmp_path, MAX_SOURCES)
    before = path.read_text(encoding="utf-8")

    with pytest.raises(ValueError, match="already has 4 sources"):
        add_source_to_series(path, 256949, {"type": "curiositystream", "series": "4242"})

    assert path.read_text(encoding="utf-8") == before, "refused before any write"


def test_the_last_source_the_form_can_edit_is_still_appended(tmp_path):
    """The ceiling is the form's row count, not one below it: a series with a
    row to spare still takes one, or the spare row was never there."""
    path = _with_sources(tmp_path, MAX_SOURCES - 1)

    add_source_to_series(path, 256949, {"type": "curiositystream", "series": "4242"})

    assert len(_sources(path, 256949)) == MAX_SOURCES


def test_a_series_already_past_the_ceiling_takes_no_more(tmp_path):
    """A file hand-edited past it, or written before this refusal existed. It
    is already the state the form won't save; this stops it getting worse."""
    path = _with_sources(tmp_path, MAX_SOURCES + 2)

    with pytest.raises(ValueError, match="already has 6 sources") as refused:
        add_source_to_series(path, 256949, {"type": "iview", "show": "x"})

    # and the recovery is the number to get back to, because "remove one" is
    # only true at the ceiling itself: from six, one fewer is still refused
    assert f"back to {MAX_SOURCES - 1}" in str(refused.value)


def test_a_series_that_is_not_there_is_refused(tmp_path):
    path = _write(tmp_path)

    with pytest.raises(ValueError, match="not in config.yml"):
        add_source_to_series(path, 999, {"type": "iview", "show": "x"})

    assert path.read_text(encoding="utf-8") == _EXISTING


def test_appending_a_source_is_atomic(tmp_path):
    path = _write(tmp_path)

    add_source_to_series(path, 256949, {"type": "youtube", "url": "https://y.example/p"})

    assert [p.name for p in path.parent.iterdir()] == [path.name]


# ── sonarr.web_url: one key, set or cleared from the Settings form ──────────
#
# The browser's Sonarr address. It shares `sonarr:` with url:, which the fetch
# loop asks, and with the paragraph in config.example.yml documenting both — so
# most of what follows is about what a save does *not* touch.

_ADDRESS = "http://10.0.0.5:8989"
_EXAMPLE = (ROOT / "config.example.yml").read_text(encoding="utf-8")

# long enough that ruamel has to break the line it goes on
_FOLDED = "https://" + "sonarr-" * 12 + ".example.test:8989"
assert len(_FOLDED) > 89, "any shorter and the line doesn't need breaking"


def _diff(before: str, after: str) -> tuple[list[str], list[str]]:
    """(added, removed) lines — for a write that has to change exactly the one
    line it says it does and no other byte of a hand-annotated file."""
    import difflib

    added, removed = [], []
    for line in difflib.ndiff(before.splitlines(), after.splitlines()):
        if line.startswith("+ "):
            added.append(line[2:])
        elif line.startswith("- "):
            removed.append(line[2:])
    return added, removed


def test_the_sonarr_address_lands_under_sonarr_and_nothing_else_moves(tmp_path):
    path = _write(tmp_path)

    update_sonarr_web_url(path, _ADDRESS)

    text = path.read_text(encoding="utf-8")
    assert _diff(_EXISTING, text) == ([f"  web_url: {_ADDRESS}"], [])
    assert "# a hand-written comment the owner will be annoyed to lose" in text
    assert "  url: http://sonarr:8989" in text


def test_the_key_goes_first_rather_than_under_the_next_key_s_comment(tmp_path):
    """ruamel hangs the comment lines following a block off that block's last
    key — the *next* top-level key's own paragraph included. So appending filed
    web_url below the paragraph documenting staging_dir:, reading as though it
    belonged to it. Asserted against the real config.example.yml, because that
    is the shape a live config.yml was copied from.
    """
    path = _write(tmp_path, _EXAMPLE)

    update_sonarr_web_url(path, _ADDRESS)

    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert _diff(_EXAMPLE, text) == ([f"  web_url: {_ADDRESS}"], [])
    assert lines[lines.index("sonarr:") + 1] == f"  web_url: {_ADDRESS}"
    staging = next(i for i, line in enumerate(lines) if line.startswith("staging_dir:"))
    assert lines[staging - 3].startswith("# the same directory, named twice")


def test_a_second_save_replaces_the_key_where_it_already_is(tmp_path):
    """One line differs and the file is no longer, so nothing about a second
    save moves the key or writes it twice."""
    path = _write(tmp_path, _EXAMPLE)
    update_sonarr_web_url(path, _ADDRESS)
    once = path.read_text(encoding="utf-8")

    update_sonarr_web_url(path, "https://sonarr.example/sonarr")

    twice = path.read_text(encoding="utf-8")
    assert _diff(once, twice) == (["  web_url: https://sonarr.example/sonarr"],
                                  [f"  web_url: {_ADDRESS}"])
    assert len(twice.splitlines()) == len(once.splitlines())


def test_a_comment_on_the_block_s_first_line_goes_down_with_the_key_it_describes(tmp_path):
    """Going first isn't a free position either, which is the other half of
    test_the_key_goes_first... above. A comment written directly under `sonarr:`
    is ruamel's for the block rather than anything attached to `url:`, so a key
    slipped in ahead of it comes out headed by it — and the line most likely to
    be written there is the one saying url: is the container's address and not the
    browser's, which read against web_url says the opposite of the truth about the
    one pair of keys this key exists to keep apart. config.example.yml doesn't
    have that shape (its api_key note sits *after* url:), so nothing else here
    covers it.
    """
    note = "  # the arr-network address, which your browser can't resolve"
    before = f"sonarr:\n{note}\n  url: http://sonarr:8989\n\n# next\nstaging_dir: /staging\n"
    path = _write(tmp_path, before)

    update_sonarr_web_url(path, _ADDRESS)

    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert _diff(before, text) == ([f"  web_url: {_ADDRESS}"], [])
    assert lines[lines.index("sonarr:") + 1] == f"  web_url: {_ADDRESS}"
    assert lines[lines.index("  url: http://sonarr:8989") - 1] == note


def test_setting_then_clearing_leaves_the_file_byte_for_byte(tmp_path):
    """Including the six commented-out lines that document the key. Those hang
    off url: *in this sequence*, because the set put web_url in front of them —
    which is the easy half. The hard half is a web_url that was already there,
    below them, and that is
    test_clearing_a_key_written_where_the_example_documents_it below.
    """
    path = _write(tmp_path, _EXAMPLE)

    update_sonarr_web_url(path, _ADDRESS)
    update_sonarr_web_url(path, "")

    assert path.read_text(encoding="utf-8") == _EXAMPLE


def test_clearing_a_key_written_where_the_example_documents_it(tmp_path):
    """The layout of every config.yml that has had this key set until now: the
    example's own `# web_url:` line, uncommented in place. That leaves web_url as
    the block's last key, directly above a blank line and the paragraph
    documenting staging_dir: — and ruamel hangs all of that off web_url, so the
    `del` took five lines out for the one it was asked for, three of them the
    warning about the two staging directories whose mismatch reports "a
    successful scan of a path that has nothing in it". Nothing said so; the file
    still loaded.
    """
    commented = "  # web_url: http://192.0.2.10:8989"
    before = _EXAMPLE.replace(commented, commented.replace("# ", "", 1))
    assert before != _EXAMPLE, "config.example.yml no longer has that line to uncomment"
    path = _write(tmp_path, before)

    update_sonarr_web_url(path, "")

    text = path.read_text(encoding="utf-8")
    assert _diff(before, text) == ([], ["  web_url: http://192.0.2.10:8989"])
    assert "# report a successful scan of a path that has nothing in it." in text


@pytest.mark.parametrize("before", [
    f"sonarr:\n  url: http://sonarr:8989\n  web_url: {_ADDRESS}   # my box\n\n"
    "# the same directory, named twice\nstaging_dir: /staging\n",
    f"sonarr:\n  url: http://sonarr:8989\n  web_url: {_ADDRESS}\n"
    "  # api_key comes from the environment\nstaging_dir: /staging\n",
    f"sonarr:\n  url: http://sonarr:8989   # the API one\n  web_url: {_ADDRESS}\n"
    "  # a note under the address\nstaging_dir: /staging\n",
    f"sonarr:\n  web_url: {_ADDRESS}\n  # this one is the API address\n"
    "  url: http://sonarr:8989\nstaging_dir: /staging\n",
    f"sonarr:\n  url: http://sonarr:8989\n  web_url: {_ADDRESS}\n  # a note\n"
    "  api_key: SECRET\nstaging_dir: /staging\n",
    f"sonarr:\n  web_url: {_ADDRESS}\n\n# next paragraph\nstaging_dir: /staging\n",
    f"staging_dir: /staging\nsonarr:\n  web_url: {_ADDRESS}\n\n# a note at the end\n",
    # a `<<:` merges keys this block never writes, and iterating the block yields
    # them anyway — so the lines below went above one of those and vanished
    f"defaults: &d\n  a: 1\nsonarr:\n  <<: *d\n  url: http://sonarr:8989\n"
    f"  web_url: {_ADDRESS}\n\n# next paragraph\nstaging_dir: /staging\n",
    # ...and a `<<:` at the document *root* merges in the block itself, so
    # `sonarr` is none of the document's own keys either — and the lookup for
    # whatever follows it up there raised rather than finding nothing
    f"base: &b\n  sonarr:\n    url: http://sonarr:8989\n    web_url: {_ADDRESS}\n"
    "\n    # api_key comes from the environment\n<<: *b\nstaging_dir: /staging\n",
], ids=["last-key-with-paragraph-below", "last-key-with-in-block-note",
        "preceding-key-has-its-own-note", "first-key", "middle-key",
        "the-only-key", "the-only-key-and-the-block-is-last", "a-merge-key-in-the-block",
        "a-merge-key-at-the-document-root"])
def test_clearing_takes_out_the_key_and_no_comment_line_with_it(tmp_path, before):
    """Every position the key can be written in, against the one mechanism that
    makes clearing it dangerous: ruamel hangs each comment line that follows a key
    off that key, in the same token as the key's own end-of-line comment, so a
    plain `del` deletes whatever was written under it — the blank line, an
    in-block note, the next top-level key's whole documentation paragraph.
    """
    import ruamel.yaml

    path = _write(tmp_path, before)

    update_sonarr_web_url(path, "")

    text = path.read_text(encoding="utf-8")
    for comment in (line for line in before.splitlines() if line.strip().startswith("#")):
        assert comment in text.splitlines(), f"lost {comment!r}"
    was, now = (ruamel.yaml.YAML(typ="safe").load(t) for t in (before, text))
    assert (was["sonarr"] or {}).pop("web_url") == _ADDRESS, "the fixture had nothing to clear"
    assert now == was, "changed something other than the one key"


def test_clearing_an_address_that_is_not_set_writes_nothing(tmp_path):
    """config.yml is live shared state — the fetch loop re-reads it — so a save
    with nothing to do doesn't rewrite it at all."""
    path = _write(tmp_path)
    before = path.stat().st_mtime_ns

    update_sonarr_web_url(path, "")

    assert path.read_text(encoding="utf-8") == _EXISTING
    assert path.stat().st_mtime_ns == before, "rewrote a file it had nothing to change"
    assert [p.name for p in path.parent.iterdir()] == [path.name]


@pytest.mark.parametrize("text", [
    "# top\nstaging_dir: /staging\n\nseries:\n  - tvdb_id: 1\n",
    "sonarr:\n\n# a hand-written comment\nstaging_dir: /staging\n",
], ids=["no-block", "an-empty-block"])
def test_the_block_is_created_or_filled_when_it_holds_nothing(tmp_path, text):
    """A block with nothing under it is the defaults (config._block), and a file
    with no block at all is a hand-written one. Either way the save has a key to
    put somewhere, and the comments around it stay."""
    import ruamel.yaml

    path = _write(tmp_path, text)

    update_sonarr_web_url(path, _ADDRESS)

    written = path.read_text(encoding="utf-8")
    assert ruamel.yaml.YAML(typ="safe").load(written)["sonarr"] == {"web_url": _ADDRESS}
    for comment in (line for line in text.splitlines() if line.startswith("#")):
        assert comment in written


def test_the_block_survives_losing_its_last_key(tmp_path):
    """Unlike an emptied providers:, which update_provider removes outright:
    nothing under sonarr: is its defaults rather than the record of somebody
    visiting a form. ruamel writes an emptied block as `sonarr: {}`, which
    Config.load reads the same way as `sonarr:` with nothing under it.

    With a paragraph under the key, because a fixture that ends at the key is the
    one shape where losing it costs nothing, and asserting the whole file is only
    worth doing on a shape where it can go wrong.
    """
    path = _write(tmp_path, f"sonarr:\n  web_url: {_ADDRESS}\n\n# where this container "
                            f"writes\nstaging_dir: /staging\n")

    update_sonarr_web_url(path, "")

    assert path.read_text(encoding="utf-8") == ("sonarr: {}\n\n# where this container writes\n"
                                                "staging_dir: /staging\n")


def test_a_sonarr_that_is_not_a_block_is_refused_by_name(tmp_path):
    """Config.load refuses this too, so the page drawing the form is already a
    refusal — this is the hand edit that lands between opening the form and
    saving it, which reached the write as a TypeError and a bare 500."""
    text = "sonarr: http://sonarr:8989\nstaging_dir: /staging\n"
    path = _write(tmp_path, text)

    with pytest.raises(ValueError, match="sonarr: has to be a block of settings"):
        update_sonarr_web_url(path, _ADDRESS)

    assert path.read_text(encoding="utf-8") == text


def test_the_container_address_and_an_api_key_beside_it_are_never_touched(tmp_path):
    """The two things under sonarr: that a save here must leave exactly alone:
    url: is what the fetch loop asks, and an api_key hand-written there against
    this project's advice is still a credential."""
    text = ("sonarr:\n  url: http://tvg:PROXYPASSWORD@sonarr:8989\n"
            "  api_key: NEWSECRETAPIKEY\nstaging_dir: /staging\n")
    path = _write(tmp_path, text)

    update_sonarr_web_url(path, _ADDRESS)
    set_text = path.read_text(encoding="utf-8")
    update_sonarr_web_url(path, "")

    assert "  url: http://tvg:PROXYPASSWORD@sonarr:8989" in set_text
    assert "  api_key: NEWSECRETAPIKEY" in set_text
    assert path.read_text(encoding="utf-8") == text


def test_a_long_address_is_folded_onto_its_own_line_and_reads_back_whole(tmp_path):
    """ruamel breaks a line at its width, and the only place it can break one of
    these is the space after the colon — an address has no space in it, which is
    exactly what config.web_url's character allow-list guarantees. So the value
    lands on a continuation line, and the parser reads back the one string that
    was written, which the next load then accepts unchanged.

    Asserted against PyYAML too, below, because this is the one thing the form and
    the loader agree about through an emitter's line-width heuristic rather than
    through the validator they share.
    """
    import ruamel.yaml

    path = _write(tmp_path)

    update_sonarr_web_url(path, _FOLDED)

    text = path.read_text(encoding="utf-8")
    assert "  web_url: \n" in text, "not folded, so this test is asserting nothing"
    assert ruamel.yaml.YAML(typ="safe").load(text)["sonarr"]["web_url"] == _FOLDED
    assert web_url(_FOLDED) == (_FOLDED, "")


@pytest.mark.skipif(_PYYAML is None, reason="PyYAML isn't installed, and conftest stubs it "
                                            "for the suite so that it needn't be")
def test_the_folded_address_reads_back_whole_through_the_parser_config_py_uses(tmp_path):
    """config.py reads config.yml with PyYAML, in the web container and in the
    fetch loop, and nothing else in the suite ever asks it: conftest stubs the
    module, and test_settings_sonarr patches ruamel's safe loader in for it.

    So a fold that ruamel emitted and ruamel read back is not yet evidence that
    the next load reads the same address. Were a plain scalar's line break ever to
    fold back to a space, the form would accept an address, write it, and
    Config.load would refuse it on the character allow-list — the drift the shared
    validator exists to prevent, with the suite green through it.
    """
    path = _write(tmp_path)

    update_sonarr_web_url(path, _FOLDED)

    text = path.read_text(encoding="utf-8")
    assert "  web_url: \n" in text, "not folded, so this test is asserting nothing"
    assert _PYYAML.safe_load(text)["sonarr"]["web_url"] == _FOLDED
    assert web_url(_FOLDED) == (_FOLDED, "")


# ── a config.yml that isn't there ───────────────────────────────────────────


@pytest.mark.parametrize("write", [
    lambda path: add_series_entry(path, {"tvdb_id": 1, "sources": [{"type": "iview", "show": "x"}]}),
    lambda path: add_source_to_series(path, 256949, {"type": "iview", "show": "x"}),
    lambda path: update_series_entry(path, 256949, {"tvdb_id": 256949,
                                                    "sources": [{"type": "iview", "show": "x"}]}),
    lambda path: update_provider(path, "youtube", {"max_per_run": 3}),
    lambda path: update_sonarr_web_url(path, "http://10.0.0.5:8989"),
], ids=["add_series_entry", "add_source_to_series", "update_series_entry", "update_provider",
        "update_sonarr_web_url"])
def test_a_missing_config_is_refused_not_started_afresh(tmp_path, write):
    """Every write here edits the file somebody already has. Started from
    nothing, it saved a config.yml holding only what was being added, and the
    fetch loop — which carries on with its last good config while config.yml
    is missing — loaded that stub at its next cycle as the real thing: Sonarr's
    default address, every other series gone."""
    path = tmp_path / "config.yml"

    with pytest.raises(FileNotFoundError, match="nothing was written"):
        write(path)

    assert list(path.parent.iterdir()) == []


# ── a config.yml ruamel won't load ──────────────────────────────────────────


# two sonarr: blocks, the example's and one pasted under it with a real key in
_TWICE = _EXISTING + "\nsonarr:\n  url: http://sonarr.lan:8989\n  api_key: NEWSECRETAPIKEY\n"


@pytest.mark.parametrize("call", [
    lambda path: add_series_entry(path, {"tvdb_id": 1, "sources": [{"type": "iview", "show": "x"}]}),
    lambda path: add_source_to_series(path, 256949, {"type": "iview", "show": "x"}),
    lambda path: update_series_entry(path, 256949, {"tvdb_id": 256949,
                                                    "sources": [{"type": "iview", "show": "x"}]}),
    lambda path: update_provider(path, "youtube", {"max_per_run": 3}),
    lambda path: update_sonarr_web_url(path, "http://10.0.0.5:8989"),
    lambda path: get_series_entry(path, 256949),
], ids=["add_series_entry", "add_source_to_series", "update_series_entry", "update_provider",
        "update_sonarr_web_url", "get_series_entry"])
def test_a_key_written_twice_is_refused_by_line_never_by_its_values(tmp_path, call):
    """PyYAML takes the second copy of a key without a word, so Config.load and
    every page that only reads config.yml carry on with it. ruamel refuses it,
    and its message quotes both copies: for a block written twice, the whole
    block, api key and all. Raised as it was, that was a bare 500 from every
    save in the web UI, with the key in the traceback in its log."""
    path = _write(tmp_path, _TWICE)

    with pytest.raises(ValueError, match="config.yml isn't valid YAML: a key that appears "
                                         "twice at line 18, column 1") as caught:
        call(path)

    assert "NEWSECRETAPIKEY" not in str(caught.value)
    assert caught.value.__suppress_context__, "or a traceback quotes the original"
    assert path.read_text(encoding="utf-8") == _TWICE


@pytest.mark.parametrize("value", ["*Hunter2", "!x!Hunter2 v"], ids=["alias", "tag-handle"])
def test_an_unquoted_value_read_as_an_alias_or_a_tag_is_said_by_line_not_quoted(tmp_path,
                                                                               value):
    """ruamel reads an unquoted value starting with * as an alias and one
    starting with ! as a tag, and its problem quotes the rest of the value,
    which for a password typed without quotes is most of the password."""
    text = _EXISTING.replace("url: http://sonarr:8989", f"url: {value}")
    assert text != _EXISTING
    path = _write(tmp_path, text)

    with pytest.raises(ValueError, match=r"a value starting with \* or ! \(quote it\) "
                                         r"at line 4, column 8") as caught:
        get_series_entry(path, 256949)

    assert "Hunter2" not in str(caught.value)


# ── the settings page's other writers ───────────────────────────────────────
#
# The scan's own block, the notify flag and the root-level playability flag are
# one function's problem (update_settings): every one of them is a scalar
# somebody ticked or typed. What they share with the Sonarr address above is the
# file they land in — annotated by hand, read by a fetch loop that logs when it
# changes — so the interesting cases here are all about not writing.

_ANNOTATED = """\
sonarr:
  url: http://sonarr:8989

staging_dir: /staging
sonarr_staging_dir: /downloads/reefarr

# the weekly walk of the catalogues
manage:
  enabled: true
  interval_days: 7
  # both platforms: [iview, curiositystream]
  platforms: [iview]
  state_file: /config/.manage.json

# settings that belong to a service rather than to one show
providers:
  youtube:
    max_per_run: 3

series:
  - tvdb_id: 256949
    sources:
      - type: iview
        show: planet-america
"""

_SCAN_DEFAULTS = {"enabled": True, "interval_days": 7, "auto_source": False,
                  "read_seasons": False}


def _loaded(path):
    """config.yml as the fetch loop's parser reads it back, not ruamel's."""
    if _PYYAML is None:
        pytest.skip("PyYAML isn't installed here")
    return _PYYAML.safe_load(path.read_text(encoding="utf-8"))


def test_a_setting_already_in_the_file_is_changed_in_place(tmp_path):
    path = _write(tmp_path, _ANNOTATED)

    update_settings(path, "manage", {"enabled": False}, _SCAN_DEFAULTS)

    text = path.read_text(encoding="utf-8")
    assert _loaded(path)["manage"]["enabled"] is False
    # ...and its neighbours, and the prose between them, are where they were
    assert "# both platforms: [iview, curiositystream]" in text
    assert "state_file: /config/.manage.json" in text
    assert text.index("enabled:") < text.index("interval_days:") < text.index("platforms:")


def test_a_setting_the_file_never_mentioned_is_written_at_the_top_of_its_block(tmp_path):
    """Appended, it would land under the comment documenting whichever key was
    last — ruamel hangs the lines following a key off that key — and read as
    part of it. The lesson learnt writing sonarr.web_url; one helper does both
    now."""
    path = _write(tmp_path, _ANNOTATED)

    update_settings(path, "manage", {"auto_source": True}, _SCAN_DEFAULTS)

    text = path.read_text(encoding="utf-8")
    assert _loaded(path)["manage"]["auto_source"] is True
    assert text.index("auto_source:") < text.index("enabled:")
    # the paragraph above the block still heads the block, not the new key
    assert text.index("# the weekly walk") < text.index("manage:")
    assert "# both platforms: [iview, curiositystream]" in text


def test_a_setting_left_at_its_default_writes_nothing_at_all(tmp_path):
    """config.yml is live shared state that somebody annotated by hand, and the
    fetch loop logs when it changes. `auto_source: false` added to it by a form
    nobody touched is a line saying what the absence of the line already said."""
    path = _write(tmp_path, _ANNOTATED)
    before = path.read_text(encoding="utf-8")

    update_settings(path, "manage", {"auto_source": False, "read_seasons": False},
                    _SCAN_DEFAULTS)

    assert path.read_text(encoding="utf-8") == before


def test_setting_a_key_to_what_it_already_says_writes_nothing(tmp_path):
    path = _write(tmp_path, _ANNOTATED)
    before = path.read_text(encoding="utf-8")

    update_settings(path, "manage", {"enabled": True, "interval_days": 7}, _SCAN_DEFAULTS)

    assert path.read_text(encoding="utf-8") == before


def test_an_explicit_false_is_written_where_the_default_is_true(tmp_path):
    """The whole reason the defaults are compared against rather than
    falsiness: manage.enabled defaults to on, so "off" is only ever a line in
    the file."""
    path = _write(tmp_path, _ANNOTATED.replace("  enabled: true\n", ""))

    update_settings(path, "manage", {"enabled": False}, _SCAN_DEFAULTS)

    assert _loaded(path)["manage"]["enabled"] is False


def test_a_root_level_setting_lands_at_the_root(tmp_path):
    path = _write(tmp_path, _ANNOTATED)

    update_settings(path, None, {"validate_playability": True},
                    {"validate_playability": False})

    assert _loaded(path)["validate_playability"] is True
    assert "# the weekly walk of the catalogues" in path.read_text(encoding="utf-8")


def test_a_block_the_file_has_not_got_is_created(tmp_path):
    """`notify:` is absent from most files — an install that never wanted a
    webhook has no reason to carry it."""
    path = _write(tmp_path, _ANNOTATED)

    update_settings(path, "notify", {"enabled": True}, {"enabled": False})

    assert _loaded(path)["notify"] == {"enabled": True}
    assert "# settings that belong to a service" in path.read_text(encoding="utf-8")


def test_a_block_is_not_created_for_a_setting_at_its_default(tmp_path):
    """Otherwise `notify: {}` is written into somebody's file to record that a
    form was submitted, with nothing in it."""
    path = _write(tmp_path, _ANNOTATED)
    before = path.read_text(encoding="utf-8")

    update_settings(path, "notify", {"enabled": False}, {"enabled": False})

    assert path.read_text(encoding="utf-8") == before


def test_a_block_that_is_not_a_block_is_refused_by_name(tmp_path):
    """A hand edit that landed between the form being drawn and being saved.
    Config.load refuses this by name too; without the guard the write reached
    holder[key] as a TypeError and a bare 500."""
    scalar = re.sub(r"manage:\n(  .*\n)+", "manage: yes\n", _ANNOTATED)
    assert "manage: yes" in scalar, "precondition: the whole block became one scalar"
    path = _write(tmp_path, scalar)

    with pytest.raises(ValueError) as refused:
        update_settings(path, "manage", {"enabled": False}, _SCAN_DEFAULTS)

    assert "manage:" in str(refused.value)
    assert "block of settings" in str(refused.value)


def test_several_settings_in_one_call_are_one_write(tmp_path):
    """One form, one button, one file. Two of these are already in the file and
    two aren't, which is the ordinary state of a config.yml this form has never
    written to."""
    path = _write(tmp_path, _ANNOTATED)

    update_settings(path, "manage",
                    {"enabled": False, "interval_days": 14, "auto_source": True,
                     "read_seasons": True},
                    _SCAN_DEFAULTS)

    assert _loaded(path)["manage"] == {
        "enabled": False, "interval_days": 14, "platforms": ["iview"],
        "state_file": "/config/.manage.json", "auto_source": True, "read_seasons": True}
    assert "# both platforms: [iview, curiositystream]" in path.read_text(encoding="utf-8")


def test_a_write_to_a_file_that_is_not_there_is_refused(tmp_path):
    """Every write here is an edit to a config somebody already has. Started
    from nothing, this one would save a config.yml holding four scan settings
    and no series at all — which the fetch loop would then load as the real
    one."""
    with pytest.raises(FileNotFoundError):
        update_settings(tmp_path / "config.yml", "manage", {"enabled": False},
                        _SCAN_DEFAULTS)


# ── a provider's block, from the Settings page ─────────────────────────────
#
# update_provider used to assign the form's dict over the block, which swapped
# the node and every comment ruamel had hung inside it: the owner's end-of-line
# notes, the line above the next provider, and — for the last provider — the
# next top-level key's whole paragraph, which ruamel files under the deepest last
# key of whatever comes before it. A new provider was appended below that same
# paragraph. The fixture is shaped to put a comment in each of those places.

_PROVIDERS = """\
sonarr:
  url: http://sonarr:8989

# per-provider settings
providers:
  # the channel that needs android
  youtube:
    max_per_run: 3   # three a run
    yt_dlp:
      player_client: android   # see 2026-09-27-01
  # the paid one
  curiositystream:
    max_per_run: 2

# the series paragraph, which belongs to series:
series: []
"""


def test_a_provider_saved_with_a_new_number_keeps_every_comment(tmp_path):
    """The end-of-line note stays beside the number even though the number
    changed: it is the owner's, and whether it is still true is theirs to say."""
    path = _write(tmp_path, _PROVIDERS)

    update_provider(path, "youtube", {"max_per_run": 5, "yt_dlp": {"player_client": "android"}})

    assert path.read_text(encoding="utf-8") == _PROVIDERS.replace(
        "max_per_run: 3   # three a run", "max_per_run: 5   # three a run")
    assert _loaded(path)["providers"]["youtube"] == {"max_per_run": 5,
                                                     "yt_dlp": {"player_client": "android"}}


def test_the_last_provider_saved_keeps_the_paragraph_under_it(tmp_path):
    """The paragraph documents series:, and lived under curiositystream's last
    key only because that is where ruamel files the lines between two top-level
    keys. Replacing the block deleted it and wrote series: straight after."""
    path = _write(tmp_path, _PROVIDERS)

    update_provider(path, "curiositystream", {"max_per_run": 4})

    assert path.read_text(encoding="utf-8") == _PROVIDERS.replace(
        "    max_per_run: 2\n", "    max_per_run: 4\n")


def test_clearing_the_last_provider_leaves_the_next_paragraph_where_it_was(tmp_path):
    """`del providers[name]` took the paragraph with it."""
    path = _write(tmp_path, _PROVIDERS)

    update_provider(path, "curiositystream", {})

    assert path.read_text(encoding="utf-8") == _PROVIDERS.replace(
        "  curiositystream:\n    max_per_run: 2\n", "")


def test_clearing_every_provider_removes_the_block_and_no_paragraph(tmp_path):
    """providers: goes with its last block, and what is left reads as the file
    did with those lines taken out. The two comments that were inside the block
    are kept above series: rather than deleted. Neither is provably the removed
    provider's — the first line under providers: can as easily be about the
    whole block — and a misplaced line can be moved by whoever wrote it, where a
    deleted one can't be got back."""
    path = _write(tmp_path, _PROVIDERS)

    update_provider(path, "youtube", {})
    update_provider(path, "curiositystream", {})

    text = path.read_text(encoding="utf-8")
    assert "providers" not in _loaded(path)
    assert "# the series paragraph, which belongs to series:\nseries: []\n" in text
    for kept in ("# per-provider settings", "# the channel that needs android", "# the paid one"):
        assert kept in text


def test_a_new_provider_goes_first_and_not_under_the_next_paragraph(tmp_path):
    """Appended, it landed after the series paragraph and read as though that
    paragraph were about it. The comment on providers:' first line moves down
    with the key it was written above, as _insert_first does for sonarr:."""
    path = _write(tmp_path, _PROVIDERS)

    update_provider(path, "iview", {"max_per_run": 1})

    assert path.read_text(encoding="utf-8") == _PROVIDERS.replace(
        "providers:\n", "providers:\n  iview:\n    max_per_run: 1\n")
    assert list(_loaded(path)["providers"]) == ["iview", "youtube", "curiositystream"]


def test_a_key_the_form_left_out_is_removed_and_nothing_else_is(tmp_path):
    """The contract the form relies on is unchanged: it submits the whole block,
    so a key it left out was cleared on purpose. Its end-of-line note goes with
    it; the lines below it belong to whatever follows."""
    path = _write(tmp_path, _PROVIDERS)

    update_provider(path, "youtube", {"yt_dlp": {"player_client": "android"}})

    assert path.read_text(encoding="utf-8") == _PROVIDERS.replace(
        "    max_per_run: 3   # three a run\n", "")


def test_a_nested_option_cleared_keeps_the_line_above_the_next_provider(tmp_path):
    """player_client is youtube's deepest last key, so "# the paid one" hangs off
    it. Removing the key must hand that line on, not drop it."""
    path = _write(tmp_path, _PROVIDERS)

    update_provider(path, "youtube", {"max_per_run": 3})

    assert path.read_text(encoding="utf-8") == _PROVIDERS.replace(
        "    yt_dlp:\n      player_client: android   # see 2026-09-27-01\n", "")


def test_two_keys_removed_in_one_save_hand_on_the_line_between_them(tmp_path):
    """The first removal hangs the comment under `note` above max_per_run; the
    second removes max_per_run and must carry that line on again rather than
    take it with it. Only reachable in one save, so only testable in one: after a
    reload ruamel files the line somewhere else entirely. The hand-written key
    goes too — the form submits the whole block, and it isn't one of its fields."""
    text = ("providers:\n  youtube:\n    note: the android one   # hand-written\n"
            "    # measured 2026-09-27\n    max_per_run: 3\n    yt_dlp:\n"
            "      player_client: android\n\n# the series paragraph\nseries: []\n")
    path = _write(tmp_path, text)

    update_provider(path, "youtube", {"yt_dlp": {"player_client": "android"}})

    assert path.read_text(encoding="utf-8") == (
        "providers:\n  youtube:\n    # measured 2026-09-27\n    yt_dlp:\n"
        "      player_client: android\n\n# the series paragraph\nseries: []\n")


def test_a_key_new_to_the_last_provider_goes_above_the_paragraph_not_under_it(tmp_path):
    """Appended, yt_dlp: landed after the lines ruamel hangs off max_per_run —
    the series paragraph — and read as though it were series:' first setting."""
    path = _write(tmp_path, _PROVIDERS)

    update_provider(path, "curiositystream",
                    {"max_per_run": 2, "yt_dlp": {"player_client": "android"}})

    assert path.read_text(encoding="utf-8") == _PROVIDERS.replace(
        "  curiositystream:\n    max_per_run: 2\n",
        "  curiositystream:\n    yt_dlp:\n      player_client: android\n    max_per_run: 2\n")


def test_a_provider_save_that_changes_nothing_writes_nothing(tmp_path):
    """config.yml is live shared state and the fetch loop logs its mtime moving;
    a form submitted unchanged is not an edit. Checked on the mtime rather than
    the text, because a rewrite that produces the same text still moves it."""
    import os

    path = _write(tmp_path, _PROVIDERS)
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))

    update_provider(path, "youtube", {"max_per_run": 3, "yt_dlp": {"player_client": "android"}})

    assert path.stat().st_mtime_ns == 1_000_000_000


_ALIASED = "sonarr:\n  url: http://sonarr:8989\nproviders:\n  youtube: &slow\n    max_per_run: 2\n"


@pytest.mark.parametrize("iview", ["  iview: *slow\n", "  iview:\n    <<: *slow\n"],
                         ids=["an-alias", "a-merge"])
def test_saving_an_anchored_provider_leaves_the_one_that_shares_it_alone(tmp_path, iview):
    """Edited in place, the anchored node was iview's too: saving youtube's
    max_per_run changed iview's."""
    path = _write(tmp_path, _ALIASED + iview)

    update_provider(path, "youtube", {"max_per_run": 7})

    providers = _loaded(path)["providers"]
    assert (providers["youtube"], providers["iview"]) == ({"max_per_run": 7}, {"max_per_run": 2})


def test_a_key_a_provider_merges_in_can_be_cleared(tmp_path):
    """The form submits the whole block, so a key it leaves out is removed.
    One that came from a `<<:` isn't the block's own to remove, and kept the
    merge, it stayed in force while the page said saved."""
    path = _write(tmp_path, "polite: &polite\n  max_per_run: 4\nproviders:\n  youtube:\n"
                            "    <<: *polite\n    yt_dlp:\n      player_client: android\n")

    update_provider(path, "youtube", {"yt_dlp": {"player_client": "android"}})

    loaded = _loaded(path)
    assert loaded["providers"]["youtube"] == {"yt_dlp": {"player_client": "android"}}
    assert loaded["polite"] == {"max_per_run": 4}


def test_a_provider_merged_into_providers_gets_an_override_and_the_anchor_is_left(tmp_path):
    path = _write(tmp_path, "p: &p\n  youtube:\n    max_per_run: 2\nproviders:\n  <<: *p\n")

    update_provider(path, "youtube", {"max_per_run": 9})

    loaded = _loaded(path)
    assert (loaded["providers"]["youtube"], loaded["p"]) == ({"max_per_run": 9},
                                                            {"youtube": {"max_per_run": 2}})


def test_a_shared_yt_dlp_block_is_replaced_for_one_provider_only(tmp_path):
    path = _write(tmp_path, "opts: &opts\n  player_client: android\nproviders:\n  youtube:\n"
                            "    yt_dlp: *opts\n  iview:\n    yt_dlp: *opts\n")

    update_provider(path, "youtube", {"yt_dlp": {"player_client": "web"}})

    providers = _loaded(path)["providers"]
    assert providers["youtube"]["yt_dlp"] == {"player_client": "web"}
    assert providers["iview"]["yt_dlp"] == {"player_client": "android"}


@pytest.mark.parametrize("text, name, settings", [
    (_ALIASED + "  iview: *slow\n", "youtube", {"max_per_run": 2}),
    ("polite: &polite\n  max_per_run: 4\nproviders:\n  youtube:\n    <<: *polite\n", "youtube",
     {"max_per_run": 4}),
    ("p: &p\n  youtube:\n    max_per_run: 2\nproviders:\n  <<: *p\n", "youtube", {"max_per_run": 2}),
    ("opts: &opts\n  a: 1\nproviders:\n  youtube:\n    yt_dlp: *opts\n", "youtube", {"yt_dlp": {"a": 1}}),
], ids=["anchored", "merging", "merged-in", "shared-yt_dlp"])
def test_a_shared_provider_saved_unchanged_writes_nothing(tmp_path, text, name, settings):
    import os

    path = _write(tmp_path, text)
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))

    update_provider(path, name, settings)

    assert path.stat().st_mtime_ns == 1_000_000_000


def test_a_provider_that_is_not_a_block_is_refused_by_name(tmp_path):
    """Config.load refuses this shape by name, so the form was drawn from the
    file before the hand edit landed. Assigning into it was a TypeError and a
    bare 500."""
    path = _write(tmp_path, _PROVIDERS.replace("  curiositystream:\n    max_per_run: 2\n",
                                               "  curiositystream: 2\n"))

    with pytest.raises(ValueError, match="providers.curiositystream: has to be a block"):
        update_provider(path, "curiositystream", {"max_per_run": 4})


def test_a_provider_refusal_names_every_key_a_provider_takes(tmp_path):
    """The same list Config.load's refusal gives (test_config), so the two
    messages about one shape don't disagree about what goes in it. Kills the
    writer's hint left at max_per_run: and yt_dlp: alone."""
    path = _write(tmp_path, _PROVIDERS.replace("  curiositystream:\n    max_per_run: 2\n",
                                               "  curiositystream: 2\n"))

    with pytest.raises(ValueError) as refused:
        update_provider(path, "curiositystream", {"max_per_run": 4})

    assert "(max_per_run:, gap_minutes:, max_concurrent:, yt_dlp:)" in str(refused.value)


@pytest.mark.parametrize("write", [
    lambda path: add_series_entry(path, {"tvdb_id": 1, "sources": [{"type": "iview", "show": "x"}]}),
    lambda path: add_source_to_series(path, 256949, {"type": "iview", "show": "x"}),
    lambda path: update_series_entry(path, 256949, {"tvdb_id": 256949,
                                                    "sources": [{"type": "iview", "show": "x"}]}),
    lambda path: update_provider(path, "youtube", {"max_per_run": 3}),
    lambda path: update_sonarr_web_url(path, "http://10.0.0.5:8989"),
    lambda path: update_settings(path, "manage", {"enabled": False}, _SCAN_DEFAULTS),
], ids=["add_series_entry", "add_source_to_series", "update_series_entry", "update_provider",
        "update_sonarr_web_url", "update_settings"])
def test_a_save_keeps_the_file_s_line_endings(tmp_path, write):
    """Text mode on Windows wrote every newline as CRLF,
    so one checkbox saved from a Windows checkout rewrote every line of an LF
    file and hid the real change in the diff. The deploy target is Linux, where
    this passes either way — it can only fail where the bug could happen."""
    path = tmp_path / "config.yml"
    path.write_bytes(_EXISTING.encode("utf-8"))

    write(path)

    assert b"\r" not in path.read_bytes()
