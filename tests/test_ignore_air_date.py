"""Wanting an episode whatever its air date says. Per series, off.

An episode is wanted once Sonarr has an air date for it that has passed
(sonarr._in_scope): an undated one may not have aired, and a future one hasn't.
TVDB has no dates at all for some series. Destination Moon (CuriosityStream,
which gives none either) has five episodes and not one date, so with that rule
nothing of it was ever wanted, and a run said "nothing missing" of a series that
was missing everything.

`ignore_air_date: true` lets an undated episode be wanted, for a running series
as much as an ended one. A future-dated episode only of a series Sonarr has as
ended: one still running has episodes dated ahead, wanted on their day. What's
here: the default, that the value and the series' status reach wanted() and the
page's counts, and the form's round trip.
"""

from __future__ import annotations

import datetime as dt

from helpers import episode

from reefarr import web as web_module
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Runner
from reefarr.sonarr import Sonarr, has_ended

SOURCE = {"type": "curiositystream", "series": "3319"}

FUTURE = (dt.date.today() + dt.timedelta(days=30)).isoformat()
EPISODES = [
    episode(season=1, number=1, title="A Matter Of Gravity", air=None),
    episode(season=1, number=2, title="Water - The Big Question", air=None),
    episode(season=1, number=3, title="Aired", air="2020-01-01"),
    episode(season=1, number=4, title="Not yet", air=FUTURE),
    episode(season=1, number=5, title="Has its file", air=None, has_file=True),
    episode(season=1, number=6, title="Unmonitored", air=None, monitored=False),
    episode(season=0, number=1, title="A special", air=None),
]


def _sonarr(monkeypatch):
    sonarr = Sonarr("http://sonarr.invalid", "key")
    monkeypatch.setattr(sonarr, "episodes", lambda series_id: list(EPISODES))
    return sonarr


def _load(tmp_path, monkeypatch, series):
    import reefarr.config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: {"series": series})
    path = tmp_path / "config.yml"
    path.write_text("ignored, safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


# ── the default ────────────────────────────────────────────────────────────


def test_a_series_that_says_nothing_wants_only_aired_episodes(monkeypatch):
    assert SeriesSpec(tvdb_id=1, sources=[]).ignore_air_date is False
    wanted = _sonarr(monkeypatch).wanted(1)

    assert [e.title for e in wanted] == ["Aired"]


def test_every_entry_already_in_a_config_file_is_off(tmp_path, monkeypatch):
    cfg = _load(tmp_path, monkeypatch, [
        {"tvdb_id": 342450, "sources": [SOURCE]},
        {"tvdb_id": 1, "sources": [SOURCE], "check_air_date": True},
    ])

    assert [spec.ignore_air_date for spec in cfg.series] == [False, False]


def test_a_series_can_ask_for_it(tmp_path, monkeypatch):
    cfg = _load(tmp_path, monkeypatch,
                [{"tvdb_id": 342450, "sources": [SOURCE], "ignore_air_date": True},
                 {"tvdb_id": 1, "sources": [SOURCE]}])

    assert {s.tvdb_id: s.ignore_air_date for s in cfg.series} == {342450: True, 1: False}


# ── what it changes ────────────────────────────────────────────────────────


def test_on_a_running_series_it_wants_undated_episodes_but_not_future_ones(monkeypatch):
    """Monitored, fileless and not a special still hold: those are Sonarr's
    say, not the date's."""
    wanted = _sonarr(monkeypatch).wanted(1, ignore_air_date=True)

    assert [e.title for e in wanted] == ["A Matter Of Gravity", "Water - The Big Question", "Aired"]


def test_on_an_ended_series_it_wants_future_episodes_too(monkeypatch):
    wanted = _sonarr(monkeypatch).wanted(1, ignore_air_date=True, ended=True)

    assert [e.title for e in wanted] == [
        "A Matter Of Gravity", "Water - The Big Question", "Aired", "Not yet"]


def test_ended_alone_changes_nothing(monkeypatch):
    """An ended series without the setting is wanted as every series is."""
    assert [e.title for e in _sonarr(monkeypatch).wanted(1, ended=True)] == ["Aired"]


def test_only_sonarrs_ended_counts_as_ended():
    assert has_ended({"status": "ended"}) is True
    for status in ("continuing", "upcoming", "deleted", "", None):
        assert has_ended({"status": status}) is False
    assert has_ended({}) is False and has_ended(None) is False


def test_the_counts_on_the_page_agree_with_what_is_wanted(monkeypatch):
    """progress() is wanted()'s denominator, so the row stops reading "nothing
    missing" of a series that is missing everything."""
    sonarr = _sonarr(monkeypatch)

    assert sonarr.progress(1) == {"present": 0, "missing": 1, "total": 1}
    assert sonarr.progress(1, None, None, True) == {"present": 1, "missing": 3, "total": 5}
    assert sonarr.progress(1, None, None, True, True) == {"present": 1, "missing": 4, "total": 6}
    assert sonarr.progress_many([(1, None, None, True, False)]) == {
        1: {"present": 1, "missing": 3, "total": 5}}
    assert sonarr.progress_many([(1, None, None, True, True)]) == {
        1: {"present": 1, "missing": 4, "total": 6}}
    # the three-part job every other caller sends still means off
    assert sonarr.progress_many([(1, None, None)]) == {1: {"present": 0, "missing": 1, "total": 1}}


class _FakeSonarr:
    def __init__(self, status):
        self.calls = []
        self.status = status

    def series_by_tvdb(self, tvdb_id):
        return {"id": 7, "tvdbId": tvdb_id, "title": "Destination Moon", "monitored": True,
                "status": self.status}

    def wanted(self, series_id, seasons=None, seasons_from=None, ignore_air_date=False, ended=False):
        self.calls.append((ignore_air_date, ended))
        return []


def test_the_setting_and_the_status_reach_wanted_from_the_runner(tmp_path):
    for flag, status in ((True, "ended"), (True, "continuing"), (False, "ended")):
        spec = SeriesSpec(tvdb_id=342450, sources=[SourceSpec(type="curiositystream",
                                                              options={"series": "3319"})],
                          ignore_air_date=flag)
        cfg = Config(sonarr_url="http://sonarr.invalid", sonarr_api_key="key",
                     staging_dir=tmp_path / "staging", sonarr_staging_dir="/downloads/reefarr",
                     series=[spec], probe_cache=tmp_path / "p.json",
                     catalogue_cache=tmp_path / "c.json", status_cache=tmp_path / "s.json")
        sonarr = _FakeSonarr(status)

        Runner(cfg, sonarr).run()

        assert sonarr.calls == [(flag, status == "ended")]


# ── the form ───────────────────────────────────────────────────────────────


def test_the_form_writes_it_only_when_asked():
    base = {"s1_type": "curiositystream", "s1_value": "3319"}

    assert "ignore_air_date" not in web_module._entry_from_form(1, base)
    assert web_module._entry_from_form(1, {**base, "ignore_air_date": "1"})["ignore_air_date"] is True


def test_it_survives_a_round_trip_through_the_edit_form():
    entry = {"tvdb_id": 342450, "ignore_air_date": True,
             "sources": [{"type": "curiositystream", "series": "3319"}]}

    form = web_module._form_from_entry(entry)
    assert form["ignore_air_date"] == "1"
    assert web_module._entry_from_form(342450, form)["ignore_air_date"] is True

    form = web_module._form_from_entry({**entry, "ignore_air_date": False})
    assert "ignore_air_date" not in web_module._entry_from_form(342450, form)

