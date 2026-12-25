"""A season's table on a series' page is a row for each episode and a box for each file, and what a
row shows as evidence.

A file of two stories is two results rows that repeat one finding (The Loud House season 6 has 26
files for 49 episodes), so the page keeps them together: an episode a row, the rows of one file
adjacent and in episode order, one box for the file spanning them, each row with its own verdict,
target, method, evidence and pictures. The reimport form takes one target for each episode a file
is on. A synopsis is in the column that names its episode, and a still's evidence is drawn as the percentages it correlated at when the results carry them.

Nothing here pins a label or a sentence: it asserts which data a row lists, field names, classes,
the order of things and what the form leaves for the container.
"""

from __future__ import annotations

import re

import pytest

import reefarr.config as config_mod
from reefarr.verify import state
from reefarr.verify import verdict as v
from reefarr.web import verifypage
from test_settings_sonarr import settings_client  # noqa: F401
from test_verify_page import NOW, _asks, _cell, _client, _episode, _rows, _text, _tip
from test_web import web_client  # noqa: F401

STILL = {"verdict": v.MATCHES, "other": None, "own": 9.2, "best": 1.1, "sure": True}
DIALOGUE = {"verdict": v.LOOKS_LIKE, "other": "6x11", "own": 0.4, "best": 7.7, "sure": True}


def _row(eid, ident, file_id, verdict=v.MATCHES, other=None, other_id=None, **more):
    """One results row: the page's own fixture row, on the file asked for."""
    row = _episode(eid, ident, verdict, other, other_id)
    row.update(file_id=file_id, title=f"Title {ident}", size=1000 + file_id, file=f"{ident}.mkv",
               description=f"Words of {ident}.", found=[])
    row.update(more)
    return row


def _season(verify_file, episodes, roster=None, number=6):
    roster = roster or [{"episode_id": e["episode_id"], "ident": e["ident"], "title": e["title"]}
                        for e in episodes]
    state.write_results(state.results_path(verify_file, 77), {"title": "Seinfeld", "seasons": {
        number: {"checked": NOW.isoformat(), "stt": "off", "same_video": False, "roster": roster,
                 "episodes": episodes}}})


def _stories(verify_file, **edits):
    """Season 6: file 1000 is two stories, 6x14 (which looks like 6x11, by its subtitles too)
    and 6x15 (which looks like 6x12, by its still alone); the rest are files of one episode.
    The rows are written out of order: 6x15 first."""
    rows = [
        _row(615, "6x15", 1000, v.LOOKS_LIKE, "6x12", 612),
        _row(614, "6x14", 1000, v.LOOKS_LIKE, "6x11", 611, subtitles=DIALOGUE,
             description="A zebra escapes the zoo.", found=["zebra"]),
        _row(611, "6x11", 1001, description="An ostrich races a train."),
        _row(612, "6x12", 1002, description="A walrus runs a bakery."),
        _row(616, "6x16", 1003),
    ]
    for e in rows:
        e.update(edits.get(e["ident"], {}))
    _season(verify_file, rows)


def _setup(settings_client, tmp_path, build=_stories):  # noqa: F811
    client, config_path, verify_file = _client(settings_client, tmp_path)
    # the library listing is the container's; the page needs only the results
    store = state.Store(verify_file, clock=lambda: NOW)
    store.data["library"] = [{"id": 77, "title": "Seinfeld", "seasons": [6]}]
    store.save()
    build(verify_file)
    return client, config_path, verify_file


def _page(client):
    return _text(client.get("/verify/77?show=all"))


def _classed_rows(page):
    """The season tables' rows as (class, markup), an episode a row: a header's row has no <td>.
    An episode is drawn as two rows, its title (tr.ep-title) and its evidence (tr.ep-data), and
    is one here, under the title row's file-first or file-more."""
    tables = re.findall(r'<table class="verify">(.*?)</table>', page, re.S)
    out = []
    for t in tables:
        rows = [(c.split(), r) for c, r in re.findall(r'<tr class="([^"]*)">(.*?)</tr>', t, re.S) if "<td" in r]
        for i, (cls, body) in enumerate(rows):
            if "ep-data" in cls:
                continue
            if "ep-title" in cls and i + 1 < len(rows):
                body += rows[i + 1][1]
            out.append((" ".join(c for c in cls if c != "ep-title"), body))
    return out


