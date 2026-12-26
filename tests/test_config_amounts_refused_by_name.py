"""Every amount in config.yml is refused by name when it isn't one, never echoed.

The queue's and the fallback's numbers already went through config.number and
config.BOUNDS. These are the rest: the top-level amounts, manage:'s and a
provider's max_per_run, which went through a bare int() or float(), and a series
entry's tvdb_id, seasons_from and min_duration. int() and float() raise
ValueError on a word with the word in the message (and the loop's reload logs
it), take .nan, which compares false with everything (a fuzzy_threshold of NaN
matches nothing, with no word said), and make a 5.9 into 5.
"""

from __future__ import annotations

import pytest

import reefarr.config as config_mod
import reefarr.web as web_module

SOURCE = {"type": "iview", "show": "planet-america"}


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


# (where it is in the file, how to write a value there, how to read it back, a value it takes)
AMOUNTS = {
    "max_per_run": (lambda v: {"max_per_run": v}, lambda c: c.max_per_run, 3),
    "catalogue_limit": (lambda v: {"catalogue_limit": v}, lambda c: c.catalogue_limit, 500),
    "fuzzy_threshold": (lambda v: {"fuzzy_threshold": v}, lambda c: c.fuzzy_threshold, 0.9),
    "max_runtime_ratio": (lambda v: {"max_runtime_ratio": v}, lambda c: c.max_runtime_ratio, 3),
    "title_match_drift_days": (lambda v: {"title_match_drift_days": v},
                               lambda c: c.title_match_drift_days, 21),
    "probe_retry_days": (lambda v: {"probe_retry_days": v}, lambda c: c.probe_retry_days, 3),
    "max_probes_per_run": (lambda v: {"max_probes_per_run": v},
                           lambda c: c.max_probes_per_run, 40),
    "catalogue_ttl_hours": (lambda v: {"catalogue_ttl_hours": v},
                            lambda c: c.catalogue_ttl_hours, 24),
    "manage.interval_days": (lambda v: {"manage": {"interval_days": v}},
                             lambda c: c.manage.interval_days, 3.5),
    "manage.resolve_budget": (lambda v: {"manage": {"resolve_budget": v}},
                              lambda c: c.manage.resolve_budget, 100),
    "manage.resolve_seconds": (lambda v: {"manage": {"resolve_seconds": v}},
                               lambda c: c.manage.resolve_seconds, 120),
    "providers.youtube.max_per_run": (lambda v: {"providers": {"youtube": {"max_per_run": v}}},
                                      lambda c: c.provider("youtube").max_per_run, 2),
}
WHOLE = {"max_per_run", "catalogue_limit", "title_match_drift_days", "probe_retry_days",
         "max_probes_per_run", "manage.resolve_budget", "providers.youtube.max_per_run"}


@pytest.mark.parametrize("name", AMOUNTS)
@pytest.mark.parametrize("bad", ["s3cret-word", float("nan"), float("inf"), True, [5], -1])
def test_an_amount_that_isnt_one_is_refused_by_name_and_not_echoed(tmp_path, monkeypatch,
                                                                    name, bad):
    """A SystemExit naming the key, which the loop keeps the last config over
    and the web UI shows as the sentence. Kills any of the amounts left on a bare
    int() or float(): a ValueError (the word), or a NaN, an inf, a 1 or a -1
    loaded as if it were a setting."""
    write, _, _ = AMOUNTS[name]
    with pytest.raises(SystemExit) as raised:
        _load(write(bad), tmp_path, monkeypatch)

    said = str(raised.value)
    assert said.startswith(f"config.yml: {name} has to be "), said
    assert "s3cret" not in said


@pytest.mark.parametrize("name", sorted(WHOLE))
def test_a_fraction_where_a_whole_number_goes_is_refused_not_cut_down(tmp_path, monkeypatch,
                                                                      name):
    """int(5.9) is 5, a different setting from the one written."""
    write, _, _ = AMOUNTS[name]
    with pytest.raises(SystemExit) as raised:
        _load(write(5.9), tmp_path, monkeypatch)

    assert f"config.yml: {name} has to be a whole number" in str(raised.value)


@pytest.mark.parametrize("name", AMOUNTS)
def test_a_good_amount_is_read_as_written(tmp_path, monkeypatch, name):
    write, read, good = AMOUNTS[name]

    assert read(_load(write(good), tmp_path, monkeypatch)) == good


def test_unset_amounts_are_the_defaults_they_always_were(tmp_path, monkeypatch):
    cfg = _load({"sonarr": {}, "providers": {"youtube": {}}}, tmp_path, monkeypatch)

    assert (cfg.max_per_run, cfg.catalogue_limit, cfg.fuzzy_threshold,
            cfg.title_match_drift_days, cfg.probe_retry_days, cfg.max_probes_per_run,
            cfg.catalogue_ttl_hours) == (5, 40, 0.82, 14, 7, 25, 0)
    assert (cfg.manage.interval_days, cfg.manage.resolve_budget,
            cfg.manage.resolve_seconds) == (7, 250, 300)
    assert cfg.provider("youtube").max_per_run is None


