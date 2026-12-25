"""The names a stored-scan row is drawn with are text, or they are not there.

.manage.json is hand-editable, and web.name_differs() calls .translate() and
.casefold() on the row's `tvdb_title`: an int, a list, a mapping or a bool there
is an AttributeError, and that is a bare 500 on /manage, on the old /recon
address behind it and on the filter's /manage/rows. `real_title` is the same two
lines away (the page's sort, the search and the row's own name all casefold it),
so the seam is the row's text fields and not that one function.

The rule is the one the rest of the stored scan is read by (see rows_in): a field
that is not what a scan writes is not there. A name that is not text is no name,
and the row is drawn the way a row with none is: TVDB's cell falls back to the
name the catalogue gave it, and nothing is flagged as a different name. A name
that is text and absurdly long is cut, and a year that is no year is no year.

And one thing no field can be trusted with: JSON's "\\ud800" escape carries a
lone surrogate through json.loads, and the first UTF-8 encode of it (Flask's, as
it sends the page) raises. It is taken out of the whole file as it is read, so
that no page, button or log entry can be handed one.
"""
from __future__ import annotations

import json
import re

import pytest

from reefarr import manage
from reefarr import web as web_module

from test_manage_season import _season_chips
from test_web import (_addable, _alternate, _drawn, _in_sonarr, _manage_state, _shown,  # noqa: F401
                      _tvdb_cell, web_client)

MISSING = object()

# everything a hand edit can leave where a name goes, that is not text
NOT_TEXT = {
    "an int": 5,
    "zero": 0,
    "a float": 1.5,
    "an infinity": float("inf"),
    "a negative infinity": float("-inf"),
    "a nan": float("nan"),
    "true": True,
    "false": False,
    "none": None,
    "an empty list": [],
    "a list": ["Bluey"],
    "an empty mapping": {},
    "a mapping": {"title": "Bluey"},
    "an int of four thousand digits": 10 ** 4000,
}

# text, and odd, and none of the scan's business: kept as they are
ODD_TEXT = {
    "a right-to-left override": "Blu‮ey",
    "a NUL": "Blu\x00ey",
    "markup": "<b>Bluey</b>",
    "accents": "Bluey" + "́" * 40,
}


# ── name_differs ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("bad", NOT_TEXT.values(), ids=NOT_TEXT.keys())
def test_a_tvdb_title_that_is_not_text_is_no_title(bad):
    assert web_module.name_differs("Bluey", bad) is False


@pytest.mark.parametrize("bad", NOT_TEXT.values(), ids=NOT_TEXT.keys())
def test_a_shown_name_that_is_not_text_is_no_name(bad):
    """`shown` is `looked_up or the title` on the page, and the first is off the
    same file."""
    assert web_module.name_differs(bad, "Bluey") is False


def test_name_differs_still_tells_a_different_name_from_a_different_case():
    assert web_module.name_differs("Play On", "Play On!") is True
    assert web_module.name_differs("The Adventures Of Paddington",
                                   "The Adventures of Paddington") is False


@pytest.mark.parametrize("odd", ODD_TEXT.values(), ids=ODD_TEXT.keys())
def test_name_differs_takes_odd_text_in_its_stride(odd):
    assert web_module.name_differs(odd, odd) is False
    assert web_module.name_differs(odd, "Bluey") is True


def test_name_differs_takes_a_very_long_name():
    assert web_module.name_differs("x" * 100_000, "x" * 100_000) is False


# ── rows_in ─────────────────────────────────────────────────────────────────

TEXT_FIELDS = ["title", "real_title", "tvdb_title", "looked_up", "network", "for_title"]


def stored(**kw):
    return {"platform": "iview", "key": "bluey", "title": "Bluey", "real_title": "Bluey",
            "tvdb_title": "Bluey", "network": "ABC", "year": 2018,
            "url": "https://iview.abc.net.au/show/bluey", "tvdb_id": 331757, **kw}


def only(row):
    (kept,) = manage.rows_in({"absent": [row]}, "absent")
    return kept


@pytest.mark.parametrize("field", TEXT_FIELDS)
@pytest.mark.parametrize("bad", NOT_TEXT.values(), ids=NOT_TEXT.keys())
def test_a_text_field_that_is_not_text_is_not_there(field, bad):
    kept = only(stored(**{field: bad}))

    assert field not in kept
    assert kept["key"] == "bluey"


@pytest.mark.parametrize("field", TEXT_FIELDS)
def test_a_text_field_that_is_absent_stays_absent(field):
    row = stored()
    row.pop(field, None)

    assert field not in only(row)


@pytest.mark.parametrize("field", TEXT_FIELDS)
@pytest.mark.parametrize("odd", ODD_TEXT.values(), ids=ODD_TEXT.keys())
def test_odd_text_is_the_scans_business_and_stays(field, odd):
    assert only(stored(**{field: odd}))[field] == odd


