"""Reading "(Season N)" off a CuriosityStream collection's title, on manage.

About 62 of CuriosityStream's collections are called things like "Deadly Science
(Season 2)": one season of a show, with the season written into the name
because the API has nowhere else to put it. TVDB has no series called that, so
before manage.read_seasons every one of them was a permanent "pick one by hand".

What this file is really defending is the bar, because a season makes a wrong
attach much worse than it was. A collection with no `season:` attached to the
wrong series mostly matches nothing — its episode titles are some other show's.
With a season written against it, every "Episode k" claims SNNEkk and the next
run imports them (see matcher.claimed_numbering). So the season is believed
only where TVDB's series has it, and Sonarr's does too; it never breaks a tie
between two TVDB entries (the network tiebreak that already existed still runs,
unchanged, and its pick has to have the season); one collection is offered per
series and platform; and nothing reaches iview or YouTube at all.

Then the cache. Every "(Season N)" row on a live box was already cached as a
miss, and misses wait 60 days, so switching reading on has to reopen exactly
those — once — without touching anything else. And off has to mean off, in
the scan, on the pages and in every writer, including for what was read while
it was on.
"""

from __future__ import annotations

import datetime as dt
import re
import types
from urllib.parse import parse_qs, unquote_plus, urlsplit

import pytest

from reefarr import catalogues, manage
from reefarr import config as config_mod
from reefarr.config import ManageSpec
from reefarr.configwriter import MAX_SOURCES
from reefarr.sources import REGISTRY
from reefarr.web.banners import SAID

from test_manage import (_Sonarr, addable_cfg, catalogue_of, cfg_for, config_for, row_for,
                         series, show, spec, tracked_cfg, tvdb, written)
# names, never test functions, or they would be collected twice. `web_client`
# is a fixture, and importing it is what makes it one here.
from test_web import _FakeSonarr, _manage_state, _row, said_at, web_client  # noqa: F401

# ── fixtures of our own ─────────────────────────────────────────────────────


def tvdb_with(title="Deadly Science", tvdb_id=555, seasons=(1, 2), year=2019,
              network="CuriosityStream"):
    """A /series/lookup record the way Sonarr really returns one: with a season
    list. test_manage.tvdb() has none, which is exactly the record this refuses."""
    return {**tvdb(title, tvdb_id, year, network),
            "seasons": [{"seasonNumber": n, "monitored": False} for n in seasons]}


def cs_row(key="1234", title="Deadly Science (Season 2)", **kw):
    return row_for(key, title, platform="curiositystream", exact=True, **kw)


def cs_show(key="1234", title="Deadly Science (Season 2)"):
    return show(key, title, platform="curiositystream", exact=True)


def reading_cfg(tmp_path, **kw):
    return cfg_for(tmp_path, read_seasons=True, **kw)


def in_sonarr(title="Deadly Science", tvdb_id=555, seasons=(1, 2), monitored=True):
    """One /series record, with Sonarr's own season list on it."""
    return {**series(title, tvdb_id=tvdb_id), "monitored": monitored,
            "seasons": [{"seasonNumber": n, "monitored": False} for n in seasons]}


def library(*records):
    return {r["tvdbId"]: r for r in records}


def offer(key, season, tvdb_id=555, title="Deadly Science", **kw):
    """A resolved collection row, as the scan leaves it for sourceable()."""
    return cs_row(key, f"{title} (Season {season})", tvdb_id=tvdb_id, tvdb_title=title,
                  kind="series", real_title=f"{title} (Season {season})",
                  season=season, looked_up=title, **kw)


MISS_WHY = ("no TVDB entry is called exactly that — closest of 1 result(s): "
            "'Deadly Science'. Pick one by hand.")


def old_miss(title="Deadly Science (Season 2)"):
    """What every "(Season N)" collection is cached as on a box that scanned
    before any of this existed: a real answer, so a kept one, and a miss."""
    return {"kind": "series", "title": title, "tvdb_id": None, "tvdb_title": None,
            "year": None, "network": None, "why": MISS_WHY, "at": manage._now()}


def report_of(*rows, resolved=None, group="absent"):
    report = {"arrivals": [], "candidates": [], "absent": [], "resolved": resolved or {}}
    report[group] = list(rows)
    return report


# ── which platforms read it at all ──────────────────────────────────────────


@pytest.mark.parametrize("platform, reading, expected", [
    ("curiositystream", True, ("Deadly Science", 2)),
    ("iview", True, ("Deadly Science (Season 2)", None)),
    ("youtube", True, ("Deadly Science (Season 2)", None)),
    ("stan", True, ("Deadly Science (Season 2)", None)),      # nothing can fetch from it
    ("curiositystream", False, ("Deadly Science (Season 2)", None)),
])
def test_only_a_source_that_takes_a_season_reads_one(platform, reading, expected):
    """An iview "(Season 2)" would have nowhere to be written, and a strip
    nobody can carry through is a match loosened for nothing."""
    assert manage.lookup_title(platform, "Deadly Science (Season 2)", reading) == expected


def test_curiositystream_is_the_only_source_that_takes_a_season():
    """iview and YouTube swallow unknown options, so a season written against
    either would be a line of config.yml that silently does nothing."""
    assert {name for name, cls in REGISTRY.items() if cls.takes_season} == {"curiositystream"}


def test_reading_is_off_by_default(tmp_path):
    """New behaviour, so off — and off means the title is asked for whole,
    exactly as it was before this existed."""
    assert ManageSpec().read_seasons is False
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})

    manage.resolve(cfg_for(tmp_path), sonarr, report_of(cs_row()))

    assert sonarr.lookups_asked == ["Deadly Science (Season 2)"]


def test_the_setting_is_read_from_config_yml(tmp_path, monkeypatch):
    import reefarr.config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    monkeypatch.setattr(config_mod.yaml, "safe_load",
                        lambda *a, **k: {"manage": {"read_seasons": True}})
    assert config_mod.Config.load(path).manage.read_seasons is True

    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: {"manage": {}})
    assert config_mod.Config.load(path).manage.read_seasons is False


# ── resolve_one: the lookup, and the bar ────────────────────────────────────


def test_the_lookup_asks_for_the_show_not_the_season():
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})

    out = manage.resolve_one(sonarr, cs_row(), read_seasons=True)

    assert sonarr.lookups_asked == ["Deadly Science"]
    assert out["tvdb_id"] == 555
    assert out["season"] == 2
    assert out["season_read"] == 2
    assert out["looked_up"] == "Deadly Science"
    assert out["title"] == "Deadly Science (Season 2)", "the platform's title is kept as it is"


def test_a_season_tvdb_does_not_have_leaves_the_row_unresolved():
    """The name matched and the season didn't, which is exactly what a
    collection of some other show with the same name looks like."""
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with(seasons=(0, 1))]})

    out = manage.resolve_one(sonarr, cs_row(), read_seasons=True)

    assert out["tvdb_id"] is None
    assert out["season"] is None
    assert "has no season 2" in out["why"]
    # the recovery for a tie is picking one; here there is nothing to pick
    assert "Pick one by hand" not in out["why"]
    assert "set its season by hand" in out["why"]
    assert not out.get("transient"), "an answer worth keeping, not a failed request"
    assert out["season_read"] == 2, "and marked, so it isn't reopened every scan"


@pytest.mark.parametrize("seasons", [(1, 3), (2019, 2020)])
def test_a_season_is_that_season_not_any_as_high(seasons):
    """A gap, and a show numbered by year: both have seasons past 2 and no
    season 2. "Has a season at least that high" is not the check, and would
    believe either."""
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with(seasons=seasons)]})

    out = manage.resolve_one(sonarr, cs_row(), read_seasons=True)

    assert out["tvdb_id"] is None
    assert "has no season 2" in out["why"]


def test_a_match_with_no_season_list_is_not_believed():
    """Nothing about a record without one says the season exists."""
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb("Deadly Science")]})

    out = manage.resolve_one(sonarr, cs_row(), read_seasons=True)

    assert out["tvdb_id"] is None
    assert "has no season 2" in out["why"]


def test_a_tie_stays_a_tie_even_when_only_one_has_the_season():
    """Having the season is a low bar — most shows have a season 1 — so it
    never picks between two series with the same name."""
    sonarr = _Sonarr(lookups={"Deadly Science": [
        tvdb_with(tvdb_id=1, seasons=(1, 2), network="Discovery"),
        tvdb_with(tvdb_id=2, seasons=(1,), network="PBS"),
    ]})

    out = manage.resolve_one(sonarr, cs_row(), read_seasons=True)

    assert out["tvdb_id"] is None
    assert "pick one by hand" in out["why"]


def test_the_network_tiebreak_runs_first_and_the_season_still_has_to_be_there():
    """The tiebreak is the one that already existed, and it is unchanged: it
    picks the CuriosityStream entry. That entry lacks the season, and the other
    one having it is not a reason to take the other one."""
    sonarr = _Sonarr(lookups={"Deadly Science": [
        tvdb_with(tvdb_id=1, seasons=(1,), network="CuriosityStream"),
        tvdb_with(tvdb_id=2, seasons=(1, 2), network="Discovery"),
    ]})

    out = manage.resolve_one(sonarr, cs_row(), read_seasons=True)

    assert out["tvdb_id"] is None
    assert "has no season 2" in out["why"]


def test_a_match_with_no_tvdb_id_carries_no_season_either():
    """Unresolved is unresolved: a season left on an entry with no series is a
    fact about nothing, and the next thing to read it would have to know that."""
    sonarr = _Sonarr(lookups={"Deadly Science": [{**tvdb_with(), "tvdbId": None}]})

    out = manage.resolve_one(sonarr, cs_row(), read_seasons=True)

    assert (out["tvdb_id"], out["season"]) == (None, None)
    assert out["why"] == "that TVDB match has no tvdbId"


def test_a_title_with_no_season_is_looked_up_exactly_as_before():
    sonarr = _Sonarr(lookups={"Deep Time": [tvdb_with("Deep Time", 808)]})

    out = manage.resolve_one(sonarr, cs_row("808", "Deep Time"), read_seasons=True)

    assert sonarr.lookups_asked == ["Deep Time"]
    assert out["tvdb_id"] == 808
    assert out["season"] is None
    assert out["looked_up"] is None
    assert "season_read" not in out


def test_an_unread_form_is_looked_up_whole():
    """Strictness end to end: "(Series 2)" is not a season as far as this is
    concerned, so the whole title goes to TVDB as it always did."""
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})

    out = manage.resolve_one(sonarr, cs_row(title="Deadly Science (Series 2)"),
                             read_seasons=True)

    assert sonarr.lookups_asked == ["Deadly Science (Series 2)"]
    assert out["tvdb_id"] is None
    assert "season_read" not in out


def test_iview_never_reads_a_season(monkeypatch):
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: {"title": "Foo (Season 2)", "kind": "series",
                                                  "episode_count": 6})
    sonarr = _Sonarr(lookups={"Foo": [tvdb_with("Foo", 42)]})

    out = manage.resolve_one(sonarr, row_for("foo", "Foo", exact=False), read_seasons=True)

    assert sonarr.lookups_asked == ["Foo (Season 2)"]
    assert out["tvdb_id"] is None
    assert "season_read" not in out


# ── the cache: reopened once, and nothing else touched ──────────────────────


def test_a_miss_cached_before_seasons_were_read_is_asked_again_once(tmp_path):
    """Without this, switching reading on changes nothing for two months: a
    miss is only asked about again after RESOLVE_RETRY_DAYS."""
    cfg = reading_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    report = report_of(cs_row(), resolved={"curiositystream:1234": old_miss()})

    manage.resolve(cfg, sonarr, report)
    manage.resolve(cfg, sonarr, report)

    assert sonarr.lookups_asked == ["Deadly Science"]
    entry = report["resolved"]["curiositystream:1234"]
    assert entry["season_read"] == 2
    assert (entry["as_read"]["tvdb_id"], entry["as_read"]["season"]) == (555, 2)
    assert report["absent"][0]["tvdb_id"] == 555
    assert report["absent"][0]["season"] == 2
    assert report["absent"][0]["looked_up"] == "Deadly Science"


def test_a_miss_that_stays_a_miss_is_not_asked_every_scan(tmp_path):
    cfg = reading_cfg(tmp_path)
    sonarr = _Sonarr()
    report = report_of(cs_row(), resolved={"curiositystream:1234": old_miss()})

    manage.resolve(cfg, sonarr, report)
    manage.resolve(cfg, sonarr, report)

    assert sonarr.lookups_asked == ["Deadly Science"]
    assert report["resolved"]["curiositystream:1234"]["season_read"] == 2


def test_a_cached_hit_is_never_reopened(tmp_path):
    """It was an exact match on the whole title, and nothing here improves on
    that."""
    cfg = reading_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    hit = {**old_miss(), "tvdb_id": 777, "tvdb_title": "Deadly Science (Season 2)", "why": ""}
    report = report_of(cs_row(), resolved={"curiositystream:1234": hit})

    manage.resolve(cfg, sonarr, report)

    assert sonarr.lookups_asked == []
    assert report["absent"][0]["tvdb_id"] == 777
    assert report["absent"][0]["season"] is None


def test_other_cached_misses_are_left_alone(tmp_path):
    """No wholesale invalidation: a miss on a title that names no season is
    exactly as settled as it was."""
    cfg = reading_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Deep Time": [tvdb_with("Deep Time", 808)]})
    report = report_of(cs_row("808", "Deep Time"),
                       resolved={"curiositystream:808": old_miss("Deep Time")})

    manage.resolve(cfg, sonarr, report)

    assert sonarr.lookups_asked == []


def test_iview_cached_misses_are_left_alone(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: asked.append(k) or {"title": "Foo (Season 2)",
                                                                     "kind": "series"})
    cfg = reading_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Foo": [tvdb_with("Foo", 42)]})
    report = report_of(row_for("foo", "Foo (Season 2)", exact=False),
                       resolved={"iview:foo": old_miss("Foo (Season 2)")})

    manage.resolve(cfg, sonarr, report)

    assert asked == [] and sonarr.lookups_asked == []


def test_nothing_is_reopened_while_reading_is_off(tmp_path):
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    report = report_of(cs_row(), resolved={"curiositystream:1234": old_miss()})

    manage.resolve(cfg_for(tmp_path), sonarr, report)

    assert sonarr.lookups_asked == []
    assert report["absent"][0]["why"] == MISS_WHY


def test_reopening_spends_the_budget_like_any_other_lookup(tmp_path):
    cfg = reading_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    report = report_of(cs_row(), resolved={"curiositystream:1234": old_miss()})

    manage.resolve(cfg, sonarr, report, budget=0)

    assert sonarr.lookups_asked == []
    assert "season_read" not in report["resolved"]["curiositystream:1234"], \
        "not asked, so still waiting to be"
    assert report["counts_by_kind"]["not_looked_up"] == 1


