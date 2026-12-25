"""The weekly catalogue scan: what a platform carries that Sonarr never heard of.

Two things this file is really defending. That the report leads with *arrivals*
rather than the whole diff — 1599 iview shows against a 430-series library makes
"everything not in Sonarr" a four-figure list nobody reads. And that auto_add
refuses to guess: it is a timer with write access to somebody's library, so every
ambiguity has to end in "left on the list for a human".
"""

from __future__ import annotations

import datetime as dt
import json
import types

import pytest

from reefarr import catalogues, configwriter, manage
from reefarr.config import ManageSpec, SeriesSpec, SourceSpec


def show(key, title=None, platform="iview", exact=False, key_is_slug=None):
    # key_is_slug follows the real catalogues by default: iview's keys are
    # names, everything else's are opaque ids. See catalogues.Show.
    return catalogues.Show(platform, key, title or catalogues.title_from_slug(key),
                           f"https://example.invalid/{key}", title_exact=exact,
                           key_is_slug=(platform == "iview") if key_is_slug is None
                           else key_is_slug)


def series(title, slug=None, tvdb_id=1):
    return {"title": title, "titleSlug": slug or title.lower().replace(" ", "-"),
            "tvdbId": tvdb_id, "id": tvdb_id}


def cfg_for(tmp_path, **manage_kw):
    settings = ManageSpec(state_file=tmp_path / "manage.json", **manage_kw)
    return types.SimpleNamespace(
        manage=settings, series=[], credentials_file=tmp_path / "credentials.json",
    )


class _Sonarr:
    def __init__(self, existing=None, lookups=None, profiles=None):
        self.existing = existing or []
        self.lookups = lookups or {}
        self.profiles = profiles or [{"id": 10, "name": "Streaming Rip"}]
        self.added = []
        self.lookups_asked = []

    def all_series(self):
        return self.existing

    def series_by_tvdb(self, tvdb_id):
        return next((s for s in self.existing if s.get("tvdbId") == tvdb_id), None)

    def lookup(self, term):
        self.lookups_asked.append(term)
        return self.lookups.get(term, [])

    def quality_profiles(self):
        return self.profiles

    def add_series(self, payload):
        self.added.append(payload)
        return {**payload, "id": 99}


def catalogue_of(*shows):
    return lambda login, timeout: list(shows)


# ── matching against what Sonarr already has ───────────────────────────────


def test_a_slug_that_matches_sonarrs_own_slug_is_a_match():
    """The strongest signal available for iview, whose catalogue entries *are*
    slugs: "planet-america" on both sides, exactly.

    Sonarr's title here is deliberately one the slug-derived title could never
    match, so this passes on the slug pass alone. It used to say "Planet
    America" on both sides, which is also an exact *title* match — so the test
    went on passing when the slug pass was gated off.
    """
    slugs, titles = manage._sonarr_index(
        [series("Planet America with Chas and John", "planet-america")])
    assert manage.in_sonarr(show("planet-america"), slugs, titles) is not None


def test_a_key_that_is_not_a_slug_is_never_compared_against_one():
    """CuriosityStream keys are numbers. Its series 24 ("Curious Minds: The
    Future") matched Sonarr's *24* on a bare slug comparison — which does not
    surface a wrong row, it *removes* a real one from the worklist, silently,
    on a coincidence of digits. See catalogues.Show.key_is_slug.
    """
    slugs, titles = manage._sonarr_index([series("24", "24", tvdb_id=76290)])
    numeric = show("24", "Curious Minds: The Future", platform="curiositystream", exact=True)
    assert manage.in_sonarr(numeric, slugs, titles) is None
    assert manage.in_sonarr(show("24", "24", platform="curiositystream", exact=True),
                            slugs, titles) is not None, \
        "...but a real title that happens to be a number still matches on the title"


def test_an_exact_title_matches_even_when_the_slug_does_not():
    slugs, titles = manage._sonarr_index([series("The InBESTigators", "inbestigators-au")])
    assert manage.in_sonarr(show("the-inbestigators"), slugs, titles) is not None


def test_a_trailing_year_does_not_prevent_a_match():
    slugs, titles = manage._sonarr_index([series("Walking With Dinosaurs (2025)", "wwd-2025")])
    assert manage.in_sonarr(show("walking-with-dinosaurs"), slugs, titles) is not None


def test_something_sonarr_genuinely_lacks_is_not_matched():
    slugs, titles = manage._sonarr_index([series("Planet America", "planet-america")])
    assert manage.in_sonarr(show("hard-quiz"), slugs, titles) is None


@pytest.mark.parametrize("catalogue_title, sonarr_title", [
    ("Hard Quiz Kids", "Hard Quiz"),
    ("Abc News At Noon", "The O.C."),
    ("Abc Kids Live Stream", "M.A.S.K."),
])
def test_the_loose_matcher_is_not_used_here(catalogue_title, sonarr_title):
    """titles_agree is right for one entry against the one series somebody chose
    on a form. Against a whole library it claimed 723 matches out of 755, and
    every one spot-checked was wrong."""
    slugs, titles = manage._sonarr_index([series(sonarr_title)])
    assert manage.in_sonarr(show("x", catalogue_title), slugs, titles) is None


# ── the scan ───────────────────────────────────────────────────────────────


def test_the_first_scan_reports_no_arrivals_and_says_so(tmp_path, monkeypatch):
    """Calling 1500 shows "new" on day one would be a lie told at exactly the
    moment somebody is deciding whether to trust this."""
    monkeypatch.setitem(catalogues.CATALOGUES, "iview",
                        catalogue_of(show("hard-quiz"), show("gruen")))
    cfg = cfg_for(tmp_path)

    report = manage.scan(cfg, _Sonarr())

    assert report["first_ever"] is True
    assert report["arrivals"] == []
    assert len(report["absent"]) == 2


def test_the_second_scan_reports_only_what_turned_up_since(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of(show("hard-quiz")))
    manage.scan(cfg, _Sonarr())

    monkeypatch.setitem(catalogues.CATALOGUES, "iview",
                        catalogue_of(show("hard-quiz"), show("gruen")))
    report = manage.scan(cfg, _Sonarr())

    assert [r["key"] for r in report["arrivals"]] == ["gruen"]
    assert len(report["absent"]) == 2, "the full diff still has both"


def test_a_show_sonarr_already_has_is_never_an_arrival(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of(show("hard-quiz")))
    manage.scan(cfg, _Sonarr())

    monkeypatch.setitem(catalogues.CATALOGUES, "iview",
                        catalogue_of(show("hard-quiz"), show("gruen")))
    report = manage.scan(cfg, _Sonarr([series("Gruen", "gruen")]))

    assert report["arrivals"] == []


def test_a_platform_added_later_does_not_arrive_all_at_once(tmp_path, monkeypatch):
    """The bug enabling curiositystream walks straight into: a platform nobody
    has scanned before has no baseline, so every one of its ~385 shows counts
    as "new since the last scan". That is false about all of them, and with
    auto_add on it is false and acted upon — years-old documentaries turning up
    in a library presented as this week's arrivals.
    """
    cfg = cfg_for(tmp_path)
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of(show("hard-quiz")))
    manage.scan(cfg, _Sonarr())  # the baseline, iview only

    cfg.manage.platforms = ["iview", "curiositystream"]
    monkeypatch.setitem(catalogues.CATALOGUES, "iview",
                        catalogue_of(show("hard-quiz"), show("gruen")))
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream",
                        catalogue_of(show("101", "Deep Time", platform="curiositystream",
                                          exact=True),
                                     show("102", "Ancient Earth", platform="curiositystream",
                                          exact=True)))
    report = manage.scan(cfg, _Sonarr())

    assert report["first_seen"] == ["curiositystream"]
    assert [r["key"] for r in report["arrivals"]] == ["gruen"], \
        "iview still reports what turned up; the new platform reports nothing"
    assert len(report["absent"]) == 4, "but the whole catalogue is still listed"


def test_the_scan_after_that_reports_arrivals_normally(tmp_path, monkeypatch):
    """The baseline was taken, so the platform behaves like any other from then
    on — the guard must not latch."""
    cfg = cfg_for(tmp_path, platforms=["curiositystream"])
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream",
                        catalogue_of(show("101", "Deep Time", platform="curiositystream",
                                          exact=True)))
    manage.scan(cfg, _Sonarr())

    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream",
                        catalogue_of(show("101", "Deep Time", platform="curiositystream",
                                          exact=True),
                                     show("102", "Ancient Earth", platform="curiositystream",
                                          exact=True)))
    report = manage.scan(cfg, _Sonarr())

    assert report["first_seen"] == []
    assert [r["key"] for r in report["arrivals"]] == ["102"]


def test_a_platform_whose_first_scan_failed_still_has_no_baseline(tmp_path, monkeypatch):
    """A failed catalogue writes an empty key list, so "the platform is in
    `known`" is not the same as "we have ever read it". Otherwise one bad
    request on the first scan turns the second one into the flood this guard
    exists to prevent."""
    cfg = cfg_for(tmp_path, platforms=["curiositystream"])
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", catalogue_of())
    first = manage.scan(cfg, _Sonarr())
    assert "curiositystream" in first["known"], "precondition: the key is written"

    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream",
                        catalogue_of(show("101", "Deep Time", platform="curiositystream",
                                          exact=True)))
    report = manage.scan(cfg, _Sonarr())

    assert report["first_seen"] == ["curiositystream"]
    assert report["arrivals"] == []