@pytest.mark.parametrize("field", TEXT_FIELDS)
def test_a_name_of_the_longest_length_is_kept_and_one_past_it_is_cut(field):
    at = "x" * manage.MAX_TITLE

    assert only(stored(**{field: at}))[field] == at
    assert only(stored(**{field: at + "y"}))[field] == at
    assert len(only(stored(**{field: "x" * 30_000}))[field]) == manage.MAX_TITLE


@pytest.mark.parametrize("bad", NOT_TEXT.values(), ids=NOT_TEXT.keys())
def test_a_url_that_is_not_text_is_not_there(bad):
    assert "url" not in only(stored(url=bad))


def test_a_url_too_long_to_be_one_is_not_there_and_is_not_a_cut_address():
    """A name cut short is still a name. An address cut short is another one."""
    at = "https://" + "u" * (manage.MAX_URL - len("https://"))

    assert only(stored(url=at))["url"] == at
    assert "url" not in only(stored(url=at + "u"))


def test_an_address_of_ten_thousand_characters_is_not_there():
    # absolute, so a raised MAX_URL cannot move this with it
    assert "url" not in only(stored(url="https://" + "u" * 10_000))


@pytest.mark.parametrize("url", ["http://iview.abc.net.au/show/bluey",
                                 "https://iview.abc.net.au/show/bluey?a=1#b",
                                 "HTTPS://IVIEW.ABC.NET.AU/", "Http://x"])
def test_a_url_that_is_http_or_https_is_kept(url):
    assert only(stored(url=url))["url"] == url


@pytest.mark.parametrize("url", ["javascript:alert(document.domain)", "JavaScript:alert(1)",
                                 " javascript:alert(1)", "\tjavascript:alert(1)",
                                 "java\nscript:alert(1)",
                                 "data:text/html,<script>alert(1)</script>",
                                 "vbscript:msgbox(1)", "file:///etc/passwd", "ftp://x/y",
                                 "//evil.example/x", "/show/bluey", "show/bluey",
                                 "iview.abc.net.au", "", "http:", "http:/x",
                                 "https:javascript:alert(1)", "xhttp://x", "://x",
                                 # an address that starts with anything before its scheme is
                                 # not read as the one after it, though a browser would
                                 " https://iview.abc.net.au/", "\thttps://iview.abc.net.au/",
                                 "\nhttps://iview.abc.net.au/", "\ufeffhttps://iview.abc.net.au/"])
def test_a_url_that_is_not_an_http_address_is_not_there(url):
    """The house's rule for a hand-edited address on this page (sonarr.web_url, in
    config.py): an allow-list, because autoescape does not stop a scheme."""
    assert "url" not in only(stored(url=url))


@pytest.mark.parametrize("year", [2018, 1, 9999])
def test_a_year_is_kept(year):
    assert only(stored(year=year))["year"] == year


@pytest.mark.parametrize("year", [True, False, 0, -1, 10000, 10 ** 4000, 2018.5, None,
                                  [2018], {"y": 1}, float("nan"), float("inf"),
                                  "", " 2018", "2018 ", "+2018", "-2018", "2_018", "20180", "0",
                                  "0000", "2018.0", "٢٠١٨", "x" * 10_000, "00007",
                                  # int() of this many digits is a ValueError
                                  "9" * 5000, "0" * 5000])
def test_a_year_that_is_no_year_is_not_there(year):
    assert "year" not in only(stored(year=year))


@pytest.mark.parametrize("year, is_read_as", [("2018", 2018), ("1", 1), ("9999", 9999),
                                              ("0007", 7)])
def test_a_year_quoted_as_text_is_the_number_it_spells(year, is_read_as):
    """The page sorts and draws one that way (_number), and a hand edit that
    quotes a year is the likeliest there is."""
    assert only(stored(year=year))["year"] == is_read_as


@pytest.mark.parametrize("season", [1, 2, 1_000_000, "2", " 2 ", "0007", 2.0, 2.5, 0, -1, True, "two", "s" * 7])
def test_a_season_short_enough_to_draw_is_kept_as_it_is(season):
    # readable or not: an unreadable one is still what keeps a row from an offer
    assert only(stored(season=season))["season"] is season


@pytest.mark.parametrize("season", [" " * 30 + "1", "1" + " " * 30, "\t1\n" + " " * 30, "+" + "0" * 30 + "1"],
                         ids=["padded before", "padded after", "whitespace kinds", "sign and zeros"])
def test_a_long_season_that_spells_a_number_is_the_number(season):
    assert only(stored(season=season))["season"] == 1


