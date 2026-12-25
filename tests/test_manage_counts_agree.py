"""The numbers `reefarr scan` and the scan's log line print, against the page's.

Manage shows' "Add from sources" count takes three things off the rows a scan
resolved to a series: the season of a series the scan found Sonarr has, any row
whose series Sonarr has, and every collection of a show but the one it offers
(manage.outranked). A tally that took only the first would make an iview slug
that doesn't read like its title ("dr-who" for Doctor Who), which resolves to a
series Sonarr has, and both "(Season N)" collections of one show, addable
to the CLI and to the log and absent from the page. Those are the two things
pinned here, and the last is the reason they can't part again: the page and the
tally ask one function (manage._split) which rows are an Add, and why not for
the rest. A tally with a rule of its own, written a second time beside the
page's, is what lets them part; what is pinned is that they agree on one stored
scan, not that anything stops a third copy.
"""

from __future__ import annotations

import re
import types

import pytest

from reefarr import catalogues, manage

from test_manage import _Sonarr, catalogue_of, resolved_row, row_for, series, show, tracked_cfg, tvdb
from test_manage_season import _add_count, _adds, cs_show, in_sonarr, offer, reading_client, tvdb_with  # noqa: F401
# names, never test functions, or they would be collected twice. `web_client` is
# what `reading_client` is built on, and importing it is what makes it a fixture here.
from test_web import _FakeSonarr, _manage_state, web_client  # noqa: F401


def _library(*records):
    """{tvdb_id: sonarr series}, the way scan() and the page both build it."""
    return {s["tvdbId"]: s for s in records if s.get("tvdbId")}


DOCTOR_WHO = in_sonarr("Doctor Who", tvdb_id=300)


# ── tally, given the library ────────────────────────────────────────────────


def test_a_row_that_resolved_to_a_series_sonarr_has_is_not_counted_addable():
    """The iview slug that doesn't read like its title: absent by name, and
    resolved to a series Sonarr has. Counted on its own, so the figures still
    add up to the rows they are of."""
    rows = [resolved_row("dr-who", "Doctor Who", tvdb_id=300),
            resolved_row("hard-quiz", "Hard Quiz", tvdb_id=500)]

    got = manage.tally(rows, _library(DOCTOR_WHO))

    assert (got["addable"], got["in_sonarr"]) == (1, 1)
    assert [r["key"] for r in manage.addable(rows, _library(DOCTOR_WHO))] == ["hard-quiz"]


def test_without_a_library_addable_is_what_it_was_and_says_it_was_not_checked():
    """A caller with no library — a scan that couldn't ask, though scan() itself
    returns before it tallies in that case — gets the figures it gets without one. No
    `in_sonarr` at all rather than a 0 nothing looked at: a 0 there would read
    as "and Sonarr has none of them"."""
    rows = [resolved_row("dr-who", "Doctor Who", tvdb_id=300),
            resolved_row("hard-quiz", "Hard Quiz", tvdb_id=500)]

    got = manage.tally(rows)

    assert got["addable"] == 2
    assert "in_sonarr" not in got
    assert len(manage.addable(rows)) == 2


def test_an_empty_library_is_a_library_that_was_asked():
    """Sonarr answering with no series at all is an answer: nothing in it, so
    nothing to take off, and the figure is there as a real zero."""
    got = manage.tally([resolved_row("hard-quiz", tvdb_id=500)], {})

    assert (got["addable"], got["in_sonarr"]) == (1, 0)


@pytest.mark.parametrize("known", [None, {}])
def test_two_collections_of_one_show_are_counted_once(known):
    """The page offers the lowest season and the other goes in by hand, so the
    other is not an add. It needs no library to know that, and says the same
    with or without one."""
    rows = [offer("1002", 2, tvdb_id=400), offer("1001", 1, tvdb_id=400),
            resolved_row("hard-quiz", tvdb_id=500)]

    got = manage.tally(rows, known)

    assert (got["addable"], got["another_collection"]) == (2, 1)
    assert [r["key"] for r in manage.addable(rows, known)] == ["1001", "hard-quiz"]


