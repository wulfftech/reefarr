"""Config.load, on what a person really types into config.yml.

Mostly the switches that turn new behaviour on: each is off by default, and a
quoted "false" is a string, and a string is truthy. Then a block that isn't
one, the example a new install is copied from, and yaml that won't parse. The
suite stubs PyYAML (see conftest.py), so the parsed dict — or the parse
error — is handed straight to Config.load here.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import re
from pathlib import Path

import pytest

import reefarr.config as config_mod

ROOT = Path(__file__).resolve().parent.parent

# the five switches that start something nobody asked for when they are on:
# probes on every save, a season read off a title, a POST to a webhook,
# sources: entries written with nobody watching, and downloads started by a
# queue on its own timetable
SWITCHES = {
    "validate_playability": (lambda raw: {"validate_playability": raw},
                             lambda cfg: cfg.validate_playability),
    "manage.read_seasons": (lambda raw: {"manage": {"read_seasons": raw}},
                            lambda cfg: cfg.manage.read_seasons),
    "manage.auto_source": (lambda raw: {"manage": {"auto_source": raw}},
                           lambda cfg: cfg.manage.auto_source),
    "notify.enabled": (lambda raw: {"notify": {"enabled": raw}},
                       lambda cfg: cfg.notify.enabled),
    "queue.enabled": (lambda raw: {"queue": {"enabled": raw}},
                      lambda cfg: cfg.queue.enabled),
}


def _load(raw, tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: raw)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


@pytest.mark.parametrize("switch", SWITCHES)
@pytest.mark.parametrize("raw", [
    "false", "no", "off", "0", "true", "yes",   # quoted, so strings
    [False], {"enabled": False}, 1,
])
def test_only_a_real_true_turns_a_switch_on(tmp_path, monkeypatch, switch, raw):
    """`is True`, not bool(): every one of these is truthy, and none of them is
    somebody deciding to turn the thing on."""
    block, read = SWITCHES[switch]
    assert read(_load(block(raw), tmp_path, monkeypatch)) is False


@pytest.mark.parametrize("switch", SWITCHES)
def test_a_real_true_does_turn_it_on(tmp_path, monkeypatch, switch):
    block, read = SWITCHES[switch]
    assert read(_load(block(True), tmp_path, monkeypatch)) is True


@pytest.mark.parametrize("switch", SWITCHES)
def test_absent_is_off(tmp_path, monkeypatch, switch):
    _, read = SWITCHES[switch]
    assert read(_load({"sonarr": {}}, tmp_path, monkeypatch)) is False


# ── a block that isn't one ──────────────────────────────────────────────────


@pytest.mark.parametrize("raw", [True, "iview", ["iview", "curiositystream"], 7,
                                 False, 0, "", []])
def test_a_manage_that_is_not_a_block_is_refused_by_name(tmp_path, monkeypatch, raw):
    """`manage: true` reads like "turn the scan on", and used to come out of
    Config.load as a TypeError or an AttributeError, which the CLI prints as a
    traceback. Refused the way every other bad value is, saying what to write.

    The falsy ones were read as an empty block, which is the scan on with every
    default: `manage: false`, and `no` and `off`, which YAML 1.1 parses as
    false, all meant a weekly catalogue walk and up to 250 TVDB lookups.

    Said of `manage:`, not of `recon:` — the rename refusal above this one
    names `recon:` too, so a test still written against the old key would pass
    on that message and stop asserting anything about block shape at all."""
    with pytest.raises(SystemExit) as raised:
        _load({"manage": raw}, tmp_path, monkeypatch)
    assert "manage:" in str(raised.value)
    assert "config.example.yml" in str(raised.value)


@pytest.mark.parametrize("raw", [False, 0])
def test_a_manage_that_reads_as_off_says_how_to_turn_it_off(tmp_path, monkeypatch, raw):
    with pytest.raises(SystemExit) as raised:
        _load({"manage": raw}, tmp_path, monkeypatch)
    assert "enabled: false" in str(raised.value)


@pytest.mark.parametrize("raw", [None, {}])
def test_an_empty_manage_block_is_the_defaults(tmp_path, monkeypatch, raw):
    cfg = _load({"manage": raw}, tmp_path, monkeypatch)
    assert (cfg.manage.enabled, cfg.manage.platforms) == (True, ["iview"])


# ── the block used to be called recon: ──────────────────────────────────────


def test_a_config_still_saying_recon_is_refused_by_both_names(tmp_path, monkeypatch):
    """A hard rename with no fallback, and the refusal is what makes that safe.

    ManageSpec's defaults are enabled, platforms: [iview], every ceiling at its
    default. So treating a config that still says `recon:` as one with no
    `manage:` block would not turn the scan off — it would start it on settings
    nobody wrote, dropping whatever platforms and budgets were under the old
    key without saying a word. On a box scanning CuriosityStream as well, that
    is a week of scanning the wrong catalogue before anybody notices.
    """
    with pytest.raises(SystemExit) as raised:
        _load({"recon": {"platforms": ["iview", "curiositystream"]}}, tmp_path, monkeypatch)

    said = str(raised.value)
    assert "recon:" in said and "manage:" in said
    # both halves of the edit, named as they are on disk. A config pinning
    # state_file: owes two changes, and hearing about one of them is how you
    # do this twice — the file name is also the one thing in this message a
    # find-and-replace over the rename can quietly collapse into "x -> x"
    assert "/config/.recon.json -> /config/.manage.json" in said
    # and it says why there is no fallback, since "just ignore it" is the
    # obvious thing to ask for
    assert "no fallback" in said


def test_the_rename_is_said_before_anything_else_in_the_file(tmp_path, monkeypatch):
    """It sits above every other key-level check, the api key's included, which
    is against this module's habit of keeping each refusal beside its block.

    The reason is that it is a statement about which version of config.yml this
    is rather than about one setting's value. Last, an operator with a stale
    recon: block and one other thing wrong fixes the other thing, restarts, and
    only then hears about the rename — two round trips on a live box.
    """
    monkeypatch.delenv("SONARR_API_KEY", raising=False)
    monkeypatch.setattr(config_mod.yaml, "safe_load",
                        lambda *a, **k: {"recon": {}, "series": [{"tvdb_id": 1}]})
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")

    with pytest.raises(SystemExit) as raised:
        config_mod.Config.load(path)

    assert "recon:" in str(raised.value)
    assert "sonarr api key" not in str(raised.value)


def test_a_config_carrying_both_blocks_is_not_refused(tmp_path, monkeypatch):
    """manage: wins and recon: is inert. Deliberately not refused: the
    migration can't produce this state — the script doing the rename refuses a
    document that already has a manage: — so the only way here is a hand edit,
    where a leftover block is a tidying job rather than a thing that breaks."""
    cfg = _load({"recon": {"platforms": ["curiositystream"]},
                 "manage": {"platforms": ["iview"]}}, tmp_path, monkeypatch)

    assert cfg.manage.platforms == ["iview"]


def test_a_key_that_is_neither_still_loads(tmp_path, monkeypatch):
    """The refusal is about one specific stale key, not about strictness: an
    unknown top-level key is ignored here exactly as it always was."""
    cfg = _load({"sonarr": {}, "spanner": 1}, tmp_path, monkeypatch)

    assert (cfg.manage.enabled, cfg.manage.platforms) == (True, ["iview"])


def test_the_state_file_a_config_gets_for_free_is_called_manage_json():
    """The other half of the hard rename, and the half with no refusal behind it.

    Asserted off the dataclass field rather than off a loaded Config, because
    conftest moves a live /config default under tmp_path (see
    _state_stays_in_tmp_path) — and it moves either spelling equally, keyed by
    field name, so the filename itself never reached an assertion. The two
    literals that carry it are two spellings of one fact, so any mechanical
    edit touches both and they never disagree; reverted together they left the
    whole suite green.

    An install that doesn't pin `state_file:` — which the example presents as
    optional, so every fresh one — would then read and write the old name, and
    on a migrated box that is the path the 1.3MB resolve cache was moved *from*:
    "No scan yet", and ~55 minutes of TVDB lookups to build it again.
    """
    field = next(f for f in dataclasses.fields(config_mod.ManageSpec)
                 if f.name == "state_file")

    assert field.default == Path("/config/.manage.json")


def test_the_state_file_config_load_falls_back_to_is_called_manage_json(tmp_path, monkeypatch):
    """Config.load restates the default rather than reading the field, so it is
    a second site that can drift on its own. Only the basename is asserted: the
    isolation fixture moves the directory, and moving it is the point of it."""
    cfg = _load({"manage": {"enabled": True}}, tmp_path, monkeypatch)

    assert cfg.manage.state_file.name == ".manage.json"


def test_the_example_documents_the_state_file_the_code_defaults_to():
    """A new install is copied from this file, so a stale value in it is the
    same outage as a stale literal — and it is one line away from the two in
    config.py that nothing else compares it against."""
    example = (ROOT / "config.example.yml").read_text(encoding="utf-8")

    assert "state_file: /config/.manage.json" in example
    assert ".recon.json" not in example


def _series(**source):
    return {"series": [{"tvdb_id": 1, "sources": [{"type": "youtube", **source}]}]}


@pytest.mark.parametrize("raw, named", [
    # the whole file one scalar, or one list
    ("sonarr: http://sonarr:8989 is all I wrote", "config.yml has to be a block of settings "
                                                  "(sonarr:, staging_dir:, series:, ...)"),
    (["sonarr", "series"], "config.yml has to be a block of settings"),
    # the url with no url: under sonarr:, which is the likely one
    ({"sonarr": "http://sonarr:8989"}, "config.yml: sonarr: has to be a block of settings, "
                                       "each indented under it (url:)"),
    ({"sonarr": ["http://sonarr:8989"]}, "config.yml: sonarr: has to be a block"),
    ({"providers": ["youtube"]}, "config.yml: providers: has to be a block"),
    ({"providers": {"youtube": 3}}, "config.yml: providers.youtube: has to be a block"),
    ({"providers": {"youtube": {"yt_dlp": "android"}}},
     "providers.youtube: yt_dlp: has to be a block of settings, each indented under it "
     "(player_client:, format:)"),
    ({"yt_dlp": "bv*+ba/b"}, "config.yml: yt_dlp: has to be a block"),
    ({"yt_dlp": {"extra_opts": "cookiefile"}}, "config.yml: yt_dlp.extra_opts: has to be a block"),
    ({"series": "planet-america"}, "config.yml: series: has to be a list, each entry starting "
                                   "with - tvdb_id:"),
    ({"series": {"tvdb_id": 1}}, "config.yml: series: has to be a list"),
    ({"series": [{"tvdb_id": 1, "sources": [{"type": "iview"}]}, 256949]},
     "config.yml: series: entry 2 has to be a block of settings, each indented under it "
     "(tvdb_id:, sources:, ...)"),
    ({"series": [{"tvdb_id": 1, "sources": "iview"}]},
     "config.yml: series 1: sources: has to be a list, each entry starting with - type:"),
    ({"series": [{"tvdb_id": 1, "sources": [{"type": "iview"}, "youtube"]}]},
     "config.yml: series 1, source 2 has to be a block of settings"),
    (_series(yt_dlp="android"), "series 1, source youtube: yt_dlp: has to be a block"),
], ids=["top-scalar", "top-list", "sonarr-scalar", "sonarr-list", "providers-list",
        "provider-scalar", "provider-yt_dlp", "yt_dlp", "extra_opts", "series-scalar",
        "series-mapping", "series-entry", "sources-scalar", "source-scalar", "source-yt_dlp"])
def test_a_value_where_a_block_goes_is_refused_by_name(tmp_path, monkeypatch, raw, named):
    """Each of these came out of Config.load as an AttributeError or a
    TypeError, and every page of the web UI said "config.yml has a value of
    the wrong kind ('str' object has no attribute 'get')", and below it "Fix
    what's named above", with nothing named."""
    with pytest.raises(SystemExit) as raised:
        _load(raw, tmp_path, monkeypatch)

    assert named in str(raised.value)
    assert "object has no attribute" not in str(raised.value)