def test_a_reopen_that_fails_keeps_the_old_answer_and_tries_again(tmp_path):
    """A blocked minute must not become the answer — the same rule as every
    other lookup, and the reason the marker only goes on a real one."""

    class _Flaky(_Sonarr):
        def lookup(self, term):
            self.lookups_asked.append(term)
            if len(self.lookups_asked) == 1:
                raise RuntimeError("connection refused")
            return self.lookups.get(term, [])

    cfg = reading_cfg(tmp_path)
    sonarr = _Flaky(lookups={"Deadly Science": [tvdb_with()]})
    report = report_of(cs_row(), resolved={"curiositystream:1234": old_miss()})

    manage.resolve(cfg, sonarr, report)
    assert report["resolved"]["curiositystream:1234"] == old_miss() | {
        "at": report["resolved"]["curiositystream:1234"]["at"]}

    manage.resolve(cfg, sonarr, report)
    assert sonarr.lookups_asked == ["Deadly Science", "Deadly Science"]
    assert report["absent"][0]["tvdb_id"] == 555


def test_a_renamed_collection_is_asked_about_its_new_season(tmp_path):
    """The cached answer was for season 2. Keeping it for a title that now says
    season 3 would go on offering season 2 — once per distinct title."""
    cfg = reading_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with(seasons=(1, 2, 3))]})
    report = report_of(cs_row())
    manage.resolve(cfg, sonarr, report)

    renamed = report_of(cs_row(title="Deadly Science (Season 3)"), resolved=report["resolved"])
    manage.resolve(cfg, sonarr, renamed)
    manage.resolve(cfg, sonarr, renamed)

    assert sonarr.lookups_asked == ["Deadly Science", "Deadly Science"]
    assert renamed["absent"][0]["season"] == 3


def test_a_collection_that_stops_naming_its_season_is_asked_about_whole(tmp_path):
    cfg = reading_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    report = report_of(cs_row())
    manage.resolve(cfg, sonarr, report)

    renamed = report_of(cs_row(title="Deadly Science"), resolved=report["resolved"])
    manage.resolve(cfg, sonarr, renamed)
    manage.resolve(cfg, sonarr, renamed)

    assert sonarr.lookups_asked == ["Deadly Science", "Deadly Science"]
    assert renamed["absent"][0]["tvdb_id"] == 555
    assert renamed["absent"][0]["season"] is None, "a season the title no longer states"


def test_an_old_cache_entry_still_loads_into_a_row(tmp_path):
    """A resolution cached before any of this has neither field. It means what
    it always meant: no season."""
    old_hit = {"kind": "series", "title": "Hard Quiz", "tvdb_id": 555,
               "tvdb_title": "Hard Quiz", "year": 2016, "network": "ABC TV", "why": "",
               "at": manage._now()}
    report = report_of(row_for(), resolved={"iview:hard-quiz": old_hit})

    manage.resolve(cfg_for(tmp_path), _Sonarr(), report)

    row = report["absent"][0]
    assert row["tvdb_id"] == 555
    assert row["season"] is None and row["looked_up"] is None


@pytest.mark.parametrize("reading", [True, False])
@pytest.mark.parametrize("entry", [
    {**old_miss(), "as_read": "x"},
    {**old_miss(), "as_read": ["tvdb_id", 555]},
    "x",
    5,
    ["kind", "series"],
], ids=["as_read-str", "as_read-list", "str", "int", "list"])
def test_a_cache_entry_that_cannot_be_read_is_asked_about_again(tmp_path, entry, reading):
    """Hand-edited or half-written. Every scan used to stop on it, an
    AttributeError before the report was written, so last_scan never moved
    and the loop walked the whole catalogue again next cycle, and the one
    after. It's treated as never having been asked, which it might as well
    have been, and its answer replaces it."""
    cfg = cfg_for(tmp_path, read_seasons=reading)
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()],
                              "Deadly Science (Season 2)": []})
    report = report_of(cs_row(), resolved={"curiositystream:1234": entry})

    manage.resolve(cfg, sonarr, report)

    assert len(sonarr.lookups_asked) == 1
    assert isinstance(report["resolved"]["curiositystream:1234"], dict)
    assert report["absent"][0]["tvdb_id"] == (555 if reading else None)


def test_switching_reading_off_unresolves_what_it_read(tmp_path):
    """Off has to mean off: a season read while it was on is otherwise cached
    for good, and would go on being offered — and written by auto_source —
    after somebody switched the feature off. The answer stays in the cache, so
    switching back on costs nothing."""
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    report = report_of(cs_row())
    manage.resolve(reading_cfg(tmp_path), sonarr, report)
    assert report["absent"][0]["season"] == 2, "precondition: it was read"

    off = report_of(cs_row(), resolved=report["resolved"])
    manage.resolve(cfg_for(tmp_path), sonarr, off)

    row = off["absent"][0]
    assert (row["tvdb_id"], row["season"], row["looked_up"]) == (None, None, None)
    assert "read_seasons" in row["why"]
    assert off["resolved"]["curiositystream:1234"]["as_read"]["tvdb_id"] == 555, \
        "the answer is kept"
    assert manage.addable(off["absent"]) == []

    on_again = report_of(cs_row(), resolved=off["resolved"])
    manage.resolve(reading_cfg(tmp_path), sonarr, on_again)
    assert on_again["absent"][0]["season"] == 2
    assert sonarr.lookups_asked == ["Deadly Science"], "no second lookup for either switch"


def test_switching_reading_off_unresolves_a_read_miss_too(tmp_path):
    """A miss has nothing to offer, but its why is what `scan --all` prints,
    and a reason about season 2 is wrong for a title that is looked up whole."""
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with(seasons=(1,))]})
    report = report_of(cs_row())
    manage.resolve(reading_cfg(tmp_path), sonarr, report)
    assert "has no season 2" in report["absent"][0]["why"], "precondition: a read miss"

    off = report_of(cs_row(), resolved=report["resolved"])
    manage.resolve(cfg_for(tmp_path), sonarr, off)

    assert off["absent"][0]["why"] == manage.READING_OFF
    assert off["absent"][0]["looked_up"] is None
    assert sonarr.lookups_asked == ["Deadly Science"]


def test_with_reading_off_a_collection_that_stops_naming_its_season_is_looked_up_whole(tmp_path):
    """Off withdraws what was read, because the title still names a season
    nobody is reading. A title that names none is not that: it is looked up
    whole, like any other, once."""
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    report = report_of(cs_row())
    manage.resolve(reading_cfg(tmp_path), sonarr, report)

    renamed = report_of(cs_row(title="Deadly Science"), resolved=report["resolved"])
    for _ in range(3):
        manage.resolve(cfg_for(tmp_path), sonarr, renamed)

    assert sonarr.lookups_asked == ["Deadly Science", "Deadly Science"]
    row = renamed["absent"][0]
    assert (row["tvdb_id"], row["season"], row["why"]) == (555, None, "")


@pytest.mark.parametrize("reading", [True, False])
def test_a_read_hit_is_settled_however_old_it_is(tmp_path, reading):
    """Its top-level tvdb_id is None on purpose (see manage._kept), so it looks
    like a miss to anything that doesn't look under as_read. Taken for one, it
    would be looked up again on every scan past RESOLVE_RETRY_DAYS — and with
    reading off, looked up whole and replaced by the miss, so switching back
    on would cost a lookup per title after all."""
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    report = report_of(cs_row())
    manage.resolve(reading_cfg(tmp_path), sonarr, report)
    entry = report["resolved"]["curiositystream:1234"]
    assert entry["tvdb_id"] is None and entry["as_read"]["tvdb_id"] == 555, \
        "precondition: a read hit, kept where an older build can't believe it"
    old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=manage.RESOLVE_RETRY_DAYS + 1)
    entry["at"] = old.isoformat(timespec="seconds")

    later = report_of(cs_row(), resolved=report["resolved"])
    manage.resolve(cfg_for(tmp_path, read_seasons=reading), sonarr, later)

    assert sonarr.lookups_asked == ["Deadly Science"], "no second lookup"
    assert later["resolved"]["curiositystream:1234"]["as_read"]["tvdb_id"] == 555
    assert later["absent"][0]["tvdb_id"] == (555 if reading else None)


# What every build before this one copies off a cache entry onto a row
# , and it takes a tvdb_id there as settled for good.
_BEFORE_SEASONS = ("kind", "tvdb_id", "tvdb_title", "year", "network", "why")


def test_what_is_read_off_a_title_is_cached_where_an_older_build_cannot_believe_it(tmp_path):
    """Rolling the code back must not leave the old code believing an answer it
    could never have given: it would offer the collection as a CuriosityStream
    source with no season, and auto_source would write it unattended. So the
    read answer is kept beside those fields, and they say what an older build
    (and this one, with reading off) should: nothing was believed."""
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    report = report_of(cs_row())
    manage.resolve(reading_cfg(tmp_path), sonarr, report)
    assert report["absent"][0]["tvdb_id"] == 555, "precondition: it was read"

    entry = report["resolved"]["curiositystream:1234"]
    assert {k: entry.get(k) for k in _BEFORE_SEASONS} == {
        "kind": "series", "tvdb_id": None, "tvdb_title": None, "year": None,
        "network": None, "why": manage.READING_OFF}


# ── the scan: matching a collection to the show Sonarr has ──────────────────


def test_a_season_collection_is_not_in_sonarr_by_its_name_without_the_season():
    """Matching against the library is exactly as strict as it was: "(Season
    2)" is not a disambiguator. What the name without it matches is written
    down beside the row instead — see the scan tests below."""
    slugs, titles = manage._sonarr_index([series("Deadly Science", tvdb_id=555)])

    assert manage.in_sonarr(cs_show(), slugs, titles) is None
    assert manage._named_without_season(cs_show(), titles, True)["tvdbId"] == 555


def test_the_exact_title_is_matched_exactly_as_before():
    slugs, titles = manage._sonarr_index([series("Deadly Science", tvdb_id=8),
                                          series("Deadly Science (Season 2)", tvdb_id=7)])

    assert manage.in_sonarr(cs_show(), slugs, titles)["tvdbId"] == 7


def test_only_a_title_that_is_read_is_named_without_its_season():
    slugs, titles = manage._sonarr_index([series("Deadly Science", tvdb_id=555)])

    assert manage._named_without_season(show("deadly-science-season-2",
                                             "Deadly Science (Season 2)", exact=True),
                                        titles, True) is None
    assert manage._named_without_season(cs_show(), titles, False) is None
    assert manage._named_without_season(cs_show("808", "Deadly Science"), titles, True) is None


def scan_cfg(tmp_path, *specs, **kw):
    return tracked_cfg(tmp_path, *specs, platforms=["curiositystream"], **kw)


def test_with_reading_off_a_season_collection_is_absent_as_before(tmp_path, monkeypatch):
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", catalogue_of(cs_show()))
    sonarr = _Sonarr(existing=[in_sonarr()], lookups={"Deadly Science": [tvdb_with()]})

    report = manage.scan(scan_cfg(tmp_path), sonarr, resolve_budget=-1)

    assert [r["key"] for r in report["absent"]] == ["1234"]
    assert report["candidates"] == []
    assert sonarr.lookups_asked == ["Deadly Science (Season 2)"]


def test_a_collection_of_a_series_curiositystream_already_fetches_is_not_offered(
        tmp_path, monkeypatch):
    """Nothing may offer a season a config entry already fetches. Sonarr has the
    show, config.yml fetches it from CuriosityStream, so this collection is not
    a source — the same "already fetched from here" as any other show — and
    not an add, because Sonarr has what it resolved to (see
    test_nothing_is_offered_as_an_add_for_a_series_sonarr_has). Offering it as a
    second CuriosityStream source would take tracking which seasons each entry
    covers; it is deliberately not offered."""
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", catalogue_of(cs_show()))
    cfg = scan_cfg(tmp_path, spec(555, "curiositystream", address="series"),
                   read_seasons=True)
    sonarr = _Sonarr(existing=[in_sonarr()], lookups={"Deadly Science": [tvdb_with()]})

    report = manage.scan(cfg, sonarr, resolve_budget=-1)

    assert report["candidates"] == []
    assert [(r["key"], r["tvdb_id"], r["for_tvdb_id"]) for r in report["absent"]] == [
        ("1234", 555, 555)]
    assert manage.sourceable(report, library(in_sonarr()), manage.tracked_sources(cfg)) == []


def test_a_collection_of_a_series_nothing_fetches_is_offered_with_its_season(
        tmp_path, monkeypatch):
    """The positive path, end to end: scan, resolve, offer, entry."""
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", catalogue_of(cs_show()))
    cfg = scan_cfg(tmp_path, read_seasons=True)
    sonarr = _Sonarr(existing=[in_sonarr()], lookups={"Deadly Science": [tvdb_with()]})

    report = manage.scan(cfg, sonarr, resolve_budget=-1)
    offers = manage.sourceable(report, library(in_sonarr()), manage.tracked_sources(cfg))

    assert [(o["key"], o["season"], o["for_tvdb_id"], o["tracked"]) for o in offers] == [
        ("1234", 2, 555, False)]
    assert manage.source_entry(offers[0]) == {"type": "curiositystream", "series": "1234",
                                              "season": 2}


def test_a_name_match_and_a_lookup_that_disagree_still_refuse(tmp_path, monkeypatch):
    """The name without its season can only add a check, never remove one.
    Sonarr has a "Deadly Science" (555) and, under another name, the series TVDB
    resolves the collection to (999). The name says one, the lookup the other:
    refused, as would-i-lie-to-you is. (Not an add either, because Sonarr has
    999 — see test_a_collection_the_name_match_disagrees_with_is_on_no_list.)"""
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", catalogue_of(cs_show()))
    cfg = scan_cfg(tmp_path, read_seasons=True)
    have = [in_sonarr(tvdb_id=555), in_sonarr("Something Else Entirely", tvdb_id=999)]
    sonarr = _Sonarr(existing=have, lookups={"Deadly Science": [tvdb_with(tvdb_id=999)]})

    report = manage.scan(cfg, sonarr, resolve_budget=-1)

    row, = report["absent"]
    assert (row["for_tvdb_id"], row["tvdb_id"]) == (555, 999), "precondition: they disagree"
    assert manage.sourceable(report, library(*have), manage.tracked_sources(cfg)) == []
    unnamed = {k: v for k, v in row.items() if k not in ("for_tvdb_id", "for_title")}
    assert [o["key"] for o in manage.sourceable({"absent": [unnamed]}, library(*have), {})] == [
        "1234"], "and the name match is the whole of the refusal: the lookup alone offers it"