@pytest.mark.parametrize("raw, name", [
    ({"fuzzy_threshold": 1.5}, "fuzzy_threshold"),        # a ratio is never past 1
    ({"catalogue_limit": 0}, "catalogue_limit"),          # lists nothing, for every series
    ({"manage": {"interval_days": 0.001}}, "manage.interval_days"),  # the Settings form's floor
    ({"probe_retry_days": 10 ** 10}, "probe_retry_days"),  # past what a timedelta holds
    ({"title_match_drift_days": 3651}, "title_match_drift_days"),
])
def test_an_amount_past_where_it_means_anything_is_refused(tmp_path, monkeypatch, raw, name):
    with pytest.raises(SystemExit) as raised:
        _load(raw, tmp_path, monkeypatch)

    assert str(raised.value).startswith(f"config.yml: {name} has to be ")


@pytest.mark.parametrize("raw, read, value", [
    ({"fuzzy_threshold": 1}, lambda c: c.fuzzy_threshold, 1),
    ({"catalogue_limit": 1}, lambda c: c.catalogue_limit, 1),
    ({"manage": {"interval_days": 0.01}}, lambda c: c.manage.interval_days, 0.01),
    ({"probe_retry_days": 3650}, lambda c: c.probe_retry_days, 3650),
    ({"max_per_run": 0}, lambda c: c.max_per_run, 0),
    ({"catalogue_ttl_hours": 1.5}, lambda c: c.catalogue_ttl_hours, 1.5),
])
def test_the_edges_of_each_range_are_inside_it(tmp_path, monkeypatch, raw, read, value):
    """Kills a floor or a ceiling moved one step in. 1.5 hours is what the
    per-source catalogue_ttl_hours takes, and is no longer cut to 1."""
    assert read(_load(raw, tmp_path, monkeypatch)) == value


def test_an_amount_with_no_ceiling_past_a_floats_range_is_refused_not_raised():
    """YAML reads four hundred nines as an int, and float() of it is an
    OverflowError: the loop's traceback where the sentence should be."""
    got, reason = config_mod.number(10 ** 400, "catalogue_ttl_hours",
                                    **config_mod.BOUNDS["catalogue_ttl_hours"])

    assert got is None
    assert reason == "catalogue_ttl_hours has to be a number of 0 or more"


def test_a_number_with_no_ceiling_says_its_floor_and_no_ceiling():
    _, reason = config_mod.number(-1, "max_per_run", **config_mod.BOUNDS["max_per_run"])

    assert reason == "max_per_run has to be a whole number of 0 or more"


# ── a series entry's numbers ────────────────────────────────────────────────


def _series(**keys):
    return {"series": [{"tvdb_id": 81189, "sources": [SOURCE], **keys}]}


@pytest.mark.parametrize("bad", ["s3cret-word", float("nan"), True, 2.5, -3, [1]])
def test_a_tvdb_id_that_isnt_one_is_refused_by_the_entrys_place(tmp_path, monkeypatch, bad):
    """By its place in the list and not its id, because the id is what's wrong:
    the value is never in the sentence."""
    with pytest.raises(SystemExit) as raised:
        _load({"series": [{"tvdb_id": bad, "sources": [SOURCE]}]}, tmp_path, monkeypatch)

    said = str(raised.value)
    assert said == ("config.yml: series: entry 1: tvdb_id: has to be the series' TVDB id, "
                    "a whole number")


@pytest.mark.parametrize("key, bad, said", [
    ("seasons_from", 2.5, "seasons_from: has to be a season number"),
    ("seasons_from", "s3cret-word", "seasons_from: has to be a season number"),
    ("seasons_from", True, "seasons_from: has to be a season number"),
    ("seasons_from", -1, "seasons_from: has to be a season number"),
    ("min_duration", 90.5, "min_duration: has to be a whole number of seconds"),
    ("min_duration", float("nan"), "min_duration: has to be a whole number of seconds"),
    ("min_duration", -600, "min_duration: has to be a whole number of seconds"),
    ("min_duration", "s3cret-word", "min_duration: has to be a whole number of seconds"),
])
def test_a_series_number_that_isnt_one_is_refused_by_name(tmp_path, monkeypatch, key, bad, said):
    with pytest.raises(SystemExit) as raised:
        _load(_series(**{key: bad}), tmp_path, monkeypatch)

    assert str(raised.value).startswith(f"config.yml: series 81189: {said}")
    assert "s3cret" not in str(raised.value)


@pytest.mark.parametrize("key, written, read", [
    ("tvdb_id", "81189", 81189),     # in quotes, as int() always read it
    ("tvdb_id", 81189.0, 81189),
    ("tvdb_id", 0, 0),               # config.example.yml's placeholder
    ("seasons_from", "2019", 2019),
    ("seasons_from", 0, 0),          # specials
    ("min_duration", 600, 600),
    ("min_duration", 0, 0),
])
def test_a_series_number_int_read_right_is_still_read(tmp_path, monkeypatch, key, written, read):
    entry = {"tvdb_id": 81189, "sources": [SOURCE], key: written}

    spec = _load({"series": [entry]}, tmp_path, monkeypatch).series[0]

    assert getattr(spec, key) == read
    assert isinstance(getattr(spec, key), int)


def test_the_series_form_will_not_save_a_negative_min_duration():
    """What Config.load refuses, the form refuses first: saved, it would leave
    the fetch loop on the last config that loaded and every page on the
    refusal."""
    form = {"s1_type": "youtube", "s1_value": "https://y/x"}
    with pytest.raises(ValueError):
        web_module._entry_from_form(1, {**form, "min_duration": "-5"})
    assert web_module._entry_from_form(1, {**form, "min_duration": "5"})["min_duration"] == 5
