"""Manage shows (/manage) — the parts of the page that are new.

Sorting and paging the two tables, and the two links a row can carry. The
rest of the page — what is on the worklist at all, what a button writes, what
happens with Sonarr down — is still test_web.py's and test_manage_season.py's
subject and stays there.

The Sonarr link is the safety-critical half. sonarr.url is the container's
address, it may carry a proxy login, and this page has no auth in front of
it, so a good half of what follows is proving that address never reaches the
HTML by any route at all.
"""

from __future__ import annotations

import html
import re
from pathlib import Path

import pytest

from reefarr import config as config_mod
from reefarr import web as web_module

from urllib.parse import parse_qs, urlsplit

from test_web import (_FakeSonarr, _alternate, _cutoff_cache,  # noqa: F401
                      _in_sonarr, _manage_state, _row, web_client)

SIZE = web_module.ADDABLE_PAGE_SIZE
WEB = "http://10.0.0.5:8989"
TEMPLATES = Path(web_module.__file__).resolve().parent / "templates"


# ── rows and the bits of the page they land in ──────────────────────────────


def _addable_row(n, platform="iview", title=None, **kw):
    """One row for the add-from-sources table, with a tvdb id that doesn't
    move between runs (test_web._addable hashes its key, which is fine for one
    row and no good for asserting which page a hundred of them land on)."""
    title = title or f"Show {n:03d}"
    kw.setdefault("tvdb_title", title)
    return _row(f"k{n}", title, platform=platform, real_title=title, kind="series",
                tvdb_id=500000 + n, year=2020, network="ABC TV", why="", **kw)


def _sonarr_row(tvdb_id, series, platform="iview", tvdb=None, **kw):
    """One row for the Sonarr-side table: a series Sonarr has and nothing
    fetches. The fixture's config.yml tracks tvdb 1 only, so any other id
    Sonarr holds lands here.

    `series` is what the platform calls the show, `tvdb` what TVDB does, and
    for_title — Sonarr's own title — follows the platform unless a test says
    otherwise, because those two agreeing is the ordinary case.
    """
    kw.setdefault("for_title", series)
    kw.setdefault("year", 2020)
    return _row(f"k{tvdb_id}", series, platform=platform, real_title=series,
                kind="series", tvdb_id=tvdb_id, for_tvdb_id=tvdb_id,
                tvdb_title=tvdb or series, network="ABC TV", why="", **kw)


def _tracked_by_sonarr(tmp_path, rows, counts=()):
    """A Track-Shows-from-Sonarr table built from `rows`, with (missing,
    cutoff) per row where given. Sonarr's series id is 100 + tvdb id."""
    ids = [r["for_tvdb_id"] for r in rows]
    _in_sonarr(1, *ids)
    _FakeSonarr.progress_by_series_id = {
        100 + t: {"present": 0, "missing": m, "total": m}
        for t, (m, _) in zip(ids, counts)}
    # the cutoff counts are the fetch loop's, not Sonarr's, as far as this page
    # is concerned — see test_web._cutoff_cache
    _cutoff_cache(tmp_path, {100 + t: c for t, (_, c) in zip(ids, counts)})
    _manage_state(tmp_path / "manage.json", candidates=rows)


def _text(fragment: str) -> str:
    """What a stretch of markup reads as on screen: tags out, whitespace
    folded, and the visually hidden words a screen reader gets left out."""
    fragment = re.sub(r'<span class="vh">.*?</span>', " ", fragment, flags=re.S)
    return " ".join(re.sub(r"<[^>]+>", " ", fragment).split())


def _region_tag(body: str) -> str:
    """The opening tag of the Track shows from Sonarr region, found by its id:
    that tag is where its `open` is if it has one."""
    found = re.findall(r'<details class="region"[^>]*\bid="tracked"[^>]*>', body)
    assert len(found) == 1, f"the tracked region is on the page {len(found)} times"
    return found[0]


def _is_open(body: str) -> bool:
    return re.search(r"\sopen(?=[\s>])", _region_tag(body)) is not None


def _sonarr_table(body: str) -> str:
    """Just the table inside the Track shows from Sonarr region, so an
    assertion about its sort can't be answered by a row in one of the other
    lists, nor by the region's own summary."""
    start = body.index(_region_tag(body))
    region = body[start:body.index("</details>", start)]
    return re.search(r"<table[^>]*>.*?</table>", region, re.S).group(0)


def _series_order(body: str) -> list[str]:
    """The Series cell of every row in the Sonarr table, top to bottom."""
    return [_text(cell) for cell in re.findall(r'<td class="title-cell"[^>]*>(.*?)</td>',
                                               _sonarr_table(body), re.S)]


def _sort_links(body: str) -> dict:
    """{column: the href pressing its header goes to}, in header order.

    A column is named by the sort its href asks for. The default column is
    the one header whose href never carries a sort — an href never
    accumulates a default — so it is the one keyed by the default's name.

    Unescaped, because that is the URL a browser asks for: a second query
    parameter puts an &amp; in the attribute, and feeding that back to the
    test client asks for a parameter called "amp;open".
    """
    links = {}
    for th in re.findall(r"<th(?:\s[^>]*)?>(.*?)</th>", _sonarr_table(body), re.S):
        href = re.search(r'<a href="([^"]*)"', th)
        if href:
            href = html.unescape(href.group(1))
            column = parse_qs(urlsplit(href).query).get("sort", ["missing"])[0]
            assert column not in links, f"two headers sort by {column!r}"
            links[column] = href
    return links


def _cells(body: str, holding: str) -> list[str]:
    """Every cell of the one table row holding `holding`, in column order."""
    rows = [r for r in re.findall(r"<tr>(.*?)</tr>", body, re.S)
            if holding in r and "<td" in r]
    assert len(rows) == 1, f"{holding!r} is on {len(rows)} rows"
    return [c.strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", rows[0], re.S)]


def _sonarr_cell(body: str, column: str, holding: str) -> str:
    """The `column` cell of the Sonarr-side row holding `holding`, the column
    found by where its sort header sits."""
    return _cells(_sonarr_table(body), holding)[list(_sort_links(body)).index(column)]


def _addable_part(body: str) -> str:
    """The add-from-sources list: the page's own #addable block, or all of a
    fragment from /manage/rows, which is that block on its own."""
    start = body.find('<div id="addable">')
    return body if start < 0 else body[start:]


def _addable_table(body: str) -> str:
    return re.search(r"<table[^>]*>.*?</table>", _addable_part(body), re.S).group(0)


def _shown(body: str) -> list[str]:
    """The name in the Show cell of every addable row, in order, with the
    pill marking a new one taken out: it is in that cell and not part of the
    name."""
    return [_text(re.sub(r'<span class="pill[^>]*>.*?</span>', "", cell, flags=re.S))
            for cell in re.findall(r'<td class="title-cell"[^>]*>(.*?)</td>',
                                   _addable_part(body), re.S)]


def _show_cell(body: str, holding: str) -> str:
    """The Show cell (the second) of the addable row holding `holding`."""
    return _cells(_addable_part(body), holding)[1]


def _tvdb_cells(body: str) -> list[str]:
    return re.findall(r'<td class="tvdb-cell"[^>]*>.*?</td>', body, re.S)


def _tvdb_cell(body: str, name: str) -> str:
    """The TVDB cell holding `name`."""
    cells = [c for c in _tvdb_cells(body) if name in c]
    assert len(cells) == 1, f"{name!r} is in {len(cells)} TVDB cells"
    return cells[0]


def _position(body: str):
    """(this page, of how many) as the pager says it, or None with no pager."""
    nav = re.search(r'<nav class="pages".*?</nav>', body, re.S)
    if not nav:
        return None
    return tuple(int(n) for n in re.findall(
        r"\d+", re.search(r'<span class="hint">(.*?)</span>', nav.group(0), re.S).group(1)))


def _pager(body: str) -> list[str]:
    """The pager's links, in the order they are drawn, unescaped."""
    nav = re.search(r'<nav class="pages".*?</nav>', body, re.S)
    return [html.unescape(h) for h in re.findall(r'<a [^>]*href="([^"]*)"', nav.group(0))] \
        if nav else []


def _page_of(href: str) -> int:
    """The page an href asks for; none is the first."""
    return int(parse_qs(urlsplit(href).query).get("page", ["1"])[0])


def _heading_count(body: str) -> int:
    """The figure on the Add from sources heading: the whole worklist."""
    return int(re.search(r'<h2 id="add">[^<]*?(\d+)\s*</h2>', body).group(1))


def _matches(body: str) -> str:
    """The line under the filter saying how many rows matched, as text."""
    return _text(re.search(r'<p [^>]*id="matches"[^>]*>(.*?)</p>', body, re.S).group(1))


def _refusals(body: str) -> list[str]:
    """Every note on the page about a refused sonarr.web_url: the one naming
    the key (the reason is config.web_url's) or sending the reader to the
    Settings page, which is where that key is set."""
    return [n for n in re.findall(r'<p class="note">.*?</p>', body, re.S)
            if "sonarr.web_url" in n or 'href="/settings"' in n]


def _row_form(body: str, key: str) -> dict:
    """One row's button, as the browser would post it: every hidden field it
    carries, plus where it posts to under "action".

    Read off the rendered page rather than written out here, because half of
    what the page has to carry through a press is state the form is the only
    copy of — the page the reader is on, the sort they set, the region the
    button is sitting in.
    """
    forms = [f for f in re.findall(r"<form method=\"post\".*?</form>", body, re.S)
             if f'name="key" value="{key}"' in f]
    assert len(forms) == 1, f"{key!r} is on {len(forms)} forms"
    fields = dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">', forms[0]))
    fields["action"] = re.search(r'action="([^"]+)"', forms[0]).group(1)
    return fields


def _press(client, body: str, key: str):
    """Press that row's button and follow where it says to go."""
    fields = dict(_row_form(body, key))
    return client.post(fields.pop("action"), data=fields)


def _one_of_each(tmp_path):
    """One row of every kind that can carry a link off this page: an addable
    row, a second-source row, and a Sonarr-side row, which carries three."""
    _in_sonarr(1, 10)
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(1, title="Bluey")],
                  candidates=[_sonarr_row(10, "Zulu"), _alternate()])


def _outbound(body: str) -> list[str]:
    """Every anchor on the page pointing somewhere off it, whole."""
    return re.findall(r"<a [^>]*href=\"https?://.*?</a>", body, re.S)