def test_a_new_season_of_a_show_sonarr_has_is_not_an_arrival(tmp_path, monkeypatch):
    """"New Shows from your Sources" means not in Sonarr. Season 2 of a show it has
    is not that."""
    def two_scans(cfg):
        monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream",
                            catalogue_of(cs_show("1001", "Deadly Science (Season 1)")))
        manage.scan(cfg, _Sonarr(existing=[in_sonarr()]), resolve_budget=0)
        monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream",
                            catalogue_of(cs_show("1001", "Deadly Science (Season 1)"),
                                         cs_show("1002", "Deadly Science (Season 2)")))
        return manage.scan(cfg, _Sonarr(existing=[in_sonarr()]), resolve_budget=0)

    assert [r["key"] for r in two_scans(scan_cfg(tmp_path / "off"))["arrivals"]] == ["1002"], \
        "precondition: without reading, it arrives"
    assert two_scans(scan_cfg(tmp_path / "on", read_seasons=True))["arrivals"] == []


def _wild_australia():
    """Sonarr has ABC's "Wild Australia". CuriosityStream's "Wild Australia
    (Season 2)" is CuriosityStream's own show of that name, which Sonarr lacks:
    TVDB has both, and the network tiebreak picks CuriosityStream's."""
    abc = in_sonarr("Wild Australia", tvdb_id=100, seasons=(1,))
    sonarr = _Sonarr(existing=[abc], lookups={"Wild Australia": [
        tvdb_with("Wild Australia", 100, seasons=(1,), network="ABC TV"),
        tvdb_with("Wild Australia", 200, seasons=(1, 2))]})
    return abc, sonarr


@pytest.mark.parametrize("fetched_from", [(), ("curiositystream",)])
def test_a_collection_named_like_a_sonarr_series_it_is_not_is_still_addable(
        tmp_path, monkeypatch, fetched_from):
    """The name without its season matching something in Sonarr is not Sonarr
    having it. Treated as if it were, the row went nowhere: not addable, since
    it wasn't absent, and not a source, since Sonarr lacks what it resolves to
    — or dropped before it was ever looked up, where CuriosityStream already
    fetches the series the name matched."""
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream",
                        catalogue_of(cs_show("777", "Wild Australia (Season 2)")))
    specs = [spec(100, *fetched_from, address="series")] if fetched_from else []
    cfg = scan_cfg(tmp_path, *specs, read_seasons=True)
    abc, sonarr = _wild_australia()

    report = manage.scan(cfg, sonarr, resolve_budget=-1)

    assert [(r["key"], r["tvdb_id"], r["season"]) for r in manage.addable(report["absent"])] == [
        ("777", 200, 2)]
    assert manage.sourceable(report, library(abc), manage.tracked_sources(cfg)) == []


def test_a_collection_of_a_series_sonarr_has_is_not_counted_addable(tmp_path, monkeypatch,
                                                                     capsys, caplog):
    """It is in `absent` only so that a lookup landing on some other series can
    be an Add. Landing on the one its name matched, it is a season of a series
    Sonarr has, and the CLI and the scan's log line counting it as addable
    disagreed with /manage's "Add from sources &middot; 0". Counted apart instead, so the
    figures still add up to the rows they are of."""
    import logging

    from reefarr import __main__ as cli

    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", catalogue_of(cs_show()))
    cfg = scan_cfg(tmp_path, spec(555, "curiositystream", address="series"),
                   read_seasons=True)
    sonarr = _Sonarr(existing=[in_sonarr()], lookups={"Deadly Science": [tvdb_with()]})
    args = types.SimpleNamespace(config=str(tmp_path / "config.yml"), platforms=None,
                                 all=False, resolve_all=True)

    with caplog.at_level(logging.INFO, logger="reefarr.manage"):
        assert cli.cmd_scan(cfg, sonarr, args) == 0

    report = manage.read_state(cfg.manage.state_file)
    assert [(r["tvdb_id"], r["for_tvdb_id"]) for r in report["absent"]] == [(555, 555)], \
        "precondition: the name and the lookup agree"
    assert report["counts_by_kind"]["addable"] == 0
    assert report["counts_by_kind"]["season_of_a_sonarr_series"] == 1
    out = " ".join(capsys.readouterr().out.split())
    assert ("of the 1 not in Sonarr: 0 addable, 0 films (Sonarr holds television), "
            "0 need a human, 1 turns out to be a season of a series Sonarr has") in out
    assert any("1 not in Sonarr (addable: 0," in r.getMessage()
               and "season_of_a_sonarr_series: 1" in r.getMessage() for r in caplog.records)


def test_two_collections_of_a_series_sonarr_has_are_counted_in_the_plural(tmp_path,
                                                                           monkeypatch, capsys):
    """The figure sits in a line headed "not in Sonarr", so it says why a row on
    that list is a series Sonarr has — the lookup turned it up — and it agrees
    with its number. "2 a season of a series Sonarr has" did neither."""
    from reefarr import __main__ as cli

    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream",
                        catalogue_of(cs_show("1001", "Deadly Science (Season 1)"),
                                     cs_show("1002", "Deadly Science (Season 2)")))
    cfg = scan_cfg(tmp_path, spec(555, "curiositystream", address="series"),
                   read_seasons=True)
    sonarr = _Sonarr(existing=[in_sonarr()], lookups={"Deadly Science": [tvdb_with()]})
    args = types.SimpleNamespace(config=str(tmp_path / "config.yml"), platforms=None,
                                 all=False, resolve_all=True)

    assert cli.cmd_scan(cfg, sonarr, args) == 0

    assert manage.read_state(cfg.manage.state_file)["counts_by_kind"][
        "season_of_a_sonarr_series"] == 2, "precondition: both landed on the name match"
    out = " ".join(capsys.readouterr().out.split())
    assert ("of the 2 not in Sonarr: 0 addable, 0 films (Sonarr holds television), "
            "0 need a human, 2 turn out to be seasons of series Sonarr has") in out


def test_with_reading_off_the_breakdown_line_is_what_it_always_was(tmp_path, monkeypatch,
                                                                    capsys):
    """No figure of none: the line ends where it did before any of this."""
    from reefarr import __main__ as cli

    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream",
                        catalogue_of(cs_show("1001", "Deadly Science (Season 1)"),
                                     cs_show("1002", "Deadly Science (Season 2)")))
    cfg = scan_cfg(tmp_path, spec(555, "curiositystream", address="series"))
    sonarr = _Sonarr(existing=[in_sonarr()], lookups={"Deadly Science": [tvdb_with()]})
    args = types.SimpleNamespace(config=str(tmp_path / "config.yml"), platforms=None,
                                 all=False, resolve_all=True)

    assert cli.cmd_scan(cfg, sonarr, args) == 0

    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("of the ")]
    assert lines == ["of the 2 not in Sonarr: 0 addable, 0 films (Sonarr holds television), "
                     "2 need a human"]


def test_the_cli_names_the_season_a_row_would_write(tmp_path, monkeypatch, capsys):
    """The page puts the season beside every button that writes one, because a
    season is what makes a wrong attach claim every episode by number. The CLI
    lists the same rows, so it says the same thing: on the offer, and on the
    row under --all."""
    from reefarr import __main__ as cli

    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", catalogue_of(cs_show()))
    cfg = scan_cfg(tmp_path, read_seasons=True)
    sonarr = _Sonarr(existing=[in_sonarr()], lookups={"Deadly Science": [tvdb_with()]})
    args = types.SimpleNamespace(config=str(tmp_path / "config.yml"), platforms=None,
                                 all=True, resolve_all=True)

    assert cli.cmd_scan(cfg, sonarr, args) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert ("Deadly Science season 2 — on curiositystream: nothing fetches it at all yet"
            " — https://example.invalid/1234") in out
    assert "Deadly Science (Season 2) -> tvdb 555 (Deadly Science 2019) season 2" in out


@pytest.mark.parametrize("row, said", [
    (offer("1234", 2), " season 2"),
    (cs_row(tvdb_id=555, tvdb_title="Deadly Science"), ""),   # read nothing: writes none
    (row_for(tvdb_id=555, season=2), ""),   # iview takes no season, so none is written
])
def test_the_cli_says_a_season_only_where_one_would_be_written(row, said):
    """Asked of source_entry, the one place a season gets into config.yml, so a
    season on a row whose source takes none is not claimed as written."""
    from reefarr import __main__ as cli

    assert cli._written_season(row) == said


def test_the_count_counts_every_other_row_exactly_as_before():
    """A lookup that lands somewhere other than the name match is an Add (see
    the Wild Australia test above); a row with no name match is untouched."""
    rows = [cs_row("1", tvdb_id=200, for_tvdb_id=100), row_for(tvdb_id=555),
            row_for(kind="feature", why="a film"), row_for(), row_for(kind="series", why="tie"),
            cs_row("2", for_tvdb_id=555), cs_row("3", tvdb_id=555, for_tvdb_id=555)]

    assert manage.tally(rows) == {"addable": 2, "films": 1, "needs_a_human": 1,
                                  "not_looked_up": 2, "season_of_a_sonarr_series": 1,
                                  "another_collection": 0}
    assert [r["key"] for r in manage.addable(rows)] == ["1", "hard-quiz"]


# ── writing it: every writer goes through source_entry ──────────────────────


def test_a_season_goes_into_the_curiositystream_entry():
    assert manage.source_entry(cs_row(season=2)) == {"type": "curiositystream",
                                                     "series": "1234", "season": 2}


@pytest.mark.parametrize("platform, address", [("iview", "show"), ("youtube", "url")])
def test_iview_and_youtube_entries_never_get_a_season(platform, address):
    """Both swallow options they don't know, so the entry would load and the
    season would do nothing — which is worse than not writing it."""
    row = row_for("x", "X (Season 2)", platform=platform, season=2)
    assert manage.source_entry(row) == {"type": platform, address: "x"}


def test_an_old_row_writes_the_entry_it_always_did():
    assert manage.source_entry(cs_row()) == {"type": "curiositystream", "series": "1234"}


def test_a_season_stored_as_text_is_written_as_a_number():
    """config.yml is read back through int() anyway; a quoted "2" in it would
    be a hand-edit waiting to be misread."""
    assert manage.source_entry(cs_row(season="2"))["season"] == 2


@pytest.mark.parametrize("season", ["two", "0", -1, 2.5, [2], {"n": 2}])
def test_a_stored_season_nobody_can_read_is_neither_written_nor_offered(season):
    """The stored scan is a JSON file somebody can edit. A season in it that
    isn't a whole number from 1 up used to be int()'d on the way to the page,
    and "two" took /manage down with a ValueError. It isn't a season anybody
    could number episodes by, and a source offered with it — or without it —
    would be a guess at what the scan meant."""
    row = offer("1001", 2, tvdb_id=555, for_tvdb_id=555) | {"season": season}

    assert "season" not in manage.source_entry(row)
    # taken off, and outranking nothing: left in the group it is a member with
    # no readable season, so no season in it is the lowest, `keep` is None and
    # every readable row is outranked by the one thing nobody can act on
    assert manage.outranked([row, offer("1002", 3, tvdb_id=555)]) == {("curiositystream", "1001")}
    assert manage.sourceable(report_of(row, group="candidates"),
                             library(in_sonarr()), {555: {"iview"}}) == []


def test_a_stored_season_nobody_can_read_does_not_take_the_manage_page_down(
        reading_client, tmp_path):
    client, _, _ = reading_client
    _sonarr_has(1)
    _manage_state(tmp_path / "manage.json",
                  absent=[_collection("5001", "two", tvdb_id=777),
                          _collection("5002", 3, tvdb_id=777)],
                  candidates=[_candidate("5003", "two")])

    assert client.get("/manage").status_code == 200


def test_the_detail_says_which_season_was_written(tmp_path):
    """The detail is what every log and the page's record of auto_source quote,
    and the season is the part of the entry most worth checking."""
    config_path = config_for(tmp_path)

    wired, detail = manage.wire_alternate(config_path, 12, cs_row(season=2))

    assert (wired, detail) == (True, "curiositystream 1234 season 2")
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 12)
    assert dict(entry["sources"][-1]) == {"type": "curiositystream", "series": "1234",
                                          "season": 2}


def test_adding_a_season_collection_adds_the_show_and_writes_its_season(tmp_path):
    cfg = addable_cfg(tmp_path, read_seasons=True)
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})

    outcome = manage.add_to_sonarr(cfg, sonarr, offer("1234", 2), config_path=config_path)

    assert outcome["ok"] is True, outcome["detail"]
    assert sonarr.lookups_asked == ["Deadly Science"]
    assert sonarr.added[0]["tvdbId"] == 555
    assert outcome["detail"] == "added to Sonarr, fetching from curiositystream 1234 season 2"
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 555)
    assert [dict(s) for s in entry["sources"]] == [
        {"type": "curiositystream", "series": "1234", "season": 2}]


@pytest.mark.parametrize("seasons", [(1,), (1, 3), (2019, 2020)])
def test_an_add_is_refused_when_tvdb_has_lost_the_season(tmp_path, seasons):
    """Checked before anything is added or written, so the refusal changes
    nothing — in Sonarr or in config.yml."""
    cfg = addable_cfg(tmp_path, read_seasons=True)
    config_path = config_for(tmp_path)
    before = config_path.read_bytes()
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with(seasons=seasons)]})

    outcome = manage.add_to_sonarr(cfg, sonarr, offer("1234", 2), config_path=config_path)

    assert outcome["ok"] is False
    assert "has no season 2" in outcome["detail"]
    assert sonarr.added == []
    assert config_path.read_bytes() == before


def test_an_add_reads_the_season_off_the_title_for_a_row_stored_without_one(tmp_path):
    """The season written is the one read and checked just now, so a row from a
    report written before any of this still gets it."""
    cfg = addable_cfg(tmp_path, read_seasons=True)
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    old = cs_row(real_title="Deadly Science (Season 2)")

    outcome = manage.add_to_sonarr(cfg, sonarr, old, config_path=config_path)

    assert outcome["ok"] is True, outcome["detail"]
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 555)
    assert entry["sources"][0]["season"] == 2


def test_an_add_is_refused_when_the_title_says_another_season_than_the_page_did(tmp_path):
    """The page showed "season 3" beside the button. Writing season 2 instead
    would be the same surprise as the series shifting under the page, and gets
    the same answer: nothing asked, added or written."""
    cfg = addable_cfg(tmp_path, read_seasons=True)
    config_path = config_for(tmp_path)
    before = config_path.read_bytes()
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with(seasons=(1, 2, 3))]})
    listed = cs_row(real_title="Deadly Science (Season 2)", tvdb_id=555, season=3)

    outcome = manage.add_to_sonarr(cfg, sonarr, listed, config_path=config_path)

    assert outcome["ok"] is False
    assert outcome["detail"] == ("this was listed as season 3, but its title now says "
                                 "season 2 — look again")
    assert sonarr.lookups_asked == [] and sonarr.added == []
    assert config_path.read_bytes() == before