def test_a_failed_catalogue_keeps_the_last_known_keys(tmp_path, monkeypatch):
    """An empty catalogue is a failed request, not a platform that shut down
    overnight — and treating it as one would report the entire catalogue as
    newly arrived on the next scan."""
    cfg = cfg_for(tmp_path)
    monkeypatch.setitem(catalogues.CATALOGUES, "iview",
                        catalogue_of(show("hard-quiz"), show("gruen")))
    manage.scan(cfg, _Sonarr())

    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of())
    manage.scan(cfg, _Sonarr())

    monkeypatch.setitem(catalogues.CATALOGUES, "iview",
                        catalogue_of(show("hard-quiz"), show("gruen")))
    report = manage.scan(cfg, _Sonarr())

    assert report["arrivals"] == []


def test_sonarr_being_down_leaves_the_last_report_alone(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of(show("hard-quiz")))
    first = manage.scan(cfg, _Sonarr())

    class _Down(_Sonarr):
        def all_series(self):
            raise RuntimeError("connection refused")

    again = manage.scan(cfg, _Down())

    assert again["last_scan"] == first["last_scan"]


_PROXIED = "http://tvg:PROXYPASSWORD@sonarr.lan:8989/api/v3"


class _Refused(Exception):
    """requests' HTTPError, near enough, for a Sonarr behind a proxy with a
    login: its text is "NNN ... for url: <response.url>", login and all."""

    def __init__(self, status):
        super().__init__(f"{status} Server Error: Service Unavailable for url: {_PROXIED}/series")
        self.response = types.SimpleNamespace(status_code=status)


class _Refusing(_Sonarr):
    def all_series(self):
        raise _Refused(503)


def test_a_scan_sonarr_fails_logs_how_and_never_requests_message(tmp_path, monkeypatch, caplog):
    """The fetch loop's own log: a Sonarr upgrade answering 503 on scan day put
    the proxy's password in the container log at WARNING, and again at each
    day's retry."""
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of(show("hard-quiz")))

    with caplog.at_level("WARNING", logger="reefarr.manage"):
        manage.scan(cfg_for(tmp_path), _Refusing())

    assert "could not ask Sonarr what it has — skipping. Sonarr answered HTTP 503. " \
           "Check Sonarr's own log" in caplog.text
    assert "PROXYPASSWORD" not in caplog.text and "Server Error" not in caplog.text


def test_every_line_this_subsystem_logs_says_which_subsystem_it_is(tmp_path, monkeypatch,
                                                                   caplog):
    """The log format is "%(asctime)s %(levelname)-7s %(message)s" — no
    %(name)s — so this prefix is the only thing in a container log saying
    which part of the process is talking. It was "recon: " and is "scan: ",
    and nothing pinned it: all fifteen could be changed one at a time and the
    suite would not notice, while the operator's log would read as two
    subsystems.
    """
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of(show("hard-quiz")))
    cfg = cfg_for(tmp_path, platforms=["iview", "netflix"])   # netflix has no catalogue

    with caplog.at_level("INFO", logger="reefarr.manage"):
        manage.scan(cfg, _Sonarr())

    said = [r.getMessage() for r in caplog.records if r.name == "reefarr.manage"]
    assert len(said) > 1, "precondition: the scan logged on more than one path"
    assert all(line.startswith("scan: ") for line in said), said


def test_no_line_in_this_module_logs_without_that_prefix():
    """The one above only reaches the lines a scan walks past. The other
    eleven are on the add and auto_source paths, several of them only on a
    failure, and exercising each to check a string literal would be a fixture
    apiece for no other reason.

    So it is asked of the file: every log call in manage.py, whatever calls it.
    A half-rename is invisible to CI and visible only in the operator's
    container log, where the format carries no logger name and this prefix is
    the only thing saying which subsystem is talking.
    """
    import ast
    from pathlib import Path

    source = Path(manage.__file__).read_text(encoding="utf-8")
    calls = [node for node in ast.walk(ast.parse(source))
             if isinstance(node, ast.Call)
             and isinstance(node.func, ast.Attribute)
             and isinstance(node.func.value, ast.Name) and node.func.value.id == "log"]

    assert len(calls) >= 15, f"precondition: this module still logs a lot ({len(calls)})"
    wrong = [ast.unparse(c)[:70] for c in calls
             if not (c.args and isinstance(c.args[0], ast.Constant)
                     and isinstance(c.args[0].value, str)
                     and c.args[0].value.startswith("scan: "))]
    assert wrong == [], wrong


def test_an_unknown_platform_is_skipped_not_fatal(tmp_path, monkeypatch, caplog):
    cfg = cfg_for(tmp_path, platforms=["iview", "netflix"])
    monkeypatch.setitem(catalogues.CATALOGUES, "iview", catalogue_of(show("hard-quiz")))

    report = manage.scan(cfg, _Sonarr())

    assert report["counts"] == {"iview": 1}


# ── when it runs ───────────────────────────────────────────────────────────


def test_a_scan_that_never_happened_is_due():
    assert manage.due({}, 7) is True


def test_a_scan_from_this_morning_is_not_due():
    now = dt.datetime(2026, 9, 13, 12, tzinfo=dt.timezone.utc)
    state = {"last_scan": (now - dt.timedelta(hours=6)).isoformat()}
    assert manage.due(state, 7, now) is False


def test_a_scan_from_last_week_is_due():
    now = dt.datetime(2026, 9, 13, 12, tzinfo=dt.timezone.utc)
    state = {"last_scan": (now - dt.timedelta(days=7, minutes=1)).isoformat()}
    assert manage.due(state, 7, now) is True


def test_an_unreadable_timestamp_is_due_rather_than_never():
    assert manage.due({"last_scan": "sometime last Tuesday"}, 7) is True


def test_the_clock_survives_a_restart(tmp_path):
    """Its own clock lives in the state file, not in a monotonic counter, so a
    container that restarts twice a day doesn't rescan twice a day."""
    path = tmp_path / "manage.json"
    manage.write_state(path, {"last_scan": dt.datetime.now(dt.timezone.utc).isoformat()})
    assert manage.due(manage.read_state(path), 7) is False


# ...and a scan that was tried and never finished. last_scan only moves once a
# scan has been saved, so a state file that can't be written, or a resolve that
# fails the same way every time, used to make every cycle a full scan.

NOW = dt.datetime(2026, 9, 13, 12, tzinfo=dt.timezone.utc)
LAST_MONTH = (NOW - dt.timedelta(days=30)).isoformat()


def test_a_scan_tried_this_morning_waits_though_the_last_one_to_finish_is_old():
    state = {"last_scan": LAST_MONTH,
             "last_attempt": (NOW - dt.timedelta(hours=6)).isoformat()}
    assert manage.due(state, 7, NOW) is False


def test_a_scan_tried_a_day_ago_is_tried_again():
    """A day, not the whole interval: a failure that was only a bad minute
    shouldn't cost a week of arrivals."""
    state = {"last_scan": LAST_MONTH,
             "last_attempt": (NOW - dt.timedelta(days=1, minutes=1)).isoformat()}
    assert manage.due(state, 7, NOW) is True


def test_a_short_interval_is_not_stretched_by_the_retry():
    state = {"last_attempt": (NOW - dt.timedelta(hours=7)).isoformat()}
    assert manage.due(state, 0.25, NOW) is True


def test_an_attempt_only_this_process_remembers_counts_as_well():
    """For a state file that can't be written, where last_attempt never
    reaches it."""
    assert manage.due({"last_scan": LAST_MONTH}, 7, NOW,
                      attempted=(NOW - dt.timedelta(hours=1)).isoformat()) is False


def test_trying_a_scan_writes_that_down_and_keeps_the_rest(tmp_path):
    path = tmp_path / "manage.json"
    manage.write_state(path, {"last_scan": LAST_MONTH, "known": {"iview": ["a"]}})

    when = manage.attempting(path, manage.read_state(path))

    state = manage.read_state(path)
    assert state["last_attempt"] == when
    assert (state["last_scan"], state["known"]) == (LAST_MONTH, {"iview": ["a"]})
    assert manage.due(state, 7) is False


