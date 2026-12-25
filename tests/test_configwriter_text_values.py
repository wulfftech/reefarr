"""A free-text value the form sets is written so that PyYAML reads it as text.

ruamel writes YAML 1.2 and Config.load reads YAML 1.1. Between them they disagree about
`yes`, `no`, `on`, `off` (bools in 1.1, words in 1.2) and about sexagesimal strings,
`1:30` being 90 to PyYAML, so a title_strip of `yes` written bare would come back
from PyYAML as True, and Config.load would refuse the whole file for it. The writers
quote a string only when it would otherwise be read as something else, so an
ordinary value is written as ruamel writes it.

PyYAML is the real one in this file (see _PYYAML): conftest stubs it for the suite, and
a stub that answers {} would agree with anything.
"""

from __future__ import annotations

import pytest

from reefarr import config as config_mod
from reefarr import configwriter, sources
from reefarr.config import Config
from reefarr.configwriter import (add_series_entry, add_source_to_series, update_provider,
                                     update_series_entry)
from reefarr.sources import youtube

# names, never test functions, or they would be collected twice
from test_configwriter import _PYYAML
from test_web import _FakeCheck, _FakeSonarr, web_client  # noqa: F401

pytestmark = pytest.mark.skipif(_PYYAML is None, reason="needs the real PyYAML installed")

# What PyYAML reads as a bool or an int and ruamel writes bare: the whole set, found
# by trying every plain scalar shape both loaders have a rule for. Casings that
# YAML 1.1 spells (yes/Yes/YES, and the same for no, on, off) and the ones it doesn't
# (yEs, oN), which are text to both.
_TRAPS = ["yes", "Yes", "YES", "no", "No", "NO", "on", "On", "ON", "off", "Off", "OFF",
          "1:30", "5:00", "1:2", "190:20:30", "12:30:45", "1:30.5"]

# What is text to both, written bare or already quoted by ruamel: none of it changes.
_ORDINARY = {
    "foo": "foo",
    "Season 1": "Season 1",
    "@channel": "'@channel'",
    "y": "y",
    "N": "N",
    "yEs": "yEs",
    "oFF": "oFF",
    "1,5": "1,5",
    "5001": "'5001'",       # a CuriosityStream collection id, quoted by ruamel already
    "2024": "'2024'",
    "1.5": "'1.5'",
    "true": "'true'",
    "null": "'null'",
    "~": "'~'",
    "0x1F": "'0x1F'",
    "1_000": "'1_000'",
    "010": "'010'",
    "a: b": "'a: b'",
    "https://www.youtube.com/@x": "https://www.youtube.com/@x",
}

_BASE = (
    "# the operator's notes\n"
    "sonarr:\n  url: http://sonarr.invalid\n"
    "series:\n"
    "  - tvdb_id: 1\n"
    "    sources:\n"
    "      - type: iview\n"
    "        show: a\n"
    "  - tvdb_id: 2\n"
    "    sources:\n"
    "      - type: youtube\n"
    "        url: https://www.youtube.com/@x\n"
)


@pytest.fixture(autouse=True)
def _real_pyyaml(monkeypatch):
    """What both the write guard and Config.load read with."""
    monkeypatch.setattr(configwriter, "yaml", _PYYAML)
    monkeypatch.setattr(config_mod, "yaml", _PYYAML)


def _file(tmp_path):
    path = tmp_path / "config.yml"
    path.write_bytes(_BASE.encode("utf-8"))
    return path


def _read(path) -> dict:
    return _PYYAML.safe_load(path.read_text(encoding="utf-8"))


def _source(value: str, key: str = "title_strip") -> dict:
    return {"type": "youtube", "url": "https://www.youtube.com/@x", key: value}


def _the_source_of(path, sid: int = 2) -> dict:
    series = {s["tvdb_id"]: s for s in _read(path)["series"]}
    return series[sid]["sources"][-1]


# ── the trap set, through every writer ──────────────────────────────────────