@pytest.mark.parametrize("season", ["s" * 30, "s" * (manage.MAX_SEASON_TEXT + 1), " " * 30 + "x", ["1"] * 30, {"1" * 30: 1}, 10 ** 4000,
                                    -(10 ** 4000), 1_000_001, " " * 30 + "1" + "0" * 30],
                         ids=["text", "one past the text limit", "padded text", "list", "mapping", "huge int", "huge negative int",
                              "one past the most", "a number past the most, as text"])
def test_a_season_that_is_a_wall_and_no_season_is_not_one_still(season):
    kept = only(stored(season=season))["season"]

    assert kept == manage.NO_SEASON
    assert manage._season_of(kept) is None


def test_a_row_with_no_season_has_none_added():
    assert "season" not in only(stored())


def test_a_row_with_nothing_wrong_comes_back_as_it_was():
    row = stored()

    assert only(row) == row


def test_the_neighbours_of_a_row_with_a_bad_field_are_untouched():
    good = stored(key="good")
    rows = manage.rows_in({"absent": [stored(tvdb_title=5), good]}, "absent")

    assert rows[1] == good
    assert "tvdb_title" not in rows[0]


def test_the_stored_scan_itself_is_not_edited_in_place():
    report = {"absent": [stored(tvdb_title=5)]}

    manage.rows_in(report, "absent")

    assert report["absent"][0]["tvdb_title"] == 5


def test_real_title_of_a_row_with_no_title_is_not_a_keyerror():
    """add_to_sonarr reads the row's own real_title and falls back to this, and
    a title that is not text is no title."""
    row = manage.rows_in({"absent": [stored(title=5, real_title=None)]}, "absent")[0]

    assert manage.real_title({**row, "title_exact": True}) is None


# ── read_state ──────────────────────────────────────────────────────────────

FFFD = "\N{REPLACEMENT CHARACTER}"


def write(path, text):
    path.write_text(text, encoding="utf-8")
    return path


def test_a_lone_surrogate_in_a_value_is_replaced(tmp_path):
    path = write(tmp_path / "s.json", '{"absent": [{"title": "a\\ud800b"}]}')

    assert manage.read_state(path)["absent"][0]["title"] == f"a{FFFD}b"


def test_a_lone_low_surrogate_is_replaced_too(tmp_path):
    path = write(tmp_path / "s.json", '{"title": "a\\udfffb"}')

    assert manage.read_state(path)["title"] == f"a{FFFD}b"


@pytest.mark.parametrize("escape", ["\\uD800", "\\uDC00", "\\uDbFf", "\\ud800", "\\udbff", "\\udc00",
                                    "\\udfff"])
def test_a_lone_surrogate_is_replaced_whatever_the_case_or_half_of_its_escape(tmp_path, escape):
    path = write(tmp_path / "s.json", '{"title": "a' + escape + 'b"}')

    assert manage.read_state(path)["title"] == f"a{FFFD}b"


def test_a_lone_surrogate_in_a_key_is_replaced(tmp_path):
    path = write(tmp_path / "s.json", '{"counts": {"a\\ud800": 1}, "resolved": {"iview:a\\ud800": {}}}')

    state = manage.read_state(path)

    assert list(state["counts"]) == [f"a{FFFD}"]
    assert list(state["resolved"]) == [f"iview:a{FFFD}"]


def test_a_lone_surrogate_deep_in_a_row_is_replaced(tmp_path):
    path = write(tmp_path / "s.json", '{"absent": [{"why": ["x", {"y": ["\\ud800"]}]}]}')

    assert manage.read_state(path)["absent"][0]["why"] == ["x", {"y": [FFFD]}]


def test_a_valid_pair_is_a_character_and_is_left_alone(tmp_path):
    path = write(tmp_path / "s.json", '{"title": "a\\ud83d\\ude00b"}')

    assert manage.read_state(path)["title"] == "a\U0001F600b"


def test_a_pair_and_a_lone_half_side_by_side(tmp_path):
    path = write(tmp_path / "s.json", '{"title": "\\ud83d\\ude00\\ud83d"}')

    assert manage.read_state(path)["title"] == "\U0001F600" + FFFD


def test_a_scan_with_nothing_in_it_to_replace_is_read_as_it_was(tmp_path):
    report = {"absent": [stored()], "counts": {"iview": 3}, "n": 1.5, "x": None, "y": True}
    path = write(tmp_path / "s.json", json.dumps(report))

    assert manage.read_state(path) == report


def test_what_is_read_can_be_encoded(tmp_path):
    path = write(tmp_path / "s.json", '{"a": ["\\ud800", {"\\udc00": "\\udbff"}]}')

    json.dumps(manage.read_state(path)).encode("utf-8")
    repr(manage.read_state(path)).encode("utf-8")