def test_an_add_with_reading_off_looks_the_title_up_whole(tmp_path):
    """The same setting as the scan."""
    cfg = addable_cfg(tmp_path)
    config_path = config_for(tmp_path)
    before = config_path.read_bytes()
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})

    outcome = manage.add_to_sonarr(cfg, sonarr, cs_row(real_title="Deadly Science (Season 2)"),
                                   config_path=config_path)

    assert sonarr.lookups_asked == ["Deadly Science (Season 2)"]
    assert outcome["ok"] is False
    assert sonarr.added == []
    assert config_path.read_bytes() == before


def test_an_offer_drawn_while_reading_was_on_is_refused_once_it_is_off(tmp_path):
    """A tab left open from before the switch. The button said "season 2", and
    with the setting off there is no season 2 to write — so nothing is."""
    cfg = addable_cfg(tmp_path)
    config_path = config_for(tmp_path)
    before = config_path.read_bytes()
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})

    outcome = manage.add_to_sonarr(cfg, sonarr, offer("1234", 2), config_path=config_path)

    assert outcome["ok"] is False
    assert outcome["detail"] == ("this was listed as season 2, but manage.read_seasons is "
                                 "off now — look again")
    assert sonarr.lookups_asked == [] and sonarr.added == []
    assert config_path.read_bytes() == before


def test_an_add_is_refused_when_the_title_no_longer_names_the_season_listed(tmp_path):
    cfg = addable_cfg(tmp_path, read_seasons=True)
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with()]})
    listed = cs_row(real_title="Deadly Science", tvdb_id=555, season=2)

    outcome = manage.add_to_sonarr(cfg, sonarr, listed, config_path=config_for(tmp_path))

    assert outcome["detail"] == ("this was listed as season 2, but its title no longer "
                                 "names a season — look again")
    assert sonarr.added == []


def test_an_iview_add_never_writes_a_season(tmp_path):
    cfg = addable_cfg(tmp_path, read_seasons=True)
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Foo (Season 2)": [tvdb_with("Foo (Season 2)", 42)]})
    row = row_for("foo", "Foo (Season 2)", real_title="Foo (Season 2)", season=2)

    outcome = manage.add_to_sonarr(cfg, sonarr, row, config_path=config_path)

    assert outcome["ok"] is True, outcome["detail"]
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 42)
    assert [dict(s) for s in entry["sources"]] == [{"type": "iview", "show": "foo"}]


def test_auto_source_leaves_a_season_read_off_a_title_for_a_person(tmp_path):
    """The one writer with nobody watching, and a season is the one thing it
    can't be trusted to write. The bar — TVDB's series has that season — is no
    bar at all for a "(Season 1)", nothing checks that CuriosityStream numbers
    its seasons the way TVDB does, and a season entry claims every episode by
    number, so a wrong one imports another show. The offer stays on the page,
    one collection per series, for somebody to press."""
    cfg = tracked_cfg(tmp_path, spec(12, "iview"), auto_source=True, read_seasons=True)
    config_path = config_for(tmp_path)
    before = config_path.read_bytes()
    report = report_of(offer("1002", 2, tvdb_id=12, for_tvdb_id=12),
                       offer("1001", 1, tvdb_id=12, for_tvdb_id=12), group="candidates")
    sonarr = _Sonarr(existing=[in_sonarr(tvdb_id=12)])

    assert manage.auto_source(cfg, sonarr, report, config_path) == []

    assert config_path.read_bytes() == before
    assert "sourced" not in report
    assert [(r["key"], r["season"]) for r in manage.sourceable(
        report, library(in_sonarr(tvdb_id=12)), manage.tracked_sources(cfg))] == [("1001", 1)], \
        "still offered, for a person to press"


def test_a_season_left_for_a_person_does_not_take_a_plain_rows_place(tmp_path, monkeypatch):
    """Left out before the cap is counted, so a season collection that sorts
    first can't hold a plain source back a week."""
    monkeypatch.setattr(manage, "MAX_AUTO_SOURCES", 1)
    cfg = tracked_cfg(tmp_path, spec(12, "iview"), auto_source=True, read_seasons=True)
    config_path = config_for(tmp_path)
    plain = cs_row("2001", "Zoo Keepers", tvdb_id=13, for_tvdb_id=13, kind="series",
                   tvdb_title="Zoo Keepers", real_title="Zoo Keepers")
    report = report_of(offer("1001", 1, tvdb_id=12, for_tvdb_id=12, title="Aardvarks"), plain,
                       group="candidates")
    sonarr = _Sonarr(existing=[in_sonarr("Aardvarks", tvdb_id=12),
                               in_sonarr("Zoo Keepers", tvdb_id=13)])

    outcomes = manage.auto_source(cfg, sonarr, report, config_path)

    assert [(o["ok"], o["detail"]) for o in outcomes] == [(True, "curiositystream 2001")]
    entries = {e["tvdb_id"]: [dict(s) for s in e["sources"]] for e in written(config_path)}
    assert entries[12] == [{"type": "iview", "show": "planet-america"}]
    assert entries[13] == [{"type": "curiositystream", "series": "2001"}]


def test_auto_source_writes_nothing_read_while_on_once_reading_is_off(tmp_path, monkeypatch):
    """On, then off, then a scan: the unattended writer is the one place "off"
    matters most, and what the last scan with it on read is exactly what it
    would otherwise go on writing."""
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", catalogue_of(cs_show()))
    config_path = config_for(tmp_path)
    before = config_path.read_bytes()
    tracked = spec(555, "iview")
    sonarr = _Sonarr(existing=[in_sonarr()], lookups={"Deadly Science": [tvdb_with()]})

    on = scan_cfg(tmp_path, tracked, read_seasons=True)
    report = manage.scan(on, sonarr, resolve_budget=-1)
    assert [(o["key"], o["season"]) for o in manage.sourceable(
        report, library(in_sonarr()), manage.tracked_sources(on))] == [("1234", 2)], \
        "precondition: with reading on it is an offer"

    off = scan_cfg(tmp_path, tracked, auto_source=True)
    report = manage.scan(off, sonarr, resolve_budget=-1)

    assert manage.auto_source(off, sonarr, report, config_path) == []
    assert config_path.read_bytes() == before
    assert sonarr.lookups_asked == ["Deadly Science"], "and switching off cost no lookup"


class _SeriesListFailsOnce(_Sonarr):
    """Sonarr failing the scan's call for the series list, then answering
    auto_source's a moment later — which is all a flaky cycle needs."""

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.failed = False

    def all_series(self):
        if not self.failed:
            self.failed = True
            raise RuntimeError("connection refused")
        return self.existing


TRACKED_555_YML = """series:
  - tvdb_id: 555
    sources:
      - type: iview
        show: deadly-science
"""


def test_auto_source_on_a_stored_report_believes_only_what_the_setting_does(
        tmp_path, monkeypatch):
    """A scan Sonarr fails hands back the stored report untouched, so nothing
    in it was withdrawn: it is the last scan's reading, from when the setting
    was on. auto_source runs on it straight after, with nobody watching."""
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", catalogue_of(cs_show()))
    config_path = _cs_config(tmp_path, TRACKED_555_YML)
    before = config_path.read_bytes()
    tracked = spec(555, "iview")
    manage.scan(scan_cfg(tmp_path, tracked, read_seasons=True),
                _Sonarr(existing=[in_sonarr()], lookups={"Deadly Science": [tvdb_with()]}),
                resolve_budget=-1)

    off = scan_cfg(tmp_path, tracked, auto_source=True)
    sonarr = _SeriesListFailsOnce(existing=[in_sonarr()])
    report = manage.scan(off, sonarr)
    assert any(r.get("season") == 2 for r in report["absent"] + report["candidates"]), \
        "precondition: the scan fell back to what the last one stored"

    assert manage.auto_source(off, sonarr, report, config_path) == []
    assert config_path.read_bytes() == before


def test_auto_source_with_reading_off_writes_no_series_found_by_reading_a_title(tmp_path):
    """believed() withdraws the whole of a read answer, the series as well as
    the season: with reading off, the series was only found by looking up a
    name nobody asked for. auto_source's season filter catches a read row that
    kept its season, so this is one that didn't. The stored scan is JSON, and a
    hand edit that drops a season leaves the row saying it was read."""
    cfg = tracked_cfg(tmp_path, spec(12, "iview"), auto_source=True)
    config_path = config_for(tmp_path)
    before = config_path.read_bytes()
    report = report_of({**offer("1002", 2, tvdb_id=12, for_tvdb_id=12), "season": None},
                       group="candidates")
    assert [r["key"] for r in manage.sourceable(
        report, library(in_sonarr(tvdb_id=12)), manage.tracked_sources(cfg))] == ["1002"], \
        "precondition: taken as it stands, it's an offer with no season on it"

    assert manage.auto_source(cfg, _Sonarr(existing=[in_sonarr(tvdb_id=12)]), report,
                              config_path) == []
    assert config_path.read_bytes() == before


# ── what makes two entries the same one ─────────────────────────────────────
#
# configwriter's duplicate refusal reads config.yml as it is now, where the
# offer was worked out from the config a scan loaded at the start of its cycle.
# A hand-written entry for a collection, added in between, must still stop
# the scan writing the same collection again with a season on it.

CS_CONFIG_YML = """# a hand-written comment
series:
  - tvdb_id: 12
    sources:
      - type: iview
        show: planet-america
      - type: curiositystream
        series: "1234"
"""


def _cs_config(tmp_path, text=CS_CONFIG_YML):
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf-8")
    return path


def test_a_collection_already_listed_without_a_season_is_not_listed_again_with_one(tmp_path):
    config_path = _cs_config(tmp_path)
    before = config_path.read_bytes()

    wired, detail = manage.wire_alternate(config_path, 12, cs_row(season=2))

    assert wired is False
    assert "already fetches from curiositystream at that address" in detail
    assert config_path.read_bytes() == before


def test_a_collection_already_listed_as_another_season_is_not_listed_again(tmp_path):
    """One collection is one season. Two entries for it that disagree about
    which is not a second source, it is a contradiction in config.yml."""
    config_path = _cs_config(tmp_path, CS_CONFIG_YML + "        season: 1\n")
    before = config_path.read_bytes()

    wired, _ = manage.wire_alternate(config_path, 12, cs_row(season=2))

    assert wired is False
    assert config_path.read_bytes() == before


def test_another_collection_of_the_same_show_is_still_a_different_address(tmp_path):
    """Leaving the season out of the comparison must not make every collection
    one collection: the address still has to match."""
    config_path = _cs_config(tmp_path)

    wired, detail = manage.wire_alternate(config_path, 12, cs_row("5678", season=2))

    assert (wired, detail) == (True, "curiositystream 5678 season 2")
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 12)
    assert dict(entry["sources"][-1]) == {"type": "curiositystream", "series": "5678",
                                          "season": 2}
    assert "# a hand-written comment" in config_path.read_text(encoding="utf-8")


# ── one offer per series and platform ───────────────────────────────────────


def offers_of(*rows, tracked=None, have=None):
    report = report_of(*rows, group="candidates")
    lib = library(*(have or [in_sonarr(seasons=(1, 2, 3))]))
    return [(o["key"], o.get("season")) for o in manage.sourceable(report, lib, tracked or {})]


def test_two_collections_of_one_series_are_offered_once():
    """Whichever was pressed second could only fail — once a series fetches
    from a platform, nothing more from that platform is offered for it."""
    assert offers_of(offer("1001", 1), offer("1002", 2)) == [("1001", 1)]


def test_the_lowest_season_is_the_one_offered():
    assert offers_of(offer("1003", 3), offer("1002", 2)) == [("1002", 2)]


def test_a_collection_without_a_season_outranks_the_ones_with():
    """It was offered before any of this, and nothing here takes that away."""
    plain = cs_row("1000", "Deadly Science", tvdb_id=555, tvdb_title="Deadly Science",
                   kind="series")
    assert offers_of(offer("1001", 1), plain) == [("1000", None)]


def test_rows_without_seasons_are_offered_exactly_as_before():
    """Two plain rows for one series were two offers before this existed; this
    only ever removes season rows."""
    rows = [cs_row(k, "Deadly Science", tvdb_id=555, tvdb_title="Deadly Science",
                   kind="series") for k in ("1000", "2000")]
    assert sorted(offers_of(*rows)) == [("1000", None), ("2000", None)]


def test_another_platform_is_its_own_offer():
    iview_row = row_for("deadly-science", "Deadly Science", tvdb_id=555,
                        tvdb_title="Deadly Science", kind="series")
    assert sorted(offers_of(offer("1002", 2), iview_row)) == [("1002", 2),
                                                             ("deadly-science", None)]


def test_two_collections_claiming_the_same_season_offer_one():
    """The lower id, compared as a number: "20" comes before "100"."""
    assert offers_of(offer("200", 2), offer("100", 2)) == [("100", 2)]
    assert offers_of(offer("100", 2), offer("20", 2)) == [("20", 2)]


def test_a_season_sonarr_does_not_have_is_not_offered():
    """The TVDB check was made once and cached for good; Sonarr's own record,
    asked fresh on every read, is what an import lands against."""
    assert offers_of(offer("1002", 2), have=[in_sonarr(seasons=(1,))]) == []
    assert offers_of(offer("1002", 2), have=[{**in_sonarr(), "seasons": []}]) == []
    assert offers_of(offer("1002", 2), have=[in_sonarr(seasons=(1, 3))]) == []
    assert offers_of(offer("1002", 2), have=[in_sonarr(seasons=(2019, 2020))]) == []
    assert offers_of(offer("1002", 2), have=[in_sonarr(seasons=(1, 2))]) == [("1002", 2)]


def test_the_collapse_counts_only_what_is_on_offer():
    """A lower season that can't be offered doesn't hide one that can. Here
    Sonarr's record lacks season 1, and then season 1's name match names
    another series; either way season 2 is the offer."""
    assert offers_of(offer("1001", 1), offer("1002", 2),
                     have=[in_sonarr(seasons=(2, 3))]) == [("1002", 2)]
    assert offers_of(offer("1001", 1, for_tvdb_id=999), offer("1002", 2)) == [("1002", 2)]


def test_the_lowest_season_is_the_lowest_number():
    """Season 10 is not lower than season 2, whatever "10" < "2" says."""
    assert offers_of(offer("1010", 10), offer("1002", 2),
                     have=[in_sonarr(seasons=tuple(range(1, 11)))]) == [("1002", 2)]


def test_a_season_is_never_offered_against_a_series_that_platform_already_fetches():
    """What stays deferred: season 2 as a second CuriosityStream source beside a
    configured season 1 would need per-season tracking. Until then it is simply
    not offered."""
    assert offers_of(offer("1002", 2), tracked={555: {"curiositystream"}}) == []


