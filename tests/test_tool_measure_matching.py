"""tools/measure_matching.py: the counts that decided two matching changes.

The tool runs on a real config, read-only, and what it reports is only worth anything if its two
rules say what they claim, if its date tie is exactly the date pass's own choice, and if
watching the passes changes nothing they decide. These hold it to that, and run it once
end to end through the real Runner._plan against a fake Sonarr and a fake listing.
"""

from __future__ import annotations

import importlib.util
import io
import sys
from pathlib import Path

import pytest

import reefarr.config as config_mod
from reefarr import matcher
from reefarr.sources.iview import IviewSource

from helpers import candidate, episode

_PATH = Path(__file__).resolve().parent.parent / "tools" / "measure_matching.py"
_spec = importlib.util.spec_from_file_location("measure_matching", _PATH)
tool = importlib.util.module_from_spec(_spec)
# registered first, as an import would: a dataclass looks its module up while it is made
sys.modules["measure_matching"] = tool
_spec.loader.exec_module(tool)


# ── the sibling rule ────────────────────────────────────────────────────────


@pytest.mark.parametrize("ep, cand, kind", [
    ("Part 1", "Part 2", "number"),
    ("The Siege Part 1", "The Siege Part 2", "number"),
    ("Chapter 1: The Siege", "Chapter 2: The Siege", "number"),
    ("The Siege, Part One", "The Siege, Part Two", "number"),
    ("Volume II", "Volume III", "number"),
    ("2025 Year in Review", "2026 Year in Review", "number"),
    ("Rescue", "Rescue 2", "added"),
    ("Rescue 2", "Rescue", "added"),
    ("Rescue", "Rescue Part 2", "added"),
    ("The Rescue", "The 2 Rescue", "added"),
])
def test_a_sibling_is_named_by_how_it_differs(ep, cand, kind):
    assert tool.sibling(ep, cand) == kind


@pytest.mark.parametrize("ep, cand", [
    ("Part One", "Part 1"),              # the same number, spelt two ways
    ("The Siege Part 1", "The Siege Part 1"),
    ("Mars", "Venus"),
    ("Rescue", "Rescue Mission"),        # a word more, not a number
    ("Rescue", "Rescue Part"),           # a label alone is no number
    ("Rescue", "Rescue 2 Mission"),      # a number and a word more is a different title
    ("Part 1 The Siege", "Part 2 The Storm"),  # a number and a word differ
    ("", "Part 2"),
    (None, "Part 2"),
    ("Part 1", None),
])
def test_what_isnt_a_sibling_isnt(ep, cand):
    assert tool.sibling(ep, cand) is None


def test_a_label_on_one_side_only_comes_off_first_as_the_fuzzy_pass_takes_it():
    """comparable() drops "Chapter 3:" from the side that has it when the other has none,
    so "Chapter 3: Rescue" against "Rescue 2" is "Rescue" against "Rescue 2"."""
    assert tool.sibling("Chapter 3: Rescue", "Rescue 2") == "added"


@pytest.mark.parametrize("token, value", [("7", 7), ("seven", 7), ("vii", 7), ("seventh", 7),
                                          ("twenty", 20), ("xx", 20), ("word", None),
                                          ("i", 1), ("zero", 0), ("0", 0), ("1234567", None)])
def test_a_number_is_digits_a_word_or_a_numeral(token, value):
    assert tool.number(token) == value


# ── the date tie ────────────────────────────────────────────────────────────


def _dated(ident, title=None, air="2026-10-01", duration=1800, **kw):
    return candidate(ident=ident, title=title, air=air, duration=duration, **kw)


def test_the_tie_holds_the_one_date_match_takes():
    ep = episode(title="Mars", air="2026-10-01")
    cands = [_dated("A"), _dated("B", duration=2700), _dated("C", air="2026-10-02")]

    taken, _ = matcher.date_match(ep, cands)
    tie = tool.date_ties(ep, cands)

    assert taken in tie
    assert [c.id for c in tie] == ["A", "B"]


def test_a_title_that_contradicts_the_episode_is_no_part_of_the_tie():
    """date_match's own `usable` filter, held to: a candidate whose real title has nothing
    in common with the episode's is not one it could take."""
    ep = episode(title="The Mars Rover", air="2026-10-01")
    cands = [_dated("A", title="The Mars Rover"), _dated("B", title="Knitting For Beginners")]

    assert [c.id for c in tool.date_ties(ep, cands)] == ["A"]
    assert matcher.date_match(ep, cands)[0].id == "A"