def _set_web_url(value):
    """sonarr.web_url on the app's config, arrived at the way Config.load does.

    Through the real validator rather than assigned straight onto the fake
    config: half of what these tests are about is what that validator refuses,
    and setting the field by hand would prove nothing about it.
    """
    cfg = web_module.Config.load(None)
    cfg.sonarr_web_url, cfg.sonarr_web_url_refused = config_mod.web_url(value)
    return cfg


# ── the two URL builders ────────────────────────────────────────────────────


@pytest.mark.parametrize("tvdb_id, expected", [
    (296404, "https://thetvdb.com/dereferrer/series/296404"),
    ("296404", "https://thetvdb.com/dereferrer/series/296404"),
    (0, None),
    (None, None),
    ("", None),
    # .manage.json is hand-editable and addable() only asks that tvdb_id be
    # truthy, so a garbage id gets no anchor rather than an href built from it
    ("296404 OR 1=1", None),
    ("../../x", None),
    ([296404], None),
    # ...and int() alone would not have said no to any of these. It is a
    # parser, not a validator: it takes surrounding whitespace, a leading sign
    # and PEP 515 underscores, so each of them is an id that reaches the page
    # as one series and would have linked to another.
    (" 296404 ", None),
    ("2_96404", None),
    ("+296404", None),
    ("296404\n", None),
])
def test_a_tvdb_link_is_built_from_a_numeric_id_or_not_at_all(tvdb_id, expected):
    assert web_module.tvdb_url(tvdb_id) == expected


def test_the_tvdb_link_is_the_dereferrer_not_the_query_form():
    """Sonarr's own UI uses ?tab=series&id=, and both forms land identically on
    a live id. They differ on a dead one: the dereferrer 404s, the query form
    answers 200 with TVDB's homepage. Resolutions are cached permanently, so a
    merged or deleted TVDB series leaves a dead id in .manage.json for good —
    which makes the failure the whole of the choice."""
    assert "?tab=series" not in web_module.TVDB_SERIES_URL
    assert web_module.TVDB_SERIES_URL.startswith("https://thetvdb.com/dereferrer/series/")


@pytest.mark.parametrize("base, slug, expected", [
    ("http://10.0.0.5:8989", "bluey", "http://10.0.0.5:8989/series/bluey"),
    ("https://h/sonarr", "the-moodys-296762", "https://h/sonarr/series/the-moodys-296762"),
    # unset is the shipped default: no base, no link, nothing said
    ("", "bluey", None),
    (None, "bluey", None),
    # and Sonarr's record having no titleSlug is a name with no link, never a
    # /series/None that can only 404
    ("http://10.0.0.5:8989", None, None),
    ("http://10.0.0.5:8989", "", None),
])
def test_a_sonarr_link_needs_both_an_address_and_a_slug(base, slug, expected):
    assert web_module.sonarr_series_url(base, slug) == expected


# ── Track shows from Sonarr: the sort ───────────────────────────────────────
#
# Three rows whose five columns each put them in a different order, so an
# assertion about one column can't be satisfied by another one's sort.

_SORTABLE = [_sonarr_row(10, "Zulu", platform="curiositystream", tvdb="Mike"),
             _sonarr_row(20, "Mike", tvdb="Alfa"),
             _sonarr_row(30, "Alfa", tvdb="Zulu")]
_COUNTS = [(5, 1), (1, 9), (9, 5)]


def test_track_shows_from_sonarr_leads_with_the_most_missing(web_client, tmp_path):
    """The section is a worklist, so it opens on the rows costing something.
    This used to be a two-bucket partition in _with_sonarr_load ("nothing
    outstanding goes last"); a real sort subsumes it and lets the reader
    change it."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, _SORTABLE, _COUNTS)

    body = client.get("/manage").get_data(as_text=True)

    assert _series_order(body) == ["Alfa", "Zulu", "Mike"]


@pytest.mark.parametrize("column, order", [
    ("source", ["Mike", "Alfa", "Zulu"]),      # ABC iview before CuriosityStream
    ("series", ["Alfa", "Mike", "Zulu"]),
    ("tvdb", ["Mike", "Zulu", "Alfa"]),        # by TVDB's name: Alfa, Mike, Zulu
    ("missing", ["Alfa", "Zulu", "Mike"]),     # 9, 5, 1
    ("cutoff", ["Mike", "Alfa", "Zulu"]),      # 9, 5, 1
])
def test_each_column_sorts_on_its_own_terms(web_client, tmp_path, column, order):
    """Every column is sortable, and one press gives each its natural
    direction: a count starts at its largest, a name at its first."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, _SORTABLE, _COUNTS)

    body = client.get(f"/manage?sort={column}").get_data(as_text=True)

    assert _series_order(body) == order


def test_pressing_the_sorted_column_again_reverses_it(web_client, tmp_path):
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, _SORTABLE, _COUNTS)

    plain = client.get("/manage").get_data(as_text=True)
    assert "dir=asc" in _sort_links(plain)["missing"]
    # ...and no other column offers this one's direction: each still points at
    # its own first press
    assert "dir=" not in _sort_links(plain)["series"]

    body = client.get(_sort_links(plain)["missing"]).get_data(as_text=True)

    assert _series_order(body) == ["Mike", "Zulu", "Alfa"]
    # and pressing it a third time is the page's default again, which is why
    # the href carries no sort of its own: a bookmark never accumulates a
    # default. What it does carry is the region — the press has to leave the
    # table it just re-sorted on screen, and that is exactly the press with no
    # sort in it to say so.
    assert _sort_links(body)["missing"] == "/manage?open=tracked#tracked"


def test_a_sort_nobody_offers_falls_back_rather_than_failing(web_client, tmp_path):
    """The page is read-only and a mistyped query param is not an error worth
    a page for — the same instinct as platform_name, which never raises and
    never blanks. The column order and the whitelist are one object, so a
    header can't offer a sort this would fall back out of either."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, _SORTABLE, _COUNTS)

    resp = client.get("/manage?sort=drop+table&dir=sideways")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert _series_order(body) == ["Alfa", "Zulu", "Mike"]   # the default
    assert 'aria-sort="descending"' in _sonarr_table(body)


def test_the_sorted_column_says_so_without_colour(web_client, tmp_path):
    """One column carries aria-sort, and it is what the rotated chevron hangs
    off in the stylesheet, so which way the table is ordered survives both
    greyscale and a screen reader. aria-sort is on the active header only —
    the spec's default is "none", and saying nothing says that with less
    noise."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, _SORTABLE, _COUNTS)

    table = _sonarr_table(client.get("/manage?sort=series").get_data(as_text=True))

    assert table.count("aria-sort=") == 1
    assert 'aria-sort="ascending"' in table


def test_a_sortable_header_says_it_sorts_before_anybody_touches_it(web_client, tmp_path):
    """The chevron is on all five, not just the sorted one. This page carries
    three tables whose head rows read alike and the other two are not controls
    at all, so a mark drawn only on the active column left "Source" in one
    table and "Source" in the next identical until a pointer was on one — and
    a press on the inert one does nothing, which reads as the page being
    broken."""
    client, _, _ = web_client
    _in_sonarr(1, 10)
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(1)],
                  candidates=[_sonarr_row(10, "Zulu")])

    body = client.get("/manage").get_data(as_text=True)

    assert _sonarr_table(body).count("#i-chev") == len(_sort_links(body)) == 5
    # ...and the tables whose headers aren't controls carry no mark that says
    # they are
    head = re.search(r"<thead>.*?</thead>", _addable_table(body), re.S).group(0)
    assert len(re.findall(r"<th[\s>]", head)) == 4
    assert "#i-chev" not in head and "<a " not in head


def test_the_sort_control_survives_the_table_stacking(web_client, tmp_path):
    """Below 560px every table head in the app is clipped to 1×1 so the rows
    can stack with their column names in front of them instead — and until
    this page, every head in the app was inert labels, which is what made that
    free. This one *is* the sort control. Clipped, it left a phone stuck in
    Missing-descending with nothing on screen saying so, and left five links
    in the tab order drawing the global focus ring inside a 1×1 box.

    So this head stays at that width, drawn as the row of controls it already
    was, and `.sortable` is what the stacking rules step around: the other two
    heads on the page really are labels and really should go. The action
    column is named because as one of those controls it is an empty box.
    """
    client, _, _ = web_client
    arrival = _addable_row(1, title="Bluey")
    _in_sonarr(1, 10)
    _manage_state(tmp_path / "manage.json", arrivals=[arrival],
                  absent=[arrival, _addable_row(2, title="Hard Quiz")],
                  candidates=[_sonarr_row(10, "Zulu"), _alternate()])

    body = client.get("/manage").get_data(as_text=True)

    assert body.count('<table class="sortable">') == 1
    assert '<table class="sortable">' in _sonarr_table(body)
    # a class nothing styles is a class that fixes nothing
    assert "table.sortable thead" in body
    # ...and the head that is a plain label keeps the clip
    assert _addable_table(body).startswith("<table>")


# The gutter every stacked value is pushed right by, and the longest label it
# has to hold. The two are one fact and are pinned together: 6.5rem was
# measured against "CUTOFF UNMET" at 11px/0.07em (about 90px, with headroom
# for a wider system stack), and neither number means anything without the
# other. A length and not a width, because the face is the system stack — a
# tripwire for the next long label rather than a measurement of this one.
STACKED_GUTTER = "min-width: 6.5rem;"
LONGEST_STACKED_LABEL = len("Cutoff Unmet")


def test_no_stacked_field_label_outgrows_the_gutter_it_lines_up_in():
    """Stacked, every value is pushed right by its own label, and the labels
    line up only while they all fit the one min-width. "Cutoff Unmet" is the
    first that didn't: it ran about 10px past a 5.5rem gutter, so the Missing
    and Cutoff figures of every block started at two different x and stopped
    reading as a column — which is the whole of why those rows are a table.

    The gutter fits it now, and this is what says so when the next label
    arrives: a longer one needs the gutter measured again, not the label
    quietly shipped.
    """
    labels = set()
    for template in TEMPLATES.glob("*.html"):
        labels |= set(re.findall(r'data-label="([^"]+)"',
                                 template.read_text(encoding="utf-8")))

    assert STACKED_GUTTER in (TEMPLATES / "base.html").read_text(encoding="utf-8")
    assert labels, "precondition: the templates still label their stacked cells"
    assert sorted(l for l in labels if len(l) > LONGEST_STACKED_LABEL) == []