# ── the pages: what a button says it will write ─────────────────────────────
#
# The web fixture's config.yml tracks tvdb 1 from iview, so a CuriosityStream
# collection resolving to tvdb 1 is a second source, and one resolving to
# 331757 (track shows from Sonarr) is a first.


def _collection(key, season, tvdb_id=331757, title="Deadly Science", **kw):
    """A resolved "(Season N)" collection row, the way a scan with reading on
    stores it."""
    kw.setdefault("tvdb_title", title)
    return _row(key, f"{title} (Season {season})", platform="curiositystream",
                real_title=f"{title} (Season {season})", kind="series", tvdb_id=tvdb_id,
                year=2019, network="CuriosityStream", why="",
                season=season, looked_up=title, **kw)


def _candidate(key, season, tvdb_id=331757, title="Deadly Science"):
    return _collection(key, season, tvdb_id, title, for_tvdb_id=tvdb_id, for_title=title)


def _sonarr_has(*tvdb_ids, seasons=(1, 2)):
    """Sonarr's library, with the season list an offer is checked against.

    titleSlug is on every real /api/v3/series record and is what the Sonarr
    link is built from, so the fake carries it too.
    """
    _FakeSonarr.series = [
        {"tvdbId": t, "title": "Already Configured" if t == 1 else "Deadly Science",
         "id": 100 + t, "monitored": True, "titleSlug": f"series-{t}",
         "seasons": [{"seasonNumber": n} for n in seasons]} for t in tvdb_ids
    ]


def _page(client, url="/manage"):
    return " ".join(client.get(url).get_data(as_text=True).split())


# What a page offers, read off its structure rather than its words: the copy on
# these pages changes freely, the forms and what they post do not.

_FORM = re.compile(r'<form method="post" action="([^"]+)">(.*?)</form>', re.S)
_HIDDEN = re.compile(r'<input type="hidden" name="([^"]+)" value="([^"]*)">')
_BUTTON = re.compile(r"<button[^>]*>(.*?)</button>", re.S)
_TAG = re.compile(r"<[^>]+>")


def _text(html):
    return " ".join(_TAG.sub(" ", html).split())


def _numbers(text):
    return re.findall(r"\d+", text)


def _forms(body, action):
    """Every POST form to `action`: its hidden fields, and the numbers its
    button's label carries (the season it names, if any) under "_button"."""
    forms = []
    for act, inner in _FORM.findall(body):
        if act == action:
            button = _BUTTON.search(inner)
            forms.append(dict(_HIDDEN.findall(inner),
                              _button=_numbers(_text(button.group(1))) if button else []))
    return forms


def _adds(body):
    """The keys the Add buttons post, in page order."""
    return [f["key"] for f in _forms(body, "/manage/add")]


def _fetches(body):
    """(key, season posted, numbers on the button) for every Fetch button."""
    return [(f["key"], f["season"], f["_button"]) for f in _forms(body, "/manage/source")]


def _add_count(body):
    """The figure on the "Add from sources" heading."""
    return int(re.search(r'<h2 id="add">[^<]*?(\d+)\s*</h2>', body).group(1))


def _season_chips(body):
    """The season shown beside a row's title, one per row that shows one."""
    chips = []
    for cell in re.findall(r'<td class="title-cell"[^>]*>(.*?)</td>', body, re.S):
        chips += [span.split()[-1]
                  for span in re.findall(r'<span class="tvdb">([^<]*)</span>', cell)]
    return chips


def _banner(body):
    """The success banner's text, or None where there is none."""
    found = re.search(r'<p class="banner">(.*?)</p>', body, re.S)
    return _text(found.group(1)) if found else None


def _sentences(text):
    return set(re.split(r"(?<=\.)\s+", text))


def _query(location):
    return parse_qs(urlsplit(location).query)


def _with_season(client, location, season):
    """The same redirect, sealed as its route seals it, with the season it carries set to `season`
    (None: none)."""
    parts = urlsplit(location)
    said = {k: v for k, (v,) in parse_qs(parts.query).items() if k in SAID}
    return said_at(client, parts.path, **{**said, "season": season})


@pytest.fixture
def reading_client(web_client):
    """test_web's client, with manage.read_seasons on.

    The fixture's config is one object that every request's Config.load hands
    back, so switching the setting on it is switching it for the app. Off (the
    fixture's default) the pages don't believe a stored season at all — see
    manage.believed and the tests after these."""
    import reefarr.web as web_module

    web_module.Config.load("config.yml").manage.read_seasons = True
    return web_client


def test_an_addable_collection_shows_the_season_it_will_write(reading_client, tmp_path):
    """And it is not highlighted as TVDB calling the show something else: it
    differs from TVDB's name by "(Season 2)" and nothing more, on every one of
    these rows, which would bury the highlights that mean something."""
    client, _, _ = reading_client
    _manage_state(tmp_path / "manage.json", absent=[_collection("1002", 2, tvdb_id=777)])

    body = _page(client)

    assert _season_chips(body) == ["2"]
    assert [(f["key"], f["season"]) for f in _forms(body, "/manage/add")] == [("1002", "2")]
    assert "Deadly Science (Season 2)" in body
    assert 'class="renamed"' not in body


def test_a_collection_renamed_by_tvdb_is_still_highlighted(reading_client, tmp_path):
    """The comparison is against the name that was looked up, not against the
    title with its season: a difference in *that* is still the one worth
    seeing."""
    client, _, _ = reading_client
    _manage_state(tmp_path / "manage.json", absent=[
        _collection("1002", 2, tvdb_id=777, title="Play On", tvdb_title="Play On!")])

    # TVDB's name is a linked column now, so .renamed is on the anchor rather
    # than on a bare span next to the title
    body = _page(client)
    assert 'class="renamed" href="https://thetvdb.com/dereferrer/series/777"' in body


def test_two_addable_collections_of_one_show_get_one_add_button(reading_client, tmp_path):
    client, _, _ = reading_client
    _manage_state(tmp_path / "manage.json", absent=[_collection("1002", 2, tvdb_id=777),
                                                    _collection("1001", 1, tvdb_id=777)])

    body = _page(client)

    assert _adds(body) == ["1001"]
    assert _add_count(body) == 1
    assert "Deadly Science (Season 1)" in body
    assert "Deadly Science (Season 2)" not in body


def test_a_collection_whose_stored_season_is_unreadable_is_not_the_one_offered(
        reading_client, tmp_path):
    """Which of the two /manage offers, not just that it draws: the Add list is
    the only place the clause in outranked that takes an unreadable row off
    still decides anything (sourceable drops one on its own line). Left in the
    group, it is a member no season can be the lowest of, so the season 2
    collection is outranked by the row nothing can act on — the page then
    offers a chip reading "season two", and its Add posts no season at all."""
    client, _, _ = reading_client
    _manage_state(tmp_path / "manage.json", absent=[_collection("5001", "two", tvdb_id=777),
                                                    _collection("5002", 2, tvdb_id=777)])

    body = _page(client)

    assert [(f["key"], f["season"]) for f in _forms(body, "/manage/add")] == [("5002", "2")]
    assert _add_count(body) == 1
    assert _season_chips(body) == ["2"]
    assert "Deadly Science (Season 2)" in body
    assert "Deadly Science (Season two)" not in body


@pytest.mark.parametrize("read", [manage._season_of, config_mod._whole],
                         ids=["manage._season_of", "config._whole"])
@pytest.mark.parametrize("value", [True, False])
def test_a_stored_true_is_not_the_season_it_would_int_to(read, value):
    """A bool is not a number at all, in both of the functions that say so.

    config._whole's docstring says it reads "the way manage._season_of reads a
    stored season", and _whole's guard is pinned by the config tests that refuse
    `seasons: [true]`. The cited reference implementation was the unpinned one:
    without it _season_of(True) is 1, _unreadable_season returns False for a
    stored "season": true, and /manage draws that row with a "season True" label
    over an Add button that can only ever refuse (_shown_season parses the
    posted field with type=int, which "True" is not).
    """
    assert read(value) is None


def test_an_arriving_collection_of_a_listed_show_is_not_a_second_add(reading_client, tmp_path):
    client, _, _ = reading_client
    s1, s2 = _collection("1001", 1, tvdb_id=777), _collection("1002", 2, tvdb_id=777)
    _manage_state(tmp_path / "manage.json", arrivals=[s2], absent=[s1, s2])

    body = _page(client)

    assert len(_adds(body)) == 1


def test_the_fetch_buttons_name_the_season(reading_client, tmp_path):
    """A second source (tvdb 1, which config.yml fetches from iview) and a
    first: each button names the season it posts, and the first sits in the
    "Track shows from Sonarr" region, which its form names to reopen."""
    client, _, _ = reading_client
    _sonarr_has(1, 331757)
    _manage_state(tmp_path / "manage.json",
                  candidates=[_candidate("2002", 2, tvdb_id=1, title="Already Configured"),
                              _candidate("5001", 1)])

    body = _page(client)

    fetches = {f["key"]: f for f in _forms(body, "/manage/source")}
    assert {k: (f["season"], f["_button"]) for k, f in fetches.items()} == {
        "2002": ("2", ["2"]), "5001": ("1", ["1"])}
    assert "open" not in fetches["2002"] and fetches["5001"]["open"] == "tracked"
    assert 'class="renamed"' not in body, "the library's name is the name looked up"


def test_discover_names_the_season_on_its_button(reading_client, tmp_path):
    """One button, for the lowest season: two collections of one show are one
    series, and whichever was pressed second could only fail."""
    client, _, _ = reading_client
    _sonarr_has(1, 331757)
    _manage_state(tmp_path / "manage.json",
                  candidates=[_candidate("5002", 2), _candidate("5001", 1)])

    body = _page(client, "/discover")

    assert _fetches(body) == [("5001", "1", ["1"])]


def test_fetching_a_collection_writes_its_season_and_says_so(reading_client, tmp_path):
    client, config_path, _ = reading_client
    _sonarr_has(1, 331757)
    _manage_state(tmp_path / "manage.json", candidates=[_candidate("5001", 1)])

    resp = client.post("/manage/source",
                       data={"platform": "curiositystream", "key": "5001", "season": "1"})

    assert resp.status_code == 302
    assert "season=1" in resp.headers["Location"]
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 331757)
    assert [dict(s) for s in entry["sources"]] == [
        {"type": "curiositystream", "series": "5001", "season": 1}]
    numbered = _banner(_page(client, resp.headers["Location"]))
    seasonless = _banner(_page(client, _with_season(client, resp.headers["Location"], None)))
    assert _numbers(numbered) == ["1"]
    # the seasonless branch's own sentence, the one asking for a season, is not
    # drawn beside the number: drawn there too, nothing would be left here
    assert _sentences(seasonless) - _sentences(numbered)


def test_fetching_a_collection_from_discover_says_its_season_there_too(reading_client, tmp_path):
    """The redirect back to /discover carried the season and the banner there
    dropped it: "now fetches from CuriosityStream", and not a word about the
    season: 1 the button had just written."""
    client, _, _ = reading_client
    _sonarr_has(1, 331757)
    _manage_state(tmp_path / "manage.json", candidates=[_candidate("5001", 1)])

    resp = client.post("/manage/source", data={"platform": "curiositystream", "key": "5001",
                                               "season": "1", "back": "discover"})

    assert resp.headers["Location"].startswith("/discover?")
    banner = _banner(_page(client, resp.headers["Location"]))
    assert "Deadly Science" in banner
    assert _numbers(banner) == ["1"]


def test_fetching_a_seasonless_collection_from_discover_asks_for_a_season_there_too(
        web_client, tmp_path):
    """The other branch of the same banner, and the commoner one: most
    collections name no season. /manage says so, /discover said nothing, and it
    is the same button on both pages — so which page it was pressed from
    decided whether anybody was told the source matches on titles alone.

    What the seasonless banner says that the numbered one doesn't is the ask,
    and it has to be the same on both pages."""
    client, _, _ = web_client
    _sonarr_has(331757)
    _manage_state(tmp_path / "manage.json", candidates=[
        _row("5001", "Deep Time", platform="curiositystream", real_title="Deep Time",
             kind="series", tvdb_id=331757, tvdb_title="Deep Time", year=2019,
             network="CuriosityStream", why="", for_tvdb_id=331757, for_title="Deep Time")])

    resp = client.post("/manage/source", data={"platform": "curiositystream", "key": "5001",
                                               "season": "", "back": "discover"})

    location = resp.headers["Location"]
    assert location.startswith("/discover?")
    assert "season" not in _query(location)

    def ask(url):
        seasonless = _banner(_page(client, url))
        assert "Deep Time" in seasonless and _numbers(seasonless) == []
        return _sentences(seasonless) - _sentences(_banner(_page(client, _with_season(client, url, 1))))

    on_discover = ask(location)
    assert on_discover
    assert on_discover == ask(location.replace("/discover?", "/manage?", 1))


def test_a_collection_outranked_on_the_page_cannot_be_posted(reading_client, tmp_path):
    """A page drawn before the collapse, or a hand-made POST: season 2 is not
    on offer while season 1 is, and config.yml is left alone. It posts the
    season it is, so nothing but the collapse stands between it and a write."""
    client, config_path, _ = reading_client
    before = config_path.read_bytes()
    _sonarr_has(1, 331757)
    _manage_state(tmp_path / "manage.json",
                  candidates=[_candidate("5001", 1), _candidate("5002", 2)])

    resp = client.post("/manage/source",
                       data={"platform": "curiositystream", "key": "5002", "season": "2"})

    assert resp.status_code == 302
    query = _query(resp.headers["Location"])
    assert "problem" in query and "sourced" not in query
    assert config_path.read_bytes() == before


def test_every_button_that_writes_a_season_posts_the_one_it_shows(reading_client, tmp_path):
    """So the route can tell the page it came from is out of date. An empty
    one is a button that showed no season."""
    client, _, _ = reading_client
    _sonarr_has(1, 331757, seasons=(1, 2, 3))
    _manage_state(tmp_path / "manage.json",
                  absent=[_collection("1002", 2, tvdb_id=777)],
                  candidates=[_candidate("2003", 3, tvdb_id=1, title="Already Configured"),
                              _candidate("5001", 1)])

    manage_page, discover_page = _page(client), _page(client, "/discover")

    for season in (2, 3, 1):
        assert f'<input type="hidden" name="season" value="{season}">' in manage_page
    assert '<input type="hidden" name="season" value="1">' in discover_page


def test_a_plain_row_posts_an_empty_season(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[
        _row("secret-river", "Secret River", real_title="The Secret River", kind="series",
             tvdb_id=296404, tvdb_title="The Secret River", year=2015, why="")])

    assert '<input type="hidden" name="season" value="">' in _page(client)