@pytest.mark.parametrize("field, value", [
    ("known", ["hard-quiz"]),
    ("known", "hard-quiz"),
    ("known", {"iview": "hard-quiz"}),      # a set of its letters, and every show "new"
    ("known", {"iview": 5}),
    ("known", {"iview": [["hard-quiz"]]}),
    ("resolved", [1, 2]),
    ("resolved", "x"),
    ("resolved", ["ab"]),                   # dict() makes that {"a": "b"}
    ("added", "x"),
    ("added", {"hard-quiz": 1}),
    ("added", ["hard-quiz"]),               # a list, and /manage .get()s each entry
    # ...and the rows, which every page .get()s too (test_web has the pages)
    ("absent", ["hard-quiz"]),
    ("arrivals", "x"),
    ("candidates", 5),
])
def test_a_stored_field_of_the_wrong_shape_is_read_as_never_seen(tmp_path, monkeypatch,
                                                                  field, value):
    """A hand edit. `known` a list or a string raised AttributeError, and a
    `resolved` dict() couldn't take raised TypeError, before the report was
    written. attempting() writes the bad field back with last_attempt, so
    every daily retry fell over the same way and no scan ever finished. As
    _cached does for one cache entry: what can't be read counts as never seen,
    and the finished report replaces it."""
    path = tmp_path / "manage.json"
    manage.write_state(path, {"last_scan": LAST_MONTH, field: value})
    monkeypatch.setitem(catalogues.CATALOGUES, "iview",
                        catalogue_of(show("hard-quiz", "Hard Quiz", exact=True)))
    manage.attempting(path, manage.read_state(path))

    report = manage.scan(cfg_for(tmp_path), _Sonarr())

    stored = manage.read_state(path)
    assert stored["last_scan"] != LAST_MONTH, "finished and saved"
    assert stored["known"] == {"iview": ["hard-quiz"]}
    assert all(isinstance(entry, dict) for entry in stored["resolved"].values())
    assert isinstance(stored["added"], list)
    assert all(isinstance(entry, dict) for entry in stored["added"])
    for group in ("arrivals", "candidates", "absent"):
        assert isinstance(stored[group], list)
        assert all(isinstance(row, dict) for row in stored[group])
    if field == "known":
        # a baseline taken, not the whole catalogue as this week's news
        assert (report["first_seen"], report["arrivals"]) == (["iview"], [])


# ── adding, which is the part that is off by default ───────────────────────


def tvdb(title, tvdb_id=555, year=2025, network=None):
    return {"title": title, "tvdbId": tvdb_id, "year": year, "titleSlug": "x",
            "network": network}


def row_for(key="hard-quiz", title="Hard Quiz", platform="iview", exact=True, **extra):
    """One catalogue row. `extra` carries the resolution fields manage.resolve
    stamps on — auto_add only acts on rows that have a tvdb_id, so a test about
    adding has to say so."""
    return {"platform": platform, "key": key, "title": title,
            "url": "https://example.invalid/x", "title_exact": exact, **extra}


def resolved_row(key="hard-quiz", title="Hard Quiz", tvdb_id=555, **kw):
    return row_for(key, title, tvdb_id=tvdb_id, kind="series", real_title=title, **kw)


def addable_cfg(tmp_path, **kw):
    # no auto flag: add_to_sonarr is the button's path and never consulted one
    return cfg_for(tmp_path, root_folder="/tv",
                   quality_profile="Streaming Rip", **kw)


def test_one_unambiguous_tvdb_match_is_added(tmp_path):
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for())

    assert outcome["ok"] is True
    assert sonarr.added[0]["tvdbId"] == 555
    assert sonarr.added[0]["rootFolderPath"] == "/tv"
    assert sonarr.added[0]["qualityProfileId"] == 10
    assert sonarr.added[0]["addOptions"]["searchForMissingEpisodes"] is False


def test_the_exact_title_wins_over_a_pile_of_near_misses(tmp_path):
    """A lookup for "Bluey" comes back with Bluey, Bluey Minisodes and The
    Making of Bluey. Only one of those *is* Bluey."""
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Bluey": [
        tvdb("Bluey Minisodes", 2), tvdb("Bluey", 1), tvdb("The Making of Bluey", 3),
    ]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for("bluey", "Bluey"))

    assert outcome["ok"] is True
    assert sonarr.added[0]["tvdbId"] == 1


def test_a_near_miss_on_its_own_is_still_refused(tmp_path):
    """"Hard Quiz Kids" satisfies any loose comparison against "Hard Quiz" and
    is a different show. This is what auto_add turns loose on a list nobody
    reviewed, so anything short of exact ends up on the page instead."""
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz Kids", 9)]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for())

    assert outcome["ok"] is False
    assert "Pick one by hand" in outcome["detail"]
    assert sonarr.added == []


def test_two_tvdb_entries_with_the_same_title_are_refused(tmp_path):
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Utopia": [tvdb("Utopia", 1, 2014), tvdb("Utopia", 2, 2013)]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for("utopia", "Utopia"))

    assert outcome["ok"] is False
    assert "pick one by hand" in outcome["detail"]
    assert sonarr.added == []


def test_nothing_in_tvdb_is_refused(tmp_path):
    cfg = addable_cfg(tmp_path)
    outcome = manage.add_to_sonarr(cfg, _Sonarr(), row_for())
    assert outcome["ok"] is False
    assert "nothing in TVDB" in outcome["detail"]


def test_something_sonarr_already_has_under_another_name_is_refused(tmp_path):
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(existing=[series("Hard Quiz AU", tvdb_id=555)],
                     lookups={"Hard Quiz": [tvdb("Hard Quiz", 555)]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for())

    assert outcome["ok"] is False
    assert "already in Sonarr" in outcome["detail"]
    assert sonarr.added == []


def test_no_root_folder_means_nothing_is_added(tmp_path):
    """There is no safe guess about where somebody wants a show to land."""
    cfg = cfg_for(tmp_path, quality_profile="Streaming Rip")
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for())

    assert outcome["ok"] is False
    assert "root_folder" in outcome["detail"]
    assert sonarr.added == []


def test_a_profile_that_does_not_exist_means_nothing_is_added(tmp_path):
    cfg = addable_cfg(tmp_path)
    cfg.manage.quality_profile = "Nonexistent"
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for())

    assert outcome["ok"] is False
    assert sonarr.added == []


def test_a_derived_title_is_replaced_with_the_real_one_before_a_lookup(tmp_path, monkeypatch):
    """A derived title is fine for "does Sonarr already have something like
    this" and is not fine for deciding what gets added to somebody's library."""
    monkeypatch.setattr(catalogues, "iview_title", lambda key, timeout=30: "Walking With Dinosaurs")
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Walking With Dinosaurs": [tvdb("Walking With Dinosaurs", 777)]})

    outcome = manage.add_to_sonarr(
        cfg, sonarr,
        row_for("walking-with-dinosaurs", "Walking With Dinosaurs", exact=False),
    )

    assert outcome["ok"] is True
    assert sonarr.added[0]["tvdbId"] == 777


# ── and the source it was found on ─────────────────────────────────────────
#
# Adding from Manage shows used to leave a show half-done: in Sonarr,
# fetching from nothing, with a line on screen telling you to go and write the
# `sources:` entry yourself. Choosing the show on that page *is* choosing the
# source, so there was nothing there to ask for.


CONFIG_YML = """# a hand-written comment, which a save must never eat
sonarr:
  url: http://sonarr:8989
series:
  - tvdb_id: 12
    sources:
      - type: iview
        show: planet-america
"""


def config_for(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text(CONFIG_YML, encoding="utf-8")
    return path


def written(path) -> list:
    """The `series:` list as it now stands on disk.

    ruamel, not PyYAML: conftest.py stubs `yaml` for the whole test run, and a
    stub that answers every safe_load with {} would let these assertions pass
    against a file nothing had written. configwriter uses ruamel for real, so
    reading it back the same way is also reading it back honestly.
    """
    from ruamel.yaml import YAML
    with path.open("r", encoding="utf-8") as f:
        return YAML().load(f)["series"]


def test_adding_a_show_writes_the_source_it_was_found_on(tmp_path):
    """The scan found this show by walking iview's sitemap, so the row *is* an
    address — there is nothing to guess and nothing for anybody to retype."""
    cfg = addable_cfg(tmp_path)
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for(), config_path=config_path)

    assert outcome["ok"] is True
    assert outcome["wired"] is True
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 555)
    assert entry["sources"] == [{"type": "iview", "show": "hard-quiz"}]
    # and the comment above it is still there — see configwriter
    assert "hand-written comment" in config_path.read_text(encoding="utf-8")


def test_a_curiositystream_show_is_addressed_by_series_id_not_by_slug(tmp_path):
    """Each source type names its address differently. That mapping lives on
    the Source class, so this is the test that it is really read from there."""
    cfg = addable_cfg(tmp_path)
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Deep Time History": [tvdb("Deep Time History", 808)]})
    row = row_for("3319", "Deep Time History", platform="curiositystream")

    outcome = manage.add_to_sonarr(cfg, sonarr, row, config_path=config_path)

    assert outcome["ok"] is True
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 808)
    assert entry["sources"] == [{"type": "curiositystream", "series": "3319"}]


def test_an_add_with_nowhere_to_write_is_still_an_add(tmp_path):
    """Sonarr and config.yml are two writes, and only the second one is
    optional. A caller that has no config path — a test, a future CLI flag —
    gets the series added and is told the source was not written."""
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for())

    assert outcome["ok"] is True
    assert outcome["wired"] is False
    assert sonarr.added[0]["tvdbId"] == 555


def test_a_series_already_in_config_keeps_the_entry_it_has(tmp_path):
    """A second entry for one tvdb_id is one config.yml Config.load would let
    shadow the first. Somebody's existing sources are their own work, so this
    reports rather than repairs — and the Sonarr add still happened."""
    cfg = addable_cfg(tmp_path)
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Planet America": [tvdb("Planet America", 12)]})
    row = row_for("planet-america-two", "Planet America")

    outcome = manage.add_to_sonarr(cfg, sonarr, row, config_path=config_path)

    assert outcome["ok"] is True
    assert outcome["wired"] is False
    assert "already in config.yml" in outcome["wiring"]
    assert "no sources: entry written" in outcome["detail"]
    entries = [e for e in written(config_path) if e["tvdb_id"] == 12]
    assert len(entries) == 1
    assert entries[0]["sources"] == [{"type": "iview", "show": "planet-america"}]


