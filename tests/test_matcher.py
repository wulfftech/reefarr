"""matcher.py: cheap_match's season guard, and confirm/date_match's date tolerance."""

from __future__ import annotations

import datetime as dt
import random

import pytest
from helpers import candidate, episode

from reefarr import matcher

TODAY = dt.date.today()


def _recent(days_ago: int) -> str:
    return (TODAY - dt.timedelta(days=days_ago)).isoformat()


# ── defect 1: cheap_match's hint match must not cross seasons ───────────────


def test_hint_match_does_not_cross_seasons():
    """One candidate, two seasons wanting the same episode number.

    Only the season the candidate could plausibly belong to (the recent one —
    iview's catalogue is short-lived) may claim it via hint. The stale season
    must fall through rather than silently consuming the candidate that the
    correct episode needed.
    """
    cand = candidate(source="iview", hint=23)  # unresolved: no air_date yet

    stale = episode(season=2025, number=23, air=_recent(400))
    current = episode(season=2026, number=23, air=_recent(12))

    assert matcher.cheap_match(stale, [cand]) is None
    hit = matcher.cheap_match(current, [cand])
    assert hit is not None
    assert hit[1] == "episode-hint"


def test_hint_match_rejects_resolved_candidate_from_wrong_season():
    """Once a candidate's real air date is known, that's the season signal to trust."""
    cand = candidate(source="iview", hint=23, air="2025-08-17", resolved=True)
    ep = episode(season=2026, number=23, air="2026-08-17")

    assert matcher.cheap_match(ep, [cand]) is None


def test_hint_match_still_works_for_a_recent_episode_with_no_date_evidence():
    """The common, unresolved-candidate case: still a free hint match when plausible."""
    cand = candidate(source="iview", hint=23)
    ep = episode(season=2026, number=23, air=_recent(5))

    hit = matcher.cheap_match(ep, [cand])
    assert hit is not None
    assert hit[0] is cand
    assert hit[1] == "episode-hint"


# ── defect 2: confirm()'s date check needs slack for inferred dates ─────────


def test_confirm_rejects_iview_date_mismatch():
    """iview's date is authoritative — any drift at all is a rejection."""
    cand = candidate(source="iview", air="2026-08-18", date_authoritative=True)
    ep = episode(air="2026-08-17")

    reason = matcher.confirm(ep, cand)
    assert reason is not None
    assert "air date mismatch" in reason


def test_confirm_accepts_youtube_one_day_upload_lag():
    """YouTube's date is an upload timestamp, not a broadcast promise."""
    cand = candidate(source="youtube", title="Socialist States of America?", air="2026-08-18")
    ep = episode(air="2026-08-17")

    assert matcher.confirm(ep, cand) is None


def test_confirm_still_rejects_youtube_two_week_gap():
    """Tolerance is for upload lag, not for a wrong video entirely."""
    cand = candidate(source="youtube", title="Socialist States of America?", air="2026-09-01")
    ep = episode(air="2026-08-17")

    reason = matcher.confirm(ep, cand)
    assert reason is not None
    assert "air date mismatch" in reason


# ── an exact title outvotes a wobbly TVDB date ──────────────────────────────


def test_confirm_takes_a_wider_tolerance_when_told_to():
    """Tom Scott: TVDB logs every episode exactly 7 days before its upload, and
    the titles match character for character. The title is the better evidence."""
    cand = candidate(source="youtube", title="How do you keep 8,995 codebreakers secret?",
                     air="2026-08-24")
    ep = episode(title="How do you keep 8,995 codebreakers secret?", air="2026-08-17")

    assert matcher.confirm(ep, cand) is not None          # default window rejects it
    assert matcher.confirm(ep, cand, matcher.Drift(earlier=14, later=None)) is None


def test_the_earlier_side_of_a_wider_tolerance_still_has_an_edge():
    """A video posted a month before the episode aired is not that episode."""
    cand = candidate(source="youtube", title="x", air="2026-07-18")  # 30 days early
    ep = episode(title="x", air="2026-08-17")

    assert matcher.confirm(ep, cand, matcher.Drift(earlier=14, later=None)) is not None


def test_the_later_side_can_be_unbounded_because_catch_up_is_normal():
    """iview republishes a 2019 series with this year's date on it. There is no
    honest cap for that, so an exact title match doesn't try to set one."""
    cand = candidate(source="iview", title="The Case of the Distracted Detective",
                     air="2026-08-09")
    ep = episode(title="The Case of the Distracted Detective", air="2019-06-14")

    assert matcher.confirm(ep, cand) is not None  # the default window rejects it
    assert matcher.confirm(ep, cand, matcher.Drift(earlier=14, later=None)) is None


