"""A stored-scan row that cannot be addressed is no row.

.manage.json is hand-editable, and manage.rows_in already says that a row which
is not a mapping is no row. A mapping with no `key` would be kept, and every
reader after it indexes row["key"]: a row in `absent` with a tvdb_id goes
through addable() (it has the id) into outranked(), and one in `candidates`
through sourceable() into the same, and both raise KeyError. That is a bare
500 on /manage and on /discover, until the next weekly scan writes the groups
again. A `key` that is a list or a mapping is worse in the same place: it is
unhashable, so outranked()'s dict of members raises TypeError instead.

The rule lives in rows_in so that every reader is covered at once, rather than
being patched in outranked() and sourceable() separately and forgotten in the
next reader. What counts as no key is what would crash or be unusable: missing,
None, a string with nothing in it, a string a button could never match (padded
with whitespace: the routes strip the form's key and platform and not the stored
one), and anything that is not a string (every key a scan writes is one: an
iview slug, or a CuriosityStream id as text). A string that is merely odd is the
scan's business and is kept.

The same edit one field over is the same 500, so `platform` (the other half of
(platform, key)) and an unhashable `tvdb_id` are held to it here too.
"""
from __future__ import annotations

import json

import pytest

from reefarr import manage

from test_manage import (_Sonarr, config_for, lib, offer_row, report_with, resolved_row, series,
                         sourcing_cfg, spec)
from test_manage_season import _forms
from test_web import (_addable, _alternate, _drawn, _in_sonarr, _manage_state, _shown,  # noqa: F401
                      web_client)

MISSING = object()

# every way a hand edit can leave a row that cannot be addressed, as (field, value).
# The key ones first: a list or a mapping is unhashable, which is a different
# exception in outranked() to the KeyError of a missing one. Then the same
# edits one field over, `platform` (half of every (platform, key) the readers
# build) and `tvdb_id` (outranked()'s grouping, and the lookup into Sonarr's
# library), and a key that is only usable by a scan, never by a button.
_KEY_SHAPES = {
    "missing": MISSING,
    "none": None,
    "empty": "",
    "spaces": "   ",
    "tab and newline": "\t\n",
    "an int": 5,
    "zero": 0,
    "a float": 1.5,
    "true": True,
    "false": False,
    "an empty list": [],
    "a list": ["gruen"],
    "an empty mapping": {},
    "a mapping": {"key": "gruen"},
    # both POST routes strip the form's key and compare it with the stored one
    # as it is, so the button drawn for a padded one can only ever 404
    "padded both sides": " gruen ",
    "padded left": " gruen",
    "padded right": "gruen ",
    "trailing newline": "gruen\n",
}
_PLATFORM_SHAPES = {
    "missing": MISSING,
    "none": None,
    "empty": "",
    "spaces": "  ",
    "an int": 5,
    "a list": ["iview"],
    "a mapping": {"a": 1},
    # the same trap as a padded key: both POST routes strip the form's platform
    # and compare it with the stored one as it is
    "padded right": "iview ",
    "padded left": " iview",
    "trailing newline": "iview\n",
}
_TVDB_SHAPES = {
    "a list": [1],
    "a mapping": {"a": 1},
}
NO_KEY = {
    **{f"key {name}": ("key", value) for name, value in _KEY_SHAPES.items()},
    **{f"platform {name}": ("platform", value) for name, value in _PLATFORM_SHAPES.items()},
    **{f"tvdb_id {name}": ("tvdb_id", value) for name, value in _TVDB_SHAPES.items()},
}

# strings a scan could conceivably have written, or that are odd but usable:
# only what would crash or be unusable is refused
ODD_BUT_KEYS = ["gruen", "24", "0", "Gruen", "a b", "x/y", "é"]


def keyed(row: dict, bad) -> dict:
    """`row` with one field damaged, or taken out: `bad` is (field, value)."""
    field, value = bad
    out = dict(row)
    if value is MISSING:
        out.pop(field, None)
    else:
        out[field] = value
    return out