def test_a_platform_nothing_can_fetch_from_is_not_written(tmp_path):
    """A `sources:` entry pointing at a type that doesn't exist is one
    Config.load refuses to start on — so it is never written."""
    cfg = addable_cfg(tmp_path)
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Some Show": [tvdb("Some Show", 42)]})
    row = row_for("x", "Some Show", platform="stan")

    outcome = manage.add_to_sonarr(cfg, sonarr, row, config_path=config_path)

    assert outcome["ok"] is True
    assert outcome["wired"] is False
    assert [e for e in written(config_path) if e["tvdb_id"] == 42] == []


# ── somewhere to fetch what Sonarr already has ─────────────────────────────
#
# The only thing this project does by itself. A show Sonarr has and a platform
# carries is somewhere to get it: a second source for a series that already has
# one, or the first for one that has none. Finding it is a name match;
# *offering* it is not, because a name match alone has picked the wrong series
# twice on one real library — see manage.sourceable. So most of what is tested
# here is the difference between a candidate and an offer.
#
# What is deliberately impossible is the other direction. Nothing in here adds
# a series to Sonarr: that was `auto_add`, and what it did was put a Channel 4
# documentary about Tony Blair in somebody's library off a weekly timer.


def spec(tvdb_id, *types, address="show"):
    return SeriesSpec(tvdb_id=tvdb_id,
                      sources=[SourceSpec(type=t, options={address: "x"}) for t in types])


def tracked_cfg(tmp_path, *specs, **kw):
    cfg = cfg_for(tmp_path, **kw)
    cfg.series = list(specs)
    return cfg


def report_with(candidates=(), absent=()):
    return {"candidates": list(candidates), "absent": list(absent), "arrivals": []}


def lib(*tvdb_ids, monitored=True, titles=None, slugs=True):
    """{tvdb_id: sonarr series} — membership of this is what decides an offer.

    titleSlug rides along because sourceable copies it onto the row as
    for_slug, which is how the page links a series to its Sonarr record.
    """
    return {t: {"tvdbId": t, "monitored": monitored,
                "title": (titles or {}).get(t, f"Series {t}"),
                **({"titleSlug": f"series-{t}"} if slugs else {})} for t in tvdb_ids}


def test_a_tracked_series_carried_elsewhere_is_offered_as_a_second_source():
    """Junior Vets is tracked from YouTube. iview turns out to carry it too."""
    tracked = {270734: {"youtube"}}
    row = row_for("junior-vets", "Junior Vets", tvdb_id=270734, for_tvdb_id=270734,
                  for_title="Junior Vets")

    offers = manage.sourceable(report_with(candidates=[row]), lib(270734), tracked)

    assert [(o["platform"], o["key"], o["have"], o["tracked"]) for o in offers] == [
        ("iview", "junior-vets", ["youtube"], True)]


def test_an_offer_carries_sonarrs_own_slug_for_the_series():
    """The key Sonarr's UI routes /series/<titleSlug> by, lifted off the record
    already in hand so the link costs no request. Absent where Sonarr's record
    hasn't got one, and the page then renders the name as text rather than as
    a link that could only 404."""
    row = row_for("bluey", "Bluey", tvdb_id=331757, for_tvdb_id=331757)

    with_slug = manage.sourceable(report_with(candidates=[row]), lib(331757), {})
    without = manage.sourceable(report_with(candidates=[row]), lib(331757, slugs=False), {})

    assert [o["for_slug"] for o in with_slug] == ["series-331757"]
    assert [o["for_slug"] for o in without] == [None]


def test_a_series_already_fetched_from_that_platform_is_not_offered():
    tracked = {270734: {"youtube", "iview"}}
    row = row_for("junior-vets", "Junior Vets", tvdb_id=270734, for_tvdb_id=270734)

    assert manage.sourceable(report_with(candidates=[row]), lib(270734), tracked) == []


def test_a_series_sonarr_has_that_nothing_fetches_gets_its_first_source():
    """The larger half, and the one that used to be discarded: Sonarr monitors
    it, config.yml has never heard of it, and a catalogue carries it. 24 of
    iview's 34 name matches on one real library looked like this."""
    row = row_for("bluey", "Bluey", tvdb_id=331757, for_tvdb_id=331757)

    offers = manage.sourceable(report_with(candidates=[row]), lib(331757),
                               {270734: {"youtube"}})

    assert [(o["key"], o["have"], o["tracked"]) for o in offers] == [("bluey", [], False)]


def test_a_show_no_longer_in_sonarr_is_not_offered():
    """Sonarr's library decides membership and is asked fresh, so a series
    removed from it since the scan has nothing left to be sourced for."""
    row = row_for("bluey", "Bluey", tvdb_id=331757, for_tvdb_id=331757)

    assert manage.sourceable(report_with(candidates=[row]), lib(), {}) == []


def test_an_unmonitored_untracked_series_is_left_alone():
    """Sonarr isn't looking for it either, so there is no gap to close — the
    same exclusion discover.missing_series makes, for the same reason."""
    row = row_for("bluey", "Bluey", tvdb_id=331757, for_tvdb_id=331757)

    assert manage.sourceable(report_with(candidates=[row]),
                             lib(331757, monitored=False), {}) == []


def test_an_unmonitored_series_that_is_tracked_still_gets_a_second_source():
    """Somebody chose to track that one, and may monitor it again."""
    row = row_for("bluey", "Bluey", tvdb_id=331757, for_tvdb_id=331757)

    offers = manage.sourceable(report_with(candidates=[row]),
                               lib(331757, monitored=False), {331757: {"youtube"}})

    assert [o["key"] for o in offers] == ["bluey"]


def test_an_offer_needs_the_lookup_to_agree_with_the_name_match():
    """The live case this exists for: iview's `would-i-lie-to-you` title-matches
    two Sonarr series — the UK show and the tracked Australian one — and which
    one the name match gets back is whichever the library lists first.

    Note which way round this has to be tested to mean anything. Both series are
    in Sonarr, so membership refuses nothing; only the disagreement can.
    """
    tracked = {416047: {"youtube"}}
    row = row_for("would-i-lie-to-you", "Would I Lie To You",
                  tvdb_id=416047,        # the lookup: the tracked Australian one
                  for_tvdb_id=82548,     # the name match: the UK one
                  for_title="Would I Lie to You?")

    assert manage.sourceable(report_with(candidates=[row]), lib(416047, 82548),
                             tracked) == [], \
        "the name match said one series and the lookup said another"


def test_the_disagreement_is_refused_whichever_way_round_it_is():
    tracked = {416047: {"youtube"}}
    row = row_for("would-i-lie-to-you", "Would I Lie To You", tvdb_id=82548,
                  for_tvdb_id=416047, for_title="Would I Lie to You? (AU)")

    assert manage.sourceable(report_with(candidates=[row]), lib(416047, 82548),
                             tracked) == []


def test_a_candidate_that_was_never_looked_up_is_not_offered():
    """A name match on its own is what makes a candidate, never an offer. The
    resolve pass is what turns one into the other."""
    tracked = {270734: {"youtube"}}
    row = row_for("junior-vets", "Junior Vets", for_tvdb_id=270734)  # no tvdb_id

    assert manage.sourceable(report_with(candidates=[row]), lib(270734), tracked) == []


def test_a_show_absent_under_a_different_name_is_offered_too():
    """No name match at all, but it resolved to a series Sonarr has. The same
    offer found the other way round — and without this it would sit on the
    worklist with an Add button that can only say "already in Sonarr"."""
    tracked = {331757: {"curiositystream"}}
    row = row_for("bluey-the-show", "Bluey The Show", tvdb_id=331757,
                  tvdb_title="Bluey")

    offers = manage.sourceable(report_with(absent=[row]), lib(331757), tracked)

    assert [o["key"] for o in offers] == ["bluey-the-show"]
    assert offers[0]["have"] == ["curiositystream"]


def test_an_offer_borrows_sonarrs_name_for_the_series_when_it_has_none():
    """The row is about a series in somebody's library, so the page has to be
    able to say what *they* call it, not only what the platform does."""
    row = row_for("bluey-the-show", "Bluey The Show", tvdb_id=331757)

    offers = manage.sourceable(report_with(absent=[row]),
                               lib(331757, titles={331757: "Bluey"}), {})

    assert offers[0]["for_title"] == "Bluey"


def test_offers_are_ordered_by_the_name_the_library_uses():
    tracked = {1: {"youtube"}, 2: {"youtube"}, 3: {"youtube"}}
    rows = [row_for("c", "C", tvdb_id=3, for_tvdb_id=3, tvdb_title="Zebra"),
            row_for("a", "A", tvdb_id=1, for_tvdb_id=1, tvdb_title="Aardvark"),
            row_for("b", "B", tvdb_id=2, for_tvdb_id=2, tvdb_title="Mongoose")]

    offers = manage.sourceable(report_with(candidates=rows), lib(1, 2, 3), tracked)

    assert [o["tvdb_title"] for o in offers] == ["Aardvark", "Mongoose", "Zebra"]