@pytest.mark.parametrize("value", _TRAPS)
def test_a_series_edit_writes_every_free_text_value_as_text(tmp_path, value):
    path = _file(tmp_path)

    update_series_entry(path, 2, {
        "tvdb_id": 2, "note": value,
        "sources": [{"type": "youtube", "url": value, "label": value, "title_strip": value}]})

    series = {s["tvdb_id"]: s for s in _read(path)["series"]}[2]
    assert series["note"] == value and type(series["note"]) is str
    source = series["sources"][0]
    for key in ("url", "label", "title_strip"):
        assert source[key] == value and type(source[key]) is str, key


@pytest.mark.parametrize("value", _TRAPS)
def test_the_quoted_value_reads_back_the_same_through_ruamel_too(tmp_path, value):
    path = _file(tmp_path)

    update_series_entry(path, 2, {"tvdb_id": 2, "sources": [_source(value)]})

    node = configwriter._new_yaml().load(path.read_text(encoding="utf-8"))
    assert node["series"][1]["sources"][0]["title_strip"] == value


@pytest.mark.parametrize("value", _TRAPS)
def test_a_series_add_writes_every_free_text_value_as_text(tmp_path, value):
    path = _file(tmp_path)

    add_series_entry(path, {"tvdb_id": 3, "note": value,
                            "sources": [{"type": "iview", "show": value, "label": value}]})

    series = {s["tvdb_id"]: s for s in _read(path)["series"]}[3]
    assert series["note"] == value and type(series["note"]) is str
    assert series["sources"][0]["show"] == value and type(series["sources"][0]["show"]) is str
    assert series["sources"][0]["label"] == value and type(series["sources"][0]["label"]) is str


@pytest.mark.parametrize("value", _TRAPS)
def test_a_source_added_to_a_series_is_written_as_text(tmp_path, value):
    path = _file(tmp_path)

    add_source_to_series(path, 2, {"type": "youtube", "url": value, "label": value})

    added = _the_source_of(path)
    assert added["url"] == value and type(added["url"]) is str
    assert added["label"] == value and type(added["label"]) is str


def test_a_value_inside_the_ytdl_block_is_written_as_text_too(tmp_path):
    path = _file(tmp_path)

    update_series_entry(path, 2, {"tvdb_id": 2, "sources": [
        {"type": "youtube", "url": "https://www.youtube.com/@x", "yt_dlp": {"format": "yes"}}]})

    block = _the_source_of(path)["yt_dlp"]
    assert block == {"format": "yes"}


def test_the_number_a_form_field_holds_stays_a_number(tmp_path):
    """Only strings are quoted: catalogue_limit and season are ints in the entry."""
    path = _file(tmp_path)

    update_series_entry(path, 2, {"tvdb_id": 2, "seasons": [2024], "sources": [
        {"type": "youtube", "url": "https://www.youtube.com/@x", "catalogue_limit": 50,
         "season": 3}]})

    text = path.read_text(encoding="utf-8")
    assert "catalogue_limit: 50\n" in text and "season: 3\n" in text
    assert _read(path)["series"][1]["seasons"] == [2024]


# ── an ordinary value is written as ruamel writes it ────────────────────────


@pytest.mark.parametrize("value, written", list(_ORDINARY.items()), ids=list(_ORDINARY))
def test_an_ordinary_value_is_written_exactly_as_ruamel_writes_it(tmp_path, value, written):
    path = _file(tmp_path)

    update_series_entry(path, 2, {"tvdb_id": 2, "note": value, "sources": [_source(value)]})

    text = path.read_text(encoding="utf-8")
    assert f"    note: {written}\n" in text
    assert f"        title_strip: {written}\n" in text
    series = {s["tvdb_id"]: s for s in _read(path)["series"]}[2]
    assert series["note"] == value


def test_a_save_of_ordinary_values_changes_nothing_else_in_the_file(tmp_path):
    path = _file(tmp_path)

    update_series_entry(path, 2, {"tvdb_id": 2, "note": "keep an eye", "sources": [
        {"type": "youtube", "url": "https://www.youtube.com/@x", "title_strip": "Foo -"}]})

    assert path.read_bytes().decode("utf-8") == _BASE.replace(
        "    sources:\n      - type: youtube\n",
        "    note: keep an eye\n    sources:\n      - type: youtube\n").replace(
        "        url: https://www.youtube.com/@x\n",
        "        url: https://www.youtube.com/@x\n        title_strip: Foo -\n")


