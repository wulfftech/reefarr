"""Config.load refuses a config.yml with nothing in it, by name.

An empty file, or one with only comments in it, or a mapping with none of the
keys Config.load reads, would load as an empty document: every default, no
series, no staging directory, no notify, platforms [iview], and a stack that
comes up looking healthy and does nothing. A config.yml cut short by a full disk
or a killed editor lands exactly there, and the fetch loop re-reads the file
every cycle. So it is refused loudly, like every other shape it cannot use.

What is refused, and what is deliberately not:

  refused   nothing in it (zero bytes, blank lines, only comments, `---`, `null`)
  refused   a scalar or a list, including the falsy ones (`false`, `0`, `[]`)
            that `or {}` would turn into an empty document
  refused   a mapping with no key Config.load reads (`{}`, `seriess:`)
  loads     a mapping with any one such key, however little else: `sonarr:`
            alone, or `series: []`, which is a key holding nothing
  absent    a file that isn't there: FileNotFoundError, raised before any text is read

The last two are the flows that must keep working, and they are pinned here
with the real parser: the web UI's first series goes into a file that already
has keys in it, and the README's quickstart copies config.example.yml.

Most of it runs against the real PyYAML, reached past conftest's stub the same
way test_configwriter.py does, because what an empty file *parses to* is the
whole premise: the stub can't say that comments-only is None. The suite's usual
stubbed safe_load is used where only the parsed value matters.
"""

from __future__ import annotations

import inspect
import logging
import re
import types
from pathlib import Path

import pytest
from helpers import real_pyyaml

import reefarr.__main__ as cli
import reefarr.config as config_mod
from reefarr import configwriter
from reefarr import web as web_module

ROOT = Path(__file__).resolve().parent.parent


# the real PyYAML, past conftest's stub, or None where it isn't installed
_PYYAML = real_pyyaml()

needs_pyyaml = pytest.mark.skipif(_PYYAML is None, reason="PyYAML isn't installed")


@pytest.fixture
def real_yaml(monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod, "yaml", _PYYAML)


def _file(tmp_path, text: str) -> Path:
    path = tmp_path / "config.yml"
    path.write_bytes(text.encode("utf-8"))
    return path


_GOOD = "sonarr:\n  url: http://sonarr.invalid\n"


# ── nothing in it ────────────────────────────────────────────────────────────


@needs_pyyaml
@pytest.mark.parametrize("text", [
    "",                                     # zero bytes: a write that never got going
    "\n\n\n",
    "   \n \n  \n",                         # whitespace-only (a tab is a parse error, refused already)
    "# copy to config/config.yml and edit.\n# sonarr:\n#   url: http://sonarr:8989\n",
    "# one comment, no newline at the end",
    "---\n",                                # an explicit document with nothing in it
    "---\n# nothing\n...\n",
    "null\n",
    "~\n",
], ids=["zero-bytes", "blank-lines", "whitespace", "comments-only", "comment-no-newline",
        "document-marker", "marker-comment-end", "null", "tilde"])
def test_a_file_with_nothing_in_it_is_refused_by_name(tmp_path, real_yaml, text):
    """Every one of these is None to PyYAML, which an `or {}` would turn into a
    config with nothing in it; Config.load refuses it by name instead."""
    with pytest.raises(SystemExit) as raised:
        config_mod.Config.load(_file(tmp_path, text))

    said = str(raised.value)
    assert said.startswith("config.yml is empty")
    assert "config.example.yml" in said


@needs_pyyaml
def test_a_comments_only_file_is_not_quoted_back(tmp_path, real_yaml):
    """The half-written case is the one most likely to be a half-typed secret
    on the last line that made it to disk, and this message goes into the
    loop's log every cycle. It says what is wrong and never what is in it."""
    path = _file(tmp_path, "# api_key: SECRETAPIKEY\n")

    with pytest.raises(SystemExit) as raised:
        config_mod.Config.load(path)

    assert "SECRETAPIKEY" not in str(raised.value)


def test_nothing_parsed_is_refused_with_the_stubbed_parser_too(tmp_path, monkeypatch):
    """The same refusal from the parsed value alone, for the suite's stub, so
    this half doesn't depend on PyYAML being installed."""
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: None)

    with pytest.raises(SystemExit, match="config.yml is empty"):
        config_mod.Config.load(_file(tmp_path, "safe_load is stubbed"))


