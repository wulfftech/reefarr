"""The Method column and the pictures of a row on a series' Episode verification page.

The Method column says what a row's verdict rests on, from the row's basis; a match the subtitle
file alone makes is drawn apart from one that merely has subtitles among its evidence, and a row
that rests on nothing is drawn empty. The Still cell sets each picture of the file with the TVDB
still it is compared with, as a pair under its verdict: this file's frame with the still of the
episode it is filed as, and, where the row looks like another episode, this file's frame nearest
that episode with that episode's still. The Title Card cell has the card's own picture.

Nothing here pins a label or a sentence: it asserts which cell differs from which, which picture
is in which pair and the order of things.
"""

from __future__ import annotations

import re

import pytest

from reefarr.verify import verdict as v
from reefarr.web import verifypage
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import _cell, _text, _tip
from test_verify_page_files import _by_episode, _page, _row, _season, _setup
from test_web import web_client  # noqa: F401


def _one(verify_file, **more):
    """Season 6: 6x14 on a file of its own, built from `more`, with 6x11 beside it."""
    _season(verify_file, [_row(614, "6x14", 1014, **more), _row(611, "6x11", 1011)])


def _methods(settings_client, tmp_path, *bases):  # noqa: F811
    """The Method cell of 6x14 for each of `bases`, a dict of what to change on its results row."""
    client, _, verify_file = _setup(settings_client, tmp_path, lambda f: _one(f))
    cells = []
    for more in bases:
        _one(verify_file, **more)
        (row,) = _by_episode(_page(client), "6x14")
        cells.append(_cell(row, "Method"))
    return cells


# ── the Method column ────────────────────────────────────────────────────────


def test_a_row_has_a_method_cell_between_its_verdict_and_its_still_then_title_card_audio_and_subtitles(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(f))
    page = _page(client)
    head = re.findall(r"<th[^>]*>(.*?)</th>", page.split('<table class="verify">', 1)[1].split("</thead>", 1)[0])
    (row,) = _by_episode(page, "6x14")
    labels = re.findall(r'<td[^>]*data-label="([^"]*)"', row)
    assert labels.index("Verdict") + 1 == labels.index("Method") == labels.index("Still") - 1 \
        == labels.index("Title Card") - 2 == labels.index("Audio") - 3 == labels.index("Subtitles") - 4
    # the title and synopsis are a row of their own across the evidence columns, under no head
    assert len([h for h in head if "<input" not in h]) == len(labels) - 1


# ── the Still and Audio columns ──────────────────────────────────────────────


def _bare(cell):
    """A kind's cell without its hover or its pictures (the Still and Title Card cells carry them)."""
    return re.sub(r'<div class="pair">.*?</div>', "", re.sub(r'title="[^"]*"', "", cell), flags=re.S)


def _says(cell):
    """The episodes a kind's column names, in order; [] for a match, a dash or an empty cell."""
    return re.findall(r"\d+x\d+", _bare(cell))


def _status(cell):
    """A kind's column without the episodes it names or its hover: what says match, mismatch or
    nothing, whichever episode it is about."""
    bare = _bare(cell)
    bare = re.sub(r"\d+x\d+", "", re.sub(r"<span[^>]*>[^<]*\d+x\d+[^<]*</span>", "", bare))
    return re.sub(r">\s+<", "><", bare).strip()


def _kind(verdict, other=None):
    return {"verdict": verdict, "other": other, "own": 1.0, "best": 0.5, "sure": False, "rival": "6x11"}


@pytest.mark.parametrize("kind, label", [("still", "Still"), ("audio", "Audio")])
def test_a_kinds_column_says_match_or_mismatch_and_names_the_other_episode(settings_client, tmp_path, kind, label):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path, lambda f: _one(f))

    def says(**more):
        _one(verify_file, **more)
        (row,) = _by_episode(_page(client), "6x14")
        return _cell(row, label)
    match, mismatch = says(**{kind: _kind(v.MATCHES)}), says(**{kind: _kind(v.LOOKS_LIKE, "6x11")})
    unsure = says(**{kind: _kind(v.CANT_TELL)})
    assert _says(match) == [], "the row's own episode is not named again"
    assert _says(mismatch) == ["6x11"]
    assert _says(unsure) == []
    assert _bare(match).strip() and _bare(unsure).strip(), "a match is shown, and a dash where it can't tell"
    assert not _bare(says(**{kind: None})).strip(), "nothing where it wasn't taken (its pictures aside)"
    assert len({_status(match), _status(mismatch), _status(unsure)}) == 3
    # a mismatch about another episode reads the same, whichever episode
    assert _status(says(**{kind: _kind(v.LOOKS_LIKE, "6x13")})) == _status(mismatch)