_GOOD = {"tvdb_id": 1, "sources": [{"type": "iview", "show": "planet-america"}]}


@pytest.mark.parametrize("raw, named", [
    # a bare "-" under series:, which PyYAML reads as None
    ({"series": [_GOOD, None]}, "config.yml: series: entry 2 has nothing in it"),
    ({"series": [_GOOD, {}]}, "config.yml: series: entry 2 has nothing in it"),
    ({"series": [{"tvdb_id": 1, "sources": [{"type": "iview", "show": "x"}, None]}]},
     "config.yml: series 1, source 2 has nothing in it"),
    # no tvdb_id to go by, so where it is in the file
    ({"series": [_GOOD, {"note": "half written"}]}, "series: entry 2 has no sources"),
    ({"series": [{"sources": "iview"}]},
     "config.yml: series: entry 1: sources: has to be a list"),
    ({"series": [{"sources": ["iview"]}]}, "config.yml: series: entry 1, source 1 has to be a block"),
    ({"series": [{"sources": [{"type": "youtube", "yt_dlp": "android"}]}]},
     "series: entry 1, source youtube: yt_dlp: has to be a block"),
], ids=["bare-dash", "empty-mapping", "empty-source", "no-tvdb_id-no-sources",
        "no-tvdb_id-sources-scalar", "no-tvdb_id-source-scalar", "no-tvdb_id-yt_dlp"])