def test_the_columns_are_in_the_order_the_operator_asked_for(web_client, tmp_path):
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, _SORTABLE, _COUNTS)

    body = client.get("/manage").get_data(as_text=True)

    assert list(_sort_links(body)) == ["source", "series", "tvdb", "missing", "cutoff"]
    # ...and the action column keeps its header out of sight, the way every
    # other table in the app does, last of the six. It is the one that is
    # named, because below 560px this head becomes a row of controls and a
    # header with nothing visible in it is an empty one.
    assert re.search(r'<th class="act"><span class="vh">[^<\s][^<]*</span></th>\s*</tr></thead>',
                     _sonarr_table(body))


def test_every_value_renders_under_the_header_it_belongs_to(web_client, tmp_path):
    """The head row is generated from _SORTS and the cells are written out in
    the macro, so the two can disagree. Swapping the Missing and Cutoff Unmet
    <td>s printed each series' cutoff count under "Missing" with the suite
    green, which is the reading the default sort is built on.

    So each value is read from the cell at the position of the header that
    sorts by it, with a different figure in each count."""
    client, _, _ = web_client
    arrival = _addable_row(1, title="Bluey")
    zulu = _sonarr_row(10, "Zulu", platform="curiositystream", tvdb="Yankee")
    _tracked_by_sonarr(tmp_path, [zulu], [(7, 3)])
    _manage_state(tmp_path / "manage.json", arrivals=[arrival],
                  absent=[arrival, _addable_row(2, title="Hard Quiz")], candidates=[zulu])

    body = client.get("/manage").get_data(as_text=True)

    assert len(_cells(_sonarr_table(body), "Zulu")) == len(_sort_links(body)) + 1
    assert _text(_sonarr_cell(body, "source", "Zulu")) == "CuriosityStream"
    assert _text(_sonarr_cell(body, "series", "Zulu")) == "Zulu"
    assert "Yankee" in _sonarr_cell(body, "tvdb", "Zulu")
    assert _sonarr_cell(body, "missing", "Zulu") == "7"
    assert _sonarr_cell(body, "cutoff", "Zulu") == "3"
    # ...and the add-from-sources table, whose head is four plain labels over
    # source, show, TVDB and the button
    table = _addable_table(body)
    assert len(re.findall(r"<th[\s>]", table)) == 4
    hard_quiz = _cells(table, "Hard Quiz")
    assert len(hard_quiz) == 4
    assert _text(hard_quiz[0]) == "ABC iview"
    assert _text(hard_quiz[1]) == "Hard Quiz"
    assert "500002" in hard_quiz[2]
    assert '<form method="post"' in hard_quiz[3]


@pytest.mark.parametrize("sort, rows, order", [
    # a year the stored report carries as a string, beside one it carries as a
    # number, under two rows TVDB gives the same name
    ("tvdb", [_sonarr_row(10, "Alfa", tvdb="Same", year="2020"),
              _sonarr_row(20, "Bravo", tvdb="Same", year=2019)], ["Bravo", "Alfa"]),
    # ...and a series title that isn't a string at all. It is no title, and the
    # row is drawn the way a row with none is: under Sonarr's own name for the
    # series, which is what for_title is when the scan gave none: manage.rows_in
    # takes a name that is not text off a row.
    ("series", [_sonarr_row(10, "Alfa", for_title=2020),
                _sonarr_row(20, "Bravo")], ["Bravo", "Series 10"]),
])
def test_a_hand_edited_report_cannot_take_the_sort_down(web_client, tmp_path,
                                                        sort, rows, order):
    """`or ""` and `or 0` guard a key against a missing value and not against
    a surprising one, and a sort is a comparison between rows: one row
    carrying "2020" beside one carrying 2019 was a TypeError and a 500 on the
    page the rest of this section was written to keep rendering. tvdb_url is
    int()-or-None one function up for exactly this reason."""
    client, _, _ = web_client
    _in_sonarr(1, 10, 20)
    _manage_state(tmp_path / "manage.json", candidates=rows)

    resp = client.get(f"/manage?sort={sort}")

    assert resp.status_code == 200
    assert _series_order(resp.get_data(as_text=True)) == order


def test_sorting_by_missing_survives_sonarr_never_answering_the_counts(web_client, tmp_path,
                                                                       monkeypatch):
    """The 500 guard. Both counts are absent from every row whenever the extra
    Sonarr calls raised, which is exactly the flaky-Sonarr case this section
    was written to survive — and the table sorts by one of them out of the
    box. A sort key reading row["missing"] would take the page down.

    The missing count is the call that can fail now; the cutoff counts come off
    the loop's cache and cost no request (cutoffcache.py). One failed call still
    takes both keys off the row, because half a set of counts in a sortable
    column is worse than none."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, _SORTABLE, _COUNTS)

    def boom(self, *a, **k):
        raise RuntimeError("connection refused")

    monkeypatch.setattr(_FakeSonarr, "progress_many", boom)

    resp = client.get("/manage")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    # no counts to sort on, so it degrades to the alphabetical order
    # sourceable() already handed over rather than to noise
    assert _series_order(body) == ["Mike", "Zulu", "Alfa"]
    assert _sonarr_cell(body, "missing", 'value="k10"') == "&mdash;"
    assert _sonarr_cell(body, "cutoff", 'value="k10"') == "&mdash;"


def test_a_sort_carries_the_search_and_the_page_with_it(web_client, tmp_path):
    """Sorting one table must not disturb the other's position or throw away
    its search."""
    client, _, _ = web_client
    rows = [_addable_row(n) for n in range(SIZE + 10)]
    _in_sonarr(1, 10)
    _manage_state(tmp_path / "manage.json", absent=rows,
                  candidates=[_sonarr_row(10, "Zulu")])

    body = client.get("/manage?q=show&page=2").get_data(as_text=True)

    for href in _sort_links(body).values():
        assert "q=show" in href and "page=2" in href


# ── Add from sources: the pages ─────────────────────────────────────────────


def test_the_first_page_is_the_first_page_size_rows(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(n) for n in range(SIZE + 10)])

    body = client.get("/manage").get_data(as_text=True)

    assert len(_shown(body)) == SIZE
    assert _shown(body)[0] == "Show 000"
    assert _position(body) == (1, 2)
    # the headline still counts the whole worklist, not this page of it
    assert _heading_count(body) == SIZE + 10


def test_a_middle_page_holds_the_rows_between(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable_row(n) for n in range(2 * SIZE + 5)])

    shown = _shown(client.get("/manage?page=2").get_data(as_text=True))

    assert shown[0] == f"Show {SIZE:03d}"
    assert shown[-1] == f"Show {2 * SIZE - 1:03d}"
    assert "Show 000" not in shown


def test_the_last_page_holds_the_remainder(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable_row(n) for n in range(2 * SIZE + 5)])

    body = client.get("/manage?page=3").get_data(as_text=True)

    assert len(_shown(body)) == 5
    assert _shown(body)[-1] == f"Show {2 * SIZE + 4:03d}"
    assert _position(body) == (3, 3)
    # nothing to go forward to, so no control going there is drawn — a
    # disabled anchor is not a thing the platform has
    assert _pager(body), "precondition: the pager still goes back"
    assert all(_page_of(href) < 3 for href in _pager(body))


def test_a_page_past_the_end_lands_on_the_last_one(web_client, tmp_path):
    """Clamped rather than refused. A ?page= past the end is a stale link or a
    typed URL, and an empty table under a heading saying how many rows there
    are would read as the list having lost them."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable_row(n) for n in range(2 * SIZE + 5)])

    resp = client.get("/manage?page=999")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert _position(body) == (3, 3)
    assert len(_shown(body)) == 5


def test_a_page_that_is_not_a_number_is_the_first_one(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable_row(n) for n in range(2 * SIZE + 5)])

    body = client.get("/manage?page=abc").get_data(as_text=True)

    assert _position(body) == (1, 3)
    assert _shown(body)[0] == "Show 000"


def test_the_pager_never_draws_two_names_for_one_link(web_client, tmp_path):
    """On page 2 of 2, First is Previous and Last is Next — same href, two
    words. A control that doesn't apply is left out rather than drawn twice."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(n) for n in range(SIZE + 10)])

    first = _pager(client.get("/manage").get_data(as_text=True))
    last = _pager(client.get("/manage?page=2").get_data(as_text=True))

    assert [_page_of(href) for href in first] == [2]
    assert [_page_of(href) for href in last] == [1]


def test_the_pager_reaches_both_ends_once_there_is_a_middle(web_client, tmp_path):
    """Page 3 of 5 is the first position where all four controls are four
    different pages, so it is where all four are drawn: first, previous, next,
    last, in that order."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable_row(n) for n in range(4 * SIZE + 5)])

    body = client.get("/manage?page=3").get_data(as_text=True)
    pager = _pager(body)

    assert [_page_of(href) for href in pager] == [1, 2, 4, 5]
    # the canonical url, with no page on it — and the fragment every one of
    # them carries, because this control sits under a hundred rows and a fresh
    # GET without one lands the reader back at the top of the page
    assert pager[0] == "/manage#add"
    assert all(href.endswith("#add") for href in pager)
    # ...and it has to land on something: a fragment naming nothing is a link
    # that still reads correctly and still drops the reader at the top of the
    # page, which is the regression the fragment was added for
    assert 'id="add"' in body


def test_a_search_reaches_a_row_pages_past_the_first(web_client, tmp_path):
    """The whole reason the filter is server-side, and the thing the old
    per-source render cap could only half answer: the search runs over the
    corpus, not over the page being looked at."""
    client, _, _ = web_client
    rows = [_addable_row(n) for n in range(SIZE + 10)]
    rows.append(_addable_row(900, title="Zebra Needle"))
    _manage_state(tmp_path / "manage.json", absent=rows)

    assert "Zebra Needle" not in client.get("/manage").get_data(as_text=True)

    body = client.get("/manage?q=needle").get_data(as_text=True)

    assert _shown(body) == ["Zebra Needle"]
    # one match is one page, so there is no pager to draw
    assert _position(body) is None and _pager(body) == []