def test_a_stale_fetch_button_cannot_write_a_season_it_did_not_show(reading_client, tmp_path):
    """The page said "Fetch season 2". Since it was drawn, CuriosityStream
    renamed the collection "(Season 3)" and a scan read that. The route builds
    its row from the stored scan as it is now, so without the posted season it
    would write season 3 — a season the page never showed."""
    client, config_path, _ = reading_client
    before = config_path.read_bytes()
    _sonarr_has(1, 331757, seasons=(1, 2, 3))
    _manage_state(tmp_path / "manage.json", candidates=[_candidate("5001", 3)])

    resp = client.post("/manage/source",
                       data={"platform": "curiositystream", "key": "5001", "season": "2"})

    assert resp.status_code == 302
    problem = unquote_plus(resp.headers["Location"])
    assert ("this was listed as season 2, but its title now says season 3 — look again"
            in problem)
    assert config_path.read_bytes() == before


def test_a_fetch_button_that_showed_no_season_cannot_write_one(reading_client, tmp_path):
    client, config_path, _ = reading_client
    before = config_path.read_bytes()
    _sonarr_has(1, 331757)
    _manage_state(tmp_path / "manage.json", candidates=[_candidate("5001", 2)])

    resp = client.post("/manage/source",
                       data={"platform": "curiositystream", "key": "5001", "season": ""})

    assert ("this was listed without a season, but its title now says season 2"
            in unquote_plus(resp.headers["Location"]))
    assert config_path.read_bytes() == before


class _SonarrThatAdds(_FakeSonarr):
    """test_web's Sonarr, plus the three calls add_to_sonarr makes."""

    lookups: dict = {}
    added: list = []

    def lookup(self, term):
        return type(self).lookups.get(term, [])

    def quality_profiles(self):
        return [{"id": 10, "name": "Streaming Rip"}]

    def add_series(self, payload):
        type(self).added.append(payload)
        return {**payload, "id": 99}


@pytest.fixture
def adding_client(reading_client, monkeypatch):
    import reefarr.web as web_module

    settings = web_module.Config.load("config.yml").manage
    settings.root_folder, settings.quality_profile = "/tv", "Streaming Rip"
    _SonarrThatAdds.lookups, _SonarrThatAdds.added = {}, []
    monkeypatch.setattr(web_module, "Sonarr", _SonarrThatAdds)
    return reading_client


def test_a_stale_add_button_cannot_write_a_season_it_did_not_show(adding_client, tmp_path):
    """The same page, the same rename, the Add button: its row said "season 2",
    and the add would put the series in Sonarr and write season 3."""
    client, config_path, _ = adding_client
    before = config_path.read_bytes()
    _SonarrThatAdds.lookups = {"Deadly Science": [tvdb_with(tvdb_id=777, seasons=(1, 2, 3))]}
    _manage_state(tmp_path / "manage.json", absent=[_collection("5001", 3, tvdb_id=777)])

    resp = client.post("/manage/add",
                       data={"platform": "curiositystream", "key": "5001", "season": "2"})

    assert resp.status_code == 302
    assert ("this was listed as season 2, but its title now says season 3 — look again"
            in unquote_plus(resp.headers["Location"]))
    assert _SonarrThatAdds.added == []
    assert config_path.read_bytes() == before


def test_an_add_button_that_showed_no_season_cannot_write_one(adding_client, tmp_path):
    """The other direction, which is the one the Add guard used to let past: the
    row was listed without a season, so its button posted an empty one, and the
    rename happened between the page and the press. Fetch refuses this (see
    test_a_fetch_button_that_showed_no_season_cannot_write_one) and Add wrote
    `season: 2` — a season nothing on screen ever offered."""
    client, config_path, _ = adding_client
    before = config_path.read_bytes()
    _SonarrThatAdds.lookups = {"Deadly Science": [tvdb_with(tvdb_id=777, seasons=(1, 2, 3))]}
    _manage_state(tmp_path / "manage.json", absent=[_collection("5001", 2, tvdb_id=777)])

    resp = client.post("/manage/add",
                       data={"platform": "curiositystream", "key": "5001", "season": ""})

    assert resp.status_code == 302
    assert ("this was listed without a season, but its title now says season 2 — look again"
            in unquote_plus(resp.headers["Location"]))
    assert _SonarrThatAdds.added == []
    assert config_path.read_bytes() == before


def test_an_add_button_that_showed_its_season_writes_it(adding_client, tmp_path):
    client, config_path, _ = adding_client
    _SonarrThatAdds.lookups = {"Deadly Science": [tvdb_with(tvdb_id=777, seasons=(1, 2, 3))]}
    _manage_state(tmp_path / "manage.json", absent=[_collection("5001", 3, tvdb_id=777)])

    resp = client.post("/manage/add",
                       data={"platform": "curiositystream", "key": "5001", "season": "3"})

    assert "wired=curiositystream" in resp.headers["Location"]
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 777)
    assert [dict(s) for s in entry["sources"]] == [
        {"type": "curiositystream", "series": "5001", "season": 3}]


def test_the_banner_after_an_add_says_which_season_it_wrote(adding_client, tmp_path):
    """The Add button says "Add to Sonarr" and the season sits beside it as a
    chip. The press writes `season: 3` as well as adding the series, and the
    banner is the one place left to say so."""
    client, _, _ = adding_client
    _SonarrThatAdds.lookups = {"Deadly Science": [tvdb_with(tvdb_id=777, seasons=(1, 2, 3))]}
    _manage_state(tmp_path / "manage.json", absent=[_collection("5001", 3, tvdb_id=777)])

    resp = client.post("/manage/add", follow_redirects=True,
                       data={"platform": "curiositystream", "key": "5001", "season": "3"})

    banner = _banner(" ".join(resp.get_data(as_text=True).split()))
    assert "Deadly Science" in banner
    assert _numbers(banner) == ["3"]


def test_an_add_over_a_config_yml_that_cant_be_edited_adds_nothing(adding_client, tmp_path):
    """A key written twice: the page reads config.yml, and ruamel, which every
    write goes through, won't. The add went to Sonarr first, which can't be
    taken back, and then found the sources: entry couldn't be written, so the
    season it had read was lost. The series form refuses this file before it
    does anything, and so does this."""
    client, config_path, _ = adding_client
    config_path.write_text(config_path.read_text(encoding="utf-8")
                           + "\ndry_run: false\ndry_run: false\n", encoding="utf-8")
    before = config_path.read_bytes()
    _SonarrThatAdds.lookups = {"Deadly Science": [tvdb_with(tvdb_id=777, seasons=(1, 2, 3))]}
    _manage_state(tmp_path / "manage.json", absent=[_collection("5001", 3, tvdb_id=777)])

    resp = client.post("/manage/add",
                       data={"platform": "curiositystream", "key": "5001", "season": "3"})

    assert resp.status_code == 302
    where = unquote_plus(resp.headers["Location"])
    # configwriter's reason, which the route only passes on
    assert "problem=config.yml isn't valid YAML: a key that appears twice" in where
    assert "added=" not in where
    assert _SonarrThatAdds.added == []
    assert config_path.read_bytes() == before


def test_an_add_whose_source_couldnt_be_written_says_what_to_write(adding_client, tmp_path,
                                                                    monkeypatch):
    """/config gone read-only between the check and the write. The series is
    in Sonarr now and that stays; what the banner gave back was "Give it a
    sources: entry", with the collection and the season it had read nowhere
    on any page. It names the entry, and links the form to write it on."""
    client, _, _ = adding_client
    _SonarrThatAdds.lookups = {"Deadly Science": [tvdb_with(tvdb_id=777, seasons=(1, 2, 3))]}
    _manage_state(tmp_path / "manage.json", absent=[_collection("5001", 3, tvdb_id=777)])

    def read_only(path, entry):
        raise OSError(30, "Read-only file system")

    monkeypatch.setattr(manage.configwriter, "add_series_entry", read_only)

    resp = client.post("/manage/add", follow_redirects=True,
                       data={"platform": "curiositystream", "key": "5001", "season": "3"})

    body = " ".join(resp.get_data(as_text=True).split())
    assert [p["tvdbId"] for p in _SonarrThatAdds.added] == [777]
    banner = re.search(r'<p class="banner">(.*?)</p>', body, re.S).group(1)
    assert "Deadly Science" in banner
    assert "could not write config.yml: [Errno 30] Read-only file system" in banner
    assert '<a href="/series/777">' in banner, "the form to write it on"
    assert "<code>type: curiositystream, series: 5001, season: 3</code>" in banner
    # The banner is the only place that entry is written out now. A log of adds
    # at the foot of the page used to hold the detail after the banner had gone,
    # and it went with the rest of that log — a series in Sonarr that nothing
    # fetches is on /discover, which is the state rather than a history of it.
    assert "type: curiositystream, series: 5001" not in _page(client)


def _read_while_on(tmp_path):
    """A report stored by a scan with reading on: one collection Sonarr lacks,
    one Sonarr has and nothing fetches."""
    _sonarr_has(1, 331757)
    _manage_state(tmp_path / "manage.json", absent=[_collection("1002", 2, tvdb_id=777)],
                  candidates=[_candidate("5001", 1)])


def test_with_reading_off_no_page_offers_a_season_the_last_scan_read(web_client, tmp_path):
    """Switched off since that scan: the setting says no, so the pages say
    nothing about those rows until the next scan redraws them."""
    client, _, _ = web_client
    _read_while_on(tmp_path)

    manage_page, discover_page = _page(client), _page(client, "/discover")

    assert _add_count(manage_page) == 0
    assert _adds(manage_page) == []
    assert _season_chips(manage_page) == []
    assert _fetches(manage_page) == [] and _fetches(discover_page) == []
    assert 'id="tracked"' not in manage_page, "no Track shows from Sonarr region"


def test_with_reading_off_a_season_the_last_scan_read_cannot_be_written(web_client, tmp_path):
    """A tab left open from before the switch posts the button it still shows,
    season and all."""
    client, config_path, _ = web_client
    before = config_path.read_bytes()
    _read_while_on(tmp_path)

    resp = client.post("/manage/source",
                       data={"platform": "curiositystream", "key": "5001", "season": "1"})

    assert resp.status_code == 302
    query = _query(resp.headers["Location"])
    assert "problem" in query and "sourced" not in query
    assert config_path.read_bytes() == before


def test_believing_a_report_changes_a_copy_and_only_the_rows_it_read():
    """The stored report is the scan's; the next scan rebuilds it, and switching
    reading back on should find it exactly as it was left."""
    read = offer("1002", 2)
    plain = cs_row("808", "Deep Time", tvdb_id=808, tvdb_title="Deep Time", kind="series")
    report = report_of(read, plain)

    assert manage.believed(report, True) is report

    off = manage.believed(report, False)
    assert off["absent"][0]["tvdb_id"] is None and off["absent"][0]["season"] is None
    assert off["absent"][0]["why"] == manage.READING_OFF
    assert off["absent"][1] == plain
    assert report["absent"] == [read, plain] and read["tvdb_id"] == 555, "the original is untouched"


def test_believing_a_report_withdraws_a_read_miss_as_well(tmp_path):
    """`looked_up` is on every row whose answer came from reading its title,
    found or not; a season is only on the ones found. A miss's why is about a
    season nobody is reading any more."""
    sonarr = _Sonarr(lookups={"Deadly Science": [tvdb_with(seasons=(1,))]})
    report = report_of(cs_row())
    manage.resolve(reading_cfg(tmp_path), sonarr, report)
    assert report["absent"][0]["season"] is None, "precondition: a read miss"

    assert manage.believed(report, False)["absent"][0]["why"] == manage.READING_OFF


def test_with_reading_off_an_arrival_the_last_scan_read_is_not_offered(web_client, tmp_path):
    """Arrivals are drawn from their own list in the stored report, and nothing
    else on the page would catch one that was left believed."""
    client, _, _ = web_client
    s2 = _collection("1002", 2, tvdb_id=777)
    _manage_state(tmp_path / "manage.json", arrivals=[s2], absent=[s2])

    body = _page(client)

    assert _season_chips(body) == []
    assert _adds(body) == []


def test_an_added_collection_does_not_hand_its_place_to_the_next(reading_client, tmp_path):
    """Season 1 was added since the scan and season 2 of the same series is
    still in the stored `absent`. One Add per series is worked out before the
    add is taken off, so season 2 doesn't come up with a button that can only
    say "already in Sonarr under a different name"."""
    client, _, _ = reading_client
    scanned = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=1)
    _manage_state(tmp_path / "manage.json", last_scan=scanned.isoformat(timespec="seconds"),
                  absent=[_collection("1001", 1, tvdb_id=777),
                          _collection("1002", 2, tvdb_id=777)],
                  added=[{"platform": "curiositystream", "key": "1001", "tvdb_id": 777,
                          "title": "Deadly Science", "at": manage._now()}])

    assert _adds(_page(client)) == []


def test_a_collection_whose_season_sonarr_lacks_is_not_offered(reading_client, tmp_path):
    client, _, _ = reading_client
    _sonarr_has(1, 331757, seasons=(1,))
    _manage_state(tmp_path / "manage.json", candidates=[_candidate("5002", 2)])

    body = _page(client)

    assert 'id="tracked"' not in body, "no Track shows from Sonarr region"
    assert _fetches(body) == []


def test_nothing_is_offered_as_an_add_for_a_series_sonarr_has(reading_client, tmp_path):
    """Sonarr has the series this collection resolved to, and lacks its season,
    so it isn't a source either. An Add button can only answer "already in
    Sonarr"; the row belongs on no list here."""
    client, _, _ = reading_client
    _sonarr_has(331757, seasons=(1,))
    _manage_state(tmp_path / "manage.json", absent=[_collection("5002", 2)])

    body = _page(client)

    assert _adds(body) == []
    assert _add_count(body) == 0


def test_an_absent_row_for_a_series_already_fetched_from_there_is_not_an_add(web_client, tmp_path):
    """The same dead button, reached without a season: an iview slug that
    doesn't read like its title, for a series config.yml already fetches from
    iview."""
    client, _, _ = web_client
    _sonarr_has(1)
    _manage_state(tmp_path / "manage.json", absent=[
        _row("already-cfg", "Already Cfg", real_title="Already Configured", kind="series",
             tvdb_id=1, tvdb_title="Already Configured", year=2015, why="")])

    assert _adds(_page(client)) == []


def test_an_arrival_for_a_series_sonarr_has_is_not_an_add(web_client, tmp_path):
    """"New Shows from your Sources" is drawn from its own list, so it needs the
    library taken off it as well as "Add from sources" does: an iview slug that
    doesn't read like its title, resolved to a series Sonarr has, is the same
    dead button in either section."""
    client, _, _ = web_client
    _sonarr_has(1)
    arrived = _row("already-cfg", "Already Cfg", real_title="Already Configured",
                   kind="series", tvdb_id=1, tvdb_title="Already Configured", year=2015, why="")
    _manage_state(tmp_path / "manage.json", arrivals=[arrived], absent=[arrived])

    assert _adds(_page(client)) == []


