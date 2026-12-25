"""The clip/episode cutoff.

A fixed 600s floor is meaningless across a library: it's right for a half-hour
panel show and it rejected all 43 episodes of xkcd's What If?, which runs about
three minutes. So an unset min_duration is now derived from how long the
source's videos actually are — see runner._derive_floor.

The medians below are the real ones, measured off the configured channels:
xkcd's What If? 195s, Superwog 264s, Tom Scott 1156s, Planet America 1881s.
"""

from __future__ import annotations

import pytest
from helpers import candidate, episode

from reefarr import matcher
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.runner import DEFAULT_MIN_DURATION, Plan, Runner, _derive_floor
from test_probecache import make_runner


def _cands(durations) -> list:
    return [candidate(ident=f"v{i}", duration=d) for i, d in enumerate(durations)]


def _spec(min_duration=None, check_air_date=False) -> SeriesSpec:
    return SeriesSpec(
        tvdb_id=1,
        sources=[SourceSpec(type="youtube", options={"url": "https://example.invalid"})],
        min_duration=min_duration,
        check_air_date=check_air_date,
    )


# ── _derive_floor ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("name, durations, expected", [
    # half the lower quartile, clamped — measured distributions, 8 samples each
    ("xkcd's What If?", [159, 168, 173, 184, 195, 210, 255, 407], 85),
    ("Superwog", [52, 214, 232, 264, 300, 438, 900, 1386], 109),   # its 52s Short fails this
    ("Tom Scott", [101, 352, 600, 1156, 1200, 1521, 1800, 1925], 207),
    ("Planet America", [51, 1755, 1800, 1881, 1900, 1921, 2000, 2991], 600),  # capped
])
def test_derived_floor_matches_the_shape_of_the_channel(name, durations, expected):
    assert _derive_floor(_cands(durations)) == expected


@pytest.mark.parametrize("duration", [210, 250, 275])
def test_a_wide_catalogues_short_end_is_not_mistaken_for_promos(duration):
    """Tom Scott runs 3 to 32 minutes. Anchoring on his median rejected these
    three real videos; anchoring on the quartile doesn't."""
    floor = _derive_floor(_cands([101, 352, 600, 1156, 1200, 1521, 1800, 1925]))
    assert duration > floor


def test_derived_floor_never_exceeds_the_old_fixed_default():
    """Capped, so this can only turn a false rejection into a pass — a very long
    show can't end up stricter than it was before any of this existed."""
    assert _derive_floor(_cands([7200] * 8)) == DEFAULT_MIN_DURATION


def test_derived_floor_never_goes_low_enough_to_wave_shorts_through():
    assert _derive_floor(_cands([20, 25, 30, 35, 40, 45, 50, 55])) == 60


def test_too_few_durations_to_be_honest_about_derives_nothing():
    assert _derive_floor(_cands([180, 190, 200, 210])) is None


def test_candidates_without_durations_are_not_samples():
    assert _derive_floor([candidate(ident=f"v{i}", duration=None) for i in range(8)]) is None


# ── which floor wins ─────────────────────────────────────────────────────────


def test_config_min_duration_beats_anything_derived():
    """A number somebody typed is a judgement about their show, not a guess."""
    floor, why = Runner._duration_floor(_spec(min_duration=600), Plan(duration_floor=60))
    assert (floor, why) == (600, "min_duration")


def test_derived_floor_is_used_when_config_says_nothing():
    floor, why = Runner._duration_floor(_spec(), Plan(duration_floor=60))
    assert floor == 60
    assert "derived" in why


def test_falls_back_to_the_default_when_nothing_could_be_derived():
    floor, why = Runner._duration_floor(_spec(), Plan())
    assert (floor, why) == (DEFAULT_MIN_DURATION, "default")


# ── the floor as _fulfil applies it ──────────────────────────────────────────