def test_a_search_and_a_page_together_page_the_matches(web_client, tmp_path):
    """Filter, then sort, then slice. Paging a filtered list has to page the
    matches — slicing first would page the corpus and then search the slice."""
    client, _, _ = web_client
    rows = [_addable_row(n) for n in range(SIZE + 10)]
    rows += [_addable_row(900 + i, title=f"Other {i}") for i in range(3)]
    _manage_state(tmp_path / "manage.json", absent=rows)

    body = client.get("/manage?q=show&page=2").get_data(as_text=True)

    assert len(_shown(body)) == 10
    assert all(name.startswith("Show ") for name in _shown(body))
    assert _matches(body).startswith(f"{SIZE + 10} ")


def test_searching_again_goes_back_to_the_first_page(web_client, tmp_path):
    """The filter form deliberately carries no page: a new search's results are
    a new list, and page 4 of the old one means nothing."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable_row(n) for n in range(2 * SIZE + 5)])

    form = re.search(r'<form class="filter".*?</form>',
                     client.get("/manage?page=3").get_data(as_text=True), re.S).group(0)

    assert 'name="page"' not in form


def test_the_filter_form_carries_the_sort_across_a_search(web_client, tmp_path):
    """A GET form with no action replaces the whole query string, so without
    these the Sonarr table's sort silently reset on every Filter press."""
    client, _, _ = web_client
    _in_sonarr(1, 10, 20, 30)
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(1)],
                  candidates=_SORTABLE)

    def form(url):
        return re.search(r'<form class="filter".*?</form>',
                         client.get(url).get_data(as_text=True), re.S).group(0)

    assert '<input type="hidden" name="sort" value="series">' in form("/manage?sort=series")
    assert '<input type="hidden" name="dir" value="asc">' in form("/manage?dir=asc")
    # ...and the default carries nothing, so a bookmark never accumulates one
    assert 'type="hidden"' not in form("/manage")


def test_clearing_the_search_keeps_the_sort_and_drops_the_page(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable_row(n) for n in range(2 * SIZE + 5)],
                  candidates=_SORTABLE)
    _in_sonarr(1, 10, 20, 30)

    body = client.get("/manage?q=show&page=2&sort=series&dir=desc").get_data(as_text=True)
    clear = html.unescape(re.search(r'<a [^>]*id="filter-clear" href="([^"]*)"', body).group(1))

    assert "sort=series" in clear and "dir=desc" in clear
    assert "q=" not in clear and "page=" not in clear


def test_page_links_carry_the_search_and_the_sort(web_client, tmp_path):
    """All four of them, on a page that draws all four. Previous is the only
    control a last page draws, so a test that asked for one could only ever
    see that href — and a Next built without them answers a filtered page 1
    with rows 101-200 of the whole catalogue, which reads as the page losing
    and regaining the search at random."""
    client, _, _ = web_client
    rows = [_addable_row(n) for n in range(4 * SIZE + 5)]
    _manage_state(tmp_path / "manage.json", absent=rows, candidates=_SORTABLE)
    _in_sonarr(1, 10, 20, 30)

    body = client.get("/manage?q=show&sort=series&dir=desc&page=3").get_data(as_text=True)

    assert [_page_of(href) for href in _pager(body)] == [1, 2, 4, 5]
    for href in _pager(body):
        assert "q=show" in href, href
        assert "sort=series" in href, href
        assert "dir=desc" in href, href


def test_every_source_is_reachable_without_knowing_to_search(web_client, tmp_path):
    """The recorded failure the per-source regions were built for: with 540
    iview rows ahead of them, every CuriosityStream row fell off the page and
    could only be reached by searching for a show you had no way of knowing was
    there. Nothing is held back now, and the ordering is what means a reader
    never has to guess: the list is sorted by Source before it is sliced, so
    every platform's rows start on the page its name lands on rather than
    wherever the biggest source runs out. ABC iview sorts before CuriosityStream,
    so its one row is on page 1 among three hundred CuriosityStream rows.

    There was a per-source tally above the table saying the same thing in
    words. The operator had it removed as detail nobody needed — the Source
    column on every row is the fact, and the sort is what makes it reachable."""
    client, _, _ = web_client
    rows = [_addable_row(n, platform="curiositystream") for n in range(SIZE * 3)]
    rows.append(_addable_row(900, platform="iview", title="Deep Time History"))
    _manage_state(tmp_path / "manage.json", absent=rows)

    body = client.get("/manage").get_data(as_text=True)

    assert _shown(body)[0] == "Deep Time History"
    assert _position(body) == (1, 4)


def test_nothing_is_held_back_from_the_add_from_sources_table(web_client, tmp_path):
    """The cap held rows back and said so out loud ("12 more on iview not
    listed"). Nothing is held back now: every row is on some page and the
    pager reaches it."""
    client, _, _ = web_client
    rows = [_addable_row(n) for n in range(2 * SIZE + 5)]
    _manage_state(tmp_path / "manage.json", absent=rows)

    seen: list[str] = []
    for page in (1, 2, 3):
        body = client.get(f"/manage?page={page}").get_data(as_text=True)
        seen += _shown(body)

    assert sorted(seen) == sorted(r["title"] for r in rows)
    assert len(seen) == len(set(seen))


# ── the TVDB column and its link ────────────────────────────────────────────


def test_the_tvdb_name_links_to_its_dereferrer_entry(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(404, title="Secret River")])

    body = client.get("/manage").get_data(as_text=True)

    assert 'href="https://thetvdb.com/dereferrer/series/500404"' in body
    assert "?tab=series" not in body
    # the id is still selectable text beside the link: it is what config.yml,
    # --tvdb and the notify payload all take, and an href is not copyable
    assert re.search(r'<span class="tvdb">[^<]*\b500404</span>', _tvdb_cell(body, "Secret River"))


def test_the_tvdb_name_is_on_every_row_not_only_the_differing_ones(web_client, tmp_path):
    """The column's whole point, and the reason the sentence that used to
    explain the old convention is gone."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[
        _addable_row(1, title="Bluey"),
        _addable_row(2, title="Hard Quiz"),
    ])

    body = client.get("/manage").get_data(as_text=True)

    assert len(_tvdb_cells(body)) == 2
    for name in ("Bluey", "Hard Quiz"):
        assert name in _tvdb_cell(body, name)
        # ...and neither is emphasised, because neither disagrees
        assert "renamed" not in _tvdb_cell(body, name)


def test_a_row_whose_tvdb_id_is_not_one_gets_no_tvdb_link(web_client, tmp_path):
    """.manage.json is hand-editable and manage.addable only asks that tvdb_id
    be truthy, so a garbage id reaches the page. It used to render as inert
    text; as an href it would become a link, and never /dereferrer/series/None
    either."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[
        _row("odd", "Odd One", real_title="Odd One", kind="series", tvdb_id="not-a-number",
             tvdb_title="Odd One", year=2020, why="")])

    body = client.get("/manage").get_data(as_text=True)

    assert "Odd One" in _tvdb_cell(body, "Odd One")
    assert "thetvdb.com" not in body
    assert "/series/None" not in body


def test_the_link_and_the_id_printed_beside_it_can_never_name_two_series(web_client,
                                                                          tmp_path):
    """The row prints the id as selectable text and links the name, and this
    is the page whose whole point is the cheap wrong-match check — so an id
    int() would have quietly read as something else gets no link at all,
    rather than one pointing at a series the cell does not name."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[
        _row("odd", "Odd One", real_title="Odd One", kind="series", tvdb_id=" 2_96404 ",
             tvdb_title="Odd One", year=2020, why="")])

    body = client.get("/manage").get_data(as_text=True)

    assert re.search(r'<span class="tvdb">[^<]* 2_96404 </span>', _tvdb_cell(body, "Odd One"))
    assert "thetvdb.com" not in body
    assert "296404" not in body


def test_the_tvdb_column_carries_its_own_ground_for_the_emphasis(web_client, tmp_path):
    """.renamed is full ink, and a table cell gave it nothing dimmer to be
    full ink against: the cell, the link rule and the emphasis were all --ink,
    so the one signal left was a 100-weight step at 14px, across a hundred
    rows of the column this check lives in. The class is the hook the
    stylesheet dims the rest of the cell with."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[
        _addable_row(1, title="Play On", tvdb_title="Play On!"),
        _addable_row(2, title="Hard Quiz"),
    ])

    body = client.get("/manage").get_data(as_text=True)

    assert len(_tvdb_cells(body)) == 2
    assert 'class="renamed"' in _tvdb_cell(body, "Play On!")
    assert "renamed" not in _tvdb_cell(body, "Hard Quiz")


def test_the_sonarr_rows_tvdb_name_is_weighed_against_the_platforms(web_client, tmp_path):
    """Three names meet on one of these rows — the platform's, Sonarr's and
    TVDB's — and only one pair is worth comparing. Sonarr's title is
    TVDB-derived, so weighing those two folds equal on essentially every row
    and the emphasis would simply never be drawn in this table."""
    client, _, _ = web_client
    _in_sonarr(1, 10)
    _manage_state(tmp_path / "manage.json", candidates=[
        _sonarr_row(10, "Play On", tvdb="Play On!", for_title="Play On!")])

    body = client.get("/manage").get_data(as_text=True)
    cell = _sonarr_cell(body, "tvdb", "Play On!")

    assert 'class="renamed"' in cell
    # ...and the words a screen reader gets for it, ahead of the name, where
    # the emphasis is invisible to it
    assert re.match(r'<span class="vh">[^<]+</span>\s*<a ', cell)


def test_the_tvdb_link_opens_in_a_new_tab_safely(web_client, tmp_path):
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(404, title="Secret River")])

    cell = _tvdb_cell(client.get("/manage").get_data(as_text=True), "Secret River")

    assert 'target="_blank"' in cell
    assert "noopener" in cell and "noreferrer" in cell


def test_the_platform_links_open_in_a_new_tab_too(web_client, tmp_path):
    """Decided deliberately rather than left as the odd one out: every one of
    these leaves the app for a third party mid-worklist, and losing the page
    now costs the reader the open regions, the scroll position in a hundred-row
    table and the ?q=&sort=&page= they built. Two links on one row behaving
    differently reads as flakiness.

    All three of them, second-source row included — that one is on a macro of
    its own and was the one no fixture here ever drew."""
    client, _, _ = web_client
    _one_of_each(tmp_path)

    body = client.get("/manage").get_data(as_text=True)

    for key in ("k1", "k10", "4242"):
        assert f'href="https://iview.abc.net.au/show/{key}" target="_blank" ' \
               'rel="noreferrer noopener"' in body
    # ...and nothing in-app takes a target
    assert 'href="/manage" target' not in body


