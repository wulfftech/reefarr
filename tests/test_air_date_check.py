"""Whether a candidate's date has to agree with Sonarr's. Per series, off.

On iview the date is usually not a claim about the broadcast: a catch-up service
stamps a video with when it went up, and a season goes up in one drop. All seven
episodes of Dr Karl's How Things Work S01 carry 2025-01-07 against TVDB's weekly
dates, so the disagreement grows by seven days an episode and reached six weeks
by E08 — nine correct matches refused every hour, and no window wide enough to
pass them is narrow enough to check anything.

The matcher's own unit tests are in test_matcher.py and the end-to-end pairing
through _fulfil is in test_duration_floor.py, next to the fixtures it needs.
What's here is the setting: that it defaults off for every entry already in a
config.yml as well as every new one, and that the value actually reaches the
check rather than stopping at the dataclass.
"""

from __future__ import annotations

import pytest
from helpers import candidate, episode

from reefarr import matcher
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Plan
from test_probecache import make_runner

SOURCE = {"type": "iview", "show": "dr-karls-how-things-work"}


def _load(tmp_path, monkeypatch, series):
    import reefarr.config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: {"series": series})
    path = tmp_path / "config.yml"
    path.write_text("ignored, safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


# ── the default, which is the whole point ──────────────────────────────────


def test_a_series_that_says_nothing_is_not_checking_dates():
    assert SeriesSpec(tvdb_id=1, sources=[]).check_air_date is False


def test_every_entry_already_in_a_config_file_is_off(tmp_path, monkeypatch):
    """The requirement in the words it was asked in: off for all shows tracked
    now. None of them mention the key, so absent has to mean off — a default
    that only applied to new entries would need a migration nobody would run."""
    cfg = _load(tmp_path, monkeypatch, [
        {"tvdb_id": 457854, "sources": [SOURCE]},
        {"tvdb_id": 459312, "sources": [SOURCE], "min_duration": 600},
        {"tvdb_id": 443317, "sources": [SOURCE], "seasons_from": 2019, "note": "x"},
    ])

    assert [spec.check_air_date for spec in cfg.series] == [False, False, False]


def test_a_series_can_ask_for_it(tmp_path, monkeypatch):
    cfg = _load(tmp_path, monkeypatch,
                [{"tvdb_id": 1, "sources": [SOURCE], "check_air_date": True}])

    assert cfg.series[0].check_air_date is True


def test_saying_false_out_loud_is_allowed_and_means_the_same(tmp_path, monkeypatch):
    cfg = _load(tmp_path, monkeypatch,
                [{"tvdb_id": 1, "sources": [SOURCE], "check_air_date": False}])

    assert cfg.series[0].check_air_date is False


def test_the_two_are_independent_within_one_file(tmp_path, monkeypatch):
    """The setting describes one show's publishing habits, so a library holds
    both kinds — an iview drop and a channel posting weekly."""
    cfg = _load(tmp_path, monkeypatch, [
        {"tvdb_id": 457854, "sources": [SOURCE]},
        {"tvdb_id": 443317, "sources": [{"type": "youtube", "url": "https://x.invalid"}],
         "check_air_date": True},
    ])

    assert {spec.tvdb_id: spec.check_air_date for spec in cfg.series} == {
        457854: False, 443317: True}


# ── and that it reaches the check ──────────────────────────────────────────


@pytest.mark.parametrize("asked", [True, False])
def test_the_series_setting_is_what_confirm_is_told(tmp_path, monkeypatch, asked):
    """Between the dataclass and the comparison there is a call to hand it over,
    and a setting that stops at the dataclass reads exactly like a working one
    in every test that doesn't look here."""
    runner = make_runner(tmp_path)
    seen = {}

    def spy(ep, cand, drift=None, check_air_date=True):
        seen["check_air_date"] = check_air_date
        return None

    monkeypatch.setattr(matcher, "confirm", spy)

    ep = episode(title="Cheese", air="2025-02-11")
    cand = candidate(source="iview", ident="v1", duration=900, resolved=True,
                     title="Cheese", air="2025-01-07")
    spec = SeriesSpec(tvdb_id=457854, sources=[SourceSpec(type="iview", options={"show": "x"})],
                      check_air_date=asked)

    runner._fulfil(spec, "Dr Karl's How Things Work", ep,
                   Plan(assignments={ep.id: (cand, "title-exact")}, listed=40,
                        duration_floor=207))

    assert seen["check_air_date"] is asked