# ── rows_in ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("group", ["arrivals", "candidates", "absent"])
@pytest.mark.parametrize("bad", NO_KEY.values(), ids=NO_KEY.keys())
def test_a_row_with_no_key_is_no_row(group, bad):
    good = resolved_row("hard-quiz", "Hard Quiz")

    assert manage.rows_in({group: [keyed(good, bad)]}, group) == []


@pytest.mark.parametrize("group", ["arrivals", "candidates", "absent"])
@pytest.mark.parametrize("bad", NO_KEY.values(), ids=NO_KEY.keys())
def test_the_rows_around_a_keyless_one_are_kept_in_order(group, bad):
    first, last = resolved_row("aardvarks", "Aardvarks"), resolved_row("zoo", "Zoo Keepers")

    kept = manage.rows_in({group: [first, keyed(resolved_row("x", "X"), bad), "not a row",
                                   None, last]}, group)

    assert kept == [first, last]


@pytest.mark.parametrize("key", ODD_BUT_KEYS)
def test_a_key_that_is_merely_odd_is_the_scans_business(key):
    row = resolved_row(key, "Whatever")

    assert manage.rows_in({"absent": [row]}, "absent") == [row]


def test_a_row_with_a_key_and_a_platform_and_nothing_else_is_kept():
    """Only how a row is addressed is asked of it here: a key and a platform,
    and a tvdb_id that can be hashed if there is one. What else is missing from
    it is each reader's own .get() to say."""
    assert manage.rows_in({"absent": [{"key": "x", "platform": "iview"}]}, "absent") == [
        {"key": "x", "platform": "iview"}]


def test_the_sourced_log_is_not_held_to_it():
    """auto_source's log is not a row group: an entry is kept whole, and one
    with no `key` is still a record of something that was written."""
    entry = {"ok": True, "title": "Gruen", "tvdb_id": 12}

    assert manage.sourced_log({"sourced": [entry, {}]}) == [entry, {}]


@pytest.mark.parametrize("bad", NO_KEY.values(), ids=NO_KEY.keys())
def test_believed_drops_the_keyless_row_from_every_group(bad):
    """believed() rebuilds the three groups when reading is off, and is what the
    pages hand the report to before anything else reads it."""
    report = {group: [keyed(resolved_row("x", "X", looked_up=True), bad),
                      resolved_row("good", "Good")]
              for group in ("arrivals", "candidates", "absent")}

    for read_seasons in (True, False):
        out = manage.believed(report, read_seasons)
        for group in ("arrivals", "candidates", "absent"):
            assert [r["key"] for r in manage.rows_in(out, group)] == ["good"]


# ── the readers behind it ───────────────────────────────────────────────────


@pytest.mark.parametrize("bad", NO_KEY.values(), ids=NO_KEY.keys())
def test_sourceable_offers_the_good_rows_around_a_keyless_candidate(bad):
    """It indexed row["key"] in outranked(), on any row that survived the
    filters above it: a tvdb_id Sonarr has, and nothing else asked of it."""
    good = offer_row("gruen", "Gruen", tvdb_id=12)
    report = report_with(candidates=[keyed(offer_row("x", "X", tvdb_id=13), bad), good])

    offers = manage.sourceable(report, lib(12, 13), {})

    assert [r["key"] for r in offers] == ["gruen"]


@pytest.mark.parametrize("bad", NO_KEY.values(), ids=NO_KEY.keys())
def test_sourceable_reads_a_keyless_absent_row_the_same_way(bad):
    """`absent` is in sourceable's loop as well as `candidates`: a collection
    whose name only matched once its season was off lands there."""
    good = offer_row("gruen", "Gruen", tvdb_id=12)
    report = report_with(absent=[keyed(offer_row("x", "X", tvdb_id=13), bad), good])

    offers = manage.sourceable(report, lib(12, 13), {})

    assert [r["key"] for r in offers] == ["gruen"]


@pytest.mark.parametrize("group", ["arrivals", "candidates", "absent"])
@pytest.mark.parametrize("bad", NO_KEY.values(), ids=NO_KEY.keys())
def test_addable_then_outranked_over_what_the_pages_read(group, bad):
    """The worklist's own pair, over each group: addable() keeps a keyless row
    with a tvdb_id and outranked() raised on it."""
    report = {group: [keyed(resolved_row("x", "X"), bad), resolved_row("good", "Good")]}

    rows = manage.addable(manage.rows_in(report, group))

    assert [r["key"] for r in rows] == ["good"]
    assert manage.outranked(rows) == set()