def test_a_wider_tolerance_never_applies_to_an_authoritative_date():
    """A source claiming the date IS the broadcast doesn't get talked out of it."""
    cand = candidate(source="iview", air="2026-08-18", date_authoritative=True)
    ep = episode(air="2026-08-17")

    assert matcher.confirm(ep, cand, matcher.Drift(earlier=14, later=None)) is not None


# ── a date that was never a claim about the broadcast ───────────────────────
#
# The live case: iview publishes a season in one drop, so all seven episodes of
# Dr Karl's How Things Work S01 carry 2025-01-07 while TVDB has the weekly
# broadcast dates. The gap grows by seven days an episode — -21, -28, -35 — so
# no window passes them all and stays narrow enough to be a check on anything.


def test_the_date_check_can_be_switched_off_entirely():
    cand = candidate(source="iview", title="Cheese", air="2025-01-07")
    ep = episode(title="Cheese", air="2025-02-11")  # 35 days later

    assert matcher.confirm(ep, cand) is not None, "the default window rejects it"
    assert matcher.confirm(ep, cand, check_air_date=False) is None


def test_switching_it_off_beats_even_an_authoritative_date():
    """`drift` is overruled by an authoritative date on purpose. This is a
    different question — whether the date is evidence at all — so it isn't."""
    cand = candidate(source="iview", air="2026-08-18", date_authoritative=True)
    ep = episode(air="2026-08-17")

    assert matcher.confirm(ep, cand, check_air_date=False) is None


def test_a_whole_season_on_one_date_passes_with_the_check_off():
    """Every episode of the drop against its own weekly broadcast date."""
    published = "2025-01-07"
    for aired, title in (("2025-01-28", "Cricket Balls"),
                         ("2025-02-04", "Lollies"),
                         ("2025-02-11", "Cheese")):
        cand = candidate(source="iview", title=title, air=published)
        ep = episode(title=title, air=aired)
        assert matcher.confirm(ep, cand, check_air_date=False) is None, title


def test_drm_is_still_refused_with_the_date_check_off():
    """Nothing about an unreliable date makes an encrypted stream downloadable."""
    cand = candidate(source="curiositystream", air="2026-08-18", has_drm=True)
    ep = episode(air="2026-08-17")

    assert matcher.confirm(ep, cand, check_air_date=False) == "DRM"


def test_the_check_is_on_unless_somebody_says_otherwise():
    """The function's default and the series default point opposite ways, and
    this is the one that has to stay strict: a caller who forgot to pass it gets
    checking, not silence."""
    cand = candidate(source="youtube", title="x", air="2026-09-01")
    ep = episode(title="x", air="2026-08-17")

    assert matcher.confirm(ep, cand) is not None


# ── date_match: a matching date is not enough on its own ────────────────────
#
# Found in production, on real data. TVDB dates Tom Scott exactly 7 days early,
# so an episode with no exact-title match lands on its *neighbour's* upload and
# takes it: 11 of 13 air-date matches were the wrong video, one of them handing
# the Mars rover episode's video to the episode after it.


def test_a_matching_date_is_refused_when_the_titles_have_nothing_in_common():
    ep = episode(title="Flying a plane badly, on purpose", air="2026-08-31")
    cand = candidate(source="youtube", ident="IJSO-BL3pEU", resolved=True, air="2026-08-31",
                     title="This Mars rover's cool. But have you seen its wheels?")

    assert matcher.date_match(ep, [cand]) is None


def test_a_title_that_was_merely_edited_still_matches_on_the_date():
    """The bar is a veto on nonsense, not a title match. This video really did
    get retitled as the view count went up."""
    ep = episode(title="This Video Has 72,234,419+ Views", air="2020-04-06")
    cand = candidate(source="youtube", ident="BxV14h0kFs0", resolved=True, air="2020-04-06",
                     title="This Video Has 77,044,676 Views")

    hit = matcher.date_match(ep, [cand])

    assert hit is not None and hit[1] == "air-date"


def test_a_source_with_no_title_is_unaffected():
    """iview's date-titled shows carry no title at all — the whole reason
    date_match exists. Planet America must never reach this check."""
    ep = episode(title="Episode 25", air="2026-08-31")
    cand = candidate(source="iview", air="2026-08-31", date_authoritative=True, resolved=True)

    assert matcher.date_match(ep, [cand]) is not None