def test_only_the_trap_is_quoted_and_the_line_says_so(tmp_path):
    path = _file(tmp_path)

    update_series_entry(path, 2, {"tvdb_id": 2, "note": "yes", "sources": [
        {"type": "youtube", "url": "https://www.youtube.com/@x", "title_strip": "Foo -"}]})

    text = path.read_text(encoding="utf-8")
    assert '    note: "yes"\n' in text
    assert "        title_strip: Foo -\n" in text


# ── the write guard ─────────────────────────────────────────────────────────


def test_a_value_the_writer_did_not_quote_is_refused_by_the_field_and_not_written(
        tmp_path, monkeypatch):
    """The quoting is decided from what PyYAML makes of the value. If that ever
    misses a shape, the write is refused, naming where, rather than written."""
    monkeypatch.setattr(configwriter, "_as_text", lambda node: node)
    path = _file(tmp_path)
    before = path.read_bytes()

    with pytest.raises(ValueError) as refusal:
        update_series_entry(path, 2, {"tvdb_id": 2, "sources": [_source("yes")]})

    said = str(refusal.value)
    assert "source 1" in said and "title_strip" in said
    assert "yes" not in said.replace("yes or no", "")
    assert path.read_bytes() == before


def test_a_refused_note_is_named_as_the_note(tmp_path, monkeypatch):
    monkeypatch.setattr(configwriter, "_as_text", lambda node: node)
    path = _file(tmp_path)

    with pytest.raises(ValueError, match="the note would be read as a number"):
        update_series_entry(path, 2, {"tvdb_id": 2, "note": "1:30", "sources": [_source("x")]})


@pytest.mark.parametrize("write", [
    lambda p: add_series_entry(p, {"tvdb_id": 3, "sources": [{"type": "iview", "show": "on"}]}),
    lambda p: add_source_to_series(p, 2, {"type": "youtube", "url": "on"}),
], ids=["add-series", "add-source"])
def test_the_other_two_writers_refuse_the_same_way(tmp_path, monkeypatch, write):
    monkeypatch.setattr(configwriter, "_as_text", lambda node: node)
    path = _file(tmp_path)
    before = path.read_bytes()

    with pytest.raises(ValueError, match="a yes or no"):
        write(path)

    assert path.read_bytes() == before


# ── the form, then the loader ───────────────────────────────────────────────


@pytest.mark.parametrize("value", ["yes", "on", "1:30"])
def test_a_title_strip_of_yes_from_the_form_loads_and_lists(web_client, monkeypatch, value):
    """The whole path: the POST is accepted, Config.load reads the file, and the
    source the loop builds from it lists a video without raising."""
    client, config_path, _ = web_client
    monkeypatch.setenv("SONARR_API_KEY", "key")
    config_path.write_bytes(_BASE.encode("utf-8"))
    _FakeSonarr.series = [{"tvdbId": t, "title": f"Show {t}", "monitored": True} for t in (1, 2)]

    resp = client.post("/series/2/edit", data={
        "source_count": "1", "s1_type": "youtube", "s1_value": "https://www.youtube.com/@x",
        "s1_title_strip": value, "confirm": "1"})

    assert resp.status_code == 302
    cfg = Config.load(config_path)
    spec = {s.tvdb_id: s for s in cfg.series}[2].sources[0]
    assert spec.options["title_strip"] == value
    monkeypatch.setattr(youtube, "flat_entries", lambda *a, **k: [{"id": "abc", "title": "Show - Foo"}])
    found = sources.build(spec.type, spec.options).enumerate(5)
    assert [c.id for c in found] == ["abc"]


def test_a_source_address_of_yes_from_the_form_loads_too(web_client, monkeypatch):
    client, config_path, _ = web_client
    monkeypatch.setenv("SONARR_API_KEY", "key")
    config_path.write_bytes(_BASE.encode("utf-8"))
    _FakeSonarr.series = [{"tvdbId": 2, "title": "Show 2", "monitored": True}]

    resp = client.post("/series/2/edit", data={
        "source_count": "1", "s1_type": "iview", "s1_value": "yes", "confirm": "1"})

    assert resp.status_code == 302
    spec = {s.tvdb_id: s for s in Config.load(config_path).series}[2].sources[0]
    assert spec.options["show"] == "yes"


# ── the Settings form's provider block ──────────────────────────────────────

