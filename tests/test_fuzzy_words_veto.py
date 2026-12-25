"""fuzzy_words_veto, and a series' own fuzzy_threshold (both off unless set).

A show whose titles follow a formula crosses fuzzy_threshold (0.82) on the formula
alone, and the word that names the episode is the one that differs. Measured on 2026-11-03 against Paw Patrol's 577 TVDB titles, 10's
listing gave 65 fuzzy picks, very nearly all another episode; with the veto, 1, which
is the same episode ("Pups Save the Bay" <- "Pups Save A Bay").
"""

from __future__ import annotations

import pytest

from helpers import candidate, episode

from reefarr import matcher
from reefarr.config import Config, _series_threshold
from reefarr.runner import Plan


@pytest.mark.parametrize("ep_title, cand_title", [
    ("Pups Save the Bears", "Pups Save The Beavers"),        # two words, 0.83 apart
    ("Pups Save a Lonely Ghost", "Pups Save A Ghost"),       # a word the video lacks
    ("Pups Save a Drive-In", "Pups Save A Friend"),
    ("Merpups Save the Turbots", "Pups Save The Turbots"),
])
def test_a_word_of_the_episodes_the_video_lacks_differs(ep_title, cand_title):
    assert matcher.words_differ(ep_title, cand_title)


@pytest.mark.parametrize("ep_title, cand_title", [
    ("Pups Save the Bay", "Pups Save A Bay"),                 # only stopwords differ
    ("The Colour of Magic", "The Color of Magic"),            # one word spelt two ways
    ("Puppy Rescue", "Puppy Rescue | Some Show | HD"),        # the uploader's decoration
    ("", "Anything"),
])
def test_the_same_words_or_more_on_the_videos_side_do_not(ep_title, cand_title):
    assert not matcher.words_differ(ep_title, cand_title)


def test_the_fuzzy_pass_skips_what_the_veto_refuses_only_when_asked():
    ep = episode(title="Pups Save the Bears", air=None)
    wrong = candidate(source="tenplay", ident="w", title="Pups Save The Beavers")

    assert matcher.fuzzy_match(ep, [wrong], 0.82) is not None
    assert matcher.fuzzy_match(ep, [wrong], 0.82, words_veto=True) is None


def test_the_veto_lets_the_next_best_through():
    ep = episode(title="Pups Save the Bay", air=None)
    cands = [candidate(source="tenplay", ident="w", title="Pups Save A Bat"),
             candidate(source="tenplay", ident="r", title="Pups Save A Bay")]

    hit = matcher.fuzzy_match(ep, cands, 0.82, words_veto=True)

    assert hit is not None and hit[0].id == "r"


# ── the runner ─────────────────────────────────────────────────────────────


def _runner(tmp_path, **cfg):
    from test_probecache import make_runner
    runner = make_runner(tmp_path, max_probes_per_run=0)
    for name, value in cfg.items():
        setattr(runner.cfg, name, value)
    return runner


def _planned(tmp_path, ydl, spec_threshold=None, spec_veto=None, **cfg):
    from reefarr.config import SeriesSpec, SourceSpec
    spec = SeriesSpec(tvdb_id=1, fuzzy_threshold=spec_threshold, fuzzy_words_veto=spec_veto, sources=[
        SourceSpec(type="youtube", options={"url": "https://www.youtube.com/playlist?list=PLa"})])
    ydl.queue.append({"entries": [{"id": "v1", "title": "Pups Save The Beavers", "duration": 1300,
                                   "url": "https://www.youtube.com/watch?v=v1"}]})
    ep = episode(title="Pups Save the Bears", air=None, ident=7)
    runner = _runner(tmp_path, **cfg)
    return runner._plan(spec, [ep], "Paw Patrol"), ep


def test_the_runner_passes_the_switch(tmp_path, ydl):
    plan, ep = _planned(tmp_path, ydl, fuzzy_words_veto=True)
    assert ep.id not in plan.assignments


def test_off_the_formula_title_is_taken(tmp_path, ydl):
    plan, ep = _planned(tmp_path, ydl, fuzzy_words_veto=False)
    assert ep.id in plan.assignments


def test_a_series_own_threshold_is_the_bar_it_is_held_to(tmp_path, ydl):
    plan, ep = _planned(tmp_path, ydl, spec_threshold=0.97)
    assert plan.fuzzy_threshold == 0.97
    assert ep.id not in plan.assignments


def test_without_one_it_is_config_ymls(tmp_path, ydl):
    plan, _ = _planned(tmp_path, ydl, fuzzy_threshold=0.9)
    assert plan.fuzzy_threshold == 0.9