def test_read_state_still_answers_nothing_for_what_cannot_be_read(tmp_path):
    assert manage.read_state(tmp_path / "missing.json") == {}
    assert manage.read_state(write(tmp_path / "s.json", '["\\ud800"]')) == {}
    assert manage.read_state(write(tmp_path / "t.json", '{"a": "\\ud800"')) == {}


# ── the pages ───────────────────────────────────────────────────────────────

PAGES = ["/manage", "/manage?q=bl", "/manage?sort=tvdb", "/manage?sort=series",
         "/manage?sort=tvdb&dir=desc", "/manage?sort=cutoff", "/manage?sort=missing",
         "/manage?sort=cutoff&dir=asc", "/manage/rows", "/manage/rows?q=bl", "/discover"]

# how big the fixtures' page is with nothing wrong in it, and how much a bad field
# may add to it: a name is cut at MAX_TITLE and a page has a few of them per row
BIGGEST = 100_000


def three_kinds(tmp_path, fields, value):
    """A stored scan with a row of each kind the page draws, every one of
    `fields` (a name, or several) set to `value` on the first of each and a
    good one beside it.

    Every field at once, so a value costs one set of page visits and not ten:
    the row-level tests above pin each field on its own, and a 500 is a 500
    whichever field it came out of.

    absent (the add-from-sources table), a candidate for a series config.yml
    already fetches (the second-source table) and a candidate for one it does
    not (the Sonarr table). Returns the Sonarr library the fixture needs.
    """
    def bad(row):
        return row if value is MISSING else {**row, **dict.fromkeys(fields, value)}

    _in_sonarr(1, 331757, 777)
    absent = [bad(_addable("x", "Broken")), _addable("bluey", "Bluey")]
    candidates = [
        bad(_alternate(key="y", title="Brokenalt", tvdb_id=1)),
        _alternate(key="z", title="Bluealt", tvdb_id=1),
        bad(_alternate(key="w", title="Brokensole", platform="iview", tvdb_id=777)),
    ]
    _manage_state(tmp_path / "manage.json", absent=absent, candidates=candidates)


def visit(client, pages=PAGES):
    for page in pages:
        resp = client.get(page)
        assert resp.status_code == 200, f"{page} answered {resp.status_code}"
        assert len(resp.get_data()) < BIGGEST, f"{page} is {len(resp.get_data())} bytes"


# not `looked_up`: with manage.read_seasons off, which is how the fixture serves it,
# a row that has one is withdrawn (manage.believed) and loses its TVDB title and
# network before it is drawn, so setting it here would hide the fields that are
# drawn. The page never draws it, only compares by it: it has its own test below.
# Nor `season`: one the row cannot be offered with takes the row off the page.
PAGE_FIELDS = ("tvdb_title", "real_title", "title", "network", "for_title", "year",
               "url", "missing", "cutoff_unmet")


@pytest.mark.parametrize("bad", NOT_TEXT.values(), ids=NOT_TEXT.keys())
def test_no_page_is_a_500_over_a_field_that_is_not_text(web_client, tmp_path, bad):
    client, _, _ = web_client
    three_kinds(tmp_path, PAGE_FIELDS, bad)

    visit(client)


@pytest.mark.parametrize("value", [MISSING, "", "x" * 30_000,
                                   "a\ud800b", "a\udfffb", "a‮b", "a\x00b", "<b>&\"'",
                                   "😀", "́" * 1000],
                         ids=["missing", "empty", "long", "high surrogate",
                              "low surrogate", "RTL", "NUL", "markup", "emoji", "accents"])
def test_no_page_is_a_500_over_text_that_is_odd_or_long(web_client, tmp_path, value):
    client, _, _ = web_client
    three_kinds(tmp_path, PAGE_FIELDS, value)
    if isinstance(value, str) and any("\ud800" <= c <= "\udfff" for c in value):
        # what the file holds is the escape, which is what a hand edit writes
        # (json.dumps of a str with a lone surrogate does exactly that)
        assert "\\ud" in (tmp_path / "manage.json").read_text(encoding="utf-8").lower()

    visit(client)


def test_the_long_names_are_on_the_page_and_are_cut_there(web_client, tmp_path):
    # the size limit above only bites for fields that reach the page, and a row
    # that vanished would pass it: so the cut name is looked for
    client, _, _ = web_client
    three_kinds(tmp_path, PAGE_FIELDS, "x" * 30_000)

    for page in ("/manage", "/discover"):
        body = client.get(page).get_data(as_text=True)

        assert "x" * manage.MAX_TITLE in body, page
        assert "x" * (manage.MAX_TITLE + 1) not in body, page