def test_nothing_leaves_this_page_without_noopener_and_noreferrer(web_client, tmp_path):
    """Structural, because target="_blank" is what made rel load-bearing:
    before it there was no opener to hand over and no third-party referrer to
    leak. noreferrer is what keeps thetvdb.com and iview from being told the
    internal http://<host>:8600/manage?q=<whatever the reader typed> they were
    standing on, and noopener what keeps the opened page from holding a handle
    to an unauthenticated LAN app."""
    client, _, _ = web_client
    _one_of_each(tmp_path)
    _set_web_url(WEB)

    body = client.get("/manage").get_data(as_text=True)
    anchors = _outbound(body)

    # every kind of outbound link this page can draw is in the sample
    assert {re.search(r'href="([^"]+)"', a).group(1) for a in anchors} == {
        "https://iview.abc.net.au/show/k1",        # an addable row's own page
        "https://iview.abc.net.au/show/4242",      # the second-source row's
        "https://iview.abc.net.au/show/k10",       # the Sonarr-side row's
        "https://thetvdb.com/dereferrer/series/500001",
        "https://thetvdb.com/dereferrer/series/10",
        # the second-source row's TVDB entry and Sonarr record. It had neither
        # while it was a flex row — an id in mono text and a title in plain
        # text, on the one page where every other row links both — and gained
        # them with the shared cells when it became a table (alternate_cells).
        "https://thetvdb.com/dereferrer/series/1",
        f"{WEB}/series/series-1",
        f"{WEB}/series/series-10",
    }
    for anchor in anchors:
        assert 'target="_blank"' in anchor, anchor
        assert "noopener" in anchor and "noreferrer" in anchor, anchor


def test_a_link_that_leaves_the_app_says_so_where_no_pointer_can(web_client, tmp_path):
    """The external mark is revealed on hover or keyboard focus, and the
    sprite's symbols carry no accessible name in either state — so a screen
    reader was told nothing at all about a link that had just stopped staying
    in the tab. The word is inside the anchor, so it is part of the link's own
    name rather than loose in the row."""
    client, _, _ = web_client
    _one_of_each(tmp_path)
    _set_web_url(WEB)

    body = client.get("/manage").get_data(as_text=True)

    said = r'<use href="#i-external"></use></svg><span class="vh">[^<]*\w[^<]*</span>'
    assert _outbound(body), "precondition: the page drew links that leave the app"
    for anchor in _outbound(body):
        assert re.search(said + r"</a>$", anchor), anchor
    # ...and nothing that stays in the tab claims otherwise
    assert len(re.findall(said, body)) == len(_outbound(body))


# ── the Sonarr link: the safety-critical half ───────────────────────────────


def test_no_sonarr_link_is_rendered_while_web_url_is_unset(web_client, tmp_path):
    """The shipped default. Unset is not a problem, so nothing is said about
    it either — the name is simply text."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, [_sonarr_row(10, "Zulu")], [(1, 1)])

    body = client.get("/manage").get_data(as_text=True)

    assert _sonarr_cell(body, "series", "Zulu") == "Zulu"
    assert _refusals(body) == []
    # the only /series/ on the page is TVDB's own dereferrer path
    assert body.count("/series/") == body.count("thetvdb.com/dereferrer/series/")


def test_a_set_web_url_links_the_series_to_its_sonarr_record(web_client, tmp_path):
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, [_sonarr_row(10, "Zulu")], [(1, 1)])
    _set_web_url(WEB)

    body = client.get("/manage").get_data(as_text=True)

    assert f'href="{WEB}/series/series-10" target="_blank"' in body
    assert "noopener" in _sonarr_cell(body, "series", "Zulu")


def test_a_trailing_slash_on_the_web_url_does_not_double_up(web_client, tmp_path):
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, [_sonarr_row(10, "Zulu")], [(1, 1)])
    _set_web_url(WEB + "/")

    body = client.get("/manage").get_data(as_text=True)

    assert f'href="{WEB}/series/series-10"' in body
    assert "//series/" not in body


def test_a_row_with_no_slug_gets_no_sonarr_link(web_client, tmp_path):
    """No slug, no link — never a /series/None that could only 404."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", candidates=[_sonarr_row(10, "Zulu")])
    _in_sonarr(1, 10, slugs=False)
    _set_web_url(WEB)

    body = client.get("/manage").get_data(as_text=True)

    assert _sonarr_cell(body, "series", "Zulu") == "Zulu"
    assert f"{WEB}/series/" not in body


def test_the_page_never_renders_the_address_the_containers_use(web_client, tmp_path):
    """sonarr.url is a docker embedded-DNS name on the arr network: the browser
    drawing this page cannot resolve it, so a link built from it is dead on
    nearly every install. web_url is never derived from it, with web_url unset
    and with it set to something else."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, [_sonarr_row(10, "Zulu")], [(1, 1)])
    web_module.Config.load(None).sonarr_url = "http://sonarr:8989"

    plain = client.get("/manage").get_data(as_text=True)
    assert "sonarr:8989" not in plain

    _set_web_url(WEB)
    linked = client.get("/manage").get_data(as_text=True)
    assert "sonarr:8989" not in linked

    # ...on a page that really drew the row. Both of the above are trivially
    # true of an error page or a redirect stub, and this whole section is the
    # absence of one string
    assert "Zulu" in plain and "Zulu" in linked


@pytest.mark.parametrize("web_url", [None, WEB])
def test_a_sonarr_url_carrying_a_login_never_reaches_the_page(web_client, tmp_path, web_url):
    """sonarr.url may carry user:password@ for a fronting proxy, and an href is
    worse than body text: it is in view-source, the hover status bar, "Copy
    link address", history, a bookmark, and it is sent to the proxy on click,
    where rel=noreferrer does not help because the credential is in the
    destination. This page has no auth in front of it and isn't meant to."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, [_sonarr_row(10, "Zulu")], [(1, 1)])
    web_module.Config.load(None).sonarr_url = "http://tvg:PROXYPASSWORD@sonarr.lan:8989"
    _set_web_url(web_url)

    resp = client.get("/manage")
    body = resp.get_data(as_text=True)

    # the page really rendered: three absences prove nothing about a 302 or an
    # error page, and the whole of this test is three absences
    assert resp.status_code == 200 and "Zulu" in body
    assert "PROXYPASSWORD" not in body
    assert "tvg:" not in body
    assert "sonarr.lan" not in body


def test_a_javascript_web_url_is_refused_and_never_reaches_an_anchor(web_client, tmp_path):
    """A scheme allow-list rather than a deny-list, applied at load, so the
    value never reaches the template at all: a hand-edited javascript: in an
    href on a page with no auth in front of it is script injection."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, [_sonarr_row(10, "Zulu")], [(1, 1)])
    _set_web_url("javascript:alert(1)")

    body = client.get("/manage").get_data(as_text=True)

    assert "javascript:" not in body
    assert "alert(1)" not in body
    assert _sonarr_cell(body, "series", "Zulu") == "Zulu"
    assert len(_refusals(body)) == 1


def test_a_refused_web_url_is_said_before_there_is_anything_else_to_say(web_client,
                                                                        tmp_path):
    """The note used to sit inside the branch that needs a stored scan, so a
    fresh install with scanning off — no scan, and nothing on this page but the
    empty box — said nothing at all about a key it had already refused, and
    the only record was one line in the container log. There are no Sonarr
    links to miss yet; this page is still where the person who can fix it is
    looking."""
    client, _, _ = web_client
    _set_web_url("javascript:alert(1)")

    body = client.get("/manage").get_data(as_text=True)

    # the empty state, with the note above it
    note, = _refusals(body)
    assert '<div class="empty">' in body
    assert body.index(note) < body.index('<div class="empty">')
    assert "sonarr.web_url" in note
    assert "javascript:" not in body and "alert(1)" not in body


def test_the_list_says_nothing_about_what_is_in_it(web_client, tmp_path):
    """Two sentences used to sit above this table: a per-source tally, and a
    line accounting for the rows the arrivals region had taken out of it. The
    operator had both removed — the first as detail nobody needed, and the
    second only existed because the two lists disagreed. One list, no gap, and
    nothing to explain.

    Pinned, because copy that was argued for at length is copy that grows
    back: with no search, nothing stands between the heading and the table but
    the filter, and the arrivals have no region of their own."""
    client, _, _ = web_client
    arrivals = [_addable_row(700, title="Brand New")]
    rows = [_addable_row(n) for n in range(2)]
    rows.append(_addable_row(900, platform="curiositystream", title="Deep Time"))
    _manage_state(tmp_path / "manage.json", arrivals=arrivals, absent=rows + arrivals)

    body = client.get("/manage").get_data(as_text=True)

    between = body[body.index('<h2 id="add">'):body.index("<table", body.index('<h2 id="add">'))]
    between = re.sub(r'<form class="filter".*?</form>', "", between, flags=re.S)
    assert "<p" not in between and "<ul" not in between
    assert _regions(body) == []
    assert _shown(body) == ["Brand New", "Show 000", "Show 001", "Deep Time"]


def test_a_show_that_arrived_since_the_last_scan_carries_a_pill(web_client, tmp_path):
    """The whole of what the arrivals region was for. A row that was in the
    catalogue at the last scan and wasn't before carries the word; every other
    row carries nothing, because a pill on all of them is a pill on none."""
    client, _, _ = web_client
    arrival = _addable_row(700, title="Brand New")
    _manage_state(tmp_path / "manage.json", arrivals=[arrival],
                  absent=[arrival, _addable_row(1, title="Been There")])

    body = client.get("/manage").get_data(as_text=True)

    assert '<span class="pill pill-new">' in _show_cell(body, "Brand New")
    assert "pill" not in _show_cell(body, "Been There")


def test_the_new_ones_are_at_the_top(web_client, tmp_path):
    """The operator's order, and the reason the colour is not carrying the
    weight: what turned up since the last scan is the reason to be on this
    page, so it is where the page starts. Ahead of the Source sort, which
    would otherwise put an iview arrival below every CuriosityStream row."""
    client, _, _ = web_client
    arrival = _addable_row(700, platform="curiositystream", title="Zebra Arrival")
    rows = [_addable_row(900, platform="curiositystream", title="Aardvark Old"),
            _addable_row(1, platform="iview", title="Been There")]
    _manage_state(tmp_path / "manage.json", arrivals=[arrival], absent=rows + [arrival])

    shown = _shown(client.get("/manage").get_data(as_text=True))

    assert shown == ["Zebra Arrival", "Been There", "Aardvark Old"]


def test_an_arrival_is_counted_once_in_the_heading_and_listed_once(web_client, tmp_path):
    """The two lists were the reason the heading's count and the table
    disagreed: arrivals were counted in the worklist and then taken out of it,
    so the numbers were short by however many had arrived and a sentence had to
    explain the difference. One list counts once.

    And the scan table at the top still says how many arrived, because that is
    a fact about the scan and not about this list."""
    client, _, _ = web_client
    arrivals = [_addable_row(700 + n, title=f"Brand New {n}") for n in range(2)]
    rows = [_addable_row(n) for n in range(2)]
    _manage_state(tmp_path / "manage.json", arrivals=arrivals, absent=rows + arrivals)

    body = client.get("/manage").get_data(as_text=True)

    assert _heading_count(body) == 4
    assert _shown(body).count("Brand New 0") == 1
    # ...and the scan table's own row for it, which is its last
    facts = re.search(r'<table class="facts">.*?</table>', body, re.S).group(0)
    last = re.findall(r"<tr>(.*?)</tr>", facts, re.S)[-1]
    assert re.findall(r"<td[^>]*>(.*?)</td>", last, re.S)[1].strip() == "2"


def test_a_search_keeps_the_pill_on_a_new_row_it_matches(web_client, tmp_path):
    """The arrivals region stepped aside under a query, because three unrelated
    rows above the matches were not a search result. A pill is a fact about the
    row rather than a section of the page, so it survives the filter that the
    region couldn't."""
    client, _, _ = web_client
    arrival = _addable_row(700, title="Brand New Thing")
    _manage_state(tmp_path / "manage.json", arrivals=[arrival],
                  absent=[arrival, _addable_row(1, title="Been There")])

    body = client.get("/manage?q=brand").get_data(as_text=True)

    assert _matches(body).startswith("1 ")
    assert "pill-new" in _show_cell(body, "Brand New Thing")


