"""A title_strip suggested for a source that has one already says it goes after that one.

A suggestion is worked out from a source's titles as they are listed, and a YouTube
source's listing has already had its own title_strip taken out of every title
(YoutubeSource._clean). So what it suggests is what to take out on top of that: it works
as the last item of a list in config.yml, after what the source has, and not in place of
it. The series form's Title strip field is one line, and a literal typed into it replaces
the one there. The example's Planet America channel search has " | Planet America", and
some of its uploads end " | Planet America | ABC News": the row said a title_strip of
" | ABC News" would make 3 of those exact titles, and in place of the one it had it made
none of them exact and lost the two that were. After it, in a list, it makes all five.

So where the source has a title_strip, the row and the log line say the suggestion goes
after it, as the last item of a list: naming the literal it has when a row can show it
exactly, and as the last item of its list when it already has a list.
"""

from __future__ import annotations

import logging

from helpers import episode

from test_cataloguecache import make_runner
from reefarr.config import SeriesSpec, SourceSpec

SHOW = "Planet America"
SEARCH = "https://www.youtube.com/@AbcNewsIndepth/search?query=Planet%20America"
HAS = " | Planet America"
SUGGESTED = " | ABC News"
WANTED = [episode(season=2026, number=n, title=title, air=None, ident=100 + n)
          for n, title in enumerate(["Trump on Trial", "Super Tuesday", "Dog Days", "The Long Game",
                                     "Swing States"], 1)]
# the three whose uploads end " | Planet America | ABC News"
LONGER = [ep.id for ep in WANTED[2:]]
# no title_strip key on the source at all
ABSENT = object()


def _plan(tmp_path, ydl, caplog, title_strip, decorate=None):
    """(plan, {episode id: its row}, ids matched on an exact title, the title_strip
    log lines) for WANTED, planned against the channel search with `title_strip`.
    The first two uploads end " | Planet America" and the other three
    " | Planet America | ABC News", unless `decorate` says otherwise."""
    decorate = decorate or (lambda ep: f"{ep.title}{HAS}" + (SUGGESTED if ep.id in LONGER else ""))
    ydl.queue.append({"entries": [{"id": f"v{ep.id}", "title": decorate(ep), "duration": 1800,
                                   "url": f"https://www.youtube.com/watch?v=v{ep.id}"} for ep in WANTED]})
    options = {"url": SEARCH, "label": "channel-search"}
    if title_strip is not ABSENT:
        options["title_strip"] = title_strip
    spec = SeriesSpec(tvdb_id=256949, sources=[SourceSpec(type="youtube", options=options)])
    runner = make_runner(tmp_path, max_probes_per_run=0)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, WANTED, SHOW)
    rows = {ep.id: runner._fulfil(spec, SHOW, ep, plan).detail for ep in WANTED if ep.id not in plan.assignments}
    exact = sorted(ep_id for ep_id, (_cand, how) in plan.assignments.items() if how == "title-exact")
    return plan, rows, exact, [r.getMessage() for r in caplog.records if "title_strip" in r.getMessage()]


def test_the_row_says_the_suggestion_goes_after_the_literal_the_source_has(tmp_path, ydl, caplog):
    plan, rows, exact, logged = _plan(tmp_path, ydl, caplog, HAS)

    assert exact == [101, 102]
    said = (f"; a title_strip of {SUGGESTED!r} on channel-search, after the {HAS!r} it has (a list in "
            "config.yml, this one last), would make 3 of these exact titles")
    assert sorted(rows) == LONGER
    for ep_id in LONGER:
        assert said in rows[ep_id], rows[ep_id]
    assert logged == [f"  channel-search: a title_strip of {SUGGESTED!r}, after the {HAS!r} it has (a list in "
                      "config.yml, this one last), would make 3 of the 3 unmatched episodes exact titles"]
    assert [(name, literal, has) for name, literal, has, _fixes in plan.title_strips] == [
        ("channel-search", SUGGESTED, HAS)]


def test_and_that_is_where_it_works(tmp_path, ydl, caplog):
    """The suggestion after the literal the source has makes the three exact, and so
    all five. In its place it makes none of them exact and loses the two that were."""
    _, rows, exact, _ = _plan(tmp_path / "list", ydl, caplog, [HAS, SUGGESTED])
    assert (exact, rows) == ([ep.id for ep in WANTED], {})

    _, _, exact, _ = _plan(tmp_path / "alone", ydl, caplog, SUGGESTED)
    assert exact == []


def test_a_source_with_a_list_is_told_the_last_item_of_it(tmp_path, ydl, caplog):
    plan, rows, exact, logged = _plan(tmp_path, ydl, caplog, [HAS])

    assert exact == [101, 102]
    for ep_id in LONGER:
        assert (f"; a title_strip of {SUGGESTED!r} on channel-search, as the last item of its title_strip "
                "list, would make 3 of these exact titles") in rows[ep_id], rows[ep_id]
    assert logged == [f"  channel-search: a title_strip of {SUGGESTED!r}, as the last item of its title_strip "
                      "list, would make 3 of the 3 unmatched episodes exact titles"]

    _, _, exact, _ = _plan(tmp_path / "again", ydl, caplog, [HAS, SUGGESTED])
    assert exact == [ep.id for ep in WANTED]


def test_a_literal_a_row_cannot_show_exactly_is_not_quoted(tmp_path, ydl, caplog):
    """A title_strip with a tab in it would show on a row as an escape, which isn't
    what to type, and one with an address in it would put the address on the row:
    the row says the title_strip it has and doesn't quote it."""
    for n, has in enumerate(["\t| Planet America", " | Planet America https://example.invalid/x"]):
        _, rows, exact, logged = _plan(tmp_path / str(n), ydl, caplog, has,
                                       decorate=lambda ep, has=has: f"{ep.title}{has}"
                                       + (SUGGESTED if ep.id in LONGER else ""))

        assert exact == [101, 102]
        for ep_id in LONGER:
            assert (f"; a title_strip of {SUGGESTED!r} on channel-search, after the title_strip it has (a list "
                    "in config.yml, this one last), would make 3 of these exact titles") in rows[ep_id], rows[ep_id]
            assert "example.invalid" not in rows[ep_id] and "\\t" not in rows[ep_id]
        assert "example.invalid" not in logged[0] and "\\t" not in logged[0]


def test_a_source_with_no_title_strip_is_told_as_before(tmp_path, ydl, caplog):
    """No title_strip, one with nothing after the key, and an empty one take nothing
    out, so the suggestion is the whole of what to set."""
    for n, has in enumerate([ABSENT, None, ""]):
        _, rows, _, logged = _plan(tmp_path / str(n), ydl, caplog, has,
                                   decorate=lambda ep: f"{ep.title}{SUGGESTED}")

        for ep in WANTED:
            assert rows[ep.id].endswith(f"; a title_strip of {SUGGESTED!r} on channel-search would make 5 of these "
                                        "exact titles"), rows[ep.id]
        assert logged == [f"  channel-search: a title_strip of {SUGGESTED!r} would make 5 of the 5 unmatched "
                          "episodes exact titles"]