def test_what_named_a_files_two_stories_names_both(settings_client, tmp_path):  # noqa: F811
    # in the order they run: 6x12 first
    stories = [{"episode_id": 612, "ident": "6x12", "title": "B", "runtime": 10, "found_at": 1.0},
               {"episode_id": 611, "ident": "6x11", "title": "A", "runtime": 10, "found_at": 700.0}]
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(
        f, verdict=v.LOOKS_LIKE, other="6x11", other_id=611, basis=["audio"], stories=stories,
        audio=_kind(v.LOOKS_LIKE, "6x11"), still=_kind(v.LOOKS_LIKE, "6x13")))
    (row,) = _by_episode(_page(client), "6x14")
    assert _says(_cell(row, "Audio")) == ["6x11", "6x12"]
    tip = _tip(_cell(row, "Audio"))
    assert [re.findall(r"\d+x\d+", line) for line in tip] == [["6x12"], ["6x11"]], \
        "the hover names the halves in the order they run, not the whole file's closest episode"
    assert _says(_cell(row, "Still")) == ["6x13"], "a kind the verdict doesn't rest on says its own"


def test_a_file_of_two_filed_where_it_belongs_names_its_own_episode(settings_client, tmp_path):  # noqa: F811
    stories = [{"episode_id": 614, "ident": "6x14", "title": "A", "runtime": 10, "found_at": 1.0},
               {"episode_id": 615, "ident": "6x15", "title": "B", "runtime": 10, "found_at": 700.0}]
    client, _, verify_file = _setup(settings_client, tmp_path, lambda f: _one(
        f, basis=["audio"], stories=stories, audio=_kind(v.MATCHES)))
    (row,) = _by_episode(_page(client), "6x14")
    assert _says(_cell(row, "Audio")) == []
    _one(verify_file, audio=_kind(v.MATCHES))
    (plain,) = _by_episode(_page(client), "6x14")
    assert _status(_cell(row, "Audio")) == _status(_cell(plain, "Audio")), "a match like any other"


def test_subtitles_and_the_title_card_each_have_a_column(settings_client, tmp_path):  # noqa: F811
    card = {"verdict": v.LOOKS_LIKE, "other": "6x12", "own": 0.3, "best": 0.9, "sure": False,
            "text": "B", "at": 5.0}
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(
        f, still=_kind(v.MATCHES), card=card, audio=_kind(v.MATCHES),
        subtitles=_kind(v.LOOKS_LIKE, "6x11")))
    (row,) = _by_episode(_page(client), "6x14")
    assert _says(_cell(row, "Still")) == []
    assert _says(_cell(row, "Title Card")) == ["6x12"]
    assert _says(_cell(row, "Audio")) == []
    assert _says(_cell(row, "Subtitles")) == ["6x11"]
    assert _status(_cell(row, "Still")) != _status(_cell(row, "Title Card"))


def test_a_season_with_nothing_to_show_has_no_heading(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(f))
    problems = client.get("/verify/77?show=problems").get_data(as_text=True)
    assert 'id="season-6"' in _page(client) and 'id="season-6"' not in problems
    assert '<table class="verify">' not in problems


def test_each_basis_is_a_method_of_its_own_and_the_kinds_of_a_basis_are_all_named(settings_client, tmp_path):  # noqa: F811
    bases = (["still"], ["audio"], ["card"], ["subtitles"], ["still", "audio"])
    cells = dict(zip(map(tuple, bases), _methods(settings_client, tmp_path, *({"basis": b} for b in bases))))
    assert len(set(cells.values())) == len(cells), "no two bases read the same"
    both = cells[("still", "audio")]
    assert cells[("still",)] in both and cells[("audio",)] in both
    assert both.index(cells[("still",)]) < both.index(cells[("audio",)]), "in the order of the basis"


def test_a_match_the_subtitle_file_alone_makes_reads_differently_from_other_subtitle_evidence(settings_client, tmp_path):  # noqa: F811
    # the same basis on a row that is not a match, and a match that has a still as well
    alone, other, more = _methods(
        settings_client, tmp_path, {"basis": ["subtitles"]},
        {"basis": ["subtitles"], "verdict": v.LOOKS_LIKE, "other": "6x11", "other_id": 611},
        {"basis": ["still", "subtitles"]})
    assert alone != other and alone != more
    assert verifypage.method({"verdict": v.MATCHES, "basis": ["subtitles"]}) != \
        verifypage.method({"verdict": v.LOOKS_LIKE, "basis": ["subtitles"]})


def test_a_row_that_rests_on_nothing_has_an_empty_method_drawn_muted(settings_client, tmp_path):  # noqa: F811
    cell, named = _methods(settings_client, tmp_path, {"basis": [], "verdict": v.CANT_TELL},
                           {"basis": ["still"]})
    assert re.fullmatch(r'\s*<span class="hint">[^<]+</span>\s*', cell), "one muted word, nothing else"
    assert cell != named and 'class="hint"' not in named
    assert verifypage.method({"verdict": v.CANT_TELL, "basis": []}) == ""
    for basis in (["still"], ["audio"], ["subtitles"], ["card"]):
        assert verifypage.method({"verdict": v.MATCHES, "basis": basis}) != ""