def test_a_scan_keeps_the_candidates_it_used_to_throw_away(tmp_path, monkeypatch):
    cfg = tracked_cfg(tmp_path, spec(555, "youtube"))
    monkeypatch.setitem(catalogues.CATALOGUES, "iview",
                        catalogue_of(show("hard-quiz"), show("bluey")))
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: {"title": catalogues.title_from_slug(k),
                                                  "kind": "series", "episode_count": 1})
    sonarr = _Sonarr(existing=[series("Hard Quiz", "hard-quiz", tvdb_id=555)],
                     lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    report = manage.scan(cfg, sonarr, resolve_budget=-1, resolve_seconds=-1)

    assert [r["key"] for r in report["candidates"]] == ["hard-quiz"], \
        "the show Sonarr has is kept; the one it lacks is an absent row instead"
    assert [r["key"] for r in report["absent"]] == ["bluey"]
    assert [o["key"] for o in manage.sourceable(report, lib(555),
                                                manage.tracked_sources(cfg))] == ["hard-quiz"]


def test_a_candidate_is_resolved_before_the_rest_of_the_backlog(tmp_path, monkeypatch):
    """It has to be resolved at all, or it can never become an offer — and it is
    a handful of rows against a backlog of a thousand, so it goes near the
    front rather than behind them."""
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: {"title": k, "kind": "series",
                                                  "episode_count": 1})
    cfg = cfg_for(tmp_path)
    report = {
        "arrivals": [row_for("new", "New", exact=False)],
        "candidates": [row_for("in-sonarr-already", "In Sonarr Already", exact=False)],
        "absent": [row_for(f"old-{i}", f"Old {i}", exact=False) for i in range(20)]
                  + [row_for("new", "New", exact=False)],
    }

    manage.resolve(cfg, _Sonarr(), report, budget=2)

    assert set(report["resolved"]) == {"iview:new", "iview:in-sonarr-already"}


def test_adding_a_second_source_appends_it_after_the_first(tmp_path):
    """runner._plan walks a series' sources in order and each only looks at
    what the ones before it missed, so appending *is* the priority decision:
    the source already there keeps first refusal."""
    config_path = config_for(tmp_path)
    row = row_for("gruen", "Gruen", platform="curiositystream", tvdb_id=12)

    wired, detail = manage.wire_alternate(config_path, 12, row)

    assert wired is True
    assert detail == "curiositystream gruen"
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 12)
    assert list(entry["sources"]) == [{"type": "iview", "show": "planet-america"},
                                      {"type": "curiositystream", "series": "gruen"}]
    assert "hand-written comment" in config_path.read_text(encoding="utf-8")


def test_the_same_second_source_is_never_written_twice(tmp_path):
    config_path = config_for(tmp_path)
    row = row_for("gruen", "Gruen", platform="curiositystream", tvdb_id=12)
    manage.wire_alternate(config_path, 12, row)

    wired, detail = manage.wire_alternate(config_path, 12, row)

    assert wired is False
    assert "already fetches from curiositystream" in detail
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 12)
    assert len(entry["sources"]) == 2, "the second press did nothing, not something"


def test_a_second_source_for_a_series_that_is_not_there_is_refused(tmp_path):
    config_path = config_for(tmp_path)
    row = row_for("gruen", "Gruen", platform="curiositystream", tvdb_id=999)

    wired, detail = manage.wire_alternate(config_path, 999, row)

    assert wired is False
    assert "not in config.yml" in detail


def test_wire_picks_the_write_that_matches_what_config_yml_has(tmp_path):
    """The caller's question is "make this fetchable" either way; which of the
    two writes that becomes is a fact about config.yml, not a decision."""
    config_path = config_for(tmp_path)
    tracked_row = row_for("gruen", "Gruen", platform="curiositystream", for_tvdb_id=12)
    new_row = row_for("bluey", "Bluey", for_tvdb_id=99)

    assert manage.wire(config_path, tracked_row, tracked=True)[0] is True
    assert manage.wire(config_path, new_row, tracked=False)[0] is True

    entries = {int(e["tvdb_id"]): e for e in written(config_path)}
    assert len(entries[12]["sources"]) == 2, "appended to the entry that existed"
    assert list(entries[99]["sources"]) == [{"type": "iview", "show": "bluey"}], \
        "and created one for the series that had none"


def test_an_offer_disappears_once_the_source_is_there():
    """Nothing is remembered about a write, because nothing needs to be: the
    offer is computed against config.yml, and config.yml is what changed."""
    tracked = {12: {"iview"}}
    row = row_for("gruen", "Gruen", platform="curiositystream", tvdb_id=12,
                  for_tvdb_id=12)
    report = report_with(candidates=[row])
    assert len(manage.sourceable(report, lib(12), tracked)) == 1

    tracked[12].add("curiositystream")

    assert manage.sourceable(report, lib(12), tracked) == []


def test_a_series_already_at_the_form_ceiling_is_not_offered(tmp_path):
    """add_source_to_series refuses the fifth source, so offering one is a
    button that can only ever come back refused — the same dead control the
    season check takes off the Add list, for the same reason."""
    cfg = tracked_cfg(tmp_path, spec(12, *(["youtube"] * configwriter.MAX_SOURCES),
                                     address="url"))
    row = row_for("gruen", "Gruen", platform="curiositystream", tvdb_id=12,
                  for_tvdb_id=12)

    assert manage.sourceable(report_with(candidates=[row]), lib(12),
                             manage.tracked_sources(cfg)) == []


def test_a_series_one_short_of_the_ceiling_is_still_offered(tmp_path):
    """The ceiling is the count the write refuses, not one below it: the whole
    point of the fourth row is that it can be filled from here."""
    cfg = tracked_cfg(tmp_path, spec(12, *(["youtube"] * (configwriter.MAX_SOURCES - 1)),
                                     address="url"))
    row = row_for("gruen", "Gruen", platform="curiositystream", tvdb_id=12,
                  for_tvdb_id=12)

    assert [o["key"] for o in manage.sourceable(report_with(candidates=[row]), lib(12),
                                                manage.tracked_sources(cfg))] == ["gruen"]


def test_a_row_names_each_platform_it_is_already_fetched_from_once(tmp_path):
    """tracked_sources counts sources and names types, and Planet America is
    both at once: three sources, two of them YouTube. "fetched from youtube
    and youtube" describes nothing."""
    cfg = tracked_cfg(tmp_path, spec(12, "iview", "youtube", "youtube", address="url"))
    row = row_for("gruen", "Gruen", platform="curiositystream", tvdb_id=12,
                  for_tvdb_id=12)

    offers = manage.sourceable(report_with(candidates=[row]), lib(12),
                               manage.tracked_sources(cfg))

    assert [o["have"] for o in offers] == [["iview", "youtube"]]


# ── auto_source, the only thing that writes unattended ─────────────────────


def sourcing_cfg(tmp_path, *specs, **kw):
    return tracked_cfg(tmp_path, *specs, auto_source=True, **kw)


def offer_row(key="gruen", title="Gruen", platform="curiositystream", tvdb_id=12):
    return row_for(key, title, platform=platform, tvdb_id=tvdb_id,
                   for_tvdb_id=tvdb_id, kind="series", real_title=title)


def test_auto_source_is_off_by_default():
    assert ManageSpec().auto_source is False


def test_auto_source_does_nothing_when_it_is_off(tmp_path):
    cfg = tracked_cfg(tmp_path, spec(12, "iview"))
    config_path = config_for(tmp_path)

    outcomes = manage.auto_source(cfg, _Sonarr(existing=[series("Gruen", tvdb_id=12)]),
                                  report_with(candidates=[offer_row()]), config_path)

    assert outcomes == []
    assert len(next(e for e in written(config_path) if e["tvdb_id"] == 12)["sources"]) == 1


def test_auto_source_writes_a_second_source_for_a_tracked_series(tmp_path):
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    config_path = config_for(tmp_path)

    outcomes = manage.auto_source(cfg, _Sonarr(existing=[series("Gruen", tvdb_id=12)]),
                                  report_with(candidates=[offer_row()]), config_path)

    assert [(o["ok"], o["detail"]) for o in outcomes] == [(True, "curiositystream gruen")]
    entry = next(e for e in written(config_path) if e["tvdb_id"] == 12)
    assert [s["type"] for s in entry["sources"]] == ["iview", "curiositystream"]


def test_auto_source_writes_a_first_source_for_a_series_nothing_fetches(tmp_path):
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    config_path = config_for(tmp_path)
    row = offer_row("bluey", "Bluey", platform="iview", tvdb_id=331757)

    manage.auto_source(cfg, _Sonarr(existing=[series("Bluey", tvdb_id=331757)]),
                       report_with(candidates=[row]), config_path)

    entry = next(e for e in written(config_path) if e["tvdb_id"] == 331757)
    assert list(entry["sources"]) == [{"type": "iview", "show": "bluey"}]


def test_auto_source_never_adds_anything_to_sonarr(tmp_path):
    """The whole point of the rewrite. The library is somebody's own statement
    of what they want, and a timer has no opinion about it."""
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(existing=[series("Gruen", tvdb_id=12)],
                     lookups={"Gruen": [tvdb("Gruen", tvdb_id=12)]})

    manage.auto_source(cfg, sonarr, report_with(candidates=[offer_row()]), config_path)

    assert sonarr.added == [], "nothing was created in Sonarr"