@pytest.mark.parametrize("value", [MISSING, 5, ["Bluey"], {"a": 1}, True, "a\ud800b"],
                         ids=["missing", "an int", "a list", "a mapping", "true", "surrogate"])
def test_no_page_is_a_500_over_a_looked_up_that_is_read(web_client, tmp_path, value):
    # with reading on the row is not withdrawn, and looked_up is the name a
    # TVDB title is compared against on every table
    client, _, _ = web_client
    web_module.Config.load("config.yml").manage.read_seasons = True
    three_kinds(tmp_path, ["looked_up"], value)

    visit(client)


@pytest.mark.parametrize("season", [" " * 30_000 + "1", "1" + " " * 30_000, "s" * 30_000, ["1"] * 30_000,
                                    {"1" * 30_000: 1}, 10 ** 4000, -10 ** 4000],
                         ids=["padded before", "padded after", "text", "list", "mapping", "huge int",
                              "huge negative int"])
def test_no_page_is_a_wall_over_a_season_that_is_one(web_client, tmp_path, season):
    # the page draws a season in the Show cell, on the button and in a hidden input
    client, _, _ = web_client
    three_kinds(tmp_path, ["season"], season)

    visit(client)


def test_a_padded_season_is_still_a_season_on_the_page(web_client, tmp_path):
    # the padded season is the number it spells: cut or refused it would take the
    # season off a row the page offers it with
    client, _, _ = web_client
    three_kinds(tmp_path, ["season"], " " * 30_000 + "2")

    body = client.get("/manage").get_data(as_text=True)

    assert "2" in _season_chips(body)
    assert 'name="season" value="2"' in body


def test_a_tvdb_title_that_is_not_text_is_drawn_as_a_row_with_none(web_client, tmp_path):
    """The Show cell's name, and not flagged: a missing TVDB name is not a
    different one."""
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable("x", "Bluey", tvdb_title=["Bluey Minisodes"]),
                          _addable("y", "Hard Quiz", tvdb_title=None)])

    body = _drawn(client)

    assert _shown(body) == ["Bluey", "Hard Quiz"]
    cell = _tvdb_cell(body, "Bluey")
    assert 'class="renamed"' not in cell
    assert "Minisodes" not in body
    assert 'class="renamed"' not in _tvdb_cell(body, "Hard Quiz")


def test_a_row_that_really_is_renamed_is_still_flagged_beside_one_that_is_mangled(web_client,
                                                                                    tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable("x", "Bluey", tvdb_title=5),
                          _addable("y", "Play On", tvdb_title="Play On!")])

    body = _drawn(client)

    assert 'class="renamed"' in _tvdb_cell(body, "Play On!")
    assert 'class="renamed"' not in _tvdb_cell(body, "Bluey")


def test_the_search_finds_a_row_whose_other_name_is_mangled(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable("x", "Bluey", tvdb_title={"a": 1}), _addable("y", "Hard Quiz")])

    body = client.get("/manage/rows?q=bluey").get_data(as_text=True)

    assert "Bluey" in body and "Hard Quiz" not in body


def test_a_mangled_row_sorts_and_the_good_rows_around_it_keep_their_order(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1, 771, 772, 773)
    _manage_state(tmp_path / "manage.json", candidates=[
        _alternate(key="a", title="Alpha", platform="iview", tvdb_id=771),
        _alternate(key="b", title="Beta", platform="iview", tvdb_id=772) | {"tvdb_title": 5},
        _alternate(key="c", title="Gamma", platform="iview", tvdb_id=773)])

    body = client.get("/manage?sort=tvdb").get_data(as_text=True)

    assert body.index("Alpha") < body.index("Gamma")
    assert "Beta" in body


def test_a_long_name_is_cut_on_the_page(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable("x", "Bluey", tvdb_title="T" * 100_000)])

    body = _drawn(client)

    assert "T" * manage.MAX_TITLE in body
    assert "T" * (manage.MAX_TITLE + 1) not in body


def test_markup_in_a_name_is_escaped(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json",
                  absent=[_addable("x", "Bluey", tvdb_title="<script>alert(1)</script>")])

    body = _drawn(client)

    assert "<script>alert(1)" not in body
    assert "&lt;script&gt;" in body


def test_a_javascript_url_never_reaches_an_href(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1, 777)
    _manage_state(
        tmp_path / "manage.json",
        absent=[_addable("x", "Broken", url="javascript:alert(document.domain)"),
                _addable("bluey", "Bluey")],
        candidates=[_alternate(key="y", title="Brokenalt", tvdb_id=1, url="data:text/html,x"),
                    _alternate(key="w", title="Brokensole", platform="iview", tvdb_id=777,
                               url="//evil.example/")])

    for page in ("/manage", "/manage/rows"):
        body = client.get(page).get_data(as_text=True)

        assert "javascript:" not in body and "data:text" not in body
        assert "evil.example" not in body
        assert "Broken" in body
        assert 'href="https://iview.abc.net.au/show/bluey"' in body
        if page == "/manage":   # the fragment behind the filter is the first table alone
            assert "Brokenalt" in body and "Brokensole" in body