def test_every_row_is_counted_once_under_one_figure():
    """The line reads "of the N not in Sonarr: ..." and the figures under it are
    that N's breakdown, so a row counted twice or nowhere is a line that does
    not add up. One row for each way the tally can put one, and two that could
    go under two: a collection of a series Sonarr has is also the second
    collection of it (Sonarr's is the more useful answer), and a season of a
    series the scan matched by name is also in the library (which the scan
    already said, without asking)."""
    rows = [
        resolved_row("hard-quiz", tvdb_id=500),                             # addable
        resolved_row("dr-who", "Doctor Who", tvdb_id=300),                  # in_sonarr
        offer("1001", 1, tvdb_id=400), offer("1002", 2, tvdb_id=400),       # addable + another
        offer("2001", 1, tvdb_id=300), offer("2002", 2, tvdb_id=300),       # in_sonarr twice
        offer("3001", 1, tvdb_id=300, for_tvdb_id=300),                     # season of one
        row_for("the-firm", "The Firm", kind="feature", why="a film"),      # films
        row_for("mystery", "Mystery"),                                      # not looked up
        row_for("tie", kind="series", why="two entries share that title"),  # needs a human
    ]

    got = manage.tally(rows, _library(DOCTOR_WHO))

    assert got == {"addable": 2, "films": 1, "needs_a_human": 1, "not_looked_up": 1,
                   "season_of_a_sonarr_series": 1, "in_sonarr": 3, "another_collection": 1}
    assert sum(got.values()) == len(rows)


def test_a_collection_outranked_and_in_sonarr_is_one_figure_not_two():
    rows = [offer("2001", 1, tvdb_id=300), offer("2002", 2, tvdb_id=300)]

    got = manage.tally(rows, _library(DOCTOR_WHO))

    assert (got["in_sonarr"], got["another_collection"], got["addable"]) == (2, 0, 0)


# ── the scan, which is where the library comes from ─────────────────────────


def _catalogues_and_sonarr(monkeypatch, doctor_who=None):
    """One of each thing the page and the tally could disagree about.

    iview's "dr-who" is absent by name and is Doctor Who, which Sonarr has, once
    the platform says so. CuriosityStream's two "Wild Things" collections are
    one series Sonarr doesn't have. "hard-quiz" is a plain add, and "the-firm"
    is a film. Two adds, on the page and on the CLI alike; a tally that took only the first
    of the three things off would say four.
    """
    monkeypatch.setitem(catalogues.CATALOGUES, "iview",
                        catalogue_of(show("dr-who"), show("hard-quiz"), show("the-firm")))
    monkeypatch.setitem(catalogues.CATALOGUES, "curiositystream",
                        catalogue_of(cs_show("1001", "Wild Things (Season 1)"),
                                     cs_show("1002", "Wild Things (Season 2)")))
    detail = {"dr-who": {"kind": "series", "title": "Doctor Who"},
              "hard-quiz": {"kind": "series", "title": "Hard Quiz"},
              "the-firm": {"kind": "feature", "title": "The Firm"}}
    monkeypatch.setattr(catalogues, "detail", lambda platform, key, timeout=30: detail[key])
    return _Sonarr(
        existing=[doctor_who or series("Doctor Who", "doctor-who", tvdb_id=300)],
        lookups={"Doctor Who": [tvdb("Doctor Who", 300)],
                 "Hard Quiz": [tvdb("Hard Quiz", 500)],
                 "Wild Things": [tvdb_with("Wild Things", 400, seasons=(1, 2))]})


def _scan_cfg(tmp_path):
    return tracked_cfg(tmp_path, platforms=["iview", "curiositystream"], read_seasons=True)


def _args(tmp_path):
    return types.SimpleNamespace(config=str(tmp_path / "config.yml"), platforms=None,
                                 all=False, resolve_all=True)


def test_a_scan_tallies_against_the_library_it_asked_sonarr_for(tmp_path, monkeypatch, caplog):
    sonarr = _catalogues_and_sonarr(monkeypatch)

    with caplog.at_level("INFO", logger="reefarr.manage"):
        report = manage.scan(_scan_cfg(tmp_path), sonarr, resolve_budget=-1, resolve_seconds=-1)

    assert report["counts_by_kind"] == {
        "addable": 2, "films": 1, "needs_a_human": 0, "not_looked_up": 0,
        "season_of_a_sonarr_series": 0, "in_sonarr": 1, "another_collection": 1}
    said = [r.getMessage() for r in caplog.records if "not in Sonarr (" in r.getMessage()]
    assert len(said) == 1
    assert "5 not in Sonarr (addable: 2," in said[0]
    assert "in_sonarr: 1" in said[0] and "another_collection: 1" in said[0]
    # the same library is what sourceable reads for the last figure on the line:
    # Doctor Who is the one series here that Sonarr has and nothing fetches
    assert said[0].endswith("1 tracked show(s) also carried here")