# ── a scalar or a list, the falsy ones included ──────────────────────────────


@needs_pyyaml
@pytest.mark.parametrize("text", [
    "iview\n", "5\n", "true\n", "yes\n",
    "- sonarr\n- series\n",
    # the ones `or {}` swallowed: falsy, so they came out as an empty document
    "false\n", "no\n", "0\n", "[]\n", '""\n', "0.0\n",
], ids=["string", "int", "true", "yes", "list", "false", "no", "zero", "empty-list",
        "empty-string", "zero-float"])
def test_a_file_that_is_not_a_mapping_is_refused_by_name(tmp_path, real_yaml, text):
    with pytest.raises(SystemExit) as raised:
        config_mod.Config.load(_file(tmp_path, text))

    said = str(raised.value)
    assert said.startswith("config.yml has to be a block of settings")
    assert "config.example.yml" in said


# ── a mapping with nothing Config.load reads ─────────────────────────────────


@needs_pyyaml
@pytest.mark.parametrize("text", [
    "{}\n",
    "seriess: []\n",                                        # a misspelt series:
    "sonar:\n  url: http://sonarr:8989\n",                  # a misspelt sonarr:
    "SONARR:\n  url: http://sonarr:8989\n",                 # keys are case-sensitive
    "somebody_elses_tool:\n  setting: 1\n",
    "spanner: 1\nwrench: 2\n",
], ids=["empty-mapping", "misspelt-series", "misspelt-sonarr", "wrong-case", "other-tool",
        "two-unknown"])
def test_a_mapping_with_no_key_it_reads_is_refused_by_name(tmp_path, real_yaml, text):
    with pytest.raises(SystemExit) as raised:
        config_mod.Config.load(_file(tmp_path, text))

    said = str(raised.value)
    assert said.startswith("config.yml has none of the settings it reads")
    assert "config.example.yml" in said


@needs_pyyaml
def test_the_recon_refusal_still_comes_first(tmp_path, real_yaml):
    """A file holding only the old block has no key this reads either, and
    should be told to rename it, which says more than that it has no keys."""
    with pytest.raises(SystemExit, match="recon: is now manage:"):
        config_mod.Config.load(_file(tmp_path, "recon:\n  platforms: [iview]\n"))


# ── what still loads ─────────────────────────────────────────────────────────


@needs_pyyaml
@pytest.mark.parametrize("text", [
    _GOOD,
    "sonarr: {}\n",                         # the block with nothing under it
    "series: []\n",                         # a legitimately empty list of series
    "series:\n",                            # ...and the same with nothing after the key
    "# a comment first\n\nstaging_dir: /staging\n",
    "dry_run: true\nspanner: 1\n",          # one key it reads is enough; the rest is ignored
    "queue:\n  enabled: false\n",
], ids=["minimal", "empty-sonarr-block", "empty-series-list", "series-with-nothing",
        "comment-then-a-key", "one-known-key-and-one-not", "queue-only"])
def test_a_mapping_with_any_key_it_reads_still_loads(tmp_path, real_yaml, text):
    cfg = config_mod.Config.load(_file(tmp_path, text))

    assert cfg.series == []


@needs_pyyaml
def test_the_example_config_still_loads(real_yaml, tmp_path):
    """The README's quickstart is `cp config.example.yml config/config.yml`, so
    the file a first run starts from has to be one this accepts."""
    path = tmp_path / "config.yml"
    path.write_bytes((ROOT / "config.example.yml").read_bytes())

    assert config_mod.Config.load(path).sonarr_url == "http://sonarr:8989"


@needs_pyyaml
def test_a_file_that_isnt_there_is_still_a_missing_file_and_not_an_empty_one(tmp_path, real_yaml):
    """Absent is not empty: it is FileNotFoundError, and the web
    UI and the loop each already say "isn't there" for it."""
    with pytest.raises(FileNotFoundError):
        config_mod.Config.load(tmp_path / "config.yml")


@needs_pyyaml
def test_the_first_series_the_web_ui_adds_lands_in_a_config_that_loads(tmp_path, real_yaml):
    """The web UI writes into a config.yml that has something in it already
    (configwriter._load_for_writing refuses one that isn't there), so a file
    with keys and no series yet is where the first series is added. What comes
    out has to be a config this loads."""
    path = _file(tmp_path, "# mine\n" + _GOOD)

    configwriter.add_series_entry(path, {
        "tvdb_id": 5, "sources": [{"type": "iview", "show": "x"}]})

    cfg = config_mod.Config.load(path)
    assert [s.tvdb_id for s in cfg.series] == [5]
    assert "# mine" in path.read_text(encoding="utf-8")