def test_a_placeholder_episode_title_cannot_contradict_anything():
    """"Episode 30" doesn't say which episode it is, so it can't disagree with
    a real video title either. Vetoing on it would break every TVDB-unnamed
    episode matched from YouTube."""
    ep = episode(title="Episode 30", air="2026-08-31")
    cand = candidate(source="youtube", resolved=True, air="2026-08-31",
                     title="Planet America | Full Episode | ABC News")

    assert matcher.date_match(ep, [cand]) is not None


def test_the_veto_also_covers_the_approximate_window():
    ep = episode(title="Flying a plane badly, on purpose", air="2026-08-31")
    cand = candidate(source="youtube", resolved=True, air="2026-09-01",
                     title="This Mars rover's cool. But have you seen its wheels?")

    assert matcher.date_match(ep, [cand]) is None


def test_a_contradicting_candidate_does_not_block_a_good_one_behind_it():
    ep = episode(title="Flying a plane badly, on purpose", air="2026-08-31")
    wrong = candidate(source="youtube", ident="wrong", resolved=True, air="2026-08-31",
                      title="This Mars rover's cool. But have you seen its wheels?")
    right = candidate(source="youtube", ident="right", resolved=True, air="2026-08-31",
                      title="Flying a plane badly, on purpose. (extended)")

    hit = matcher.date_match(ep, [wrong, right])

    assert hit is not None and hit[0].id == "right"


# ── date_match: exact beats within-tolerance ─────────────────────────────────


def test_date_match_prefers_exact_hit_over_within_tolerance():
    ep = episode(air="2026-08-17")
    exact = candidate(source="iview", ident="exact", air="2026-08-17",
                       date_authoritative=True, resolved=True)
    approx = candidate(source="youtube", ident="approx", air="2026-08-18", resolved=True)

    hit = matcher.date_match(ep, [approx, exact])
    assert hit is not None
    assert hit[0] is exact
    assert hit[1] == "air-date"


def test_date_match_falls_back_to_within_tolerance_when_no_exact_hit():
    ep = episode(air="2026-08-17")
    approx = candidate(source="youtube", ident="approx", air="2026-08-18", resolved=True)

    hit = matcher.date_match(ep, [approx])
    assert hit is not None
    assert hit[0] is approx
    assert hit[1] == "air-date-approx"


def test_date_match_does_not_stretch_tolerance_for_an_authoritative_source():
    """An iview candidate off by a day is wrong, not merely late — no fallback for it."""
    ep = episode(air="2026-08-17")
    off_by_one = candidate(source="iview", ident="off", air="2026-08-18",
                            date_authoritative=True, resolved=True)

    assert matcher.date_match(ep, [off_by_one]) is None


# ── fuzzy_match: fast, and identical to the obvious implementation ───────────
#
# fuzzy_match is the hot loop of a deep backfill — 621 wanted Tom Scott episodes
# against 755 candidates is ~470k comparisons — so it's written the way difflib
# intends, reusing one SequenceMatcher and rejecting hopeless pairs on cheap
# upper bounds. That's only worth doing if it cannot change an answer, which is
# what these pin down.


def _naive_fuzzy(ep, candidates, threshold):
    """fuzzy_match as it reads before any of the optimisation."""
    if not ep.title:
        return None
    best, best_score = None, 0.0
    for c in candidates:
        if not c.title:
            continue
        score = matcher.title_ratio(ep.title, c.title)
        if score > best_score:
            best, best_score = c, score
    if best is not None and best_score >= threshold:
        return best, f"title-fuzzy:{best_score:.2f}"
    return None


def _fuzzy_corpus(seed=11, n_cands=60):
    words = ("what if you could power a house with bananas hidden monorail broke down "
             "codebreakers secret mining disasters walk towards the weird curved elevator").split()
    rng = random.Random(seed)
    def title():
        return " ".join(rng.choice(words) for _ in range(rng.randint(3, 9)))
    cands = [candidate(source="youtube", ident=f"v{i}", title=title()) for i in range(n_cands)]
    # some episodes deliberately share a candidate's exact title, some don't
    eps = [episode(number=i, title=(cands[i].title if i % 4 == 0 else title())) for i in range(40)]
    return eps, cands


@pytest.mark.parametrize("threshold", [0.6, 0.82, 0.95])
def test_fuzzy_match_agrees_with_the_naive_implementation(threshold):
    eps, cands = _fuzzy_corpus()
    for ep in eps:
        fast = matcher.fuzzy_match(ep, cands, threshold)
        slow = _naive_fuzzy(ep, cands, threshold)
        assert (fast is None) == (slow is None), ep.title
        if fast is not None:
            assert fast[0] is slow[0], ep.title   # same candidate object
            assert fast[1] == slow[1], ep.title   # same reported score