def _tracked(body):
    """The Sonarr table's region (details#tracked), as drawn."""
    return re.search(r'<details class="region" id="tracked".*?</details>', body, re.S).group()


def test_a_row_with_no_name_and_no_address_is_still_a_row_you_can_tell_apart(web_client,
                                                                             tmp_path):
    """A title, real_title and url that are not usable leave nothing to draw the
    Show cell with. Drawn as those values ('5', '10'), or as an empty link (which
    opens a copy of this page in a new tab) beside a live Add button, it would say
    nothing about which row it is. It is the row's key, as text, in all three
    tables that carry a button."""
    client, _, _ = web_client
    _in_sonarr(1, 777)
    nameless = {"title": 5, "real_title": ["a"], "tvdb_title": None, "url": 10}
    _manage_state(
        tmp_path / "manage.json",
        absent=[{**_addable("anon-absent", "x"), **nameless}],
        candidates=[{**_alternate(key="anon-alt", title="x", tvdb_id=1), **nameless},
                    {**_alternate(key="anon-sole", title="x", platform="iview", tvdb_id=777),
                     **nameless}])

    body = _drawn(client)

    assert 'href=""' not in body
    shown = _shown(body)
    assert sorted(shown) == ["anon-absent", "anon-alt"]
    tracked = _tracked(body)
    assert not any("<a" in cell for cell in re.findall(
        r'<td class="title-cell"[^>]*>(.*?)</td>', body.replace(tracked, ""), re.S))
    # the Sonarr table has no Show column, so its Source cell (a row's first) is
    # text where the address would have been a link
    sources = re.findall(r'<tr>\s*<td[^>]*>(.*?)</td>', tracked, re.S)
    assert len(sources) == 1 and "<a" not in sources[0]
    # and the TVDB cell of every table has the key to say, not an empty link
    for key in ("anon-absent", "anon-alt", "anon-sole"):
        assert key in _tvdb_cell(body, key)


def test_a_long_address_is_not_drawn_as_a_link_or_at_all(web_client, tmp_path):
    # a real https:// address, so it is the length that takes it off and not the
    # scheme: every table draws it as an href in the Show or Source cell
    client, _, _ = web_client
    _in_sonarr(1, 777)
    long = "https://" + "u" * 30_000
    _manage_state(tmp_path / "manage.json",
                  absent=[{**_addable("bluey", "Bluey"), "url": long}],
                  candidates=[{**_alternate(key="w", title="Brokensole", platform="iview", tvdb_id=777),
                               "url": long}])

    for page in ("/manage", "/discover"):
        body = client.get(page).get_data(as_text=True)

        assert "u" * 1000 not in body, page
        # the row is drawn, as text: it is the address that is gone
        assert page != "/manage" or "Bluey" in body


def test_a_row_with_an_address_is_still_a_link(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", absent=[_addable("bluey", "Bluey")])

    cells = re.findall(r'<td class="title-cell"[^>]*>(.*?)</td>',
                       _drawn(client).split('id="addable">', 1)[1], re.S)

    assert 'href="https://iview.abc.net.au/show/bluey"' in cells[0]


# ── a count that is no count, and a sort over it ────────────────────────────


@pytest.mark.parametrize("field", ["missing", "cutoff_unmet"])
@pytest.mark.parametrize("count", [0, 3, 1_000_000])
def test_a_count_is_kept(field, count):
    assert only(stored(**{field: count}))[field] == count


def test_the_ceiling_on_a_rows_count_is_not_the_one_on_a_platforms():
    """Two ceilings, two names: a platform's count of shows goes to nine
    million and a bit, a row's own counts and season to a million."""
    assert manage.counts_in({"counts": {"iview": 9_999_999}}) == {"iview": 9_999_999}
    assert manage.counts_in({"counts": {"iview": 10_000_000}}) == {}
    assert only(stored(missing=1_000_000))["missing"] == 1_000_000
    assert "missing" not in only(stored(missing=1_000_001))


@pytest.mark.parametrize("field", ["missing", "cutoff_unmet"])
@pytest.mark.parametrize("count, is_read_as", [("7", 7), ("0007", 7), ("0", 0)])
def test_a_count_quoted_as_text_is_the_number_it_spells(field, count, is_read_as):
    assert only(stored(**{field: count}))[field] == is_read_as


@pytest.mark.parametrize("field", ["missing", "cutoff_unmet"])
@pytest.mark.parametrize("count", [True, False, -1, 1_000_001, 10 ** 4000, 2.5, 3.0, None, [1],
                                   {"n": 1}, float("nan"), float("inf"), float("-inf"),
                                   "", " 7", "+7", "-7", "7.0", "\u0667", "9" * 5000, "x",
                                   "00000001"])
def test_a_count_that_is_no_count_is_not_there(field, count):
    assert field not in only(stored(**{field: count}))


@pytest.mark.parametrize("sort", ["cutoff", "missing"])
@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan"), 10 ** 4000, "x", [1]],
                         ids=["inf", "-inf", "nan", "huge", "text", "list"])