def test_a_sonarr_record_with_no_tvdb_id_is_not_a_library_entry(tmp_path, monkeypatch):
    """A record Sonarr holds without one — a stub, or a series it never matched
    to TVDB — has nothing a row could resolve to, and building the library out
    of it must not be what stops a scan. scan() keys the dict by tvdbId the way
    the page does and leaves the record out."""
    sonarr = _catalogues_and_sonarr(monkeypatch)
    sonarr.existing.append({"title": "Homemade", "titleSlug": "homemade", "id": 8})

    report = manage.scan(_scan_cfg(tmp_path), sonarr, resolve_budget=-1, resolve_seconds=-1)

    assert (report["counts_by_kind"]["addable"], report["counts_by_kind"]["in_sonarr"]) == (2, 1)


def test_the_scans_lookup_line_says_when_the_library_was_not_to_hand(tmp_path, caplog):
    """resolve() is handed the library by scan(), which has it or has stopped.
    A caller that has none gets the figures without it, and the line that
    prints them says so, so an "addable" that was never checked against Sonarr
    doesn't read as one that was."""
    cfg = tracked_cfg(tmp_path)
    row = resolved_row("hard-quiz", tvdb_id=500, at=manage._now())
    report = {"absent": [row], "arrivals": [], "candidates": [],
              "resolved": {"iview:hard-quiz": {**row, "title": "Hard Quiz"}}}

    with caplog.at_level("INFO", logger="reefarr.manage"):
        manage.resolve(cfg, _Sonarr(), report)
        manage.resolve(cfg, _Sonarr(), report, library={})

    said = [r.getMessage() for r in caplog.records if r.getMessage().startswith("scan: looked up")]
    assert len(said) == 2
    assert "library was not to hand" in said[0]
    assert "library was not to hand" not in said[1]


def test_the_cli_says_what_else_is_on_the_list_that_is_not_an_add(tmp_path, monkeypatch, capsys):
    from reefarr import __main__ as cli

    sonarr = _catalogues_and_sonarr(monkeypatch)

    assert cli.cmd_scan(_scan_cfg(tmp_path), sonarr, _args(tmp_path)) == 0

    out = " ".join(capsys.readouterr().out.split())
    assert ("of the 5 not in Sonarr: 2 addable, 1 films (Sonarr holds television), "
            "0 need a human, 1 turns out to be a series Sonarr already has, "
            "1 is another collection of a show offered once") in out


@pytest.mark.parametrize("kinds, tail", [
    ({"in_sonarr": 1}, ", 1 turns out to be a series Sonarr already has"),
    ({"in_sonarr": 3}, ", 3 turn out to be series Sonarr already has"),
    ({"another_collection": 1}, ", 1 is another collection of a show offered once"),
    ({"another_collection": 2}, ", 2 are other collections of shows offered once"),
    ({"in_sonarr": 0, "another_collection": 0}, ""),
    ({"season_of_a_sonarr_series": 1, "in_sonarr": 2, "another_collection": 1},
     ", 1 turns out to be a season of a series Sonarr has, 2 turn out to be series "
     "Sonarr already has, 1 is another collection of a show offered once"),
])
def test_the_breakdown_names_only_the_figures_that_are_not_none(kinds, tail):
    from reefarr import __main__ as cli

    assert cli._not_an_add(kinds) == tail


# ── the page and the CLI, on the same stored scan ───────────────────────────


