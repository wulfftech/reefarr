"""placeholder_titles: more episode titles that name nothing, off by default.

TVDB leaves some episodes "Unknown", which the matcher read as a real title: the date
pass's title veto then refused a video dated the very day (Planet America S2021E03,
aAvGWZYRUps, scored 0.07 against "Unknown"). config.yml's placeholder_titles adds such
titles to the ones always known. Empty by default, because it
changes what matches: on 2026-11-03 "Unknown" was 3 missing episodes in tracked series.
"""

from __future__ import annotations

import types

import pytest

from reefarr import matcher, naming
from reefarr.config import Config, _titles
from reefarr.runner import Runner

from helpers import candidate, episode


def _planet_america():
    ep = episode(season=2021, number=3, title="Unknown", air="2021-02-05", ident=1)
    video = candidate(source="youtube", ident="aAvGWZYRUps",
                      title="Biden pushes for COVID relief deal while Republicans", air="2021-02-05")
    return ep, video


def test_unknown_vetoes_the_date_match_by_default():
    ep, video = _planet_america()
    assert matcher.date_match(ep, [video]) is None


def test_listed_as_a_placeholder_it_no_longer_vetoes():
    ep, video = _planet_america()
    naming.use_placeholders(["Unknown"])
    assert matcher.date_match(ep, [video]) == (video, "air-date")


def test_a_placeholder_is_matched_case_and_space_insensitively():
    naming.use_placeholders(["  unknown "])
    assert naming.is_placeholder_title("UNKNOWN")
    assert not naming.is_placeholder_title("Unknown Pleasures")


def test_a_runner_takes_its_configs_list_and_drops_the_last_ones():
    naming.use_placeholders(["Unknown"])
    cfg = types.SimpleNamespace(placeholder_titles=[])
    try:
        Runner(cfg, None)
    except Exception:  # noqa: BLE001 — the rest of a Runner needs more than this; the list is taken first
        pass
    assert not naming.is_placeholder_title("Unknown")


@pytest.mark.parametrize("value, taken", [(None, []), ("Unknown", ["Unknown"]),
                                          (["Unknown", " TBC "], ["Unknown", "TBC"])])
def test_config_takes_a_list_or_one_title(value, taken):
    assert _titles(value, "placeholder_titles") == taken


@pytest.mark.parametrize("value", [5, [""], ["ok", 3], {"a": 1}])
def test_config_refuses_anything_else_by_name(value):
    with pytest.raises(SystemExit, match="placeholder_titles has to be a list of episode titles"):
        _titles(value, "placeholder_titles")


def test_the_default_is_empty():
    assert Config.__dataclass_fields__["placeholder_titles"].default_factory() == []