def test_auto_source_will_not_touch_a_show_sonarr_does_not_have(tmp_path):
    """Everything on the absent list is exactly that. It is a worklist for a
    human, and pressing Add is the only way anything from it enters a library."""
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    config_path = config_for(tmp_path)
    before = config_path.read_text(encoding="utf-8")

    outcomes = manage.auto_source(
        cfg, _Sonarr(existing=[series("Gruen", tvdb_id=12)]),
        report_with(absent=[offer_row("hard-quiz", "Hard Quiz", platform="iview",
                                      tvdb_id=555)]),
        config_path)

    assert outcomes == []
    assert config_path.read_text(encoding="utf-8") == before


def test_auto_source_does_its_cap_and_leaves_the_rest(tmp_path, caplog):
    """Unlike the old cap this does not refuse outright. Every row is verified
    against one specific series Sonarr already has, and the population is
    bounded by the library — so a partial pass is useful, not dangerous."""
    flood = [offer_row(f"cs-{i}", f"Show {i}", tvdb_id=1000 + i)
             for i in range(manage.MAX_AUTO_SOURCES + 4)]
    existing = [series(f"Show {i}", tvdb_id=1000 + i) for i in range(len(flood))]
    cfg = sourcing_cfg(tmp_path, *[spec(1000 + i, "iview") for i in range(len(flood))])
    config_path = config_for(tmp_path)

    with caplog.at_level("INFO"):
        outcomes = manage.auto_source(cfg, _Sonarr(existing=existing),
                                      report_with(candidates=flood), config_path)

    assert len(outcomes) == manage.MAX_AUTO_SOURCES
    assert "the rest next" in caplog.text


def test_what_was_sourced_is_remembered(tmp_path):
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    config_path = config_for(tmp_path)
    report = report_with(candidates=[offer_row()])

    manage.auto_source(cfg, _Sonarr(existing=[series("Gruen", tvdb_id=12)]),
                       report, config_path)

    stored = json.loads((tmp_path / "manage.json").read_text(encoding="utf-8"))
    assert [(r["tvdb_id"], r["platform"]) for r in stored["sourced"]] == \
        [(12, "curiositystream")]


def test_auto_source_will_not_grow_a_series_past_what_the_form_can_edit(tmp_path, caplog):
    """The one way the app could put a series beyond its own edit form, and it
    did it with nobody watching.

    A scan appended a source to a series that already had every row the form
    draws. Weeks later somebody opens that series to change something and the
    page refuses every save, telling them to hand-edit config.yml — a file the
    web container is also writing — over a source the app added by itself
    overnight.

    Left off the offers, not attempted and refused: the ceiling doesn't move
    by itself, so a row kept and refused is a row attempted and logged on
    every scan for as long as the series stays at four. The write refuses it
    too (configwriter.add_source_to_series), which is what catches the entry
    somebody fills in by hand mid-cycle.
    """
    cfg = sourcing_cfg(tmp_path, spec(12, *(["youtube"] * configwriter.MAX_SOURCES),
                                      address="url"))
    config_path = tmp_path / "config.yml"
    rows = "\n".join(f"      - type: youtube\n        url: https://y.example/{i}"
                     for i in range(configwriter.MAX_SOURCES))
    full = f"sonarr:\n  url: http://sonarr:8989\nseries:\n  - tvdb_id: 12\n    sources:\n{rows}\n"
    config_path.write_text(full, encoding="utf-8")

    with caplog.at_level("INFO"):
        outcomes = manage.auto_source(cfg, _Sonarr(existing=[series("Gruen", tvdb_id=12)]),
                                      report_with(candidates=[offer_row()]), config_path)

    assert outcomes == []
    assert "Gruen" not in caplog.text, "nothing to report every scan, forever"
    assert config_path.read_text(encoding="utf-8") == full, "refused before any write"


def test_auto_source_with_sonarr_down_writes_nothing(tmp_path):
    """Its whole test is "does Sonarr have this", so an unanswered Sonarr means
    it cannot know and must not guess."""
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    config_path = config_for(tmp_path)
    before = config_path.read_text(encoding="utf-8")

    class _Down(_Sonarr):
        def all_series(self):
            raise RuntimeError("connection refused")

    assert manage.auto_source(cfg, _Down(), report_with(candidates=[offer_row()]),
                              config_path) == []
    assert config_path.read_text(encoding="utf-8") == before


def test_auto_source_sonarr_fails_logs_how_and_never_requests_message(tmp_path, caplog):
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))

    with caplog.at_level("WARNING", logger="reefarr.manage"):
        manage.auto_source(cfg, _Refusing(), report_with(candidates=[offer_row()]),
                           config_for(tmp_path))

    assert "auto_source could not ask Sonarr what it has — skipping. Sonarr answered " \
           "HTTP 503. Check Sonarr's own log" in caplog.text
    assert "PROXYPASSWORD" not in caplog.text and "Server Error" not in caplog.text


def test_auto_source_with_config_yml_missing_writes_no_stub(tmp_path):
    """The loop keeps its last good config through a config.yml that has gone
    missing, so auto_source still runs, and a first source for an untracked
    series used to create config.yml holding that one series. The next cycle
    loaded it as the real config: Sonarr's default address, and every other
    series gone."""
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    config_path = tmp_path / "config.yml"
    row = offer_row("bluey", "Bluey", platform="iview", tvdb_id=331757)

    outcomes = manage.auto_source(cfg, _Sonarr(existing=[series("Bluey", tvdb_id=331757)]),
                                  report_with(candidates=[row]), config_path)

    assert [o["ok"] for o in outcomes] == [False]
    assert "nothing was written" in outcomes[0]["detail"]
    assert not config_path.exists()


def test_auto_source_on_a_config_yml_that_wont_parse_says_so_and_goes_on(tmp_path, caplog):
    """Somebody halfway through an edit. ruamel's parse error used to escape
    _wire, and the loop logged it as a failed scan — the scan had
    been fine — with every row after the first never tried."""
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    config_path = tmp_path / "config.yml"
    broken = 'sonarr:\n  url: http://sonarr:8989\nseries:\n  - tvdb_id: 12\n    note: "half typed\n'
    config_path.write_text(broken, encoding="utf-8")
    rows = [offer_row("bluey", "Bluey", platform="iview", tvdb_id=331757),
            offer_row("gruen", "Gruen", platform="iview", tvdb_id=331758)]

    with caplog.at_level("WARNING"):
        outcomes = manage.auto_source(
            cfg, _Sonarr(existing=[series("Bluey", tvdb_id=331757),
                                   series("Gruen", tvdb_id=331758)]),
            report_with(candidates=rows), config_path)

    assert [o["ok"] for o in outcomes] == [False, False], "each row is tried, and each says why"
    assert all("isn't valid YAML" in o["detail"] and "line 6" in o["detail"] for o in outcomes)
    assert "could not write the source" in caplog.text
    assert config_path.read_text(encoding="utf-8") == broken


# a key written twice, carrying a secret each time. PyYAML takes the second
# without a word, so Config.load, the loop and the web UI all carry on with the
# file, and only ruamel's write fails — with both values in its problem text
DOUBLED = ("sonarr:\n  url: http://sonarr.invalid\nnotify:\n  enabled: false\n"
           "  url: https://hooks.example/SECRET1\n  url: https://hooks.example/SECRET2\n\n"
           "series:\n  - tvdb_id: 12\n    sources:\n      - type: iview\n"
           "        show: already-configured\n")


def test_a_key_written_twice_is_said_by_line_and_never_by_its_values(tmp_path, caplog):
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"))
    config_path = tmp_path / "config.yml"
    config_path.write_text(DOUBLED, encoding="utf-8")
    row = offer_row("bluey", "Bluey", platform="iview", tvdb_id=331757)

    with caplog.at_level("INFO"):
        outcomes = manage.auto_source(cfg, _Sonarr(existing=[series("Bluey", tvdb_id=331757)]),
                                      report_with(candidates=[row]), config_path)

    assert [o["ok"] for o in outcomes] == [False]
    assert "a key that appears twice at line 6, column 3" in outcomes[0]["detail"]
    assert "SECRET" not in outcomes[0]["detail"]
    assert "SECRET" not in caplog.text
    assert config_path.read_text(encoding="utf-8") == DOUBLED


# ── what a row actually is: 45% of iview is films ──────────────────────────


def test_a_film_is_never_offered_to_sonarr(monkeypatch):
    """The single biggest reason a scan row isn't addable, and it isn't naming.

    iview files films under /show/ exactly as it files television — "The Firm"
    is a slug beside "Poldark" — and 45% of its sitemap is films. Sonarr holds
    television, so a film is not a near-miss to be matched harder at; it's the
    wrong library, and saying so is the whole answer.
    """
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: {"title": "The Firm", "kind": "feature",
                                                  "episode_count": None})
    sonarr = _Sonarr(lookups={"The Firm": [tvdb("The Firm")]})

    out = manage.resolve_one(sonarr, row_for("firm", "Firm", exact=False))

    assert out["kind"] == "feature"
    assert out["tvdb_id"] is None
    assert "film" in out["why"]
    # and it was never looked up: a film's name is not the question
    assert sonarr.lookups_asked == []


def test_a_film_is_refused_even_if_something_asks_directly(tmp_path):
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"The Firm": [tvdb("The Firm")]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for(
        "firm", "Firm", kind="feature", why="a film, not a series"))

    assert outcome["ok"] is False
    assert sonarr.added == []