def test_the_refusal_names_the_key_without_echoing_the_value(web_client, tmp_path):
    """Said once, above the two Sonarr-backed sections, the way a Sonarr
    failure is — not per row. It names the key and the reason and stops: a
    refusal that quoted the address would quote the login it was refused
    for."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, [_sonarr_row(10, "Zulu")], [(1, 1)])
    _set_web_url("http://tvg:PROXYPASSWORD@sonarr.lan:8989")

    body = client.get("/manage").get_data(as_text=True)

    note, = _refusals(body)
    # the reason is config.web_url's, and it names the key
    assert "sonarr.web_url has a login in it" in note
    # ...and the recovery is the page that writes the key, not a text editor: the
    # only way to reach this note is a value hand-edited into config.yml, so its
    # reader is exactly the person who needs telling the form exists
    assert '<a href="/settings">' in note
    # above the sections it is about, not inside one of them
    assert body.index(note) < body.index(_region_tag(body))
    for secret in ("PROXYPASSWORD", "tvg", "sonarr.lan"):
        assert secret not in body


def test_the_sonarr_link_is_absent_from_the_two_source_side_regions(web_client, tmp_path):
    """Structural, not a per-row test: both source-side lists are filtered to
    exclude anything Sonarr has, so the list a row is on already answers "is it
    in Sonarr?" and no row on either of them can carry one."""
    client, _, _ = web_client
    arrival = _addable_row(1, title="Bluey")
    _manage_state(tmp_path / "manage.json", arrivals=[arrival],
                  absent=[arrival, _addable_row(2, title="Hard Quiz")],
                  candidates=[_sonarr_row(10, "Zulu")])
    _in_sonarr(1, 10)
    _set_web_url(WEB)

    body = client.get("/manage").get_data(as_text=True)

    assert body.count(f"{WEB}/series/") == 1
    assert _sonarr_table(body).count(f"{WEB}/series/") == 1


# ── the two supporting regions ──────────────────────────────────────────────


def _regions(body: str) -> list[str]:
    return re.findall(r'<details class="region"[^>]*>.*?</summary>', body, re.S)


def test_the_supporting_region_arrives_closed(web_client, tmp_path):
    """The operator's call, and it is the narrower reading of the open-by-
    default rule rather than a break with it: the page's own worklist is the
    table at the foot, and this one is short, often empty, and not what the
    reader came for.

    There were two of these. The arrivals region's rows are in the list at the
    foot now, each with a pill, so the page has one collapsible section left."""
    client, _, _ = web_client
    arrival = _addable_row(1, title="Bluey")
    _manage_state(tmp_path / "manage.json", arrivals=[arrival], absent=[arrival],
                  candidates=[_sonarr_row(10, "Zulu")])
    _in_sonarr(1, 10)

    body = client.get("/manage").get_data(as_text=True)

    assert len(_regions(body)) == 1
    # found by its id and read off its own opening tag, rather than by matching
    # one literal tag: a tag written out here is a spelling of the markup as
    # well as an assertion about it, and the day an attribute moves it stops
    # matching anything and passes on whatever the page does.
    assert not _is_open(body)


def test_a_closed_region_still_says_how_much_is_in_it(web_client, tmp_path):
    """A click that tells you nothing is not a disclosure. The count in the
    summary is what makes closed honest, and it is the whole argument for
    shipping it that way."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  candidates=[_sonarr_row(10, "Zulu"), _sonarr_row(20, "Mike")])
    _in_sonarr(1, 10, 20)

    body = client.get("/manage").get_data(as_text=True)
    tracked, = _regions(body)

    assert tracked.startswith(_region_tag(body))
    assert '<span class="count">2</span>' in tracked


def test_the_regions_keep_the_pages_outline_when_closed(web_client, tmp_path):
    """<summary> takes one heading element, and a page whose sections collapse
    must not lose its outline to that. h2, because these are sections of the
    page — peers of "Add from sources", not sub-headings of it."""
    client, _, _ = web_client
    arrival = _addable_row(1, title="Bluey")
    _manage_state(tmp_path / "manage.json", arrivals=[arrival], absent=[arrival],
                  candidates=[_sonarr_row(10, "Zulu")])
    _in_sonarr(1, 10)

    body = client.get("/manage").get_data(as_text=True)

    for region in _regions(body):
        assert "<h2>" in region and "</h2>" in region
    assert "<h3>" not in body
    # and the page still has exactly one title
    assert body.count("<h1>") == 1


def test_the_rename_reaches_the_rail(web_client, tmp_path):
    """The page was renamed from Recon, route and all. The rail is what a
    bookmark gets replaced from, so it must never be the thing still pointing
    at the redirect — and on this page it is the current one."""
    client, _, _ = web_client

    body = client.get("/manage").get_data(as_text=True)

    assert re.search(r'<a class="nav" href="/manage"\s+aria-current="page"', body)
    assert 'href="/recon"' not in body


def test_every_icon_the_rail_points_at_is_in_the_sprite(web_client):
    """A <use href="#i-x"> with no <symbol id="i-x"> renders as an empty 1em
    box, on every page, and nothing else goes wrong — so renaming one half of
    the pair is invisible to a test suite and visible to everybody else. The
    rename of #i-recon to #i-manage is exactly that shape, and .impeccable's
    rail snapshot inlines the glyph rather than referencing the id, so it
    would not have caught it either."""
    client, _, _ = web_client

    body = client.get("/manage").get_data(as_text=True)

    drawn = set(re.findall(r'<symbol id="([^"]+)"', body))
    # the one the strip's script builds by hand is skipped: its id is a
    # concatenation, so it has no literal in the markup to match
    used = {name for name in re.findall(r'<use href="#([^"]+)"', body)
            if "'" not in name}
    assert "i-manage" in used, "precondition: the rail still draws this page's icon"
    assert used <= drawn, sorted(used - drawn)


_OWNED = ("manage-", "tvdb-")


def test_every_class_this_page_owns_is_styled_somewhere(web_client, tmp_path):
    """The same pair one attribute away: a class attribute and its selector.

    A class is written in one of this page's templates and styled ~700 lines
    away in another file, so renaming one half is invisible here and visible to
    everybody else — nothing errors, nothing 500s, the page just looks broken.
    Mutating the markup side alone left the whole suite green.

    `.tvdb-cell` is the one carrying that risk now, and it carries more of it
    than `.manage-row` ever did: it is the dim ground the wrong-match emphasis
    is a step *against*, so losing it doesn't rearrange a layout, it silently
    turns off the one signal on the page that catches a series pointed at
    another show's episodes (see .tvdb-cell in base.html).

    `manage-` stays in the prefix list with nothing left to match. That is the
    other half of this commit: the flex row those classes styled is a table now,
    and its CSS came out with its markup. A `.manage-row` reintroduced in either
    half alone still fails here.

    Scoped to the classes this page owns rather than to every utility base.html
    declares, so it stays a statement about this page's own vocabulary and not a
    census of the design system. Equality rather than containment, because
    either half can be the one that moves, and CSS comments are stripped first —
    several of them still name the flex row historically, and a selector renamed
    out from under a comment would otherwise read as declared.
    """
    client, _, _ = web_client
    # an alternates row draws the TVDB cell, which is where .tvdb-cell is worn
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", candidates=[_alternate()])

    body = client.get("/manage").get_data(as_text=True)

    worn = {token for attr in re.findall(r'class="([^"]+)"', body)
            for token in attr.split() if token.startswith(_OWNED)}
    declared = {name for name in re.findall(r'\.([A-Za-z0-9_-]+)',
                                            re.sub(r"/\*.*?\*/", "", body, flags=re.S))
                if name.startswith(_OWNED)}
    assert worn, "precondition: the page still names classes of its own"
    assert worn == declared, f"worn not styled: {sorted(worn - declared)}; " \
                             f"styled but not worn: {sorted(declared - worn)}"


# The rail's widest label, in characters: "Episode verification", which with
# the alert mark and "99+" beside it is the item a 15rem rail was measured
# against. A longer label needs the rail measured again.
WIDEST_RAIL_LABEL = 20


def test_the_rail_is_wide_enough_for_the_longest_label_it_carries(web_client):
    """The rail's width and its labels are one fact, and it is a measured one.

    "Add from Sonarr" is 149.3px in Archivo at 14px/600 — the weight the
    *current* route takes. The label column inside a 208px rail was 145px, so
    the item wrapped to two lines on /discover and only there: 22px taller than
    its neighbours, with the 1px accent rule running down a two-line block. At
    an 18px browser default it wrapped at 400 too, on every page, because
    --rail was px while every label, pad and gap around it was rem.

    Neither number can be measured from here, so both are pinned instead: a
    longer label or a narrower rail trips this, and the answer is to re-measure
    rather than to nudge the literal. It scales, so an enlarged default font
    moves both sides.

    The rail's counts made the widest item "Episode verification" with the
    alert mark and "99+" beside it: 173.7px of the 177px a 15rem rail leaves
    (it wrapped at 13.5rem with a one-figure count). So the links that carry a
    count and the cap on what a count says are pinned with the rest: a count on
    a longer label, or a wider cap, has to be measured again too.
    """
    client, _, _ = web_client

    body = client.get("/discover").get_data(as_text=True)

    assert "--rail: 15rem;" in body, "the rail's width is the other half of this"
    labels = re.findall(r'<a class="nav"[^>]*>.*?<span>([^<]+)</span>', body, re.S)
    assert labels, "precondition: the rail still labels its routes"
    assert max(len(label) for label in labels) <= WIDEST_RAIL_LABEL, labels
    # the routes whose rail link carries a count, read off the template by
    # where each link goes
    links = (TEMPLATES / "base.html").read_text(encoding="utf-8").split('<a class="nav" ')[1:]
    counted = [re.search(r"url_for\('([^']+)'\)", link).group(1)
               for link in links if "rail_count(" in link.split("</a>")[0]]
    assert sorted(counted) == ["fallback_page", "manage", "verify_page"], counted
    assert web_module.RAIL_COUNT_MAX == 99


# ── the regions and the controls that live inside them ──────────────────────
#
# Every control on this page is a whole-page navigation, and a <details> with
# no `open` renders closed — so a control inside a collapsed region hides its
# own result unless the region can work out that it is the one being used.


def test_the_sonarr_regions_own_sort_leaves_the_table_it_sorted_on_screen(web_client,
                                                                          tmp_path):
    """Five sort headers inside a region that ships closed. Pressing one used
    to re-sort a table and shut it in the same navigation, so the answer was
    behind a second click every time — including on the press that puts the
    table back to its default, which is the one carrying no sort of its own to
    say what it was."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, _SORTABLE, _COUNTS)

    plain = client.get("/manage").get_data(as_text=True)
    assert not _is_open(plain)

    seen = plain
    for _ in range(3):                       # three presses of the same column
        seen = client.get(_sort_links(seen)["missing"]).get_data(as_text=True)
        assert _is_open(seen)

    for column, href in _sort_links(plain).items():
        body = client.get(href).get_data(as_text=True)
        assert _is_open(body), column