def test_the_no_source_row_names_the_bar_the_series_was_held_to(tmp_path, ydl):
    runner = _runner(tmp_path)
    plan = Plan(fuzzy_threshold=0.97, nearest={7: ("Pups Save The Beavers", 0.95)}, listed=1)
    detail = runner._no_source_has_it(plan, episode(title="Pups Save the Bears", ident=7))
    assert "fuzzy_threshold 0.97" in detail


@pytest.mark.parametrize("value, taken", [(None, None), (0.9, 0.9), (1, 1)])
def test_a_series_threshold_reads_as_the_top_level_one_does(value, taken):
    assert _series_threshold(value, "series 1") == taken


@pytest.mark.parametrize("value", [1.5, -0.1, "high"])
def test_one_out_of_range_is_refused_by_where_it_is(value):
    with pytest.raises(SystemExit, match="series 1: fuzzy_threshold"):
        _series_threshold(value, "series 1")


def test_the_veto_is_off_by_default():
    assert Config.__dataclass_fields__["fuzzy_words_veto"].default is False


# ── the series form, which can't show a series' own threshold ───────────────


def test_the_form_refuses_to_save_over_a_series_threshold_it_cant_show():
    from reefarr import web
    entry = {"tvdb_id": 272472, "fuzzy_threshold": 0.95,
             "sources": [{"type": "tenplay", "show": "paw-patrol"}]}

    said = web._form_refusal(entry)

    assert said is not None and "fuzzy_threshold" in said, "refused, naming the key a save would drop"
    assert not any(ch.isdigit() for ch in said), "as the series' own key, not one of its sources'"


def test_an_entry_with_only_the_forms_own_keys_is_not_refused():
    from reefarr import web
    assert web._form_refusal({"tvdb_id": 1, "note": "x", "check_air_date": True,
                              "sources": [{"type": "iview", "show": "gruen"}]}) is None


@pytest.mark.parametrize("ep_title, cand_title", [
    ("The Zip Line of Doom", "The Zipline of Doom"),
    ("The Rain Dance Badge", "The Raindance Badge"),
    ("Cat-astrophe", "Catastrophe"),
    ("The Corridor Outside 6E", "The Corridor Outside 6 E"),
    # a title Sonarr has cut short, whose last word is a fragment
    ("Who has been implicated in the latest Epstein Files rel…",
     "Who has been implicated in the latest Epstein Files release?"),
    ("Who has been implicated in the latest Epstein Files rel...",
     "Who has been implicated in the latest Epstein Files release?"),
])
def test_one_word_written_two_ways_or_a_cut_last_word_does_not_differ(ep_title, cand_title):
    assert not matcher.words_differ(ep_title, cand_title)


def test_a_cut_title_still_differs_where_a_whole_word_does():
    assert matcher.words_differ("The Maze Badge and the…", "The Cake Badge and the Something")


def test_a_series_can_turn_the_veto_on_for_itself(tmp_path, ydl):
    plan, ep = _planned(tmp_path, ydl, spec_veto=True, fuzzy_words_veto=False)
    assert plan.words_veto is True and ep.id not in plan.assignments


def test_a_series_can_turn_it_off_where_config_yml_has_it_on(tmp_path, ydl):
    plan, ep = _planned(tmp_path, ydl, spec_veto=False, fuzzy_words_veto=True)
    assert plan.words_veto is False and ep.id in plan.assignments


@pytest.mark.parametrize("value, taken", [(None, None), (True, True), (False, False)])
def test_config_reads_a_series_own_veto(tmp_path, monkeypatch, value, taken):
    from test_config import _load
    entry = {"tvdb_id": 1, "sources": [{"type": "iview", "show": "x"}]}
    if value is not None:
        entry["fuzzy_words_veto"] = value
    cfg = _load({"sonarr": {"url": "http://sonarr.invalid"}, "series": [entry]}, tmp_path, monkeypatch)
    assert cfg.series[0].fuzzy_words_veto is taken


@pytest.mark.parametrize("value", ["true", "yes", 1, 0, [True]])
def test_a_series_veto_that_is_neither_is_refused_by_name(tmp_path, monkeypatch, value):
    """Read as off, a quoted "true" switched the top level's own veto off for that series."""
    from test_config import _load
    entry = {"tvdb_id": 272472, "fuzzy_words_veto": value, "sources": [{"type": "iview", "show": "x"}]}
    with pytest.raises(SystemExit, match="series 272472: fuzzy_words_veto has to be true or false"):
        _load({"sonarr": {"url": "http://sonarr.invalid"}, "fuzzy_words_veto": True, "series": [entry]},
              tmp_path, monkeypatch)