def test_fuzzy_match_keeps_the_first_of_two_equally_good_candidates():
    """A tie is resolved by order, and the shortcut must not quietly flip that."""
    first = candidate(source="youtube", ident="first", title="What If You Jumped")
    second = candidate(source="youtube", ident="second", title="What If You Jumped")
    ep = episode(title="What If You Jumped")

    hit = matcher.fuzzy_match(ep, [first, second], 0.82)
    assert hit is not None and hit[0] is first


def test_a_score_exactly_on_the_threshold_still_counts():
    ep = episode(title="abcdefghij")
    cand = candidate(source="youtube", ident="c", title="abcdefghij")

    hit = matcher.fuzzy_match(ep, [cand], 1.0)
    assert hit is not None and hit[1] == "title-fuzzy:1.00"


def test_candidates_without_titles_are_skipped_not_crashed_on():
    ep = episode(title="What If You Jumped")
    titled = candidate(source="youtube", ident="titled", title="What If You Jumped")

    hit = matcher.fuzzy_match(ep, [candidate(source="iview", ident="bare", title=None), titled], 0.82)
    assert hit is not None and hit[0] is titled


def test_an_episode_with_no_usable_title_matches_nothing():
    cands = [candidate(source="youtube", ident="c", title="Whatever")]
    assert matcher.fuzzy_match(episode(title=""), cands, 0.82) is None
    assert matcher.fuzzy_match(episode(title="!!!"), cands, 0.82) is None  # normalises to empty


def test_normalise_is_cached_so_a_repeated_title_is_only_computed_once():
    matcher.normalise.cache_clear()
    for _ in range(50):
        matcher.normalise("Socialist States of America?")
    info = matcher.normalise.cache_info()
    assert info.misses == 1
    assert info.hits == 49


def test_fuzzy_match_keeps_title_ratios_argument_order():
    """difflib indexes the *second* sequence, so ratio() is asymmetric — these two
    titles score 0.2903 one way round and 0.3226 the other. fuzzy_match must
    report the same number title_ratio(ep, candidate) does.

    Putting the episode in seq2 lets difflib index it once and reuse it across
    every candidate, which is meaningfully faster and quietly rescores everything:
    it invented a 0.65 match where the naive code found none. If someone tries
    that again, this fails.
    """
    ep_title = "hidden bananas you a"
    cand_title = "with monorail hidden if hidden what secret"
    ep = episode(title=ep_title)
    cand = candidate(source="youtube", ident="c", title=cand_title)

    expected = matcher.title_ratio(ep_title, cand_title)
    assert expected != matcher.title_ratio(cand_title, ep_title)  # asymmetric, as assumed

    hit = matcher.fuzzy_match(ep, [cand], threshold=0.0)
    assert hit is not None
    assert hit[1] == f"title-fuzzy:{expected:.2f}"


# ── a weak key must not beat a strong one to the punch ──────────────────────


def test_a_hint_that_cannot_survive_confirm_does_not_block_the_title_match():
    """The Inbestigators: CK1904H036S00's house number is 36, which is the
    episode's position in the *show*, and its title is the episode's title
    exactly. Matching the hint against Sonarr's absoluteEpisodeNumber was tried
    and reverted — the hint runs first, so it claimed the video by the weaker
    key and then confirm() rejected all 25 on the catch-up publication date.
    """
    ep = episode(season=2, number=16, title="The Case of the Distracted Detective",
                 air="2019-06-14")
    cand = candidate(source="iview", ident="CK1904H036S00", hint=36,
                     title="The Case of the Distracted Detective", air="2026-08-09")

    hit = matcher.cheap_match(ep, [cand])

    assert hit is not None and hit[1] == "title-exact"


# ── an exact title has to be unique to count as exact ───────────────────────


def test_two_candidates_with_the_same_title_are_not_an_exact_match():
    """A title-exact match is trusted enough to override the date entirely, so
    it has to actually identify one video. Two of them is a coin toss."""
    ep = episode(title="The Case of the Copy Cat")
    a = candidate(source="iview", ident="a", title="The Case of the Copy Cat")
    b = candidate(source="iview", ident="b", title="the case of the COPY CAT")

    assert matcher.cheap_match(ep, [a, b]) is None


def test_one_candidate_with_that_title_still_matches():
    ep = episode(title="The Case of the Copy Cat")
    a = candidate(source="iview", ident="a", title="The Case of the Copy Cat")
    b = candidate(source="iview", ident="b", title="The Case of the Robot Robbery")

    hit = matcher.cheap_match(ep, [a, b])

    assert hit is not None and hit[0].id == "a" and hit[1] == "title-exact"