def test_a_three_minute_episode_survives_a_three_minute_show(tmp_path, ydl):
    """The bug this all came from: What If? S2026E01, 196s, rejected by a 600s
    floor it never should have been measured against."""
    runner = make_runner(tmp_path)
    ep = episode(season=2026, number=1, title="How long would you survive with no DNA?", air="2026-01-08")
    cand = candidate(source="youtube", ident="s3oLIDaElaE", duration=196, resolved=True,
                     title="How long would you survive with no DNA?", air="2026-01-08")

    plan = Plan(assignments={ep.id: (cand, "title-exact")}, listed=40, duration_floor=60)
    result = runner._fulfil(_spec(), "xkcd's What If?", ep, plan)

    assert result.status == "dry-run"


def test_a_promo_clip_is_still_rejected_and_says_what_by(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode()
    cand = candidate(source="youtube", ident="promo", duration=45, resolved=True, air="2026-08-17")

    plan = Plan(assignments={ep.id: (cand, "title-exact")}, listed=40, duration_floor=473)
    result = runner._fulfil(_spec(), "Planet America", ep, plan)

    assert result.status == "rejected"
    assert "45s" in result.detail and "473s" in result.detail
    assert "derived" in result.detail


def test_rejection_names_min_duration_when_that_is_what_did_it(tmp_path, ydl):
    runner = make_runner(tmp_path)
    ep = episode()
    cand = candidate(source="youtube", ident="short", duration=196, resolved=True, air="2026-08-17")

    plan = Plan(assignments={ep.id: (cand, "title-exact")}, listed=40, duration_floor=60)
    result = runner._fulfil(_spec(min_duration=600), "Planet America", ep, plan)

    assert result.status == "rejected"
    assert "min_duration" in result.detail


# ── which matches earn the wider date window ─────────────────────────────────


def test_only_an_exact_title_match_widens_the_date_window(tmp_path):
    runner = make_runner(tmp_path, title_match_drift_days=14)

    # later is unbounded on purpose — catch-up publication has no honest cap
    assert runner._drift("title-exact") == matcher.Drift(earlier=14, later=None)
    # everything else keeps the plain upload-lag window
    for strategy in ("title-fuzzy:0.91", "air-date", "air-date-approx", "episode-hint", ""):
        assert runner._drift(strategy) is None


def test_a_seven_day_tvdb_offset_survives_an_exact_title_match(tmp_path, ydl):
    """The Tom Scott case, end to end through _fulfil.

    check_air_date has to be on for this to be about anything: the drift window
    is how much slack the date gets, and a series that isn't consulting the date
    has no use for slack. Tom Scott is exactly the series that would opt in —
    one upload a week, honestly dated.
    """
    runner = make_runner(tmp_path, title_match_drift_days=14)
    ep = episode(season=2026, number=22, title="How do you keep 8,995 codebreakers secret?",
                 air="2026-08-17")
    cand = candidate(source="youtube", ident="tsvid", duration=900, resolved=True,
                     title="How do you keep 8,995 codebreakers secret?", air="2026-08-24")
    spec = _spec(check_air_date=True)

    plan = Plan(assignments={ep.id: (cand, "title-exact")}, listed=40, duration_floor=207)
    assert runner._fulfil(spec, "Tom Scott", ep, plan).status == "dry-run"

    # same dates, same video, matched by a weaker key — still rejected
    plan_fuzzy = Plan(assignments={ep.id: (cand, "title-fuzzy:0.91")}, listed=40, duration_floor=207)
    rejected = runner._fulfil(spec, "Tom Scott", ep, plan_fuzzy)
    assert rejected.status == "rejected"
    assert "air date mismatch" in rejected.detail


def test_the_same_pairing_is_taken_when_the_series_is_not_checking_dates(tmp_path, ydl):
    """The default, and the reason it changed. A fuzzy match on a date the source
    never meant as a broadcast date is refused only while somebody is still
    treating that date as evidence."""
    runner = make_runner(tmp_path, title_match_drift_days=14)
    ep = episode(season=2026, number=22, title="How do you keep 8,995 codebreakers secret?",
                 air="2026-08-17")
    cand = candidate(source="youtube", ident="tsvid", duration=900, resolved=True,
                     title="How do you keep 8,995 codebreakers secret?", air="2026-08-24")

    plan = Plan(assignments={ep.id: (cand, "title-fuzzy:0.91")}, listed=40, duration_floor=207)

    assert runner._fulfil(_spec(), "Tom Scott", ep, plan).status == "dry-run"


# ── the parse check's second attempt ─────────────────────────────────────────


class _PickySonarr:
    """Sonarr's parser, as it really behaves on a placeholder title: a trailing
    "Episode 11" is read as absolute episode 11 and the SxxExx is discarded."""

    def __init__(self):
        self.asked: list[str] = []

    def parse(self, stem: str) -> dict:
        self.asked.append(stem)
        if "Episode 11" in stem:
            return {"episodes": []}
        return {"episodes": [{"seasonNumber": 2019, "episodeNumber": 11}]}


def _placeholder_case(tmp_path):
    runner = make_runner(tmp_path)
    runner.verify_parse = True
    runner.sonarr = _PickySonarr()
    ep = episode(season=2019, number=11, title="Episode 11", air="2019-08-17")
    cand = candidate(source="youtube", ident="v1", duration=1800, resolved=True, air="2019-08-17")
    plan = Plan(assignments={ep.id: (cand, "title-exact")}, listed=40, duration_floor=60)
    return runner, ep, plan


def test_a_title_that_breaks_the_parse_is_dropped_and_retried(tmp_path, ydl):
    runner, ep, plan = _placeholder_case(tmp_path)

    result = runner._fulfil(_spec(), "Planet America", ep, plan)

    assert result.status == "dry-run"
    assert result.release == "Planet America - S2019E11 [WEBDL-720p][AAC 2.0][h264]-youtube"


def test_the_retry_only_costs_a_request_when_the_first_name_failed(tmp_path, ydl):
    runner, ep, plan = _placeholder_case(tmp_path)
    runner._fulfil(_spec(), "Planet America", ep, plan)

    # naming already drops the placeholder, so the good name is asked first and
    # no second request is needed at all
    assert len(runner.sonarr.asked) == 1


def test_still_a_parse_mismatch_when_dropping_the_title_does_not_help(tmp_path, ydl):
    class _AlwaysNo:
        @staticmethod
        def parse(stem):
            return {"episodes": [{"seasonNumber": 1, "episodeNumber": 4}]}

    runner = make_runner(tmp_path)
    runner.verify_parse = True
    runner.sonarr = _AlwaysNo()
    ep = episode(season=2019, number=11, title="A Real Title", air="2019-08-17")
    cand = candidate(source="youtube", ident="v1", duration=1800, resolved=True, air="2019-08-17")
    plan = Plan(assignments={ep.id: (cand, "title-exact")}, listed=40, duration_floor=60)

    result = runner._fulfil(_spec(), "Planet America", ep, plan)

    assert result.status == "parse-mismatch"
    assert "S01E04" in result.detail


# ── "no source has it" vs "we never looked" ──────────────────────────────────


def test_no_match_says_so_plainly_when_sources_did_list_things(tmp_path, ydl):
    runner = make_runner(tmp_path)
    result = runner._fulfil(_spec(), "Show", episode(), Plan(listed=40))

    assert result.status == "no-match"
    assert result.detail == "no source has it"


def test_no_match_owns_up_when_nothing_was_ever_listed(tmp_path, ydl):
    """The bare-channel-URL case: 0 candidates is not evidence nobody has it."""
    result = make_runner(tmp_path)._fulfil(_spec(), "Show", episode(), Plan(listed=0))

    assert result.status == "no-match"
    assert "0 candidates" in result.detail
    assert "source URL" in result.detail