@pytest.mark.parametrize("basis", [["still"], ["still", "audio"], ["card", "subtitles"]])
def test_the_method_is_in_the_basis_order_the_results_keep(basis):
    named = verifypage.method({"verdict": v.LOOKS_LIKE, "basis": basis}).split(" + ")
    assert len(named) == len(basis) and len(set(named)) == len(basis)


def test_the_verdict_cell_no_longer_carries_the_basis_as_a_hint(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(f, basis=["subtitles"]))
    (row,) = _by_episode(_page(client), "6x14")
    assert 'class="hint"' not in _cell(row, "Verdict")


# ── the pictures ─────────────────────────────────────────────────────────────


def _pairs(row):
    """The row's pairs, each as [(which, episode id)] in the order drawn, or 'none' for the
    placeholder of a picture there is not."""
    out = []
    for body in re.findall(r'<div class="pair">(.*?)</div>', _cell(row, "Still") + _cell(row, "Title Card"), re.S):
        pair = []
        for figure in re.findall(r"<figure([^>]*)>(.*?)</figure>", body, re.S):
            m = re.search(r"/verify/77/picture/(\d+)/(\w+)", figure[1])
            pair.append((m.group(2), int(m.group(1))) if m else ("none" if "none" in figure[0] else "?"))
        out.append(pair)
    return out


def _looks(verify_file, pictures, **more):
    _season(verify_file, [_row(614, "6x14", 1014, v.LOOKS_LIKE, "6x11", 611, pictures=pictures, **more),
                          _row(611, "6x11", 1011)])


def test_a_files_frame_is_set_beside_the_still_of_the_episode_it_is_filed_as(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(f, pictures=["frame", "still"]))
    (row,) = _by_episode(_page(client), "6x14")
    assert _pairs(row) == [[("frame", 614), ("still", 614)]], "one pair, of the one episode"


def test_a_row_that_looks_like_another_has_a_second_pair_of_the_frame_nearest_it_and_its_still(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path,
                          lambda f: _looks(f, ["frame", "still", "xframe"]))
    (row,) = _by_episode(_page(client), "6x14")
    assert _pairs(row) == [[("frame", 614), ("still", 614)], [("xframe", 614), ("other", 611)]]


@pytest.mark.parametrize("verdict", [v.MATCHES, v.SUBTITLES_ARE, v.CANT_TELL])
def test_a_row_that_does_not_look_like_another_has_no_second_pair_whatever_it_lists(settings_client, tmp_path, verdict):  # noqa: F811
    # the reader keeps the other episode of a "subtitles are" row, which is not the still's
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(
        f, verdict=verdict, pictures=["frame", "still", "xframe"], other="6x11", other_id=611))
    (row,) = _by_episode(_page(client), "6x14")
    assert _pairs(row) == [[("frame", 614), ("still", 614)]]


def test_a_frame_that_is_missing_leaves_a_placeholder_where_it_would_be_and_the_still_stays(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path, lambda f: _looks(f, ["still"]))
    (row,) = _by_episode(_page(client), "6x14")
    assert _pairs(row) == [["none", ("still", 614)], ["none", ("other", 611)]]
    assert "/picture/614/frame" not in row and "/picture/614/xframe" not in row


def test_a_row_with_no_still_and_no_frame_has_no_first_pair(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path, lambda f: _one(f, pictures=[]))
    (row,) = _by_episode(_page(client), "6x14")
    assert _pairs(row) == []


def test_a_title_card_is_drawn_in_a_pair_of_its_own(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path,
                          lambda f: _one(f, pictures=["frame", "still", "card"]))
    (row,) = _by_episode(_page(client), "6x14")
    assert _pairs(row) == [[("frame", 614), ("still", 614)], [("card", 614)]]


def test_the_rows_of_one_file_each_have_their_own_pictures(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path, lambda f: _season(f, [
        _row(614, "6x14", 1000, v.LOOKS_LIKE, "6x11", 611, pictures=["frame", "still", "xframe"]),
        _row(615, "6x15", 1000, pictures=["frame", "still"]), _row(611, "6x11", 1001)]))
    (a,) = _by_episode(_page(client), "6x14")
    (b,) = _by_episode(_page(client), "6x15")
    assert _pairs(a) == [[("frame", 614), ("still", 614)], [("xframe", 614), ("other", 611)]]
    assert _pairs(b) == [[("frame", 615), ("still", 615)]]
    assert _text(client.get("/verify/77?show=all")).count('<div class="pair">') == 4, "two, one and 6x11's one"