def test_a_candidate_that_states_another_number_is_no_part_of_the_tie():
    ep = episode(season=1, number=5, title="Mars", air="2026-10-01")
    cands = [_dated("A"), _dated("B", numbering=(1, 6))]

    assert [c.id for c in tool.date_ties(ep, cands)] == ["A"]


def test_an_episode_with_no_date_has_no_tie():
    assert tool.date_ties(episode(air=None), [_dated("A"), _dated("B")]) == []


@pytest.mark.parametrize("tied, twice", [
    ([_dated("A", title="Mars"), _dated("B", title="Mars")], True),
    ([_dated("A", title="Mars"), _dated("B", title="Mars", duration=1850)], True),
    ([_dated("A", title="Mars"), _dated("B", title="Mars", duration=1900)], False),
    ([_dated("A", title="Mars"), _dated("B", title="Venus")], False),
    ([_dated("A"), _dated("B")], True),                     # no titles, one length
    ([_dated("A", duration=None), _dated("B", duration=None)], True),
])
def test_one_video_twice_is_one_length_and_one_title(tied, twice):
    assert tool.one_video_twice(tied) is twice


# ── the reach, a source at a time ───────────────────────────────────────────


def test_one_video_in_each_of_two_sources_on_the_day_is_no_tie():
    """Planet America on iview and on YouTube the same day: _plan asks one source at a
    time, so the two never compete, and the first answers."""
    ep = episode(title="Mars", air="2026-10-01")

    _, ties = tool.reach([ep], [[_dated("A")], [_dated("B")]], 0.82)

    assert ties == []


def test_two_videos_in_one_source_on_the_day_are_a_tie():
    ep = episode(title="Mars", air="2026-10-01")

    _, ties = tool.reach([ep], [[_dated("A"), _dated("B", duration=2700)]], 0.82)

    assert [(e.title, [c.id for c in tie]) for e, tie in ties] == [("Mars", ["A", "B"])]


def test_the_first_source_with_the_day_answers_for_it():
    ep = episode(title="Mars", air="2026-10-01")

    _, ties = tool.reach([ep], [[_dated("A")], [_dated("B"), _dated("C")]], 0.82)

    assert ties == []


def test_a_source_with_nothing_on_the_day_passes_to_the_next():
    ep = episode(title="Mars", air="2026-10-01")

    _, ties = tool.reach([ep], [[_dated("A", air="2026-09-01")], [_dated("B"), _dated("C")]], 0.82)

    assert [[c.id for c in tie] for _, tie in ties] == [["B", "C"]]


def test_an_exact_title_in_an_earlier_source_ends_the_search_before_any_fuzzy_pick():
    ep = episode(title="Part 1", air=None)

    hits, _ = tool.reach([ep], [[_dated("A", title="Part 1", air=None)],
                                [_dated("B", title="Part 2", air=None)]], 0.82)

    assert hits == []


def test_the_first_sources_fuzzy_pick_is_the_one_counted():
    ep = episode(title="Part 1", air=None)

    hits, _ = tool.reach([ep], [[_dated("A", title="Mars", air=None)],
                                [_dated("B", title="Part 2", air=None)]], 0.82)

    assert [(e.title, c.id, kind) for e, c, kind in hits] == [("Part 1", "B", "number")]


def test_a_fuzzy_pick_that_isnt_a_sibling_ends_the_search_too():
    ep = episode(title="The Siege Part 1", air=None)

    first = [_dated("A", title="The Siege Part 1 HD", air=None)]   # a fuzzy pick, not exact
    assert matcher.fuzzy_match(ep, first, 0.82) is not None

    hits, _ = tool.reach([ep], [first, [_dated("B", title="The Siege Part 2", air=None)]], 0.82)

    assert hits == []


# ── watching changes nothing it watches ─────────────────────────────────────


def test_watching_records_each_claim_and_returns_what_the_pass_returns():
    claims = tool.Claims()
    ep = episode(title="Part 1", air="2026-10-01")
    cands = [_dated("A", title="Part 2", air=None)]
    expected = matcher.fuzzy_match(ep, cands, 0.82)

    with tool.watching(claims):
        got = matcher.fuzzy_match(ep, cands, 0.82)

    assert got == expected
    assert [(e.title, c.id, kind) for e, c, _, kind in claims.fuzzy] == [("Part 1", "A", "number")]