def _body_rows(page):
    return [r for _, r in _classed_rows(page)]


def _files(page):
    """The rows grouped by file: each group is a file-first row and the file-more rows after it."""
    groups = []
    for cls, row in _classed_rows(page):
        if cls == "file-first":
            groups.append([])
        groups[-1].append(row)
    return groups


def _episode_of(row):
    """The episode a row is for: the first one named in its Episode cell, as the cell goes on to
    name the others of the same file."""
    return _idents(_cell(row, "Episode"))[0]


def _by_episode(page, ident):
    """The rows that are for the episode, which another row's verdict naming it as the one it
    looks like is not."""
    return [r for r in _body_rows(page) if _episode_of(r) == ident]


def _file_rows(page, file_id):
    """The rows of one file, the one with its box first."""
    (group,) = [g for g in _files(page) if f'name="move" value="{file_id}"' in g[0]]
    return group


def _file_row(page, file_id):
    """A file's rows as one piece of markup, for what is asked of the file as a whole."""
    return "".join(_file_rows(page, file_id))


def _pill_classes(markup):
    return re.findall(r'<span class="pill ([^"]*)">', markup)


def _idents(markup):
    return re.findall(r'<span class="mono">(\d+x\d+)</span>', markup)


# ── one row for each file ────────────────────────────────────────────────────


def test_a_file_of_two_stories_is_a_row_for_each_episode_adjacent_and_in_episode_order(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path)
    page = _page(client)
    assert len(_body_rows(page)) == 5, "five episodes, a row each"
    assert [_episode_of(r) for r in _body_rows(page)] == ["6x14", "6x15", "6x11", "6x12", "6x16"], \
        "6x15 was written first; the file's rows are in episode order and together"
    assert [len(g) for g in _files(page)] == [2, 1, 1, 1], "four files"
    assert [c for c, _ in _classed_rows(page)] == \
        ["file-first", "file-more", "file-first", "file-first", "file-first"]
    first, more = _file_rows(page, 1000)
    assert _episode_of(first) == "6x14" and _episode_of(more) == "6x15"
    assert "Title 6x14" in _cell(first, "Title") and "Title 6x15" in _cell(more, "Title")
    assert len(_by_episode(page, "6x14")) == 1 and len(_by_episode(page, "6x15")) == 1