@pytest.mark.parametrize("bad", NO_KEY.values(), ids=NO_KEY.keys())
def test_auto_source_wires_the_good_row_and_is_not_stopped_by_a_keyless_one(tmp_path, bad):
    """The one thing that writes config.yml unattended. The loop's try swallows
    the KeyError, so a keyless row in `candidates` would mean nothing was
    sourced, every cycle, silently."""
    cfg = sourcing_cfg(tmp_path, spec(12, "iview"), spec(13, "iview"))
    config_path = config_for(tmp_path)
    report = report_with(candidates=[keyed(offer_row("x", "X", tvdb_id=13), bad),
                                     offer_row("gruen", "Gruen", tvdb_id=12)])

    outcomes = manage.auto_source(
        cfg, _Sonarr(existing=[series("Gruen", tvdb_id=12), series("X", tvdb_id=13)]),
        report, config_path)

    assert [(o["key"], o["ok"]) for o in outcomes] == [("gruen", True)]


def test_the_cli_tally_counts_what_the_scan_built():
    """tally() and cmd_scan are handed the report scan() has just built, which
    cannot hold a keyless row (rows_in drops one when it reads the file). But
    tally() decides what is offered with the same function the page does, and
    that one groups rows by (platform, key), so it has to survive a row that has
    none: it is not outranked and it outranks nothing, and it is counted as
    what it was handed."""
    rows = [keyed(resolved_row("x", "X"), ("key", MISSING)), resolved_row("good", "Good")]

    assert manage.tally(rows)["addable"] == 2


@pytest.mark.parametrize("bad", NO_KEY.values(), ids=NO_KEY.keys())
def test_outranked_skips_a_row_it_cannot_address(bad):
    """outranked() is called by tally() as well as by the pages, so it is the one
    reader that can be handed a row rows_in never saw. A row with no usable key
    can neither outrank a collection nor be outranked by one."""
    kept = manage.outranked([resolved_row("good", "Good")])
    rows = [keyed(resolved_row("x", "X"), bad), resolved_row("good", "Good")]

    assert manage.outranked(rows) == kept == set()


# ── the pages ───────────────────────────────────────────────────────────────


def _bad_and_good(group, bad, tmp_path):
    """A stored scan with a keyless row and a good one in `group`, and the
    fixture's Sonarr holding both series so that neither is filtered away for
    some other reason."""
    _in_sonarr(1, 331757, 777)
    if group == "candidates":
        broken = keyed(_alternate(key="x", title="Broken", tvdb_id=777), bad)
        good = _alternate(key="bluey", title="Bluey", platform="iview", tvdb_id=331757)
    else:
        broken = keyed(_addable("x", "Broken"), bad)
        good = _addable("bluey", "Bluey")
    _manage_state(tmp_path / "manage.json", **{group: [broken, good]})


@pytest.mark.parametrize("group", ["arrivals", "candidates", "absent"])
@pytest.mark.parametrize("bad", NO_KEY.values(), ids=NO_KEY.keys())
def test_manage_renders_over_a_keyless_row(web_client, tmp_path, group, bad):
    client, _, _ = web_client
    _bad_and_good(group, bad, tmp_path)

    body = _drawn(client)

    assert "Broken" not in body
    if group == "absent":
        assert _shown(body) == ["Bluey"]
    elif group == "candidates":
        assert "Bluey" in body
    assert client.get("/manage/rows").status_code == 200
    assert client.get("/recon", follow_redirects=True).status_code == 200


def _fetch_buttons(body):
    """(platform, key) of every Fetch button on the page, in order."""
    return [(f["platform"], f["key"]) for f in _forms(body, "/manage/source")]