def test_watching_records_an_exact_date_claim_with_its_tie_and_not_an_approximate_one():
    claims = tool.Claims()
    ep = episode(title="Mars", air="2026-10-01")

    with tool.watching(claims):
        matcher.date_match(ep, [_dated("A"), _dated("B")])
        matcher.date_match(episode(title="Venus", air="2026-10-01"),
                           [_dated("C", air="2026-10-02")])

    assert [(e.title, c.id, [t.id for t in tie]) for e, c, tie in claims.dated] == \
        [("Mars", "A", ["A", "B"])]


def test_watching_puts_the_passes_back():
    fuzzy, dated = matcher.fuzzy_match, matcher.date_match

    with pytest.raises(RuntimeError):
        with tool.watching(tool.Claims()):
            raise RuntimeError

    assert (matcher.fuzzy_match, matcher.date_match) == (fuzzy, dated)


# ── a number on a placeholder title ─────────────────────────────────────────


def test_a_placeholders_claims_are_counted_with_what_each_question_refuses():
    """Season 7 of the recorded case: Cook Islands is named for S07E10 and numbered S07E08, a
    placeholder, so both questions refuse it. "Season 7 Ep 3" names nothing TVDB has: the veto refuses
    it for Cook Islands' sake, and its own title doesn't."""
    eps = [episode(season=7, number=n, title=t, ident=n) for n, t in
           [(3, "Episode 3"), (8, "Episode 8"), (9, "Episode 9"), (10, "Cook Islands")]]
    eight = candidate(ident="a", title="Bondi Vet Season 7 Ep 8 Cook Islands")
    three = candidate(ident="b", title="Bondi Vet Season 7 Ep 3")
    got = tool.placeholder_claims(eps, [[], [eight, three]], "Bondi Vet", 0.82)
    assert [(e.number, c.id, veto, own) for e, c, veto, own in got] == [
        (3, "b", True, False), (8, "a", True, True)]
    # a channel of labels alone shows nothing, and the first source that has a claim answers
    other = candidate(ident="c", title="Bondi Vet Season 7 Ep 3")
    got = tool.placeholder_claims(eps, [[three], [other, eight]], "Bondi Vet", 0.82)
    assert [(e.number, c.id, veto, own) for e, c, veto, own in got] == [
        (3, "b", False, False), (8, "a", True, True)]


# ── once through, end to end ────────────────────────────────────────────────


class _Sonarr:
    def __init__(self, wanted, everything):
        self._wanted, self._everything = wanted, everything
        self.asked = []

    def all_series(self):
        self.asked.append("series")
        return [{"tvdbId": 1, "id": 10, "title": "Gruen", "monitored": True,
                 "status": "continuing"},
                {"tvdbId": 2, "id": 20, "title": "Off", "monitored": False}]

    def wanted(self, series_id, *args):
        self.asked.append("wanted")
        return self._wanted

    def episodes(self, series_id):
        self.asked.append("episodes")
        return self._everything


def _config(tmp_path, monkeypatch):
    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: {
        "sonarr": {"url": "http://sonarr.invalid"},
        "series": [{"tvdb_id": 1, "sources": [{"type": "iview", "show": "gruen"}]},
                   {"tvdb_id": 2, "sources": [{"type": "iview", "show": "off"}]},
                   {"tvdb_id": 3, "sources": [{"type": "iview", "show": "gone"}]}]})
    path = tmp_path / "config.yml"
    path.write_text("safe_load is stubbed", encoding="utf-8")
    return config_mod.Config.load(path)