def test_the_sort_headers_land_the_reader_on_the_table_they_moved(web_client, tmp_path):
    """The query string is for the server and the fragment is for the browser,
    and neither does the other's half: a region can render open and still be
    below the fold on a page with a hundred-row table under it."""
    client, _, _ = web_client
    arrival = _addable_row(1, title="Bluey")
    _in_sonarr(1, 10)
    _manage_state(tmp_path / "manage.json", arrivals=[arrival], absent=[arrival],
                  candidates=[_sonarr_row(10, "Zulu")])

    body = client.get("/manage").get_data(as_text=True)

    assert _region_tag(body)
    for href in _sort_links(body).values():
        assert href.endswith("#tracked")

    sorted_now = client.get(_sort_links(body)["series"]).get_data(as_text=True)

    assert _is_open(sorted_now)


def test_fetching_from_the_sonarr_table_brings_that_region_back_open(web_client, tmp_path):
    """The section's other control. Wiring ten series used to cost ten extra
    presses to reopen the list they were being wired from."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, [_sonarr_row(10, "Zulu"), _sonarr_row(20, "Mike")],
                       [(1, 1), (2, 2)])

    body = client.get("/manage").get_data(as_text=True)
    assert _row_form(body, "k10")["open"] == "tracked"

    resp = _press(client, body, "k10")

    assert resp.status_code == 302
    assert "open=tracked" in resp.headers["Location"]
    after = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert _is_open(after)
    assert "Mike" in after


def test_fetching_leaves_the_sonarr_table_in_the_order_it_was_sorted_into(web_client,
                                                                          tmp_path):
    """Bringing the region back open is only half of putting the reader where
    they left off. This is the one section on the page with a sort, and its
    rows are the ones wired one after another — so a Fetch that came back
    sorted by Missing again moved the next row the reader wanted out from
    under them, with the list open and looking right.

    The form carrying the sort and the handler handing it back are two
    separate things to get wrong, so this drives the round trip rather than
    reading the hidden field."""
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, _SORTABLE, _COUNTS)

    plain = client.get("/manage").get_data(as_text=True)
    body = client.get(_sort_links(plain)["series"]).get_data(as_text=True)
    assert _series_order(body) == ["Alfa", "Mike", "Zulu"]

    resp = _press(client, body, "k30")

    assert "sort=series" in resp.headers["Location"]
    after = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert _series_order(after) == ["Alfa", "Mike", "Zulu"]


def test_fetching_keeps_a_reversed_default_column_reversed(web_client, tmp_path):
    """The half of that round trip the sort can't carry for itself.

    Reversing the *default* column leaves no sort in the URL at all — the page
    is already on Missing, and an href never accumulates a default — so the
    direction is the only thing holding the order. Dropping it there doesn't
    degrade to the default list, it inverts the one the reader is working
    down, with the header still reading Missing and the region still open: the
    row under the cursor becomes the series with the most missing episodes
    rather than the nearly-complete one about to be wired.
    """
    client, _, _ = web_client
    _tracked_by_sonarr(tmp_path, _SORTABLE, _COUNTS)

    plain = client.get("/manage").get_data(as_text=True)
    body = client.get(_sort_links(plain)["missing"]).get_data(as_text=True)
    assert _series_order(body) == ["Mike", "Zulu", "Alfa"]   # 1, 5, 9

    resp = _press(client, body, "k30")

    assert "dir=asc" in resp.headers["Location"]
    after = client.get(resp.headers["Location"]).get_data(as_text=True)
    assert _series_order(after) == ["Mike", "Zulu", "Alfa"]


def test_adding_a_row_comes_back_to_the_same_page_of_the_same_search(web_client, tmp_path,
                                                                   monkeypatch):
    """Every button here is a full-page POST-redirect-GET, so the form is the
    only copy of where the reader was standing. Adding the first of three
    arrivals used to shut the region they were in; the rows are in the main
    list now, where the equivalent failure is coming back to page 1 of six with
    the search gone."""
    client, _, _ = web_client
    rows = [_addable_row(n, title=f"Show {n:03d}") for n in range(2 * SIZE + 5)]
    _manage_state(tmp_path / "manage.json", absent=rows)
    monkeypatch.setattr(web_module.manage_module, "add_to_sonarr",
                        lambda cfg, sonarr, row, config_path=None: {
                            "ok": True, "title": "Show 200", "tvdb_id": 500200,
                            "detail": "added", "wired": True, "wiring": "iview k200"})

    body = client.get("/manage?q=show&page=3").get_data(as_text=True)
    key = f"k{2 * SIZE}"
    assert _row_form(body, key)["page"] == "3"
    # ...and no row names a region, because the list they are in is not one
    assert "open" not in _row_form(body, key)

    resp = _press(client, body, key)

    assert "page=3" in resp.headers["Location"] and "q=show" in resp.headers["Location"]
    assert "open=" not in resp.headers["Location"]


@pytest.mark.parametrize("asked", ["everything", "", "tracked'", "<script>", "arrivals"])
def test_a_region_the_page_never_drew_cannot_be_opened_from_the_query_string(web_client,
                                                                            tmp_path,
                                                                            asked):
    """?open= reaches the template, so it is a whitelist of the ids the page
    actually has — the same instinct as the sort whitelist, and a mistyped one
    falls back rather than 400-ing for the same reason.

    "arrivals" is in here because it used to be one of the two. A bookmark or a
    tab from before the two lists were merged carries it, and what it has to do
    is nothing at all."""
    client, _, _ = web_client
    arrival = _addable_row(1, title="Bluey")
    _in_sonarr(1, 10)
    _manage_state(tmp_path / "manage.json", arrivals=[arrival], absent=[arrival],
                  candidates=[_sonarr_row(10, "Zulu")])

    resp = client.get(f"/manage?open={asked}")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert not _is_open(body)


# ── what a row's button has to carry back ───────────────────────────────────


def test_a_row_button_carries_everything_the_page_is_holding(web_client, tmp_path):
    """Both POSTs answer with a redirect, and the form is the only copy of
    where the reader was standing when they pressed.

    All four, not just the two the worklist's own controls set: the sort
    belongs to the other table, but a press anywhere on the page is one
    navigation for the whole of it, so a button that dropped it would re-order
    a list the reader never touched. desc on Series because asc is that
    column's natural direction and dir_arg leaves a natural direction out.
    """
    client, _, _ = web_client
    rows = [_addable_row(n) for n in range(2 * SIZE + 5)]
    _manage_state(tmp_path / "manage.json", absent=rows)

    body = client.get("/manage?q=show&page=3&sort=series&dir=desc").get_data(as_text=True)
    shown = _shown(body)[0]
    key = f"k{2 * SIZE}"

    assert shown == f"Show {2 * SIZE:03d}"
    assert _row_form(body, key)["page"] == "3"
    assert _row_form(body, key)["q"] == "show"
    assert _row_form(body, key)["sort"] == "series"
    assert _row_form(body, key)["dir"] == "desc"


def test_adding_from_a_later_page_comes_back_to_that_page(web_client, tmp_path,
                                                          monkeypatch):
    """574 rows over six pages and the worklist's primary action landed on
    page 1 of them, so every row after the first cost five presses of Next to
    reach again."""
    client, _, _ = web_client
    rows = [_addable_row(n) for n in range(2 * SIZE + 5)]
    _manage_state(tmp_path / "manage.json", absent=rows)
    monkeypatch.setattr(web_module.manage_module, "add_to_sonarr",
                        lambda cfg, sonarr, row, config_path=None: {
                            "ok": True, "title": "Show 200", "tvdb_id": 500200,
                            "detail": "added", "wired": True, "wiring": "iview"})

    body = client.get("/manage?q=show&page=3").get_data(as_text=True)
    resp = _press(client, body, f"k{2 * SIZE}")

    assert resp.status_code == 302
    assert "page=3" in resp.headers["Location"] and "q=show" in resp.headers["Location"]
    assert _position(client.get(resp.headers["Location"]).get_data(as_text=True)) == (3, 3)


def test_a_refused_press_leaves_the_reader_where_they_were(web_client, tmp_path,
                                                           monkeypatch):
    """The refusals hand back the same state the success does. A sentence
    saying why nothing happened, over page 1 of a list the reader was three
    pages into, has moved them for a press that changed nothing."""
    client, _, _ = web_client
    rows = [_addable_row(n) for n in range(2 * SIZE + 5)]
    _manage_state(tmp_path / "manage.json", absent=rows)
    monkeypatch.setattr(web_module.manage_module, "add_to_sonarr",
                        lambda cfg, sonarr, row, config_path=None: {
                            "ok": False, "detail": "Sonarr already has it"})

    body = client.get("/manage?q=show&page=3").get_data(as_text=True)
    resp = _press(client, body, f"k{2 * SIZE}")

    assert "problem=" in resp.headers["Location"]
    after = client.get(resp.headers["Location"]).get_data(as_text=True)
    error = re.search(r'<p class="error">.*?</p>', after, re.S)
    assert error and "Sonarr already has it" in error.group(0)
    assert _position(after) == (3, 3)


def test_a_press_from_the_first_page_still_redirects_to_the_canonical_url(web_client,
                                                                          tmp_path,
                                                                          monkeypatch):
    """Nothing the reader didn't set comes back on the URL, the same as every
    link on the page."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(1, title="Bluey")])
    monkeypatch.setattr(web_module.manage_module, "add_to_sonarr",
                        lambda cfg, sonarr, row, config_path=None: {
                            "ok": True, "title": "Bluey", "tvdb_id": 500001,
                            "detail": "added", "wired": True, "wiring": "iview"})

    resp = _press(client, client.get("/manage").get_data(as_text=True), "k1")

    for dropped in ("page=", "q=", "sort=", "dir=", "open="):
        assert dropped not in resp.headers["Location"]