@pytest.mark.parametrize("group", ["arrivals", "candidates", "absent"])
@pytest.mark.parametrize("bad", NO_KEY.values(), ids=NO_KEY.keys())
def test_discover_renders_over_a_keyless_row(web_client, tmp_path, group, bad):
    client, _, _ = web_client
    _bad_and_good(group, bad, tmp_path)

    resp = client.get("/discover")
    body = resp.get_data(as_text=True)

    assert resp.status_code == 200
    assert 'href="/discover" aria-current="page"' in body
    assert "Broken" not in body
    assert _fetch_buttons(body) == ([("iview", "bluey")] if group == "candidates" else [])


def test_discover_still_offers_the_good_candidate_beside_a_keyless_one(web_client, tmp_path):
    client, _, _ = web_client
    _bad_and_good("candidates", ("key", MISSING), tmp_path)

    body = " ".join(client.get("/discover").get_data(as_text=True).split())

    assert "Bluey" in body and _fetch_buttons(body) == [("iview", "bluey")]


@pytest.mark.parametrize("url, data", [
    ("/manage/add", {"platform": "iview", "key": ""}),
    ("/manage/add", {"platform": "iview"}),
    ("/manage/add", {"platform": "iview", "key": "   "}),
    ("/manage/source", {"platform": "iview", "key": ""}),
    ("/manage/source", {"platform": "iview", "key": "   "}),
])
@pytest.mark.parametrize("group", ["arrivals", "candidates", "absent"])
def test_a_button_pressed_with_no_key_finds_no_keyless_row(web_client, tmp_path, url, data, group):
    """The buttons match the form's key against the stored rows', and an empty
    form field is an empty key: a row stored with `"key": ""` would be found by it
    and acted on. It is no row, so there is nothing for the press to find."""
    client, config_path, _ = web_client
    _in_sonarr(1, 331757)
    before = config_path.read_bytes()
    row = (_alternate(key="", title="Bluey", platform="iview", tvdb_id=331757)
           if group == "candidates" else _addable("", "Bluey"))
    _manage_state(tmp_path / "manage.json", **{group: [row]})

    resp = client.post(url, data=data)

    assert resp.status_code == 404
    assert config_path.read_bytes() == before


# ── a tvdb_id that hashes and is still no id ────────────────────────────────

# json.dumps writes these as bare tokens and json.loads reads them back, so a
# hand edit (or a tool that writes JSON loosely) can leave one. Each is a float,
# so each hashes, so the hashability check above lets it through, and int() of
# an infinity is an OverflowError where int() of everything else the link
# builder refuses is a TypeError or a ValueError.
NON_FINITE = {"infinity": float("inf"), "minus infinity": float("-inf"), "nan": float("nan")}


@pytest.mark.parametrize("tvdb_id", NON_FINITE.values(), ids=NON_FINITE.keys())
def test_the_tvdb_link_refuses_a_non_finite_id(tvdb_id):
    from reefarr import web as web_module

    assert web_module.tvdb_url(tvdb_id) is None


# (page, is Sonarr holding the series). /discover draws Sonarr's own series, and
# Sonarr's JSON has no infinity to answer with: an id on that page comes from
# the API, not from the file, so that half is not a state a hand edit can reach.
PAGES = [("/manage", False), ("/manage", True), ("/manage/rows", False),
         ("/manage/rows", True), ("/discover", False)]


@pytest.mark.parametrize("url, in_library", PAGES)
@pytest.mark.parametrize("tvdb_id", NON_FINITE.values(), ids=NON_FINITE.keys())
def test_a_non_finite_tvdb_id_is_not_a_500_on_any_page(web_client, tmp_path, url, in_library,
                                                       tvdb_id):
    """Sonarr holding the series matters: it is what puts the row in front of
    the template that builds the TVDB link, and what the reporter did."""
    client, _, _ = web_client
    _in_sonarr(1, 331757, *([tvdb_id] if in_library else []))
    _manage_state(tmp_path / "manage.json", absent=[
        {**_addable("x", "Broken"), "tvdb_id": tvdb_id}, _addable("bluey", "Bluey")])

    resp = client.get(url)

    assert resp.status_code == 200
    if url != "/discover":
        assert "Bluey" in resp.get_data(as_text=True)