def test_the_file_name_is_drawn_once_for_a_file_on_the_first_of_its_rows(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _stories(verify_file, **{"6x14": {"file": "One.File.mkv"}, "6x15": {"file": "One.File.mkv"}})
    page = _page(client)
    first, more = _file_rows(page, 1000)
    assert "One.File.mkv" in _cell(first, "Episode")
    assert "One.File.mkv" not in more
    assert page.count("One.File.mkv") == 1


def test_a_row_of_a_two_story_file_names_the_other_episodes_of_the_file(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path)
    first, more = _file_rows(_page(client), 1000)
    assert _idents(_cell(first, "Episode")) == ["6x14", "6x15"], "itself, then the other"
    assert _idents(_cell(more, "Episode")) == ["6x15", "6x14"]
    (alone,) = _by_episode(_page(client), "6x16")
    assert _idents(_cell(alone, "Episode")) == ["6x16"]


def test_a_file_has_one_box_however_many_episodes_it_is_on(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path)
    page = _page(client)
    assert re.findall(r'name="move" value="(\d+)"', page) == ["1000"]
    assert len(re.findall(r'class="pick-box"', page)) == 1


def test_the_box_is_in_the_files_first_row_and_spans_every_row_of_the_file(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    first, more = _file_rows(_page(client), 1000)
    (cell,) = re.findall(r'<td class="pick"([^>]*)>(.*?)</td>', first, re.S)
    # an episode is two rows, its title and its evidence
    assert 'rowspan="4"' in cell[0] and 'name="move" value="1000"' in cell[1]
    assert 'class="pick"' not in more and "pick-box" not in more, "the spanning cell stands for it"
    # a file of one episode spans its own two rows; one of three spans six
    (alone,) = _by_episode(_page(client), "6x16")
    assert re.search(r'<td class="pick" rowspan="2">', alone)
    rows = [_row(614, "6x14", 1000, v.LOOKS_LIKE, "6x11", 611), _row(615, "6x15", 1000),
            _row(616, "6x16", 1000), _row(611, "6x11", 1001)]
    _season(verify_file, rows)
    group = _file_rows(_page(client), 1000)
    assert len(group) == 3 and 'rowspan="6"' in group[0]
    assert all("pick" not in r for r in group[1:])


def test_a_file_that_cannot_be_reimported_has_an_empty_pick_cell_and_no_box(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    # a file of one episode that matches has an empty pick cell, as its row has no cell to span from
    (match,) = _by_episode(_page(client), "6x16")
    assert re.findall(r'<td class="pick"[^>]*></td>', match) != []
    assert "pick-box" not in match


def test_each_episode_of_a_file_has_its_own_pill(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    page = _page(client)
    (alone,) = _by_episode(page, "6x16")
    matches = _pill_classes(_cell(alone, "Verdict"))
    assert len(matches) == 1
    first, more = _file_rows(page, 1000)
    looks = _pill_classes(_cell(first, "Verdict"))
    assert len(looks) == 1 and looks != matches
    assert _pill_classes(_cell(more, "Verdict")) == looks, "6x15 looks like another episode too"
    # 6x15 matches and 6x14 does not: each row keeps its own, whatever the other's is
    _stories(verify_file, **{"6x15": {"verdict": v.MATCHES, "other": None, "other_id": None}})
    first, more = _file_rows(_page(client), 1000)
    assert _pill_classes(_cell(first, "Verdict")) == looks
    assert _pill_classes(_cell(more, "Verdict")) == matches
    # and where every episode of the file matches, every row says so
    _stories(verify_file, **{"6x14": {"verdict": v.MATCHES, "other": None, "other_id": None},
                             "6x15": {"verdict": v.MATCHES, "other": None, "other_id": None}})
    assert [_pill_classes(_cell(r, "Verdict")) for r in _by_episode(_page(client), "6x14") +
            _by_episode(_page(client), "6x15")] == [matches, matches]


def test_the_file_with_the_worse_verdict_is_listed_before_one_that_matches_whatever_the_order_written(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path)
    page = _page(client)
    order = [page.index(f'data-label="Episode"><span class="mono">{i}</span>') for i in ("6x14", "6x11", "6x12", "6x16")]
    assert order == sorted(order), "the two-story file with a looks-like row first"


def test_the_counts_stay_one_for_each_episode_where_the_table_is_one_for_each_file(settings_client, tmp_path):  # noqa: F811
    client, config_path, _ = _setup(settings_client, tmp_path)
    cfg = config_mod.Config.load(config_path)
    (season,) = verifypage.series_page(cfg, 77, NOW)["seasons"]
    assert season["total"] == 5 and len(season["rows"]) == 4
    assert season["counts"][v.LOOKS_LIKE] == 2 and season["counts"][v.MATCHES] == 3
    hint = re.search(r"Season 6<span class=\"count\">\d+</span></h2></summary>\s*<p class=\"hint\">(.*?)</p>",
                     _page(client), re.S).group(1)
    assert [int(n) for n in re.findall(r"\d+", re.sub(r"<time[^>]*>.*?</time>", "", hint))][:3] == [5, 3, 2]


def test_a_problems_only_view_keeps_a_file_whole_when_any_of_its_episodes_is_one(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _stories(verify_file, **{"6x14": {"verdict": v.MATCHES, "other": None, "other_id": None}})
    page = _text(client.get("/verify/77?show=problems"))
    assert len(_files(page)) == 1
    rows = _file_rows(page, 1000)
    assert [_episode_of(r) for r in rows] == ["6x14", "6x15"], "both episodes, one of them a match"
    assert not _by_episode(page, "6x16")


def test_files_of_one_episode_each_stay_one_row_each(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _stories(verify_file, **{"6x15": {"file_id": 1005}})
    page = _page(client)
    assert len(_body_rows(page)) == 5 and [len(g) for g in _files(page)] == [1] * 5
    assert {c for c, _ in _classed_rows(page)} == {"file-first"}
    assert len(_by_episode(page, "6x14")) == 1
    assert _by_episode(page, "6x15") != _by_episode(page, "6x14")
    # nothing spans more than an episode's own two rows
    assert all(set(re.findall(r'rowspan="(\d+)"', r)) <= {"2"} for r in _body_rows(page))


def test_rows_with_no_file_are_not_run_together(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _stories(verify_file, **{"6x11": {"file_id": None, "file": ""}, "6x12": {"file_id": None, "file": ""}})
    page = _page(client)
    assert len(_by_episode(page, "6x11")) == 1
    assert _by_episode(page, "6x11") != _by_episode(page, "6x12")


# ── the form: one target for each episode ───────────────────────────────────


def _selects(row):
    """{select name: (selected option, [every option])} of a row."""
    got = {}
    for name, body in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', row, re.S):
        options = re.findall(r'<option value="(\d+)"( selected)?>', body)
        selected = [o for o, sel in options if sel]
        got[name] = (selected[0] if selected else None, [o for o, _ in options])
    return got


def test_a_file_has_a_target_for_each_episode_prefilled_with_that_episodes_suggestion(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path)
    got = _selects(_file_row(_page(client), 1000))
    assert set(got) == {"target-1000-614", "target-1000-615"}
    assert got["target-1000-614"][0] == "611" and got["target-1000-615"][0] == "612", \
        "each segment's own suggestion, which is not the same episode"


def test_each_row_holds_its_own_episodes_target_and_no_other(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path)
    first, more = _file_rows(_page(client), 1000)
    assert set(_selects(first)) == {"target-1000-614"}
    assert set(_selects(more)) == {"target-1000-615"}
    # a match of one episode has no target at all: the file is not its to move
    (alone,) = _by_episode(_page(client), "6x16")
    assert _selects(alone) == {}


def test_a_segment_that_looks_like_no_other_is_prefilled_with_its_own_episode(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _stories(verify_file, **{"6x15": {"verdict": v.MATCHES, "other": None, "other_id": None}})
    got = _selects(_file_row(_page(client), 1000))
    assert got["target-1000-614"][0] == "611" and got["target-1000-615"][0] == "615"
    # a file's own episodes are offered to it: a segment may stay where it is
    assert "615" in got["target-1000-615"][1] and "614" in got["target-1000-614"][1]


def test_a_file_of_one_episode_is_offered_every_episode_but_its_own(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _stories(verify_file, **{"6x15": {"file_id": 1005}})
    got = _selects(_by_episode(_page(client), "6x14")[0])
    assert set(got) == {"target-1000-614"}
    selected, options = got["target-1000-614"]
    assert selected == "611" and "614" not in options and {"611", "612", "615", "616"} <= set(options)


def test_the_form_holds_the_table_so_what_is_ticked_and_picked_is_what_posts(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path)
    page = _page(client)
    form = re.split(r'class="picks"[^>]*>', page, maxsplit=1)[1].split("</form>", 1)[0]
    assert 'name="target-1000-614"' in form and 'name="target-1000-615"' in form


# ── the route ────────────────────────────────────────────────────────────────


def _post(client, data):
    return client.post("/verify/77/reimport", data=data)


def _asked(verify_file):
    return _asks(verify_file)["reimport"]


def test_a_two_story_file_leaves_one_ask_with_a_target_for_each_episode_in_episode_order(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    resp = _post(client, {"move": "1000", "target-1000-614": "611", "target-1000-615": "612"})
    assert resp.headers["Location"].endswith("?done=reimport")
    assert _asked(verify_file) == ["77:1000:611+612"]
    assert state.parse_reimport("77:1000:611+612") == (77, [(1000, [611, 612])])
    # another pick, and the fields posted in the other order
    _post(client, {"move": "1000", "target-1000-615": "616", "target-1000-614": "612"})
    assert _asked(verify_file)[-1] == "77:1000:612+616"


def test_a_target_not_posted_is_the_episodes_suggestion(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _post(client, {"move": "1000"})
    assert _asked(verify_file) == ["77:1000:611+612"]
    _post(client, {"move": "1000", "target-1000-615": "616"})
    assert _asked(verify_file)[-1] == "77:1000:611+616"


def test_the_old_one_field_for_a_file_is_ignored_for_a_file_on_two_episodes_and_read_for_one_on_one(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _post(client, {"move": "1000", "target-1000": "616"})
    assert _asked(verify_file) == ["77:1000:611+612"], "one field cannot name two episodes"
    _stories(verify_file, **{"6x15": {"file_id": 1005}})
    _post(client, {"move": "1000", "target-1000": "616"})
    assert _asked(verify_file)[-1] == "77:1000:616", "a page of before posts as it did"


def test_a_file_with_a_row_that_looks_like_another_is_movable_even_when_the_other_episodes_match(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _stories(verify_file, **{"6x15": {"verdict": v.MATCHES, "other": None, "other_id": None}})
    _post(client, {"move": "1000", "target-1000-614": "611"})
    assert _asked(verify_file) == ["77:1000:611+615"], "the matching episode stays where it is"


def test_a_file_whose_every_row_matches_is_not_movable(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    assert _post(client, {"move": "1001"}).headers["Location"].endswith("?done=invalid")
    assert _post(client, {"move": "1001", "target-1001-611": "612"}).headers["Location"].endswith("?done=invalid")
    _stories(verify_file, **{"6x14": {"verdict": v.MATCHES, "other": None, "other_id": None},
                             "6x15": {"verdict": v.MATCHES, "other": None, "other_id": None}})
    assert _post(client, {"move": "1000"}).headers["Location"].endswith("?done=invalid")
    assert _asked(verify_file) == []


@pytest.mark.parametrize("form", [
    # two episodes of one file to one target
    {"target-1000-614": "611", "target-1000-615": "611"},
    # a file back onto the episodes it is on, as they are or swapped between themselves
    {"target-1000-614": "614", "target-1000-615": "615"},
    {"target-1000-614": "615", "target-1000-615": "614"},
    # a target the series does not have, or a value that is not an id
    {"target-1000-614": "999", "target-1000-615": "612"},
    {"target-1000-614": "611", "target-1000-615": "6x12"},
    {"target-1000-614": "611", "target-1000-615": ""},
    {"target-1000-614": "611", "target-1000-615": "0612"},
    {"target-1000-614": "611", "target-1000-615": "612+616"},
    {"target-1000-614": "611,612", "target-1000-615": "612"},
    {"target-1000-614": "-1", "target-1000-615": "612"},
    {"target-1000-614": "١١", "target-1000-615": "612"},
])
def test_a_hostile_form_for_a_two_story_file_leaves_nothing(settings_client, tmp_path, form):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    resp = _post(client, {"move": "1000", **form})
    assert resp.headers["Location"].endswith("?done=invalid")
    assert _asked(verify_file) == []


def test_a_field_for_an_episode_the_file_is_not_on_is_not_read(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _post(client, {"move": "1000", "target-1000-616": "611", "target-1000-999": "5x"})
    assert _asked(verify_file) == ["77:1000:611+612"]


def test_an_episode_two_ticked_files_would_both_take_leaves_nothing(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _stories(verify_file, **{"6x11": {"verdict": v.LOOKS_LIKE, "other": "6x16", "other_id": 616}})
    both = {"move": ["1000", "1001"], "target-1000-614": "612", "target-1000-615": "615",
            "target-1001-611": "612"}
    assert _post(client, both).headers["Location"].endswith("?done=invalid")
    assert _asked(verify_file) == []
    fine = {**both, "target-1001-611": "616"}
    assert _post(client, fine).headers["Location"].endswith("?done=reimport")
    assert _asked(verify_file) == ["77:1000:612+615,1001:616"]


def test_a_file_ticked_twice_leaves_nothing(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    assert _post(client, {"move": ["1000", "1000"]}).headers["Location"].endswith("?done=invalid")
    assert _asked(verify_file) == []


@pytest.mark.parametrize("key", [
    "77:1000:611+612", "77:1000:611+612,1001:613", "77:1000:" + "+".join(str(600 + n) for n in range(state.MAX_TARGETS)),
])
def test_an_ask_for_a_file_on_several_episodes_is_an_ask(tmp_path, key):
    path = tmp_path / ".verify-asks.json"
    assert state.ask_ok("reimport", key) and state.ask(path, "reimport", key, NOW)
    seen, pairs = state.parse_reimport(key)
    assert state.reimport_key(seen, pairs) == key


@pytest.mark.parametrize("key", [
    "77:1000:611+", "77:1000:+611", "77:1000:611++612", "77:1000:611+611", "77:1000:611+612,1001:612",
    "77:1000:611,1001:611", "77:1000:6x11+612", "77:1000:011+612", "77:1000:611+ 612",
    "77:1000:" + "+".join(str(600 + n) for n in range(state.MAX_TARGETS + 1)),
    "77:1000:611 +612", "77:1000:611+612\n",
])
def test_an_ask_that_gives_an_episode_twice_or_is_not_the_shape_the_page_writes_is_not_an_ask(tmp_path, key):
    path = tmp_path / ".verify-asks.json"
    assert state.ask_ok("reimport", key) is False
    assert state.ask(path, "reimport", key, NOW) is False and not path.exists()


def test_a_key_made_of_single_targets_is_what_it_always_was():
    assert state.reimport_key(77, [(1406, 522), (1419, [506])]) == "77:1406:522,1419:506"


# ── the evidence ─────────────────────────────────────────────────────────────


def _synopses(row):
    return re.findall(r'<p class="description[^"]*">(.*?)</p>', row, re.S)


def test_each_synopsis_is_in_the_column_that_names_its_episode(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path)
    page = _page(client)
    first, more = _file_rows(page, 1000)
    (own,) = _synopses(_cell(first, "Title"))
    assert "zebra" in own and "<mark" not in own, "the synopsis as written, nothing marked in it"
    (theirs,) = _synopses(_cell(first, "Resolved"))
    assert "ostrich" in theirs, "6x11's, from the row of 6x11"
    assert _idents(theirs) == ["6x11"], "beside a target that can be changed it says whose it is"
    (other,) = _synopses(_cell(more, "Resolved"))
    assert "walrus" in other, "a row judged by its still alone has it too"
    for row in _body_rows(page):
        assert _synopses(_cell(row, "Still")) == _synopses(_cell(row, "Audio")) == []


@pytest.mark.parametrize("edit", [
    {}, {"verdict": v.CANT_TELL}, {"verdict": v.SUBTITLES_ARE, "other": "6x12", "other_id": 612}])
def test_a_row_that_resolves_to_its_own_episode_or_to_none_has_the_one_synopsis(settings_client, tmp_path, edit):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _stories(verify_file, **{"6x11": edit})
    (row,) = _by_episode(_page(client), "6x11")
    assert len(_synopses(_cell(row, "Title"))) == 1
    assert _synopses(_cell(row, "Resolved")) == []


def test_the_resolved_synopsis_is_found_when_the_view_leaves_its_row_out(settings_client, tmp_path):  # noqa: F811
    client, _, _ = _setup(settings_client, tmp_path)
    page = _text(client.get("/verify/77?show=problems"))
    assert not _by_episode(page, "6x11")
    assert any("ostrich" in s for s in _synopses(_file_row(page, 1000)))


@pytest.mark.parametrize("edits", [
    {"6x14": {"other_id": 613, "other": "6x13"}},   # no row for it
    {"6x11": {"description": ""}},                  # a row with no description
])
def test_a_resolved_episode_with_no_synopsis_has_none_drawn(settings_client, tmp_path, edits):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path)
    _stories(verify_file, **edits)
    resp = client.get("/verify/77?show=all")
    assert resp.status_code == 200
    first = _file_rows(_text(resp), 1000)[0]
    assert _synopses(_cell(first, "Resolved")) == []
    assert len(_synopses(_cell(first, "Title"))) == 1


# ── a still's raw correlations ───────────────────────────────────────────────


def _two(verify_file, still):
    """Season 2: 2x19 looks like 2x44 by its still, which is `still`; 2x44 is on a file of its own."""
    rows = [_row(219, "2x19", 1219, v.LOOKS_LIKE, "2x44", 244, still=still),
            _row(244, "2x44", 1244)]
    _season(verify_file, rows, number=2)


def _percentages(markup):
    text = re.sub(r"<[^>]+>", " ", markup)
    return sorted(int(n) for n in re.findall(r"(-?\d+)%", text))


def _still_li(row):
    """The Still column's hover, its lines joined."""
    return "\n".join(_tip(_cell(row, "Still")))


def _raw_still(**more):
    return {"verdict": v.LOOKS_LIKE, "other": "2x44", "own": 4.0, "best": 12.5, "sure": True, **more}


def test_a_still_is_drawn_as_the_percentages_it_correlated_at_and_not_as_z_scores(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path, lambda f: _two(
        f, _raw_still(own_raw=0.49, best_raw=0.42, home_raw=1.0)))
    (row,) = _rows(_text(client.get("/verify/77?show=all")), 'name="move" value="1219"')
    li = _still_li(row)
    assert _percentages(li) == [42, 49, 100]
    assert "12.5" not in li and "4.0" not in li, "no z score where the percentages are"


def test_each_correlation_that_is_known_is_drawn_and_one_that_is_not_is_left_out(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path, lambda f: _two(
        f, _raw_still(own_raw=0.49, best_raw=0.42, home_raw=None)))
    (row,) = _rows(_text(client.get("/verify/77?show=all")), 'name="move" value="1219"')
    assert _percentages(_still_li(row)) == [42, 49]
    _two(verify_file, _raw_still(own_raw=None, best_raw=0.42, home_raw=0.97))
    (row,) = _rows(_text(client.get("/verify/77?show=all")), 'name="move" value="1219"')
    assert _percentages(_still_li(row)) == [42, 97]
    _two(verify_file, _raw_still(own_raw=-0.03, best_raw=0.5, home_raw=0.6))
    (row,) = _rows(_text(client.get("/verify/77?show=all")), 'name="move" value="1219"')
    assert _percentages(_still_li(row)) == [-3, 50, 60]


def test_a_result_written_before_the_fields_existed_is_drawn_as_its_z_scores(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path, lambda f: _two(f, _raw_still()))
    (row,) = _rows(_text(client.get("/verify/77?show=all")), 'name="move" value="1219"')
    li = _still_li(row)
    assert _percentages(li) == [] and len(li.split("\n")) == 2, "the filed episode's and the suggested one's"
    assert li.split("\n")[1].startswith("2x44")


def test_a_match_is_drawn_with_the_files_own_percentage_and_the_best_other(settings_client, tmp_path):  # noqa: F811
    still = {"verdict": v.MATCHES, "other": None, "own": 9.0, "best": 1.5, "sure": True,
             "own_raw": 0.88, "best_raw": 0.31, "home_raw": None}
    client, _, verify_file = _setup(settings_client, tmp_path, lambda f: _season(
        f, [_row(244, "2x44", 1244, still=still)], number=2))
    (row,) = _by_episode(_text(client.get("/verify/77?show=all")), "2x44")
    assert _percentages(_still_li(row)) == [31, 88]


def test_a_rival_turned_down_for_a_shared_picture_is_said_so_apart_from_one_that_was_not(settings_client, tmp_path):  # noqa: F811
    client, _, verify_file = _setup(settings_client, tmp_path, lambda f: None)

    def cell(shared):
        _two(verify_file, {**_raw_still(own_raw=0.49, best_raw=0.42, home_raw=0.42), "shared": shared,
                           "verdict": v.CANT_TELL, "other": None})
        (row,) = _by_episode(_text(client.get("/verify/77?show=all")), "2x19")
        return _cell(row, "Still")
    assert cell(True) != cell(False)


# ── the reader keeps the new fields ──────────────────────────────────────────


def test_the_reader_keeps_the_correlations_as_floats_and_the_flag_and_drops_what_is_not_one(tmp_path):
    path = state.results_path(tmp_path / ".verify.json", 77)
    mixed = {"own_raw": 0.5, "best_raw": 1, "home_raw": "0.9", "shared": 1}
    _season(tmp_path / ".verify.json", [_row(219, "2x19", 1219, still={**_raw_still(), **mixed})], number=2)
    (row,) = state.read_results(path)["seasons"][2]["episodes"]
    still = row["still"]
    assert (still["own_raw"], still["best_raw"], still["home_raw"], still["shared"]) == (0.5, 1.0, None, False)
    assert type(still["best_raw"]) is float
    for bad in (1.5, -1.5, float("inf"), True, None, [0.5], "x"):
        _season(tmp_path / ".verify.json", [_row(219, "2x19", 1219, still={**_raw_still(), "own_raw": bad})],
                number=2)
        (row,) = state.read_results(path)["seasons"][2]["episodes"]
        assert row["still"]["own_raw"] is None, bad
    _season(tmp_path / ".verify.json", [_row(219, "2x19", 1219, still={**_raw_still(), "shared": True})],
            number=2)
    (row,) = state.read_results(path)["seasons"][2]["episodes"]
    assert row["still"]["shared"] is True


def test_a_result_with_none_of_the_new_fields_reads_them_as_missing(tmp_path):
    path = state.results_path(tmp_path / ".verify.json", 77)
    _season(tmp_path / ".verify.json", [_row(219, "2x19", 1219, still=_raw_still())], number=2)
    (row,) = state.read_results(path)["seasons"][2]["episodes"]
    assert (row["still"]["own_raw"], row["still"]["best_raw"], row["still"]["home_raw"]) == (None, None, None)
    assert row["still"]["shared"] is False


def test_an_episodes_title_and_synopsis_span_the_evidence_columns(settings_client, tmp_path):  # noqa: F811
    """The title and synopsis are a row of their own above the evidence, from Resolved Episode to
    the last column; the Episode cell spans both rows."""
    client, _, _ = _setup(settings_client, tmp_path)
    page = _page(client)
    table = page.split('<table class="verify">', 1)[1]
    heads = [h for h in re.findall(r"<th[^>]*>(.*?)</th>", table.split("</thead>", 1)[0]) if "<input" not in h]
    (title,) = re.findall(r'<tr class="ep-title[^"]*">(.*?)</tr>', table, re.S)[:1]
    (span,) = re.findall(r'<td class="synopsis-cell" colspan="(\d+)"', title)
    assert int(span) == len(heads) - 1, "every column but Episode"
    assert re.search(r'<td class="title-cell" rowspan="2" data-label="Episode">', title)
    evidence = re.search(r'<tr class="ep-data">(.*?)</tr>', table, re.S).group(1)
    assert len(re.findall(r"<td", evidence)) == int(span)