def test_with_sonarr_down_a_collection_the_scan_found_sonarr_has_is_not_an_add(
        reading_client, tmp_path, monkeypatch):
    """The page can't take the library off with Sonarr down, but the scan
    wrote down that Sonarr had this one: its name without the season is
    Sonarr's 331757, and the lookup landed on the same series. An Add button
    could only be refused. A row whose lookup landed elsewhere is still an
    Add, as it was with Sonarr up (see
    test_a_collection_named_like_a_sonarr_series_it_is_not_is_still_addable)."""
    client, _, _ = reading_client
    _manage_state(tmp_path / "manage.json", absent=[
        _collection("5002", 2, for_tvdb_id=331757, for_title="Deadly Science"),
        _collection("8002", 2, tvdb_id=200, title="Wild Australia",
                    for_tvdb_id=100, for_title="Wild Australia")])

    def boom(self):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(_FakeSonarr, "all_series", boom)

    body = _page(client)

    assert _add_count(body) == 1
    assert _adds(body) == ["8002"]
    assert "Wild Australia (Season 2)" in body
    assert "Deadly Science (Season 2)" not in body


def test_a_collection_the_name_match_disagrees_with_is_on_no_list(reading_client, tmp_path):
    """The name says Sonarr's 331757, the lookup says 1 — also in Sonarr. Not a
    source (the two disagree) and not an add (Sonarr has it)."""
    client, _, _ = reading_client
    _sonarr_has(1, 331757)
    _manage_state(tmp_path / "manage.json", absent=[
        _collection("5002", 2, tvdb_id=1, for_tvdb_id=331757, for_title="Deadly Science")])

    body = _page(client)

    assert _adds(body) == []
    assert _fetches(body) == []


def test_a_banner_with_no_season_still_asks_for_one(web_client, tmp_path):
    """The source just written has no season — whether the title didn't say, or
    reading is off — so the banner numbers nothing, and says something the
    numbered one doesn't."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[])
    url = said_at(client, "/manage", sourced="curiositystream", series_title="Deep Time", tvdb=4)

    seasonless = _banner(_page(client, url))
    numbered = _banner(_page(client, _with_season(client, url, 2)))

    assert "Deep Time" in seasonless
    assert _numbers(seasonless) == [] and _numbers(numbered) == ["2"]
    assert _sentences(seasonless) - _sentences(numbered)


def test_a_report_written_before_seasons_still_renders(web_client, tmp_path):
    """No `season` and no `looked_up` on any row: every row is offered as it
    was, and no button names or posts a season."""
    client, _, _ = web_client
    _sonarr_has(1, 331757)

    def without_season(row, **changes):
        return {k: v for k, v in row.items() if k not in ("season", "looked_up")} | changes

    _manage_state(
        tmp_path / "manage.json",
        candidates=[without_season(_candidate("4242", 1, tvdb_id=1, title="Already Configured")),
                    without_season(_candidate("bluey", 1), platform="iview", title="Bluey",
                                   real_title="Bluey", for_title="Bluey")],
        absent=[_row("secret-river", "Secret River", real_title="The Secret River",
                     kind="series", tvdb_id=296404, tvdb_title="The Secret River",
                     year=2015, network="ABC TV", why="")])

    manage_page, discover_page = client.get("/manage"), client.get("/discover")

    assert manage_page.status_code == discover_page.status_code == 200
    body = " ".join(manage_page.get_data(as_text=True).split())
    fetches = {f["key"]: f for f in _forms(body, "/manage/source")}
    # 4242 is a second source for tvdb 1, bluey the first for 331757, in the
    # "Track shows from Sonarr" region its form names to reopen
    assert {k: (f["platform"], f["season"], f["_button"], f.get("open"))
            for k, f in fetches.items()} == {
        "4242": ("curiositystream", "", [], None), "bluey": ("iview", "", [], "tracked")}
    assert _adds(body) == ["secret-river"]
    assert "https://thetvdb.com/dereferrer/series/296404" in body
    assert _season_chips(body) == []
    discover = " ".join(discover_page.get_data(as_text=True).split())
    assert [(k, s) for k, s, _ in _fetches(discover)] == [("bluey", "")]


# ── the probe that measures it on the live box ──────────────────────────────
#
# tools/probe_cs_seasons.py is piped into the container by hand, against the
# real stored scan, with the checkout's reefarr copied in beside the image's.
# It must read and never write, must never print the Sonarr URL (a failed
# request's message carries it), and must measure the code it was pointed at.


@pytest.fixture(autouse=True)
def _no_probe_settings_from_the_shell(monkeypatch):
    """main() takes its defaults from TVG_* variables, so the command piped
    into the container needs no arguments. Called in-process here, it would
    take them from whatever shell ran pytest: TVG_PROBE_OFFLINE=1 there failed
    ten of these, and TVG_PROBE_LIMIT=1 four. _pipe_probe strips them from its
    child's environment for the same reason. A test that wants one sets it."""
    for var in ("TVG_PROBE_OFFLINE", "TVG_PROBE_LIMIT", "TVG_MANAGE_STATE", "TVG_CONFIG",
                "TVG_CODE"):
        monkeypatch.delenv(var, raising=False)


def _probe():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "tools" / "probe_cs_seasons.py"
    loaded = importlib.util.spec_from_file_location("probe_cs_seasons", path)
    module = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(module)
    return module


def _probe_state(tmp_path):
    rows = [cs_row("1001", "Deadly Science (Season 1)"),
            cs_row("1002", "Deadly Science (Season 2)"),
            cs_row("2001", "Nature Nightmares (Series 2)"),
            cs_row("3001", "Deep Time"),
            cs_row("4001", "Wild Things (Season 2) (AU)"),
            cs_row("5001", "Gone (Season 1)")]
    path = tmp_path / "manage.json"
    manage.write_state(path, {
        "last_scan": manage._now(), "counts": {"curiositystream": 378},
        "absent": rows, "candidates": [], "arrivals": [],
        "resolved": {"curiositystream:1001": old_miss("Deadly Science (Season 1)"),
                     "curiositystream:1002": old_miss()},
    })
    return path


def _state_of(tmp_path, *rows, resolved=None):
    path = tmp_path / "manage.json"
    manage.write_state(path, {"last_scan": manage._now(), "candidates": [], "arrivals": [],
                              "absent": list(rows), "resolved": resolved or {}})
    return path


class _LookupsOnly:
    """A Sonarr with no add_series at all, so anything that tried would raise,
    which counts what it is asked."""

    def __init__(self, library=(), answers=None, fail=()):
        self.library, self.answers, self.fail = list(library), answers or {}, set(fail)
        self.asked, self.series_lists = [], 0

    def all_series(self):
        self.series_lists += 1
        return self.library

    def lookup(self, term):
        self.asked.append(term)
        if term in self.fail or "*" in self.fail:
            raise RuntimeError(f"500 Server Error for url: http://sonarr.invalid/api/v3/"
                               f"series/lookup?term={term}")
        return self.answers.get(term, [])


def test_the_probe_offline_reads_and_writes_nothing(tmp_path, capsys):
    state = _probe_state(tmp_path)
    before, mtime = state.read_bytes(), state.stat().st_mtime_ns

    assert _probe().main(["--state", str(state), "--offline"]) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert state.read_bytes() == before and state.stat().st_mtime_ns == mtime
    assert "CuriosityStream rows in the stored report: 6" in out
    assert "which the last scan counted as 378" in out
    assert 'trailing "(Season N)" in any spelling: 3; read by this build: 3' in out
    # every trailing bracket that isn't read, and whether a lookup drops it anyway
    assert "(Series N) 1 no 'Nature Nightmares (Series 2)'" in out
    assert "(AU) 1 yes 'Wild Things (Season 2) (AU)'" in out
    assert "'Wild Things (Season 2) (AU)' [(Season N) with more after it]" in out, \
        "what isn't read is listed verbatim"
    assert "before: the stored scan, with manage.read_seasons off" in out
    assert "resolved: 0 of 3" in out
    assert "would reopen 2 cached answer(s); 1 more are not cached at all" in out
    assert "lookup(s)" not in out
    assert "before: 0 of 3 read title(s) resolved in the stored scan" in out
    assert "nothing was written" in out


def test_the_probe_counts_every_bracket_it_leaves_alone(tmp_path, capsys):
    """"(Part 1)" says nothing about a season and is still something the
    strict form left out, so the report says so; a year or a country is
    already taken off for the lookup, and says that instead."""
    state = _state_of(tmp_path, cs_row("1", "Cosmos (Part 1)"), cs_row("2", "Cosmos (Part 2)"),
                      cs_row("3", "Cosmos (2014)"), cs_row("4", "Deep Time  (Season 2)"),
                      cs_row("5", "Deep Time (Season 0)"), cs_row("6", "Deep Time (Season 3)"))

    assert _probe().main(["--state", str(state), "--offline"]) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert 'in any spelling: 3; read by this build: 1' in out
    assert "(Part N) 2 no 'Cosmos (Part 1)', 'Cosmos (Part 2)'" in out
    assert "(YYYY) 1 yes 'Cosmos (2014)'" in out
    assert "(Season N), not the form read 2 no" in out
    assert "'Deep Time (Season 0)' [(Season 0)]" in out


@pytest.mark.parametrize("junk", [
    ["not a row", 7, None],
    [{"platform": "curiositystream", "title": "a row with no key"}],
    "not a list of rows",
    5,
], ids=["rows-that-arent-mappings", "a-row-with-no-key", "a-string-where-the-list-goes",
        "a-number-where-the-list-goes"])
def test_the_probe_reads_a_hand_edited_report_the_way_the_pages_do(tmp_path, capsys, junk):
    """/manage and /discover have manage.rows_in for exactly these shapes,
    and this reader was left out — the one the README sends somebody to before
    they switch read_seasons on, and the one most likely to meet a hand edit,
    because reaching for the probe and poking at .manage.json are the same
    afternoon's work. It used to stop on an AttributeError or a KeyError, which
    reads as a broken tool rather than an edited file."""
    path = tmp_path / "manage.json"
    manage.write_state(path, {"last_scan": manage._now(), "counts": {"curiositystream": 378},
                              "arrivals": [], "resolved": {}, "absent": junk,
                              "candidates": [cs_row("1002", "Deadly Science (Season 2)")]})

    assert _probe().main(["--state", str(path), "--offline"]) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert "CuriosityStream rows in the stored report: 1" in out
    assert 'trailing "(Season N)" in any spelling: 1; read by this build: 1' in out


@pytest.mark.parametrize("cache", [
    ["curiositystream:1002"],
    "not a cache",
    7,
    {"curiositystream:1002": "looked this one up by hand, it is tvdb 555"},
    {"curiositystream:1002": ["resolved", 555]},
], ids=["a-list-where-the-cache-goes", "a-string-where-the-cache-goes",
        "a-number-where-the-cache-goes", "an-entry-left-as-a-note",
        "an-entry-left-as-a-list"])
def test_the_probe_reads_a_hand_edited_resolve_cache_the_way_a_scan_does(tmp_path, capsys,
                                                                         cache):
    """Same file, same run, same afternoon's editing as the test above: the
    row groups went through rows_in and `resolved` beside them was still read
    raw, so the tool printed its header and its bracket table and then stopped
    on an AttributeError, with nothing on screen saying the file was the
    problem. A scan survives all of these (manage.cache_in and manage._cached),
    and an answer nothing can read counts as never asked — which is what the
    scan this is predicting would do with it."""
    path = tmp_path / "manage.json"
    manage.write_state(path, {"last_scan": manage._now(), "counts": {"curiositystream": 378},
                              "arrivals": [], "absent": [], "resolved": cache,
                              "candidates": [cs_row("1002", "Deadly Science (Season 2)")]})

    assert _probe().main(["--state", str(path), "--offline"]) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert "resolved: 0 of 1" in out
    assert "not resolved: not looked up: 1" in out
    assert "would reopen 0 cached answer(s); 1 more are not cached at all" in out


@pytest.mark.parametrize("counts", ["378", ["curiositystream", 378], 378],
                         ids=["a-string", "a-list", "a-number"])
def test_the_probe_prints_its_header_whatever_counts_was_left_as(tmp_path, capsys, counts):
    """The catalogue total is one line of context in the header, and reading it
    raw took the whole report down before a single row was printed."""
    path = tmp_path / "manage.json"
    manage.write_state(path, {"last_scan": manage._now(), "counts": counts,
                              "arrivals": [], "absent": [], "resolved": {},
                              "candidates": [cs_row("1002", "Deadly Science (Season 2)")]})

    assert _probe().main(["--state", str(path), "--offline"]) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert "CuriosityStream rows in the stored report: 1" in out
    assert "this is not the catalogue's total.)" in out


def test_the_probe_looks_up_through_sonarr_without_writing_or_leaking(tmp_path, capsys):
    """By default, which is how it is piped into the container: one lookup per
    read title, through a Sonarr that can only look things up, and one series
    list. A failure's message carries the URL, so only its category is shown."""
    state = _probe_state(tmp_path)
    before = state.read_bytes()
    sonarr = _LookupsOnly([in_sonarr(tvdb_id=555)], {"Deadly Science": [tvdb_with()]},
                          fail={"Gone"})

    assert _probe().main(["--state", str(state)], sonarr=sonarr, cfg=tracked_cfg(tmp_path)) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert state.read_bytes() == before
    assert sorted(sonarr.asked) == ["Deadly Science", "Deadly Science", "Gone"]
    assert sonarr.series_lists == 1
    assert "sonarr.invalid" not in out
    assert "'Gone (Season 1)' -> looked up 'Gone': lookup failed" in out
    assert ("'Deadly Science (Season 2)' -> 'Deadly Science', tvdb 555, season 2, "
            "Sonarr has it: yes tvdb 555 'Deadly Science' 2019 CuriosityStream "
            "TVDB seasons: 1,2 lands: Track shows from Sonarr") in out
    assert "(config.yml has it off)" in out
    assert "newly resolved: 2 of 3 that weren't before" in out
    assert "one offer per series collapses 1 of 2 newly resolved collection(s)" in out
    assert "before: 0 of 3 read title(s) resolved in the stored scan" in out
    assert "after: 2 of 3 resolved, 2 of them newly" in out


def test_the_probe_hands_resolve_one_nothing_but_a_lookup():
    probe = _probe()
    assert [name for name in dir(probe.LookupOnly(None)) if not name.startswith("_")] == \
        ["answered", "lookup"]