def _the_cli_then_the_page(client, tmp_path, monkeypatch, capsys, doctor_who=None, also=()):
    """One scan through the CLI, then the page over what it stored.

    (the addable the CLI printed, the report the scan stored, the count on the
    page's heading, the page's body, Sonarr's series as the scan saw them).
    `also` is more records for Sonarr to hold, and Doctor Who's is `doctor_who`.
    """
    from reefarr import __main__ as cli

    sonarr = _catalogues_and_sonarr(monkeypatch, doctor_who)
    sonarr.existing.extend(also)
    _FakeSonarr.series = sonarr.existing

    assert cli.cmd_scan(_scan_cfg(tmp_path), sonarr, _args(tmp_path)) == 0

    printed = int(re.search(r"not in Sonarr: (\d+) addable",
                            " ".join(capsys.readouterr().out.split())).group(1))
    stored = manage.read_state(tmp_path / "manage.json")
    body = " ".join(client.get("/manage").get_data(as_text=True).split())
    on_page = _add_count(body)
    return printed, stored, on_page, body, sonarr.existing


@pytest.mark.parametrize("doctor_who, also", [
    pytest.param(None, (), id="plain"),
    # unmonitored is still in Sonarr: it is what the Add button would answer
    # "already in Sonarr" to, so neither the page nor the tally may let it back
    # onto the list
    pytest.param(in_sonarr("Doctor Who", tvdb_id=300, monitored=False), (), id="unmonitored"),
    # a stub Sonarr holds without a tvdbId is nothing a row could resolve to
    pytest.param(None, ({"title": "Homemade", "titleSlug": "homemade", "id": 8},), id="stub"),
])
def test_the_cli_and_the_page_count_the_same_adds(
        doctor_who, also, reading_client, tmp_path, monkeypatch, capsys):
    """The whole path. One scan, written to the file the page reads:
    the number the CLI prints, the number the scan stored, the number tally
    gives for the stored rows and the number on the page's heading are one
    number. It is 2, so it isn't agreeing by both being 0."""
    client, _, _ = reading_client

    printed, stored, on_page, body, existing = _the_cli_then_the_page(
        client, tmp_path, monkeypatch, capsys, doctor_who, also)

    tallied = manage.tally(manage.rows_in(stored, "absent"), _library(*existing))["addable"]
    assert printed == stored["counts_by_kind"]["addable"] == tallied == on_page == 2
    assert stored["counts_by_kind"]["in_sonarr"] == 1
    assert len(_adds(body)) == 2
    assert "Wild Things (Season 1)" in body and "Wild Things (Season 2)" not in body


# ── a row somebody edited by hand ───────────────────────────────────────────

# the rows a scan can leave off the list without asking what they are called
UNNAMED_SEASONS = [
    {"platform": "curiositystream", "tvdb_id": 5, "for_tvdb_id": 5},
    {"key": "9", "tvdb_id": 5, "for_tvdb_id": 5},
    {"tvdb_id": 5, "for_tvdb_id": 5},
]
UNNAMED_IN_LIBRARY = [
    {"platform": "iview", "tvdb_id": 300},
    {"key": "dr-who", "tvdb_id": 300},
    {"tvdb_id": 300},
]


@pytest.mark.parametrize("row, figure",
                         [(r, "season_of_a_sonarr_series") for r in UNNAMED_SEASONS]
                         + [(r, "in_sonarr") for r in UNNAMED_IN_LIBRARY])
def test_the_tally_counts_a_hand_edited_row_that_has_no_key_or_no_platform(row, figure):
    """The stored report is a file a person can edit, and a row that lost its
    key or its platform still has a figure to be counted under. Nothing reads
    what a row that is left off the list is called (manage._ident), and this is
    what would, if that were an index."""
    got = manage.tally([row], _library(DOCTOR_WHO))

    assert (got[figure], got["addable"]) == (1, 0)
    assert manage.addable([row], _library(DOCTOR_WHO)) == []


@pytest.mark.parametrize("row", UNNAMED_SEASONS)
def test_the_page_answers_when_a_season_of_a_sonarr_series_has_no_key_or_platform(
        row, reading_client, tmp_path):
    """/manage builds its list through the same function, so a row there that
    is left off it for one of these reasons is left off before anything asks
    its name, and the page answers. (A row that resolved to a series the
    library has goes on to sourceable, which does ask; that is not this.)"""
    client, _, _ = reading_client
    _FakeSonarr.series = [DOCTOR_WHO]
    _manage_state(tmp_path / "manage.json", absent=[row])

    assert client.get("/manage").status_code == 200
    assert client.get("/manage/rows").status_code == 200