def test_a_series_entry_with_nothing_to_name_it_by_is_named_by_where_it_is(
        tmp_path, monkeypatch, raw, named):
    """It was named by its tvdb_id whether it had one or not, so a bare "-"
    under series: was "series None has no sources", and so was an entry
    somebody had only started writing. None of them says where to look."""
    with pytest.raises(SystemExit) as raised:
        _load(raw, tmp_path, monkeypatch)

    assert named in str(raised.value)
    assert "None" not in str(raised.value)


@pytest.mark.parametrize("raw, named", [
    ({"series": [{"tvdb_id": 1, "sources": [{"type": "iview", "show": "x"}, {"show": "y"}]}]},
     "config.yml: series 1, source 2 has no type:"),
    ({"series": [{"tvdb_id": 1, "sources": [{"type": None, "show": "y"}]}]},
     "config.yml: series 1, source 1 has no type:"),
    ({"series": [_GOOD, {"sources": [{"type": "iview", "show": "x"}]}]},
     "config.yml: series: entry 2 has no tvdb_id:"),
    ({"series": [{"tvdb_id": None, "sources": [{"type": "iview", "show": "x"}]}]},
     "config.yml: series: entry 1 has no tvdb_id:"),
], ids=["source-no-type", "source-empty-type", "series-no-tvdb_id", "series-empty-tvdb_id"])
def test_an_entry_missing_the_one_thing_it_needs_is_named_by_where_it_is(
        tmp_path, monkeypatch, raw, named):
    """An entry with nothing in it was already named. One with settings and no
    type:, or sources and no tvdb_id:, got as far as s["type"] or
    entry["tvdb_id"] and raised KeyError: a traceback from the CLI and the
    fetch loop, and "an entry with no type:" on every page, naming none of
    the twenty-odd it could be."""
    with pytest.raises(SystemExit) as raised:
        _load(raw, tmp_path, monkeypatch)

    assert named in str(raised.value)
    assert "config.example.yml" in str(raised.value)
    assert "None" not in str(raised.value)


# ── a number where a list of them goes, and the other way round ─────────────


def _seasons(value):
    return {"series": [{"tvdb_id": 2026, "seasons": value,
                        "sources": [{"type": "iview", "show": "planet-america"}]}]}


def _source(**options):
    return {"series": [{"tvdb_id": 1, "sources": [{"type": "curiositystream", **options}]}]}


@pytest.mark.parametrize("raw, named", [
    # `seasons: 2026` for a show whose seasons are calendar years, which is
    # the whole of the file's example for seasons:
    (_seasons(2026), "config.yml: series 2026: seasons: has to be a list of season numbers"),
    (_seasons("2026"), "config.yml: series 2026: seasons:"),
    (_seasons([2025, "two"]), "config.yml: series 2026: seasons:"),
    (_seasons([2025, None]), "config.yml: series 2026: seasons:"),
    (_seasons([[2025]]), "config.yml: series 2026: seasons:"),
    (_seasons({"2026": True}), "config.yml: series 2026: seasons:"),
    # a source's own season: — one number, and CuriositystreamSource.__init__
    # int()s it, so a word there raised ValueError out of sources.build in the
    # middle of a run rather than before the run started
    (_source(series=123, season="two"), "config.yml: series 1, source 1: season: has to be "
                                        "a season number"),
    (_source(series=123, season=[2]), "config.yml: series 1, source 1: season:"),
    (_source(series=123, season=2.5), "config.yml: series 1, source 1: season:"),
    # and the platform list, which list() turned into five one-character
    # platforms with no catalogue between them
    ({"manage": {"platforms": "iview"}},
     "config.yml: manage.platforms: has to be a list of platform names"),
    ({"manage": {"platforms": {"iview": True}}}, "config.yml: manage.platforms:"),
], ids=["seasons-number", "seasons-string", "seasons-word-in-list", "seasons-empty-in-list",
        "seasons-list-in-list", "seasons-mapping", "source-season-word", "source-season-list",
        "source-season-fraction", "platforms-string", "platforms-mapping"])