def test_a_sort_over_a_count_that_cannot_be_a_number_is_not_a_500(web_client, tmp_path, sort, bad):
    """?sort=cutoff on a Sonarr-table row whose stored cutoff_unmet is Infinity (a
    bare token json.loads accepts) is int(inf): an OverflowError, and a 500. The
    file's value stays on a row when the page has nothing of its own to put there,
    so it is what the sort read."""
    client, _, _ = web_client
    _in_sonarr(1, 777, 778)
    _manage_state(tmp_path / "manage.json", candidates=[
        _alternate(key="a", title="Alpha", platform="iview", tvdb_id=777),
        _alternate(key="b", title="Beta", platform="iview", tvdb_id=778, cutoff_unmet=bad,
                   missing=bad)])

    for direction in ("asc", "desc"):
        resp = client.get(f"/manage?sort={sort}&dir={direction}")

        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        assert "Alpha" in body and "Beta" in body


@pytest.mark.parametrize("bad", [float("inf"), float("-inf"), float("nan"), None, "x", [1], {}])
def test_number_is_zero_for_anything_that_cannot_be_one(bad):
    """The sort's own guard, and not only the seam in front of it: int() of an
    infinity is an OverflowError, which is neither of the two errors it caught."""
    assert web_module._number(bad) == 0


# ── a lone surrogate, on the pages and in front of the buttons ──────────────


def test_a_lone_surrogate_in_a_key_is_a_row_the_button_can_still_find(web_client, tmp_path):
    """The key is a hidden field in the row's form, and the form posts back what
    the page drew. The half that is escaped in the file is drawn as U+FFFD, so
    that is what comes back, and it is the key the row has."""
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", absent=[_addable("a\ud800b", "Bluey")])

    body = _drawn(client)

    assert f'name="key" value="a{FFFD}b"' in body


def test_a_lone_surrogate_in_the_sourced_log_is_not_a_500(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", sourced=[
        {"title": "Bl\ud800uey", "detail": "iview \udc00", "tracked": True,
         "at": "2026-01-01T00:00:00+00:00"}])

    body = _drawn(client)

    assert f"Bl{FFFD}uey" in body