def test_the_probe_says_why_each_title_still_does_not_resolve(tmp_path, capsys):
    state = _state_of(tmp_path, cs_row("1", "Lonely (Season 4)"),
                      cs_row("2", "Twin Peaks (Season 3)"), cs_row("3", "Hard Quiz (Season 1)"),
                      cs_row("4", "Nowhere (Season 1)"))
    sonarr = _LookupsOnly(answers={
        "Lonely": [tvdb_with("Lonely", 42)],
        "Twin Peaks": [tvdb_with("Twin Peaks", 1, year=1990, network="ABC"),
                       tvdb_with("Twin Peaks", 2, seasons=(1, 2, 3), year=2017,
                                 network="Showtime")],
        "Hard Quiz": [tvdb_with("Hard Quiz Kids", 9)]})

    assert _probe().main(["--state", str(state)], sonarr=sonarr, cfg=tracked_cfg(tmp_path)) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert "not resolved: no exact title: 1, nothing: 1, season absent: 1, tie: 1" in out
    assert "still not resolved (4):" in out
    assert ("'Lonely (Season 4)' -> looked up 'Lonely': season absent "
            "tvdb 42 'Lonely' 2019 CuriosityStream TVDB seasons: 1,2") in out
    assert ("'Twin Peaks (Season 3)' -> looked up 'Twin Peaks': tie "
            "tvdb 1 'Twin Peaks' 1990 ABC TVDB seasons: 1,2 "
            "tvdb 2 'Twin Peaks' 2017 Showtime TVDB seasons: 1,2,3") in out
    assert "looked up 'Hard Quiz': no exact title closest: 'Hard Quiz Kids'" in out
    assert "'Nowhere (Season 1)' -> looked up 'Nowhere': nothing" in out
    assert "after: 0 of 4 resolved, 0 of them newly" in out


def test_the_probe_keeps_a_whole_title_hit_apart_from_what_reading_says(tmp_path, capsys):
    """A title TVDB had whole was resolved before reading existed, and a scan
    never reopens a hit. So it is resolved before and after, not a change, and
    what reading would have made of it is shown beside it."""
    hit = {**old_miss("Odd Show (Season 2)"), "tvdb_id": 777, "tvdb_title": "Odd Show (Season 2)",
           "why": ""}
    state = _state_of(tmp_path, cs_row("1", "Odd Show (Season 2)"),
                      resolved={"curiositystream:1": hit})

    assert _probe().main(["--state", str(state)], sonarr=_LookupsOnly(),
                         cfg=tracked_cfg(tmp_path)) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert "'Odd Show (Season 2)': resolved whole, tvdb 777" in out
    assert "resolved whole before (1), and a scan keeps that answer, with no season:" in out
    assert "'Odd Show (Season 2)': tvdb 777; read, it would be nothing" in out
    assert "newly resolved: 0 of 0 that weren't before" in out
    assert "after: 1 of 1 resolved, 0 of them newly" in out


def test_the_probe_stops_when_sonarr_stops_answering(tmp_path, capsys):
    """Each failed lookup can be a 30-second timeout, and the fourth teaches
    nothing the third didn't."""
    rows = [cs_row(str(n), f"Show {n} (Season 1)") for n in range(1, 7)]
    sonarr = _LookupsOnly(fail={"*"})

    assert _probe().main(["--state", str(_state_of(tmp_path, *rows))],
                         sonarr=sonarr, cfg=tracked_cfg(tmp_path)) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert len(sonarr.asked) == _probe().MAX_FAILURES_IN_A_ROW == 3
    assert "stopped: 3 lookups failed running, so Sonarr isn't answering; 3 not looked up" in out
    assert "(only 3 of 6 looked up)" in out
    assert "sonarr.invalid" not in out


def test_the_probe_names_a_series_list_failure_without_its_url(tmp_path, capsys):
    """Sonarr down: the exception's message carries the URL, the class name
    says enough."""
    class _Down:
        def all_series(self):
            raise ConnectionError("HTTPConnectionPool(host='sonarr.invalid', port=8989): "
                                  "Max retries exceeded with url: /api/v3/series")

        def lookup(self, term):
            raise AssertionError("nothing is looked up without the series list")

    assert _probe().main(["--state", str(_probe_state(tmp_path))],
                         sonarr=_Down(), cfg=tracked_cfg(tmp_path)) == 0

    out = capsys.readouterr().out
    assert "sonarr.invalid" not in out
    assert "(ConnectionError)" in out


def test_the_probe_names_a_config_that_will_not_load_without_its_message(
        tmp_path, capsys, monkeypatch):
    import reefarr.config as config_mod

    def load(path):
        raise ValueError("sonarr_url http://sonarr.invalid:8989 did not answer")

    monkeypatch.setattr(config_mod.Config, "load", staticmethod(load))

    assert _probe().main(["--state", str(_probe_state(tmp_path))]) == 1

    out = capsys.readouterr().out
    assert "sonarr.invalid" not in out
    assert "(ValueError)" in out


def test_the_probe_takes_its_paths_from_the_environment(tmp_path, capsys, monkeypatch):
    """So it can be pointed at a copy anywhere without arguments, and so the
    command piped into the container needs none."""
    import reefarr.config as config_mod

    loaded = []
    monkeypatch.setattr(config_mod.Config, "load",
                        staticmethod(lambda path: loaded.append(path) or 1 / 0))
    monkeypatch.setenv("TVG_MANAGE_STATE", str(_probe_state(tmp_path)))
    monkeypatch.setenv("TVG_CONFIG", str(tmp_path / "elsewhere.yml"))

    assert _probe().main([]) == 1

    assert "CuriosityStream rows in the stored report: 6" in capsys.readouterr().out
    assert loaded == [str(tmp_path / "elsewhere.yml")]


def test_the_probe_counts_a_failed_lookup_by_its_kind_not_its_message():
    why = ("TVDB lookup failed: 500 Server Error for url: "
           "http://sonarr.invalid/api/v3/series/lookup?term=Gone")
    assert _probe().why_category(why) == "lookup failed"


class _ProbeLibrary(_LookupsOnly):
    """A Sonarr with five series and TVDB's answers for four collections:
    one that lands as an offer, one whose name match disagrees with a lookup
    that lands on another series Sonarr has, one whose season Sonarr's record
    lacks, and one whose name match disagrees with a lookup that lands on a
    series Sonarr doesn't have (_wild_australia's)."""

    def __init__(self):
        super().__init__(
            [in_sonarr(tvdb_id=555),
             in_sonarr("Nature Nightmares", tvdb_id=888),
             in_sonarr("Something Else Entirely", tvdb_id=999),
             in_sonarr("Wild Things", tvdb_id=777, seasons=(1, 2)),
             in_sonarr("Wild Australia", tvdb_id=100, seasons=(1,))],
            {"Deadly Science": [tvdb_with()],
             "Nature Nightmares": [tvdb_with("Nature Nightmares", 999)],
             "Wild Things": [tvdb_with("Wild Things", 777, seasons=(1, 2, 3))],
             "Wild Australia": [
                 tvdb_with("Wild Australia", 100, seasons=(1,), network="ABC TV"),
                 tvdb_with("Wild Australia", 200, seasons=(1, 2))]})


def _landing_state(tmp_path):
    return _state_of(tmp_path, cs_row("1002", "Deadly Science (Season 2)"),
                     cs_row("6002", "Nature Nightmares (Season 2)"),
                     cs_row("7003", "Wild Things (Season 3)"),
                     cs_row("8002", "Wild Australia (Season 2)"))


def test_the_probe_lands_each_answer_where_the_page_would(tmp_path, capsys):
    """The "after" is what decides whether to switch reading on, so a row the
    page would refuse must not be counted as an offer — and a row the page
    lists under "Add from sources" must not be counted as a refusal. A name that
    matched only once its season was off leaves the row absent (see
    manage._named_without_season), so a disagreeing lookup refuses only where
    it lands on a series Sonarr has: anywhere else the row is on the Add list,
    exactly as test_a_collection_named_like_a_sonarr_series_it_is_not_is_still_addable
    has it."""
    assert _probe().main(["--state", str(_landing_state(tmp_path))],
                         sonarr=_ProbeLibrary(), cfg=tracked_cfg(tmp_path)) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert ("lands: refused: the name match disagrees (the name is Sonarr's tvdb 888, "
            "the lookup says 999)") in out
    assert "lands: not offered: Sonarr's series lacks the season (season 3)" in out
    assert "lands: Track shows from Sonarr" in out
    assert ("'Wild Australia (Season 2)' -> 'Wild Australia', tvdb 200, season 2, "
            "Sonarr has it: no tvdb 200 'Wild Australia' 2019 CuriosityStream "
            "TVDB seasons: 1,2 lands: Add from sources (Sonarr doesn't have it)") in out
    assert ("landing: Add from sources (Sonarr doesn't have it): 1, "
            "Track shows from Sonarr: 1, "
            "not offered: Sonarr's series lacks the season: 1, "
            "refused: the name match disagrees: 1") in out


def test_the_probe_lands_a_tracked_series_on_its_second_source(tmp_path, capsys):
    """The other half of the same count: what the series is fetched from names
    each platform once, however many entries there are."""
    assert _probe().main(["--state", str(_landing_state(tmp_path))],
                         sonarr=_ProbeLibrary(),
                         cfg=tracked_cfg(tmp_path, spec(555, "iview", "youtube",
                                                        "youtube"))) == 0

    out = " ".join(capsys.readouterr().out.split())

    assert "lands: Add a second source (after iview and youtube)" in out


def test_the_probe_lands_a_full_series_where_the_page_leaves_it_out(tmp_path, capsys):
    """The probe's whole job is saying where a row would turn up, so the
    ceiling sourceable() stops at has to be one of its answers — otherwise it
    counts an offer the page would never draw."""
    assert _probe().main(["--state", str(_landing_state(tmp_path))],
                         sonarr=_ProbeLibrary(),
                         cfg=tracked_cfg(tmp_path,
                                         spec(555, *(["youtube"] * MAX_SOURCES)))) == 0

    out = " ".join(capsys.readouterr().out.split())

    assert ("lands: not offered: already at the sources the series form edits "
            "(4 sources)") in out


def test_the_probe_refuses_a_candidate_whose_lookup_sonarr_lacks(tmp_path, capsys):
    """A whole-title name match is a candidate, never absent, so it is on no
    Add list whatever its lookup says: a disagreeing lookup is a refusal even
    where Sonarr lacks the series it lands on."""
    path = tmp_path / "manage.json"
    manage.write_state(path, {
        "last_scan": manage._now(), "absent": [], "arrivals": [], "resolved": {},
        "candidates": [cs_row("9002", "Deadly Science (Season 2)",
                              for_tvdb_id=4242, for_title="Deadly Science (Season 2)")]})
    sonarr = _ProbeLibrary()
    sonarr.library = [in_sonarr("Deadly Science (Season 2)", tvdb_id=4242)]

    assert _probe().main(["--state", str(path)], sonarr=sonarr, cfg=tracked_cfg(tmp_path)) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert ("lands: refused: the name match disagrees (the name is Sonarr's tvdb 4242, "
            "the lookup says 555)") in out


def test_the_probe_keeps_to_its_limit(tmp_path, capsys):
    sonarr = _ProbeLibrary()

    assert _probe().main(["--state", str(_landing_state(tmp_path)), "--limit", "1"],
                         sonarr=sonarr, cfg=tracked_cfg(tmp_path)) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert sonarr.asked == ["Deadly Science"]
    assert "after: 1 lookup(s)" in out
    assert "(only 1 of 4 looked up)" in out


# ── ...and run the way it is run: piped into `python -` ─────────────────────
#
# In the container that puts /app, the image's own reefarr, ahead of
# PYTHONPATH on sys.path. These run the real thing in a child process against
# a stand-in for each, so they need the runtime dependencies this suite
# otherwise stubs, and are skipped where those aren't installed.


def _pipe_probe(code, workdir, **env):
    import os
    import subprocess
    import sys
    from pathlib import Path

    have = subprocess.run([sys.executable, "-c", "import yt_dlp, requests, yaml, ruamel.yaml"],
                          capture_output=True)
    if have.returncode:
        pytest.skip("the probe's child process needs the container's runtime dependencies")
    script = (Path(__file__).resolve().parent.parent / "tools" / "probe_cs_seasons.py")
    child = {k: v for k, v in os.environ.items()
             if not k.startswith("TVG_") and k not in ("PYTHONPATH", "PYTHONDONTWRITEBYTECODE")}
    # UTF-8 as the container's C.UTF-8 locale gives it; a Windows pipe wouldn't
    child.update({"PYTHONPATH": str(code), "TVG_PROBE_OFFLINE": "1",
                  "PYTHONIOENCODING": "utf-8", **env})
    return subprocess.run([sys.executable, "-"], input=script.read_text(encoding="utf-8"),
                          capture_output=True, text=True, cwd=workdir, env=child,
                          encoding="utf-8", timeout=120)


def _copy_of_reefarr(into):
    import shutil
    from pathlib import Path

    source = Path(manage.__file__).resolve().parent
    shutil.copytree(source, into / "reefarr", ignore=shutil.ignore_patterns("__pycache__"))
    return into


def test_piped_in_the_probe_measures_the_copy_it_was_pointed_at(tmp_path):
    """A decoy where /app would be, the real code where PYTHONPATH says: the
    decoy must never be imported, and the copy must come away with no
    __pycache__, because nothing at all may be written on the box."""
    import os
    image = tmp_path / "app" / "reefarr"
    image.mkdir(parents=True)
    (image / "__init__.py").write_text("raise SystemExit('the image copy was imported')\n")
    verify = _copy_of_reefarr(tmp_path / "verify")
    state = _probe_state(tmp_path)
    before = state.read_bytes()

    ran = _pipe_probe(verify, tmp_path / "app", TVG_MANAGE_STATE=str(state))

    assert ran.returncode == 0, ran.stderr
    first = ran.stdout.splitlines()[0]
    assert first.startswith("reefarr from: ")
    assert (os.path.normcase(os.path.realpath(first.split(": ", 1)[1]))
            == os.path.normcase(os.path.realpath(verify / "reefarr")))
    assert "resolved: 0 of 3" in ran.stdout
    assert state.read_bytes() == before
    assert not list(verify.rglob("__pycache__"))


def test_piped_in_the_probe_refuses_code_from_anywhere_else(tmp_path):
    """PYTHONPATH naming a directory with no reefarr in it falls through to
    the working directory's, which in the container is the image's build.
    Measuring that and calling it the checkout is the one wrong answer."""
    image = _copy_of_reefarr(tmp_path / "app")
    empty = tmp_path / "verify"
    empty.mkdir()

    ran = _pipe_probe(empty, image, TVG_MANAGE_STATE=str(_probe_state(tmp_path)))

    assert ran.returncode == 1
    assert "which isn't the" in ran.stderr and "Nothing was read." in ran.stderr
    assert ran.stdout == ""