_WITH_BLOCK = _BASE + (
    "providers:\n"
    "  youtube:\n"
    "    # how many a run may fetch\n"
    "    max_per_run: 3\n"
)


@pytest.mark.parametrize("value", _TRAPS)
def test_a_provider_block_is_written_as_text_whether_it_is_new_or_edited(tmp_path, value):
    settings = {"max_per_run": 3, "yt_dlp": {"format": value, "player_client": value}}

    fresh = _file(tmp_path)
    update_provider(fresh, "youtube", settings)
    edited = tmp_path / "edited.yml"
    edited.write_bytes(_WITH_BLOCK.encode("utf-8"))
    update_provider(edited, "youtube", settings)

    for path in (fresh, edited):
        block = _read(path)["providers"]["youtube"]
        assert block["max_per_run"] == 3
        for key in ("format", "player_client"):
            assert block["yt_dlp"][key] == value and type(block["yt_dlp"][key]) is str, key
    assert "    # how many a run may fetch\n" in edited.read_text(encoding="utf-8")


def test_an_ordinary_provider_setting_is_written_as_it_always_was(tmp_path):
    path = _file(tmp_path)

    update_provider(path, "youtube", {"yt_dlp": {"format": "bestvideo+bestaudio",
                                                 "player_client": "android"}})

    text = path.read_text(encoding="utf-8")
    assert "      format: bestvideo+bestaudio\n      player_client: android\n" in text
    assert '"' not in text


def test_a_provider_value_the_writer_did_not_quote_is_refused_by_the_field(tmp_path, monkeypatch):
    monkeypatch.setattr(configwriter, "_as_text", lambda node: node)
    path = _file(tmp_path)
    before = path.read_bytes()

    with pytest.raises(ValueError, match="yt_dlp player_client would be read as a yes or no"):
        update_provider(path, "youtube", {"yt_dlp": {"format": "best", "player_client": "on"}})

    assert path.read_bytes() == before


# a player client is a lowercase word, so 1:30 can only be a format
@pytest.mark.parametrize("fmt, player", [("yes", "on"), ("off", "no"), ("1:30", "android")])
def test_a_provider_format_of_yes_from_the_settings_form_still_loads(web_client, monkeypatch,
                                                                     fmt, player):
    """The Settings form, then Config.load: a file Config.load refuses is one the
    operator has no page left to fix it from."""
    client, config_path, _ = web_client
    monkeypatch.setenv("SONARR_API_KEY", "key")
    config_path.write_bytes(_BASE.encode("utf-8"))

    resp = client.post("/settings", data={"provider": "youtube", "format": fmt,
                                          "player_client": player})

    assert resp.status_code == 302
    spec = Config.load(config_path).providers["youtube"]
    assert spec.ytdl == {"format": fmt, "player_client": player}


# ── the wording and the walk ────────────────────────────────────────────────


@pytest.mark.parametrize("value, kind", [("yes", "a yes or no"), ("1:30", "a number"),
                                         ("1:30.5", "a number")])
def test_the_refusal_says_what_kind_of_value_it_would_have_been(tmp_path, monkeypatch, value, kind):
    monkeypatch.setattr(configwriter, "_as_text", lambda node: node)
    path = _file(tmp_path)

    with pytest.raises(ValueError, match=f"the note would be read as {kind} and not as text"):
        update_series_entry(path, 2, {"tvdb_id": 2, "note": value, "sources": [_source("x")]})


def test_a_value_that_reads_back_as_neither_a_number_nor_a_bool_is_named_as_such():
    with pytest.raises(ValueError, match="the note would be read as something that isn't text"):
        configwriter._compare("x", None, ("note",))


def test_the_comparison_stops_at_the_shorter_of_two_lists():
    configwriter._compare(["a", "b"], ["a"], ("seasons",))


def test_a_key_is_never_quoted_only_a_value():
    (key,) = configwriter._as_text({"yes": "no"})
    assert type(key) is str


def test_a_string_pyyaml_cannot_read_at_all_is_left_to_ruamel(monkeypatch):
    class Refuses:
        @staticmethod
        def safe_load(text):
            raise ValueError("no")

    monkeypatch.setattr(configwriter, "yaml", Refuses)

    assert type(configwriter._as_text("foo")) is str