def test_a_season_number_where_a_list_goes_is_refused_by_name(tmp_path, monkeypatch,
                                                              raw, named):
    """`seasons:` was the one value Config.load copied through untouched, so a
    number there reached sonarr._in_scope's `e.season not in seasons` three
    files away and raised a TypeError: the fetch loop backed off every cycle
    and fetched nothing at all, the tracked-series page and `check` blamed
    Sonarr for not answering, and the edit form was a bare 500."""
    with pytest.raises(SystemExit) as raised:
        _load(raw, tmp_path, monkeypatch)

    assert named in str(raised.value)
    assert "config.example.yml" in str(raised.value)


def test_a_refused_seasons_says_what_to_write_instead(tmp_path, monkeypatch):
    """`seasons: 2019` is as likely to mean "2019 onwards" as "only 2019", and
    the second is a grabber that retires itself on New Year's Day."""
    with pytest.raises(SystemExit) as raised:
        _load(_seasons(2019), tmp_path, monkeypatch)
    assert "[2025, 2026]" in str(raised.value)
    assert "seasons_from:" in str(raised.value)


@pytest.mark.parametrize("raw, seasons", [
    (None, None),
    ([], []),                     # a list of none of them: as it has always read
    ([2025, 2026], [2025, 2026]),
    (["2025", 2026.0], [2025, 2026]),   # coerced, the way seasons_from and min_duration are
])
def test_a_seasons_list_arrives_as_whole_numbers(tmp_path, monkeypatch, raw, seasons):
    """A "2025" never equalled Sonarr's 2025, so the series quietly fetched
    nothing rather than saying anything was wrong."""
    cfg = _load(_seasons(raw), tmp_path, monkeypatch)
    assert cfg.series[0].seasons == seasons


@pytest.mark.parametrize("raw", [None, "", 2, "2", 2.0])
def test_a_source_season_that_is_one_is_kept_as_it_was(tmp_path, monkeypatch, raw):
    """Refusing the wrong kind mustn't change what the source is handed: "" is
    how CuriositystreamSource reads "no season", same as absent."""
    cfg = _load(_source(series=123, season=raw), tmp_path, monkeypatch)
    assert cfg.series[0].sources[0].options["season"] == raw