def test_a_slug_the_sitemap_still_lists_but_the_api_404s(monkeypatch):
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: {"title": None, "kind": "gone",
                                                  "episode_count": None})
    out = manage.resolve_one(_Sonarr(), row_for("australia-remastered-wild", "x", exact=False))
    assert out["kind"] == "gone"
    assert out["tvdb_id"] is None


def test_the_real_title_is_what_gets_looked_up_not_the_slug(monkeypatch):
    """iview's slugs drop a leading "The", so the derived title misses.

    "secret-river" is *The* Secret River, which TVDB has and "Secret River"
    doesn't match. Measured over a sample of 40, fetching the real title lifted
    single exact matches from 15 to 19 — for one request.
    """
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: {"title": "The Secret River",
                                                  "kind": "series", "episode_count": 6})
    sonarr = _Sonarr(lookups={"The Secret River": [tvdb("The Secret River", tvdb_id=296404)]})

    out = manage.resolve_one(sonarr, row_for("secret-river", "Secret River", exact=False))

    assert out["tvdb_id"] == 296404
    assert out["title"] == "The Secret River"


# ── the network tiebreak, which is deliberately weak ───────────────────────


def test_the_platforms_own_network_breaks_a_tie_on_the_title():
    """"The Moodys" is an ABC show and a FOX one. This is iview, so: the ABC one."""
    sonarr = _Sonarr(lookups={"The Moodys": [
        tvdb("The Moodys", tvdb_id=1, year=2012, network="ABC TV"),
        tvdb("The Moodys (US)", tvdb_id=2, year=2019, network="FOX"),
    ]})
    # the (US) one doesn't match on title anyway; make both match exactly
    sonarr.lookups["The Moodys"][1]["title"] = "The Moodys"

    match, why = manage.find_in_tvdb(sonarr, "The Moodys",
                                     catalogues.PLATFORM_NETWORKS["iview"])

    assert match["tvdbId"] == 1, why


def test_a_tie_with_no_candidate_on_the_platform_stays_a_tie():
    """iview carries a great deal of imported British television.

    Poldark (1975) and Poldark (2015) are both BBC One. There is no ABC
    candidate to prefer and no honest way to choose between them, so the
    tiebreak has to decline — its whole licence is "exactly one of these is on
    the platform's own network".
    """
    sonarr = _Sonarr(lookups={"Poldark": [
        tvdb("Poldark", tvdb_id=1, year=1975, network="BBC One"),
        tvdb("Poldark", tvdb_id=2, year=2015, network="BBC One"),
    ]})

    match, why = manage.find_in_tvdb(sonarr, "Poldark",
                                     catalogues.PLATFORM_NETWORKS["iview"])

    assert match is None
    assert "pick one by hand" in why


def test_the_tiebreak_cannot_promote_something_that_did_not_match_the_name():
    """It only ever chooses among exact title matches, never widens the net."""
    sonarr = _Sonarr(lookups={"Hard Quiz": [
        tvdb("Hard Quiz Kids", tvdb_id=9, network="ABC TV"),
    ]})

    match, why = manage.find_in_tvdb(sonarr, "Hard Quiz",
                                     catalogues.PLATFORM_NETWORKS["iview"])

    assert match is None
    assert "exactly that" in why


# ── the resolution cache ───────────────────────────────────────────────────


def test_a_settled_answer_is_never_asked_about_twice(tmp_path, monkeypatch):
    """~700 films a week, forever, is the cost of not caching this."""
    calls = []

    def detail(platform, key, timeout=30):
        calls.append(key)
        return {"title": "The Firm", "kind": "feature", "episode_count": None}

    monkeypatch.setattr(catalogues, "detail", detail)
    cfg = cfg_for(tmp_path)
    report = {"absent": [row_for("firm", "Firm", exact=False)], "arrivals": []}

    manage.resolve(cfg, _Sonarr(), report)
    first = list(calls)
    # second pass, same report object reused the way scan() reuses state
    manage.resolve(cfg, _Sonarr(), report)

    assert first == ["firm"]
    assert calls == ["firm"], "a film was asked about twice"


def test_the_budget_stops_the_first_scan_short_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: {"title": k, "kind": "series",
                                                  "episode_count": 1})
    cfg = cfg_for(tmp_path)
    rows = [row_for(f"show-{i}", f"Show {i}", exact=False) for i in range(10)]
    report = {"absent": rows, "arrivals": []}

    manage.resolve(cfg, _Sonarr(), report, budget=4)

    assert len(report["resolved"]) == 4
    assert report["counts_by_kind"]["not_looked_up"] == 6


def test_a_negative_budget_means_no_ceiling(tmp_path, monkeypatch):
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: {"title": k, "kind": "series",
                                                  "episode_count": 1})
    cfg = cfg_for(tmp_path)
    report = {"absent": [row_for(f"s-{i}", f"S {i}", exact=False) for i in range(7)],
              "arrivals": []}

    manage.resolve(cfg, _Sonarr(), report, budget=-1)

    assert len(report["resolved"]) == 7
    assert report["counts_by_kind"]["not_looked_up"] == 0


def test_arrivals_are_resolved_before_the_rest_of_the_backlog(tmp_path, monkeypatch):
    """The report leads with arrivals, so they must never be the rows that
    got cut off by the budget."""
    asked = []

    def detail(platform, key, timeout=30):
        asked.append(key)
        return {"title": key, "kind": "series", "episode_count": 1}

    monkeypatch.setattr(catalogues, "detail", detail)
    cfg = cfg_for(tmp_path)
    backlog = [row_for(f"old-{i}", f"Old {i}", exact=False) for i in range(20)]
    new = row_for("brand-new", "Brand New", exact=False)
    report = {"absent": backlog + [new], "arrivals": [new]}

    manage.resolve(cfg, _Sonarr(), report, budget=1)

    assert asked == ["brand-new"]


def test_a_film_is_never_offered_however_it_arrives(tmp_path):
    """45% of iview's catalogue is films, and no amount of title matching makes
    one into something Sonarr can hold. The old cap arithmetic that had to keep
    40 of them from crowding out the real arrivals is gone with auto_add."""
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    outcome = manage.add_to_sonarr(
        cfg, sonarr, row_for("film-1", "Film 1", kind="feature", why="a film"))

    assert outcome["ok"] is False
    assert sonarr.added == []


def test_a_row_whose_tvdb_id_shifted_underneath_the_page_is_refused(tmp_path):
    """The page named a series next to the button. Adding a different one
    because a lookup moved is the worst kind of surprise."""
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz", tvdb_id=999)]})

    outcome = manage.add_to_sonarr(cfg, sonarr, resolved_row(tvdb_id=555))

    assert outcome["ok"] is False
    assert "look again" in outcome["detail"]
    assert sonarr.added == []


def test_a_long_sweep_does_not_lose_everything_if_it_dies_halfway(tmp_path, monkeypatch):
    """--resolve-all over iview is ~1600 requests over several minutes.

    Holding the answers in memory until the end means one timeout throws away
    all of them and the next attempt starts from nothing — which is worst on
    the first sweep, the one where there's the most to lose.
    """
    monkeypatch.setattr(manage, "RESOLVE_FLUSH_EVERY", 5)
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: {"title": k, "kind": "series",
                                                  "episode_count": 1})
    cfg = cfg_for(tmp_path)
    rows = [row_for(f"s-{i}", f"S {i}", exact=False) for i in range(12)]

    boom = {"n": 0}
    real_one = manage.resolve_one

    def explode(sonarr, row, timeout=30, **kw):
        boom["n"] += 1
        if boom["n"] > 7:
            raise RuntimeError("iview stopped answering")
        return real_one(sonarr, row, timeout=timeout, **kw)

    monkeypatch.setattr(manage, "resolve_one", explode)

    with pytest.raises(RuntimeError):
        manage.resolve(cfg, _Sonarr(), {"absent": rows, "arrivals": []}, budget=-1)

    stored = json.loads((tmp_path / "manage.json").read_text(encoding="utf-8"))
    assert len(stored["resolved"]) == 5, "the first flush should have survived"


class _Killed(BaseException):
    """The process going away mid-scan — `docker compose up -d`, a host
    restart — which nothing in a scan catches or gets to clean up after."""


def test_a_scan_that_dies_after_a_flush_is_tried_again_in_a_day(tmp_path, monkeypatch):
    """The flush used to write the whole half-done report: last_scan now, no
    last_attempt, this scan's `known`. So a scan that died after one was on
    disk as a scan that had finished, due() waited the full interval, and the
    arrivals it never got to report weren't new any more when it came round.
    Only the answers are the flush's to keep; the rest is the last scan's
    until this one is saved."""
    monkeypatch.setattr(manage, "RESOLVE_FLUSH_EVERY", 5)
    path = tmp_path / "manage.json"
    last_week = (NOW - dt.timedelta(days=8)).isoformat()
    manage.write_state(path, {"last_scan": last_week, "counts_by_kind": {"addable": 0},
                              "known": {"curiositystream": ["1"]}})
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream", catalogue_of(*(
        show(str(i), f"Show {i}", platform="curiositystream", exact=True)
        for i in range(1, 13))))

    class _Dies(_Sonarr):
        def lookup(self, term):
            if len(self.lookups_asked) == 7:
                raise _Killed()
            return super().lookup(term)

    when = manage.attempting(path, manage.read_state(path))
    with pytest.raises(_Killed):
        manage.scan(cfg_for(tmp_path, platforms=["curiositystream"]), _Dies())

    stored = manage.read_state(path)
    assert len(stored["resolved"]) == 5, "the answers it had are kept"
    assert (stored["last_scan"], stored["last_attempt"]) == (last_week, when)
    assert stored["known"] == {"curiositystream": ["1"]}, "and 2 to 12 are still news"
    assert stored["counts_by_kind"] == {"addable": 0}
    tried = dt.datetime.fromisoformat(when)
    assert manage.due(stored, 7, tried + dt.timedelta(hours=6)) is False
    assert manage.due(stored, 7, tried + dt.timedelta(days=manage.RETRY_DAYS, minutes=1)) is True