def test_once_through_counts_what_the_real_passes_claim(tmp_path, monkeypatch):
    listing = [
        candidate(ident="LE1", title="Part 2", air=None),
        candidate(ident="LE2", title=None, air="2026-10-01", duration=1500),
        candidate(ident="LE3", title=None, air="2026-10-01", duration=2700),
    ]
    monkeypatch.setattr(IviewSource, "enumerate", lambda self, limit: [
        dataclass_copy(c) for c in listing])

    def probe(self, cand):
        raise AssertionError("probed: the tool asks the platform nothing per video")

    monkeypatch.setattr(IviewSource, "resolve", probe)
    wanted = [episode(season=1, number=1, title="Part 1", air=None, ident=1),
              episode(season=1, number=3, title="Mars", air="2026-10-01", ident=3)]
    everything = wanted + [episode(season=1, number=2, title="Part 2", air="2026-09-01",
                                   ident=2, has_file=True)]
    sonarr = _Sonarr(wanted, everything)
    out = io.StringIO()

    assert tool.main([], out, config=_config(tmp_path, monkeypatch), sonarr=sonarr) == 0

    said = out.getvalue()
    assert "Gruen (tvdb 1): 2 missing, 3 listed" in said
    assert "this cycle: 1 fuzzy claim(s), the veto refusing 1; 1 date claim(s), 1 of them a tie" in said
    assert 'S01E01 "Part 1" <- "Part 2" (title-fuzzy:0.83, number)' in said
    assert "S01E03 \"Mars\" 2026-10-01: took - of 2, different videos" in said
    assert "series measured: 1; not in Sonarr or unmonitored: 2; couldn't be measured: 0" in said
    assert "the veto would refuse 1 (1 a different number, 0 a number more)" in said
    assert "1 of them a tie (0 one video twice, 1 different videos)" in said
    # the reach: Part 1's fuzzy pick is still Part 2 (a sibling); Part 2 has its own title
    assert "finding 1, reach over 3 episodes: 1 whose fuzzy pick is a sibling" in said
    assert "finding 11c, reach: 1 episode(s) with a tie on their air date" in said
    assert "finding 3, reach: 0 episode(s) with a placeholder title claimed by a number" in said
    assert set(sonarr.asked) <= {"series", "wanted", "episodes"}


def test_once_through_writes_nothing(tmp_path, monkeypatch):
    """The container mounts config/ read-only; this holds the code to it as well. Every file
    under the config's directory is what it was."""
    monkeypatch.setattr(IviewSource, "enumerate", lambda self, limit: [
        candidate(ident="LE1", title="Part 2", air=None)])
    cfg = _config(tmp_path, monkeypatch)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}

    tool.main([], io.StringIO(), config=cfg,
              sonarr=_Sonarr([episode(season=1, number=1, title="Part 1", air=None, ident=1)], []))

    assert {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()} == before


def test_cached_only_lists_nothing(tmp_path, monkeypatch):
    def refuse(self, limit):
        raise AssertionError("listed with --cached-only")

    monkeypatch.setattr(IviewSource, "enumerate", refuse)
    out = io.StringIO()

    tool.main(["--cached-only"], out, config=_config(tmp_path, monkeypatch),
              sonarr=_Sonarr([episode(season=1, number=1, title="Part 1", air=None, ident=1)], []))

    assert "Gruen (tvdb 1): 1 missing, 0 listed" in out.getvalue()


def test_one_series_that_raises_is_counted_and_the_rest_go_on(tmp_path, monkeypatch):
    def broken(self, limit):
        raise RuntimeError("the listing broke")

    monkeypatch.setattr(IviewSource, "enumerate", broken)
    out = io.StringIO()

    tool.main([], out, config=_config(tmp_path, monkeypatch), sonarr=_Sonarr([], []))

    said = out.getvalue()
    assert "Gruen (tvdb 1): couldn't be measured (RuntimeError)" in said
    assert "couldn't be measured: 1" in said
    assert "the listing broke" not in said


def test_only_the_series_asked_for(tmp_path, monkeypatch):
    monkeypatch.setattr(IviewSource, "enumerate", lambda self, limit: [])
    out = io.StringIO()

    tool.main(["--series", "3"], out, config=_config(tmp_path, monkeypatch), sonarr=_Sonarr([], []))

    assert "Gruen" not in out.getvalue()
    assert "series measured: 0; not in Sonarr or unmonitored: 1" in out.getvalue()


def test_no_reach_reports_this_cycle_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(IviewSource, "enumerate", lambda self, limit: [])
    out = io.StringIO()

    tool.main(["--no-reach"], out, config=_config(tmp_path, monkeypatch), sonarr=_Sonarr([], []))

    assert "reach" not in out.getvalue()


def test_a_title_is_said_on_one_line_and_cut():
    assert tool.said("a\nb") == '"a b"'
    assert tool.said("x" * 61) == '"' + "x" * 59 + '…"'
    assert tool.said("x" * 60) == '"' + "x" * 60 + '"'
    assert tool.said(None) == "-"


def dataclass_copy(cand):
    import dataclasses

    return dataclasses.replace(cand)