def test_an_empty_entry_says_what_to_do_about_it(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as raised:
        _load({"series": [_GOOD, None]}, tmp_path, monkeypatch)
    assert "Delete its -, or" in str(raised.value)
    assert "config.example.yml" in str(raised.value)


@pytest.mark.parametrize("empty", [None, "", [], False, {}])
def test_a_block_left_empty_is_still_the_defaults(tmp_path, monkeypatch, empty):
    """As `or {}` always read it: nothing under sonarr: is its defaults, not a
    refusal. manage: is the exception, because its default is on."""
    cfg = _load({"sonarr": empty, "providers": empty, "yt_dlp": empty,
                 "series": [{"tvdb_id": 1, "sources": [{"type": "youtube", "yt_dlp": empty}]}]},
                tmp_path, monkeypatch)

    assert cfg.sonarr_url == "http://sonarr:8989"
    assert (cfg.providers, cfg.ytdl_extra_opts) == ({}, {})


# ── the download queue's settings ───────────────────────────────────────────
#
# Nothing reads these yet but the loader. What it must already do is refuse
# every value the queue can't use, by the key's name, because the first thing
# to read them will be a cap that kills downloads and a gap that paces them.


def _queue(**settings):
    return {"queue": settings}


def _provider(**settings):
    return {"providers": {"curiositystream": settings}}


_NAN, _INF = float("nan"), float("inf")


@pytest.mark.parametrize("raw, key", [
    # queue.limit: 0 would admit nothing and look like a full queue
    *[(_queue(limit=v), "queue.limit") for v in (0, -1, 2.5, 51, True, "5", _INF)],
    # queue.max_hours: under an hour kills ordinary downloads within minutes
    *[(_queue(max_hours=v), "queue.max_hours")
      for v in (0, 0.5, -1, 337, _NAN, _INF, True, "24")],
    *[(_provider(gap_minutes=v), "providers.curiositystream.gap_minutes")
      for v in (-1, 1441, _NAN, _INF, True)],
    # 0 reads as "turn it off", which is max_per_run: 0's job
    *[(_provider(max_concurrent=v), "providers.curiositystream.max_concurrent")
      for v in (0, 1.5, 51, True)],
    # not numbers at all: a date is what YAML makes of 2026-01-01, and a list
    # or a block is the shape going wrong
    (_queue(limit=[5]), "queue.limit"),
    (_queue(max_hours={"hours": 24}), "queue.max_hours"),
    (_provider(gap_minutes=dt.date(2026, 1, 1)),
     "providers.curiositystream.gap_minutes"),
    # -inf, below any lo, as well as +inf above any hi
    (_queue(max_hours=-_INF), "queue.max_hours"),
])
def test_a_queue_number_it_cannot_use_is_refused_by_name(tmp_path, monkeypatch, raw, key):
    """The §J.2 table, every row. Each is a SystemExit, so the fetch loop keeps
    the config that last loaded and the pages say which key, rather than a
    queue that runs on it: `limit: true` read by int() is one place, a NaN cap
    is never passed so it never kills, and 2.5 places silently becomes 2.

    Kills dropping the bool check, isfinite, either end of a range, or the
    whole-number check, and a quoted number parsed rather than refused — each
    one lets a row through."""
    with pytest.raises(SystemExit) as raised:
        _load(raw, tmp_path, monkeypatch)

    assert str(raised.value).startswith(f"config.yml: {key} has to be ")


@pytest.mark.parametrize("raw, reason", [
    (_queue(limit=True), "not true or false"),
    (_queue(max_hours="24"), "without quotes round it"),
    (_queue(max_hours=_NAN), "infinity and NaN"),
    (_queue(max_hours=_INF), "infinity and NaN"),
    (_queue(max_hours=-_INF), "infinity and NaN"),
    (_queue(limit=2.5), "has to be a whole number from 1 to 50"),
    (_queue(max_hours=0.5), "has to be a number from 1 to 336"),
])
def test_a_refused_queue_number_says_what_to_write_instead(tmp_path, monkeypatch, raw, reason):
    """Each refusal is a different edit, so each says its own. An infinity
    also fails the range check below it, which is why this asserts the words:
    without the isfinite check .inf is still refused, but as out of range,
    which isn't the edit to make. A quoted number is the same: it is refused
    as not a number without its own check, which says nothing about the
    quotes. Kills isfinite narrowed to NaN alone, and the quoted-string check
    dropped."""
    with pytest.raises(SystemExit) as raised:
        _load(raw, tmp_path, monkeypatch)

    assert reason in str(raised.value)


@pytest.mark.parametrize("raw, read", [
    (_provider(gap_minutes=0), lambda cfg: cfg.provider("curiositystream").gap_minutes == 0.0),
    (_provider(gap_minutes=1440), lambda cfg: cfg.provider("curiositystream").gap_minutes == 1440),
    (_provider(max_concurrent=1), lambda cfg: cfg.provider("curiositystream").max_concurrent == 1),
    (_provider(max_concurrent=50),
     lambda cfg: cfg.provider("curiositystream").max_concurrent == 50),
    (_queue(limit=1), lambda cfg: cfg.queue.limit == 1),
    (_queue(limit=50), lambda cfg: cfg.queue.limit == 50),
    (_queue(max_hours=1), lambda cfg: cfg.queue.max_hours == 1.0),
    (_queue(max_hours=336), lambda cfg: cfg.queue.max_hours == 336.0),
], ids=["gap-0", "gap-1440", "concurrent-1", "concurrent-50", "limit-1", "limit-50",
        "hours-1", "hours-336"])
def test_a_queue_number_at_either_end_of_its_range_is_kept(tmp_path, monkeypatch, raw, read):
    """The bounds are inclusive, and gap_minutes: 0 is the one that matters:
    it's how a provider is told "no gap", and refusing it would leave no way
    to say so. Kills a bound written with < for <=, or a lo of 1 for the gap."""
    assert read(_load(raw, tmp_path, monkeypatch))


def test_a_whole_queue_number_arrives_as_an_int_and_the_rest_as_floats(tmp_path, monkeypatch):
    """limit: 5.0 is five places, and the pump compares and slices with it;
    max_hours: 24 is the same cap as 24.0 and multiplies into seconds either way."""
    cfg = _load({"queue": {"limit": 5.0, "max_hours": 24},
                 "providers": {"youtube": {"gap_minutes": 10, "max_concurrent": 2.0}}},
                tmp_path, monkeypatch)

    assert (cfg.queue.limit, type(cfg.queue.limit)) == (5, int)
    assert (cfg.queue.max_hours, type(cfg.queue.max_hours)) == (24.0, float)
    youtube = cfg.provider("youtube")
    assert (youtube.gap_minutes, type(youtube.gap_minutes)) == (10.0, float)
    assert (youtube.max_concurrent, type(youtube.max_concurrent)) == (2, int)


def test_a_provider_that_sets_neither_still_equals_the_defaults(tmp_path, monkeypatch):
    """Absent is None, not the built-in value: the built-ins live in one place
    (downloads.py), and every caller that compares a block with ProviderSpec()
    keeps working. Kills the loader filling either in."""
    cfg = _load({"providers": {"youtube": {"max_per_run": None}}}, tmp_path, monkeypatch)

    assert cfg.provider("youtube") == config_mod.ProviderSpec()
    assert (cfg.provider("youtube").gap_minutes,
            cfg.provider("youtube").max_concurrent) == (None, None)


@pytest.mark.parametrize("raw", [None, False, 0, "", {}, {"limit": None, "max_hours": None}])
def test_a_queue_block_left_empty_is_the_defaults(tmp_path, monkeypatch, raw):
    """Unlike manage:, a falsy scalar here is safe to read as the defaults,
    because the defaults are off: `queue: false` means what it says. Kills a
    refusal of the falsy ones, or a key left empty read as 0."""
    cfg = _load({"queue": raw}, tmp_path, monkeypatch)

    assert cfg.queue == config_mod.QueueSpec(enabled=False, limit=5, max_hours=24.0)


def test_no_queue_block_at_all_is_the_defaults_and_off(tmp_path, monkeypatch):
    cfg = _load({"sonarr": {}}, tmp_path, monkeypatch)

    assert cfg.queue == config_mod.QueueSpec()
    assert cfg.queue.enabled is False


@pytest.mark.parametrize("raw", [True, "on", ["enabled"], 5])
def test_a_queue_that_is_not_a_block_is_refused_by_name(tmp_path, monkeypatch, raw):
    """`queue: true` reads like "turn it on", and a switch that starts
    downloads on its own is turned on by `enabled: true` under it and nothing
    else. Read as a switch, a scalar would be exactly the guess _on exists to
    refuse; read as an empty block it would be silently off while the file
    says true. Kills either reading."""
    with pytest.raises(SystemExit) as raised:
        _load({"queue": raw}, tmp_path, monkeypatch)

    said = str(raised.value)
    assert "config.yml: queue: has to be a block of settings" in said
    assert "(enabled:, limit:, max_hours:)" in said


def test_a_downloads_file_config_yml_names_is_the_one_used(tmp_path, monkeypatch):
    """The example documents downloads_file: as a key beside manual_file:, so
    a /config somewhere else moves it too. Kills Config.load leaving it to the
    dataclass default, which the isolation fixture would hide by moving that
    default under tmp_path anyway."""
    named = tmp_path / "elsewhere" / "queue.json"

    cfg = _load({"downloads_file": str(named)}, tmp_path, monkeypatch)

    assert cfg.downloads_file == named


def test_number_leaves_unset_to_the_caller():
    """(None, "") is unset, the caller's default, and not a refusal."""
    assert config_mod.number(None, "queue.limit", **config_mod.BOUNDS["limit"]) == (None, "")


def test_number_refuses_an_int_too_big_for_a_float_without_raising():
    """YAML reads four hundred nines as an int, and math.isfinite on one of
    those raises OverflowError instead of answering: a bare 500 on every page
    and a traceback in the loop's log, in place of the sentence. Kills the
    isfinite check applied to ints as well as floats."""
    got, reason = config_mod.number(10 ** 400, "queue.limit", **config_mod.BOUNDS["limit"])

    assert got is None
    assert reason == "queue.limit has to be a whole number from 1 to 50"


def test_a_provider_block_refusal_names_the_new_keys(tmp_path, monkeypatch):
    """The hint says what goes under a provider, and there are four things now.
    configwriter's says the same list (test_configwriter)."""
    with pytest.raises(SystemExit) as raised:
        _load({"providers": {"youtube": 3}}, tmp_path, monkeypatch)

    assert "(max_per_run:, gap_minutes:, max_concurrent:, yt_dlp:)" in str(raised.value)


# ── sonarr.web_url: the one Sonarr address that reaches a page ──────────────
#
# url: above is the container's address — a docker DNS name the browser can't
# resolve, which may carry a proxy login. This one is the browser's, it is
# optional, and nothing derives it from the other. Every refusal below names
# the key and never the value.


@pytest.mark.parametrize("raw", [None, "", "   ", "\t\n"])
def test_an_unset_web_url_is_not_a_problem_to_report(tmp_path, monkeypatch, raw):
    """Unset is the shipped default and how nearly every install runs: no
    Sonarr links, and nothing said about it."""
    cfg = _load({"sonarr": {"url": "http://sonarr:8989", "web_url": raw}},
                tmp_path, monkeypatch)

    assert (cfg.sonarr_web_url, cfg.sonarr_web_url_refused) == ("", "")


def test_web_url_is_never_defaulted_from_url(tmp_path, monkeypatch):
    """The whole point of the key. url: is a docker DNS name that resolves
    inside the arr network and nowhere else, and it may carry a proxy login —
    so a silent fallback is both a dead link and the way the login gets into
    an href on a page with no auth in front of it."""
    cfg = _load({"sonarr": {"url": "http://tvg:PROXYPASSWORD@sonarr:8989"}},
                tmp_path, monkeypatch)

    assert cfg.sonarr_web_url == ""
    assert cfg.sonarr_web_url_refused == ""  # not setting it is not a mistake


@pytest.mark.parametrize("raw, normalised", [
    ("http://10.0.0.5:8989", "http://10.0.0.5:8989"),
    ("https://sonarr.example/sonarr", "https://sonarr.example/sonarr"),
    # Sonarr's URL Base with the slash a person naturally types after it
    ("http://10.0.0.5:8989/", "http://10.0.0.5:8989"),
    ("https://sonarr.example/sonarr/", "https://sonarr.example/sonarr"),
    ("  http://10.0.0.5:8989  ", "http://10.0.0.5:8989"),
    # whitespace at the ends, whichever character it is: str.strip takes it
    # several lines before any check, and what it takes changes no host and no
    # port. An interior one is refused now instead — see the table below.
    ("http://10.0.0.5:8989\n", "http://10.0.0.5:8989"),
    ("\thttp://10.0.0.5:8989", "http://10.0.0.5:8989"),
])
def test_a_usable_web_url_is_kept_with_one_trailing_slash_at_most(tmp_path, monkeypatch,
                                                                  raw, normalised):
    cfg = _load({"sonarr": {"web_url": raw}}, tmp_path, monkeypatch)

    assert cfg.sonarr_web_url == normalised
    assert cfg.sonarr_web_url_refused == ""


@pytest.mark.parametrize("raw, reason", [
    # the one that matters: an href on an unauthenticated page
    ("javascript:alert(1)", "http:// or https://"),
    ("data:text/html,x", "http:// or https://"),
    ("file:///etc/passwd", "http:// or https://"),
    ("ftp://sonarr.lan", "http:// or https://"),
    ("sonarr.lan:8989", "http:// or https://"),        # no scheme at all
    ("http://tvg:pw@sonarr.lan:8989", "has a login in it"),
    # the @ lands in the path, not the netloc, so checking netloc alone misses
    # it and the whole credential survives
    ("http://tvg:pa/ss@sonarr.lan:8989", "has a login in it"),
    ("http://", "has no host in it"),
    ("http://sonarr.lan?tab=series", "query or fragment"),
    ("http://sonarr.lan#series", "query or fragment"),
    ("http://[::1:8989", "isn't an address"),          # urlsplit's ValueError
    (8989, "isn't an address"),                        # not a string at all
    # the three urlsplit would have closed up instead: this parsed as port 8989
    # and linked there, which is not the address the file says
    ("http://10.0.0.5:89\t89", "can't be part of an address"),
    ("http://10.0.0.5:89\r89", "can't be part of an address"),
    ("http://10.0.0.5:89\n89", "can't be part of an address"),
])
def test_a_web_url_that_cannot_be_linked_to_is_refused_by_reason(tmp_path, monkeypatch,
                                                                 raw, reason):
    cfg = _load({"sonarr": {"web_url": raw}}, tmp_path, monkeypatch)

    assert cfg.sonarr_web_url == ""
    assert cfg.sonarr_web_url_refused.startswith("sonarr.web_url ")
    assert reason in cfg.sonarr_web_url_refused


def test_a_refused_web_url_does_not_stop_the_loop(tmp_path, monkeypatch, caplog):
    """config.py's exits are for values that corrupt what happens next. A
    display address that won't do costs one link, so it is a warning and the
    rest of the file still loads — taking the fetch loop down over a link would
    be the disproportionate answer."""
    cfg = _load({"sonarr": {"web_url": "javascript:alert(1)"},
                 "series": [{"tvdb_id": 1, "sources": [{"type": "iview", "show": "x"}]}]},
                tmp_path, monkeypatch)

    assert [s.tvdb_id for s in cfg.series] == [1]
    assert "No Sonarr links are shown" in caplog.text


@pytest.mark.parametrize("raw", ["http://tvg:PROXYPASSWORD@sonarr.lan:8989",
                                 "http://tvg:PROXY/PASSWORD@sonarr.lan:8989"])
def test_a_refusal_never_quotes_the_value(tmp_path, monkeypatch, caplog, raw):
    """Same discipline _where keeps for a YAML error: a refusal that quoted the
    address would quote the login it was refused for, into a log the web
    container writes on every request."""
    cfg = _load({"sonarr": {"web_url": raw}}, tmp_path, monkeypatch)

    for said in (cfg.sonarr_web_url_refused, caplog.text):
        assert "PROXYPASSWORD" not in said and "PROXY/PASSWORD" not in said
        assert "tvg" not in said and "sonarr.lan" not in said


# ── what a new install starts with ──────────────────────────────────────────


def _example_block(example: str, name: str) -> str:
    """One top-level block of config.example.yml, up to the next top-level key."""
    return re.split(r"\n(?=[a-z_]+:)", example.split(f"\n{name}:", 1)[1], maxsplit=1)[0]


def test_the_example_config_ships_every_switch_off():
    """config.example.yml is what `cp` makes a new install out of, so a switch
    flipped on there is on for everybody who sets up after the edit. Read as
    text, because the yaml module is stubbed in this suite."""
    example = (ROOT / "config.example.yml").read_text(encoding="utf-8")

    assert "\nvalidate_playability: false\n" in example
    assert "\n  enabled: false\n" in _example_block(example, "notify")
    manage = _example_block(example, "manage")
    assert "\n  read_seasons: false\n" in manage
    assert "\n  auto_source: false\n" in manage
    assert "\n  enabled: false\n" in _example_block(example, "queue")
    # and nowhere else in the file sets one of them on
    for switch in ("validate_playability", "read_seasons", "auto_source"):
        assert not re.search(rf"^[ \t]*{switch}:[ \t]*(?![ \t]|false\b)", example, re.M), switch
    # enabled: is manage:'s key too, and manage: ships on, so the queue's is
    # looked for in its own block
    assert not re.search(r"^[ \t]*enabled:[ \t]*(?![ \t]|false\b)",
                         _example_block(example, "queue"), re.M)


def test_the_example_config_ships_no_sonarr_web_url():
    """Same reasoning as the switches: an uncommented web_url: would ship every
    new install a link to somebody else's LAN address. The key is documented
    under sonarr: and commented out, so the default stays "no Sonarr links"."""
    sonarr = _example_block((ROOT / "config.example.yml").read_text(encoding="utf-8"), "sonarr")

    assert "# web_url:" in sonarr
    assert not re.search(r"^[ \t]*web_url:", sonarr, re.M)


def test_the_example_config_says_the_address_can_be_set_from_settings():
    """The key is documented here and written from /settings, and the comment
    that sends people to a text editor for it is the one that rots first."""
    sonarr = _example_block((ROOT / "config.example.yml").read_text(encoding="utf-8"), "sonarr")

    assert "Settings page" in sonarr
    # ...and it still ships commented out, whatever the comment says
    assert not re.search(r"^[ \t]*web_url:", sonarr, re.M)


# ── yaml that won't parse ───────────────────────────────────────────────────


class _Mark:
    def __init__(self, line, column):
        self.name, self.line, self.column = "<unicode string>", line, column


class _ScannerError(Exception):
    """PyYAML's error for a quote left open, str() and all. Its marks carry a
    snippet of the text, so the message quotes the line it stopped on — here,
    the api_key line somebody was halfway through editing."""

    context = "while scanning a quoted scalar"
    problem = "found unexpected end of stream"

    def __init__(self):
        super().__init__()
        self.context_mark, self.problem_mark = _Mark(3, 11), _Mark(5, 0)

    def __str__(self):
        return ('while scanning a quoted scalar\n  in "<unicode string>", line 4, column 12:\n'
                '      api_key: "SECRETAPIKEY\n               ^\n'
                'found unexpected end of stream\n  in "<unicode string>", line 6, column 1:\n'
                '    \n    ^')


def _unparseable(tmp_path, monkeypatch):
    def safe_load(*a, **k):
        raise _ScannerError()

    monkeypatch.setattr(config_mod.yaml, "safe_load", safe_load)
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return path


def test_yaml_that_wont_parse_is_refused_by_line_without_quoting_it(tmp_path, monkeypatch):
    import traceback

    with pytest.raises(ValueError) as raised:
        config_mod.Config.load(_unparseable(tmp_path, monkeypatch))

    said = str(raised.value)
    assert "found unexpected end of stream at line 6, column 1" in said
    assert "while scanning a quoted scalar from line 4, column 12" in said
    # nor in a traceback of it, which is what the web UI's log gets
    assert "SECRETAPIKEY" not in "".join(traceback.format_exception(raised.value))


class _ReaderError(config_mod.yaml.YAMLError):
    """PyYAML's error for a character YAML doesn't allow anywhere: ESC from a
    pasted terminal escape, a form feed, NUL from an unclean shutdown. It has
    no mark, only how many characters into the text it is, and the character's
    code point."""

    def __init__(self, position, character):
        super().__init__()
        self.position, self.character = position, character
        self.reason = "special characters are not allowed"


def _loading(tmp_path, monkeypatch, text, error):
    def safe_load(*a, **k):
        raise error

    monkeypatch.setattr(config_mod.yaml, "safe_load", safe_load)
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf-8")
    return path


class _Marked(Exception):
    """A PyYAML error whose problem, or context, is worded around a piece of
    the value itself."""

    def __init__(self, problem, context=None):
        super().__init__(problem)
        self.problem, self.context = problem, context
        self.problem_mark, self.context_mark = _Mark(2, 12), (_Mark(1, 12) if context else None)


@pytest.mark.parametrize("error, said", [
    # `api_key: *Hunter2`: an unquoted value starting with * is an alias
    (_Marked("found undefined alias 'Hunter2'"),
     "a value starting with * or ! (quote it) at line 3, column 13"),
    # ...and one starting with ! a tag, or a tag handle if it has a second !
    (_Marked("could not determine a constructor for the tag '!Hunter2'"),
     "a value starting with * or ! (quote it) at line 3, column 13"),
    (_Marked("found undefined tag handle '!Hunt!'", context="while parsing a node"),
     "a value starting with * or ! (quote it) at line 3, column 13, while parsing a node "
     "from line 2, column 13"),
    # and two starting with the same & are one anchor written twice
    (_Marked("second occurrence", context="found duplicate anchor 'Hunter2'; first occurrence"),
     "a second value starting with the same & (quote them) at line 3, column 13, "
     "the first from line 2, column 13"),
], ids=["alias", "tag", "tag-handle", "anchor"])
def test_a_value_read_as_an_alias_tag_or_anchor_is_said_by_line_not_quoted(tmp_path,
                                                                           monkeypatch,
                                                                           error, said):
    """PyYAML's problem text for these quotes the rest of the value, so a
    password typed without quotes was on every page of the web UI, and in the
    loop's log every cycle."""
    path = _loading(tmp_path, monkeypatch, "safe_load is stubbed", error)

    with pytest.raises(config_mod.NotYaml) as raised:
        config_mod.Config.load(path)

    assert str(raised.value) == f"config.yml isn't valid YAML: {said}"
    assert "Hunt" not in str(raised.value)


def test_a_character_yaml_does_not_allow_is_refused_by_line(tmp_path, monkeypatch):
    """ReaderError has no problem_mark, so it went past Config.load as it was,
    and every page was Flask's bare 500 with a traceback at every poll."""
    text = "sonarr:\n  url: http://sonarr:8989\nnote: a\x1bb\n"
    path = _loading(tmp_path, monkeypatch, text, _ReaderError(text.index("\x1b"), 0x1b))

    with pytest.raises(config_mod.NotYaml) as raised:
        config_mod.Config.load(path)

    assert str(raised.value) == ("config.yml isn't valid YAML: a character YAML doesn't allow "
                                 "(U+001B) at line 3, column 8")


def test_yaml_nested_too_deep_to_parse_is_refused_as_that(tmp_path, monkeypatch):
    """PyYAML recurses once per level and raises RecursionError, which has no
    mark and isn't a YAMLError."""
    path = _loading(tmp_path, monkeypatch, "a: " + "[" * 5000,
                    RecursionError("maximum recursion depth exceeded"))

    with pytest.raises(config_mod.NotYaml, match="nested too deep"):
        config_mod.Config.load(path)


def test_any_other_error_of_pyyamls_with_no_mark_is_refused_by_its_kind(tmp_path, monkeypatch):
    class _Unmarked(config_mod.yaml.YAMLError):
        def __str__(self):
            return "SECRETAPIKEY"

    path = _loading(tmp_path, monkeypatch, "sonarr: {}\n", _Unmarked())

    with pytest.raises(config_mod.NotYaml) as raised:
        config_mod.Config.load(path)

    assert str(raised.value) == "config.yml isn't valid YAML: _Unmarked"


def test_the_loop_says_which_line_and_not_what_is_on_it(tmp_path, monkeypatch, caplog):
    """Every cycle the loop re-reads config.yml, and logged why it couldn't at
    ERROR: with PyYAML's own message, that was the half-typed Sonarr key, once
    an hour until somebody closed the quote."""
    import logging
    import types

    from reefarr import __main__ as cli

    path = _unparseable(tmp_path, monkeypatch)
    good, sonarr = object(), object()

    with caplog.at_level(logging.ERROR):
        kept = cli._reload(types.SimpleNamespace(config=path, limit=None), good, sonarr)

    assert kept == (good, sonarr)
    assert "line 6, column 1" in caplog.text
    assert "SECRETAPIKEY" not in caplog.text