# ── the filter that runs as you type ────────────────────────────────────────
#
# The filtering stays on the server, which is why there is a route here at all:
# the list is paged at a hundred rows, so most of a real catalogue is not in the
# document, and a filter over the rendered rows would only ever search the page
# being looked at. So the script fetches the list back (base.html) and what
# comes back is the fragment the page embeds, not JSON — one rendering path, so
# a row can't gain a link or lose a button depending on how it arrived.


def _fragment(client, query=""):
    resp = client.get(f"/manage/rows{query}")
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def test_the_fragment_is_the_same_rows_the_page_draws(web_client, tmp_path):
    client, _, _ = web_client
    rows = [_addable_row(n) for n in range(3)]
    _manage_state(tmp_path / "manage.json", absent=rows)

    page = client.get("/manage").get_data(as_text=True)
    fragment = _fragment(client)

    assert _shown(fragment) == _shown(page) == ["Show 000", "Show 001", "Show 002"]
    # ...and nothing else: no rail, no heading, no strip. It is swapped into the
    # middle of a page that already has all three.
    assert "<h1>" not in fragment and "<nav" not in fragment.split("<nav class=\"pages\"")[0]


def test_the_fragment_filters_over_the_whole_list_not_one_page(web_client, tmp_path):
    """The reason this is a request at all. A row that would be on page six is
    not in the document the script is filtering, so a filter in the browser
    could never reach it."""
    client, _, _ = web_client
    # named so it sorts past the hundred that fit: the list is ordered by
    # source then name before it is sliced, so which page a row lands on is its
    # name's business and not the order the scan wrote it in
    rows = [_addable_row(n) for n in range(SIZE + 40)]
    rows.append(_addable_row(9000, title="Zebra Treasure"))
    _manage_state(tmp_path / "manage.json", absent=rows)

    assert "Zebra Treasure" not in _fragment(client), "precondition: past page 1"

    fragment = _fragment(client, "?q=zebra")

    assert _shown(fragment) == ["Zebra Treasure"]
    assert _matches(fragment).startswith("1 ") and "zebra" in _matches(fragment)


def test_the_fragments_rows_carry_the_search_they_were_found_by(web_client, tmp_path):
    """Every row is a POST form, and the press has to come back to the list the
    reader is looking at — which after typing is a list the page it was served
    with knows nothing about."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(1, title="Bluey")])

    fragment = _fragment(client, "?q=blue")

    assert _row_form(fragment, "k1")["q"] == "blue"
    assert _row_form(fragment, "k1")["action"] == "/manage/add"


def test_the_fragments_pager_links_back_to_the_page(web_client, tmp_path):
    """The pager is ordinary navigation, and this route serves no page — a link
    to itself would answer with a fragment in a bare window."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable_row(n) for n in range(SIZE + 5)])

    fragment = _fragment(client, "?q=show")

    assert _position(fragment) == (1, 2)
    for href in _pager(fragment):
        assert href.startswith("/manage?") and "q=show" in href


def test_the_fragment_costs_nothing_the_page_needed(web_client, tmp_path, monkeypatch):
    """A request per few keystrokes, so this route is the cheap half of /manage
    and nothing else: no cutoff counts, no per-series episode reads, no pass
    over what Sonarr already has. One library fetch and the report off disk."""
    client, _, _ = web_client
    _in_sonarr(1, 10)
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(1, title="Bluey")],
                  candidates=[_sonarr_row(10, "Zulu")])

    def never(self, *a, **k):
        raise AssertionError("the filter asked Sonarr for counts")

    monkeypatch.setattr(_FakeSonarr, "progress", never)
    monkeypatch.setattr(_FakeSonarr, "progress_many", never)
    monkeypatch.setattr(_FakeSonarr, "cutoff_unmet_counts", never)

    assert _shown(_fragment(client)) == ["Bluey"]


def test_the_fragment_survives_sonarr_not_answering(web_client, tmp_path, monkeypatch):
    """A filter that 500ed because Sonarr was restarting would be a worse
    answer than a list with nothing taken off it — which is exactly what the
    page itself does with Sonarr down."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(1, title="Bluey")])

    def refused(self, *a, **k):
        raise ConnectionError("[Errno 111] Connection refused")

    monkeypatch.setattr(_FakeSonarr, "all_series", refused)

    assert _shown(_fragment(client, "?q=blue")) == ["Bluey"]


def test_the_fragment_marks_the_new_rows_too(web_client, tmp_path):
    """Same macro, same list, same order — so a row that arrived since the last
    scan keeps its pill and its place at the top after the filter has run."""
    client, _, _ = web_client
    arrival = _addable_row(700, title="Zebra Arrival")
    _manage_state(tmp_path / "manage.json", arrivals=[arrival],
                  absent=[arrival, _addable_row(1, title="Been There")])

    fragment = _fragment(client)

    assert _shown(fragment) == ["Zebra Arrival", "Been There"]
    assert "pill-new" in _show_cell(fragment, "Zebra Arrival")


def test_the_field_the_script_reads_is_on_the_page(web_client, tmp_path):
    """The script is opt-in per page: it finds the field, the list and the route
    on the document or does nothing at all, which is what keeps every other
    page free of it. All three in one assertion, because two of them without
    the third is a filter that silently stops working."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(1)])

    body = client.get("/manage").get_data(as_text=True)

    assert 'id="q"' in body and 'data-rows="/manage/rows"' in body
    assert '<form class="filter" method="get" id="filter">' in body
    assert '<div id="addable">' in body
    # ...and the button is still a plain submit, for a reader without it
    form = re.search(r'<form class="filter".*?</form>', body, re.S).group(0)
    assert re.search(r'<button class="small secondary">[^<]+</button>', form)


@pytest.mark.parametrize("sort, direction", [
    ("everything", "sideways"),           # not offered
    ("<script>", "desc'"),                # not offered, and shaped like an attack
    ("x" * 400, "y" * 400),               # long enough to matter on a hundred hrefs
])
def test_the_fragment_does_not_echo_a_sort_it_was_never_offered(web_client, tmp_path,
                                                                sort, direction):
    """Those two parameters go into every pager link the fragment draws, so a
    route that reflected whatever arrived would put an arbitrary string on a
    hundred hrefs. The page ignores a sort it doesn't offer anyway (_SORTS is a
    whitelist), so passing it on would also be a lie about where those links
    lead."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable_row(n) for n in range(SIZE + 5)])

    fragment = _fragment(client, f"?q=show&sort={sort}&dir={direction}")

    assert _position(fragment) == (1, 2)
    for href in _pager(fragment):
        assert "sort=" not in href and "dir=" not in href, href
    assert sort[:12] not in fragment


def test_the_fragment_carries_a_sort_the_page_does_offer(web_client, tmp_path):
    """...and the live filter sends them for a reason: every link and every
    button in what comes back carries the page's state onward, so a fragment
    fetched without them answered a press with a redirect that had silently
    dropped the sort the reader set on the table above."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable_row(n) for n in range(SIZE + 5)])

    fragment = _fragment(client, "?q=show&sort=series&dir=desc")

    assert _row_form(fragment, "k0")["sort"] == "series"
    assert _row_form(fragment, "k0")["dir"] == "desc"
    for href in _pager(fragment):
        assert "sort=series" in href and "dir=desc" in href


def test_clear_is_on_the_page_hidden_when_there_is_nothing_to_clear(web_client, tmp_path):
    """The filter script shows it as the list it draws is filtered (base.html)."""
    client, _, _ = web_client
    _manage_state(tmp_path / "manage.json", absent=[_addable_row(1)], candidates=_SORTABLE)
    _in_sonarr(1, 10, 20, 30)

    assert re.search(r'id="filter-clear" href="[^"]*" hidden>',
                     client.get("/manage").get_data(as_text=True))