@needs_pyyaml
def test_a_write_into_an_empty_file_makes_it_a_config_and_not_a_refusal(tmp_path, real_yaml):
    """An empty config.yml can't be loaded, but a writer that reaches one (the
    Settings page saves a value into it) leaves keys behind, and the file is a
    config from then on rather than an error."""
    path = _file(tmp_path, "")

    configwriter.add_series_entry(path, {
        "tvdb_id": 5, "sources": [{"type": "iview", "show": "x"}]})

    assert [s.tvdb_id for s in config_mod.Config.load(path).series] == [5]


# ── mid-run: a refusal is not fatal after the first load ─────────────────────


@needs_pyyaml
@pytest.mark.parametrize("text", ["", "# gone\n", "{}\n"], ids=["empty", "comments", "no-keys"])
def test_a_config_that_becomes_empty_mid_run_keeps_the_last_good_one(
        tmp_path, real_yaml, monkeypatch, caplog, text):
    """The scenario this refusal exists for: the loop is running on a good
    config and the file is truncated under it. First load exits; every load
    after keeps what worked, and says which file and what was wrong."""
    path = _file(tmp_path, _GOOD)
    good = config_mod.Config.load(path)
    sonarr = object()
    path.write_bytes(text.encode("utf-8"))
    monkeypatch.setattr(cli, "Sonarr", lambda *a: pytest.fail("rebuilt Sonarr from a bad config"))

    with caplog.at_level(logging.ERROR):
        cfg, kept = cli._reload(types.SimpleNamespace(config=path, limit=None), good, sonarr)

    assert cfg is good
    assert kept is sonarr
    assert "config.yml could not be re-read" in caplog.text
    assert "carrying on with the last good one" in caplog.text
    assert "config.yml is empty" in caplog.text or "none of the settings" in caplog.text


@needs_pyyaml
def test_the_loop_picks_the_file_up_again_once_it_is_restored(tmp_path, real_yaml, monkeypatch):
    path = _file(tmp_path, _GOOD)
    good = config_mod.Config.load(path)
    path.write_bytes(b"")
    args = types.SimpleNamespace(config=path, limit=None)
    kept, _ = cli._reload(args, good, object())
    assert kept is good

    path.write_text(_GOOD + "max_per_run: 9\n", encoding="utf-8")
    cfg, _ = cli._reload(args, good, object())

    assert cfg is not good
    assert cfg.max_per_run == 9


@needs_pyyaml
@pytest.mark.parametrize("text, said", [
    ("", "config.yml is empty"),
    ("# only this\n", "config.yml is empty"),
    ("{}\n", "config.yml has none of the settings it reads"),
], ids=["empty", "comments", "no-keys"])
def test_the_web_ui_shows_the_refusal_and_does_not_fall_over(
        tmp_path, real_yaml, monkeypatch, text, said):
    """A page that renders only when the config is fine is no use for fixing
    the config (see web._read_config): the refusal is a page that says what is
    wrong, on every route, /progress.json's poll included."""
    import html

    monkeypatch.setattr(web_module, "Config", config_mod.Config)
    path = _file(tmp_path, text)
    client = web_module.create_app(str(path)).test_client()

    for url in ("/", "/manage", "/progress.json"):
        resp = client.get(url)
        body = html.unescape(" ".join(resp.get_data(as_text=True).split()))

        assert said in body, url
        assert "Traceback" not in body, url


# ── the list of keys can't drift from what load reads ────────────────────────


def test_every_key_load_reads_is_one_that_counts_as_a_setting():
    """TOP_LEVEL_KEYS is written out beside the class rather than derived, so
    this is what stops it drifting: a key read in Config.load and missing from
    the set would make a config holding only that key refused as empty, and one
    in the set that nothing reads would let a file of nothing but it through."""
    source = inspect.getsource(config_mod.Config.load)
    read = set(re.findall(r'(?<![\w.])raw\.get\("(\w+)"', source))

    assert read == set(config_mod.TOP_LEVEL_KEYS)
