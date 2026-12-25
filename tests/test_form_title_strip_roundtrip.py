"""An unchanged Save on the edit form writes nothing, whatever the entry holds.

config.example.yml is the one config every operator starts from, so every series
in it goes round the form and back. The title_strip cases are the ones that
broke: it is text matched against titles verbatim, so a stored " | Planet
America" has to come back with its space.
"""
import os
import shutil

import pytest
from ruamel.yaml import YAML

from reefarr import configwriter
from reefarr.sources.youtube import YoutubeSource
from reefarr.web import _entry_from_form, _form_from_entry, _parse_source

EXAMPLE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "config.example.yml")

with open(EXAMPLE, encoding="utf-8") as _f:
    EXAMPLE_TVDB_IDS = [s["tvdb_id"] for s in YAML(typ="safe").load(_f)["series"]]


def _youtube(strip):
    return _parse_source({"s1_type": "youtube", "s1_value": "https://www.youtube.com/@x",
                          "s1_title_strip": strip}, "s1")


@pytest.mark.parametrize("tvdb_id", EXAMPLE_TVDB_IDS)
def test_every_example_series_round_trips_the_form_equal(tmp_path, tvdb_id):
    path = tmp_path / "config.yml"
    shutil.copy(EXAMPLE, path)
    stored = configwriter.get_series_entry(path, tvdb_id)
    assert _entry_from_form(tvdb_id, _form_from_entry(stored)) == stored


@pytest.mark.parametrize("tvdb_id", EXAMPLE_TVDB_IDS)
def test_unchanged_save_of_every_example_series_writes_nothing(tmp_path, tvdb_id):
    path = tmp_path / "config.yml"
    shutil.copy(EXAMPLE, path)
    os.utime(path, ns=(1_000_000_000, 1_000_000_000))
    before = path.read_bytes()
    stored = configwriter.get_series_entry(path, tvdb_id)
    configwriter.update_series_entry(path, tvdb_id, _entry_from_form(tvdb_id, _form_from_entry(stored)))
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == 1_000_000_000


def test_padded_title_strip_is_kept_as_typed():
    assert _youtube(" | Planet America")["title_strip"] == " | Planet America"
    assert _youtube(" HD ")["title_strip"] == " HD "


def test_internal_spaces_are_kept():
    assert _youtube("(full  episode)")["title_strip"] == "(full  episode)"


def test_blank_title_strip_is_no_title_strip():
    assert "title_strip" not in _youtube("   ")
    assert "title_strip" not in _youtube("")
    assert "title_strip" not in _parse_source(
        {"s1_type": "youtube", "s1_value": "https://www.youtube.com/@x"}, "s1")


def test_a_line_break_the_field_could_not_have_typed_is_dropped():
    assert _youtube(" HD\r\n")["title_strip"] == " HD"
    assert "title_strip" not in _youtube("  \r\n")


def test_a_padded_strip_still_matches_the_way_it_was_stored():
    # " HD" keeps the S of "SHD Zoo Vets"; "HD" would eat into it
    kept = YoutubeSource("https://www.youtube.com/@x", **{"title_strip": _youtube(" HD")["title_strip"]})
    assert kept._clean("SHD Zoo Vets") == "SHD Zoo Vets"
    assert kept._clean("Zoo Vets HD") == "Zoo Vets"