def test_a_lone_surrogate_in_a_platform_name_is_not_a_500(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    _manage_state(tmp_path / "manage.json", absent=[_addable("x", "Bluey", platform="iv\ud800")],
                  counts={"iv\ud800": 3})

    visit(client)


# ── a surrogate escape beside a value nested past the recursion limit ───────


def deepest_that_reads(tmp_path, nest):
    """The deepest nesting read_state (json.loads under it) will still parse from
    here, as the text of a value. It is not a constant: what json.loads allows is
    the interpreter's, and it is a frame or two less from inside read_state than
    from inside a test. A value json.loads refuses is cut (the file is still read),
    so `x` being there says nothing: it has come through whole only when it is as
    deep as it was written."""
    for depth in (1800, 1500, 1200, 1000, 900, 800):
        deep = ("[" * depth + "]" * depth if nest == "list"
                else '{"a":' * depth + "1" + "}" * depth)
        path = write(tmp_path / "probe.json", '{"last_scan": "x", "x": %s}' % deep)
        if levels_of(manage.read_state(path).get("x")) == depth:
            return deep
    pytest.skip("this interpreter does not parse a deep value at all")


def levels_of(value):
    """How many arrays or objects deep `value` goes, following the first of each."""
    count = 0
    while isinstance(value, (list, dict)):
        value = next(iter(value.values()), None) if isinstance(value, dict) else \
            (value[0] if value else None)
        count += 1
    return count


@pytest.mark.parametrize("nest", ["list", "dict"])
def test_a_deeply_nested_value_beside_a_lone_surrogate_does_not_lose_the_file(tmp_path, nest):
    """json.loads takes a value nested deeper than a Python function can recurse
    into, so a walk that recursed once per level would raise RecursionError,
    which read_state's blanket except reads as a file it cannot read: {}. The
    next scan then writes over `known`, `added` and `resolved`."""
    deep = deepest_that_reads(tmp_path, nest)
    text = ('{"last_scan": "2026-01-01", "added": [{"key": "x"}], "x": %s, "y": "a\\ud800b"}'
            % deep)
    path = write(tmp_path / "s.json", text)

    state = manage.read_state(path)

    assert state["last_scan"] == "2026-01-01"
    assert state["added"] == [{"key": "x"}]
    assert state["y"] == f"a{FFFD}b"


@pytest.mark.parametrize("nest", [list, dict])
def test_the_walk_takes_a_value_nested_far_past_the_recursion_limit(nest):
    """Built here, not parsed (json.loads has a limit of its own), so that the
    depth is one no recursive walk gets through whatever the interpreter."""
    depth = 20_000
    node = ["\ud800"] if nest is list else {"\ud800": "\ud800"}
    for _ in range(depth):
        node = [node] if nest is list else {"a": node}

    out = manage._no_lone_surrogates({"x": node})

    out = out["x"]
    for _ in range(depth):
        out = out[0] if nest is list else out["a"]
    assert out == ([FFFD] if nest is list else {FFFD: FFFD})


# ── what the page draws that is not a name, and could still be a wall ───────

FAR_TOO_LONG = "k" * 150_000   # over BIGGEST by itself: the cap is 200, so a megabyte proves nothing more


@pytest.mark.parametrize("field", ["key", "platform"])
def test_a_key_or_platform_of_a_sane_length_is_kept_and_one_past_it_is_no_row(field):
    at = "k" * manage.MAX_KEY

    assert only(stored(**{field: at}))[field] == at
    assert manage.rows_in({"absent": [stored(**{field: at + "k"})]}, "absent") == []


@pytest.mark.parametrize("field", ["key", "platform"])
def test_a_key_or_platform_far_past_the_cap_is_no_row_and_its_neighbours_stay(field):
    rows = manage.rows_in({"absent": [stored(**{field: FAR_TOO_LONG}), stored(key="good")]},
                          "absent")

    assert [r["key"] for r in rows] == ["good"]


def test_a_tvdb_id_that_is_text_is_kept_when_short_and_is_no_row_when_a_wall():
    assert only(stored(tvdb_id="331757"))["tvdb_id"] == "331757"
    at = "9" * manage.MAX_KEY
    assert only(stored(tvdb_id=at))["tvdb_id"] == at
    assert manage.rows_in({"absent": [stored(tvdb_id=at + "9")]}, "absent") == []
    assert manage.rows_in({"absent": [stored(tvdb_id=FAR_TOO_LONG)]}, "absent") == []


def test_a_tvdb_id_that_is_an_int_is_not_measured():
    assert only(stored(tvdb_id=10 ** 4000))["tvdb_id"] == 10 ** 4000


@pytest.mark.parametrize("field", ["title", "detail", "at"])
def test_a_sourced_entry_text_is_cut_like_a_name(field):
    entry = {"title": "Bluey", "detail": "iview", "at": "2026-01-01T00:00:00+00:00",
             "tracked": False, field: "x" * 30_000}

    (kept,) = manage.sourced_log({"sourced": [entry]})

    assert kept[field] == "x" * manage.MAX_TITLE
    assert kept["tracked"] is False
    assert len(entry[field]) == 30_000   # a copy, not an edit


@pytest.mark.parametrize("field", ["title", "detail", "at"])
@pytest.mark.parametrize("bad", NOT_TEXT.values(), ids=NOT_TEXT.keys())
def test_a_sourced_entry_text_that_is_not_text_is_not_there(field, bad):
    (kept,) = manage.sourced_log({"sourced": [{"title": "Bluey", "detail": "iview", "at": "x",
                                               "tracked": True, field: bad}]})

    assert field not in kept and kept["tracked"] is True


def test_a_sourced_entry_with_nothing_wrong_is_kept_whole():
    entry = {"title": "Bluey", "detail": "iview", "at": "2026-01-01T00:00:00+00:00",
             "tracked": True, "platform": "iview", "key": "bluey", "extra": [1, {"a": 2}]}

    assert manage.sourced_log({"sourced": [entry]}) == [entry]


@pytest.mark.parametrize("field", ["key", "platform", "tvdb_id"])
def test_no_page_is_a_wall_over_a_key_platform_or_id_that_is_one(web_client, tmp_path, field):
    client, _, _ = web_client
    three_kinds(tmp_path, [field], FAR_TOO_LONG)

    visit(client)


def test_no_page_is_a_wall_over_a_sourced_log_of_walls(web_client, tmp_path):
    client, _, _ = web_client
    _in_sonarr(1)
    wall = "w" * 30_000
    _manage_state(tmp_path / "manage.json", sourced=[
        {"title": wall, "detail": wall, "tracked": True, "at": wall} for _ in range(5)])

    visit(client, ["/manage", "/discover"])