def test_a_failed_request_is_not_cached_as_an_answer(tmp_path, monkeypatch):
    """A blocked minute must not become a 60-day verdict about a show."""
    calls = []

    def detail(platform, key, timeout=30):
        calls.append(key)
        return None if len(calls) == 1 else {"title": "Bluey", "kind": "series",
                                             "episode_count": 50}

    monkeypatch.setattr(catalogues, "detail", detail)
    cfg = cfg_for(tmp_path)
    sonarr = _Sonarr(lookups={"Bluey": [tvdb("Bluey", tvdb_id=331757)]})
    report = {"absent": [row_for("bluey", "Bluey", exact=False)], "arrivals": []}

    manage.resolve(cfg, sonarr, report, budget=-1)
    assert report["resolved"] == {}, "an unreachable platform was cached"

    # the next scan tries again, and gets a real answer
    manage.resolve(cfg, sonarr, report, budget=-1)
    assert report["resolved"]["iview:bluey"]["tvdb_id"] == 331757
    assert calls == ["bluey", "bluey"]


def test_a_failed_request_is_counted_as_not_looked_up_not_as_a_refusal(tmp_path):
    """Not cached, and not counted as an answer either. It used to reach the
    row as a `why`, so the scan's figures said it needed a human, and the
    stored report went on saying so until the next weekly scan — three rows
    "needing a human" because Sonarr 500'd for a minute."""

    class _Erroring(_Sonarr):
        def lookup(self, term):
            raise RuntimeError("500 Server Error: Internal Server Error")

    cfg = cfg_for(tmp_path)
    rows = [row_for(f"show-{i}", f"Show {i}") for i in range(3)]
    report = {"absent": rows, "arrivals": []}

    manage.resolve(cfg, _Erroring(), report, budget=-1)

    assert report["resolved"] == {}
    assert report["counts_by_kind"]["needs_a_human"] == 0
    assert report["counts_by_kind"]["not_looked_up"] == 3
    assert not any(row.get("why") for row in report["absent"])


def test_tvdb_having_nothing_by_that_name_is_an_answer_and_is_kept(tmp_path, monkeypatch):
    """The distinction being drawn: "TVDB doesn't have this" is worth keeping,
    "Sonarr didn't answer" isn't."""
    monkeypatch.setattr(catalogues, "detail",
                        lambda p, k, timeout=30: {"title": "Football: VFL",
                                                  "kind": "series", "episode_count": 3})
    cfg = cfg_for(tmp_path)
    report = {"absent": [row_for("football-vfl", "Football Vfl", exact=False)],
              "arrivals": []}

    manage.resolve(cfg, _Sonarr(), report, budget=-1)

    entry = report["resolved"]["iview:football-vfl"]
    assert entry["tvdb_id"] is None
    assert "nothing in TVDB" in entry["why"]
    assert not entry.get("transient")


def test_an_add_with_no_source_arrives_unmonitored_by_default(tmp_path):
    """An add that writes no `sources:` entry is inert: nothing here will fetch
    it. A Sonarr with RSS indexers and a download client attached makes that
    false the moment the series is monitored — it starts grabbing. So it keeps
    manage.monitor, and the default is none.
    """
    cfg = addable_cfg(tmp_path)
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    manage.add_to_sonarr(cfg, sonarr, resolved_row())

    payload = sonarr.added[0]
    assert payload["addOptions"]["monitor"] == "none"
    assert payload["monitored"] is False
    assert payload["addOptions"]["searchForMissingEpisodes"] is False


def test_an_add_that_writes_a_source_arrives_monitored(tmp_path):
    """The fetch loop skips a series Sonarr doesn't monitor. Adding from Manage
    Shows writes the show's source and says "fetching from iview", so with the
    default it was a promise nothing kept: the series sat unmonitored and
    unfetched. What it is fetched for has to be
    monitored, and still not searched for — Sonarr's own search stays off."""
    cfg = addable_cfg(tmp_path)
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for(), config_path=config_path)

    assert outcome["wired"] is True
    payload = sonarr.added[0]
    assert payload["monitored"] is True
    assert payload["addOptions"]["monitor"] == "all"
    assert payload["addOptions"]["searchForMissingEpisodes"] is False
    assert payload["addOptions"]["searchForCutoffUnmetEpisodes"] is False


def test_a_source_add_keeps_a_monitor_setting_that_monitors_something(tmp_path):
    """"none" is the one setting that would leave nothing to fetch, so it is the
    one that's overridden. A narrower choice is somebody's, and is kept."""
    cfg = addable_cfg(tmp_path, monitor="future")
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    manage.add_to_sonarr(cfg, sonarr, row_for(), config_path=config_path)

    assert sonarr.added[0]["addOptions"]["monitor"] == "future"
    assert sonarr.added[0]["monitored"] is True


def test_a_series_already_in_config_is_added_monitored_too(tmp_path):
    """Its own entry is kept rather than a second written, and that entry
    fetches it, so it is wanted all the same."""
    cfg = addable_cfg(tmp_path)
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Planet America": [tvdb("Planet America", 12)]})

    outcome = manage.add_to_sonarr(cfg, sonarr, row_for("planet-america-two", "Planet America"),
                                   config_path=config_path)

    assert outcome["wired"] is False
    assert sonarr.added[0]["monitored"] is True


def test_a_platform_nothing_can_fetch_from_keeps_the_add_inert(tmp_path):
    """No source can be written for it, so nothing here would fetch it, and
    monitoring it would only hand it to Sonarr's indexers."""
    cfg = addable_cfg(tmp_path)
    config_path = config_for(tmp_path)
    sonarr = _Sonarr(lookups={"Some Show": [tvdb("Some Show", 42)]})

    manage.add_to_sonarr(cfg, sonarr, row_for("x", "Some Show", platform="stan"),
                         config_path=config_path)

    assert sonarr.added[0]["monitored"] is False
    assert sonarr.added[0]["addOptions"]["monitor"] == "none"


def test_asking_for_monitoring_is_honoured(tmp_path):
    """It's the user's Sonarr — the default is safe, not compulsory."""
    cfg = addable_cfg(tmp_path, monitor="all")
    sonarr = _Sonarr(lookups={"Hard Quiz": [tvdb("Hard Quiz")]})

    manage.add_to_sonarr(cfg, sonarr, resolved_row())

    assert sonarr.added[0]["addOptions"]["monitor"] == "all"
    assert sonarr.added[0]["monitored"] is True


def test_a_slow_tvdb_stops_the_pass_on_the_clock_not_the_count(tmp_path, monkeypatch):
    """A count budget is a poor stand-in for "how long will this block the loop".

    A TVDB lookup through Sonarr's skyhook proxy measured 3.3s on average, so
    250 of them is fourteen minutes — and the scan rides the same loop that
    answers "Run now". The clock has to be the ceiling that actually binds.
    """
    clock = {"t": 0.0}
    monkeypatch.setattr(manage.time, "monotonic", lambda: clock["t"])

    def detail(platform, key, timeout=30):
        clock["t"] += 3.3
        return {"title": key, "kind": "series", "episode_count": 1}

    monkeypatch.setattr(catalogues, "detail", detail)
    cfg = cfg_for(tmp_path)
    rows = [row_for(f"s-{i}", f"S {i}", exact=False) for i in range(100)]
    report = {"absent": rows, "arrivals": []}

    manage.resolve(cfg, _Sonarr(), report, budget=250, seconds=30)

    # 30s at 3.3s a lookup: stops around 10, nowhere near the count budget
    assert 8 <= len(report["resolved"]) <= 11, len(report["resolved"])
    assert report["counts_by_kind"]["not_looked_up"] > 80


def test_resolve_all_lifts_both_ceilings(tmp_path, monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(manage.time, "monotonic", lambda: clock["t"])

    def detail(platform, key, timeout=30):
        clock["t"] += 3.3
        return {"title": key, "kind": "series", "episode_count": 1}

    monkeypatch.setattr(catalogues, "detail", detail)
    cfg = cfg_for(tmp_path)
    report = {"absent": [row_for(f"s-{i}", f"S {i}", exact=False) for i in range(40)],
              "arrivals": []}

    manage.resolve(cfg, _Sonarr(), report, budget=-1, seconds=-1)

    assert len(report["resolved"]) == 40


def test_the_seconds_cap_has_a_config_default():
    from reefarr.config import ManageSpec
    assert ManageSpec().resolve_seconds == 300
