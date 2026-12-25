"""IviewSource: listing via ABC's own API.

yt-dlp's showseries extractor stopped finding the initial-state blob in the show
page, which took the whole source down — 0 candidates, every Planet America
episode reported "no source has it" — while its video extractor kept working.
So the listing is ABC's API now, and these payloads are trimmed copies of what
it really returns: both `videoEpisodes` shapes below were observed in the wild
(planet-america gives a dict with "items", gruen gives a bare list).
"""

from __future__ import annotations

import datetime as dt

import pytest

from reefarr.sources.iview import IviewSource


def _episode(vid="NC2607H025S00", pub="2026-08-31 21:00:00", duration=1870, **kw):
    row = {
        "id": vid,
        "houseNumber": vid,
        "title": "Monday 31/8/2026",
        "pubDate": pub,
        "duration": duration,
        "shareUrl": f"https://iview.abc.net.au/video/{vid}",
    }
    row.update(kw)
    return row


def _series(href, episodes, as_list=False):
    return {
        "_links": {"self": {"href": href}},
        "payload": {"_embedded": {"videoEpisodes": episodes if as_list else {"items": episodes}}},
    }


def _source(*series, show_payload=None):
    """An IviewSource whose HTTP is replaced by the payloads given."""
    routes = {"/show/planet-america": show_payload if show_payload is not None else {
        "_embedded": {"seriesList": [{"_links": {"self": {"href": s["_links"]["self"]["href"]}}} for s in series]}
    }}
    for s in series:
        routes[s["_links"]["self"]["href"]] = s["payload"]

    src = IviewSource(show="planet-america")
    src.asked = []

    def fake_get(path):
        src.asked.append(path)
        return routes.get(path)

    src._get = fake_get
    return src


# ── the shapes ABC actually returns ──────────────────────────────────────────


def test_lists_episodes_from_a_single_series():
    src = _source(_series("/series/planet-america/0", [_episode()]))

    cands = src.enumerate(limit=40)

    assert len(cands) == 1
    assert cands[0].id == "NC2607H025S00"
    assert cands[0].url == "https://iview.abc.net.au/video/NC2607H025S00"


def test_handles_videoepisodes_as_a_bare_list():
    """gruen returns a list where planet-america returns {"items": [...]}."""
    src = _source(_series("/series/gruen/15", [_episode(vid="LE2327H001S00")], as_list=True))

    assert [c.id for c in src.enumerate(limit=40)] == ["LE2327H001S00"]


def test_walks_every_series_of_a_multi_season_show():
    src = _source(
        _series("/series/gruen/15", [_episode(vid="LE2327H001S00", pub="2023-05-01 21:00:00")]),
        _series("/series/gruen/16", [_episode(vid="LE2427H001S00", pub="2024-05-01 21:00:00")]),
        _series("/series/gruen/17", [_episode(vid="LE2428H001S00", pub="2025-05-01 21:00:00")]),
    )

    cands = src.enumerate(limit=40)

    assert len(cands) == 3
    assert "/series/gruen/16" in src.asked


def test_extras_are_never_listed():
    """videoExtras is where trailers live, and a trailer's house number would
    match a real episode's hint perfectly happily."""
    src = _source({
        "_links": {"self": {"href": "/series/planet-america/0"}},
        "payload": {"_embedded": {
            "videoEpisodes": {"items": [_episode()]},
            "videoExtras": {"items": [_episode(vid="NC2607H024S99", pub="2026-08-24 21:00:00")]},
        }},
    })

    assert [c.id for c in src.enumerate(limit=40)] == ["NC2607H025S00"]


# ── what a listed candidate carries ──────────────────────────────────────────


def test_the_broadcast_date_comes_straight_off_the_listing():
    """This is the whole point: matching an iview episode used to need a probe
    per candidate just to learn the date."""
    cand = _source(_series("/s/0", [_episode(pub="2026-08-31 21:00:00")])).enumerate(limit=40)[0]

    assert cand.air_date == dt.date(2026, 8, 31)
    assert cand.date_authoritative is True


def test_duration_comes_off_the_listing_too():
    cand = _source(_series("/s/0", [_episode(duration=1870)])).enumerate(limit=40)[0]
    assert cand.duration == 1870


def test_the_house_number_yields_an_episode_hint():
    cand = _source(_series("/s/0", [_episode(vid="NC2607H023S00")])).enumerate(limit=40)[0]
    assert cand.episode_hint == 23


def test_an_unparseable_house_number_just_has_no_hint():
    cand = _source(_series("/s/0", [_episode(vid="ZZZZ")])).enumerate(limit=40)[0]
    assert cand.episode_hint is None
    assert cand.id == "ZZZZ"


def test_title_is_left_unset_because_it_is_only_the_air_date():
    """"Monday 31/8/2026" is not a title, and handing it to the fuzzy matcher
    would just give it noise to match real episode titles against."""
    cand = _source(_series("/s/0", [_episode()])).enumerate(limit=40)[0]
    assert cand.title is None


def test_candidates_are_not_resolved_so_the_probe_before_download_still_happens():
    """A listing knows the date and duration; it does not know pixel height, and
    naming a 720p rip as 480p because we skipped the probe would be worse than
    any number of extra requests."""
    cand = _source(_series("/s/0", [_episode()])).enumerate(limit=40)[0]
    assert cand.resolved is False
    assert cand.height is None


# ── ordering, limits and failure ─────────────────────────────────────────────


def test_newest_first_so_a_small_limit_keeps_what_iview_still_carries():
    src = _source(_series("/s/0", [
        _episode(vid="OLD", pub="2020-01-01 21:00:00"),
        _episode(vid="NEW", pub="2026-08-31 21:00:00"),
        _episode(vid="MID", pub="2023-05-05 21:00:00"),
    ]))

    assert [c.id for c in src.enumerate(limit=40)] == ["NEW", "MID", "OLD"]


def test_limit_truncates_after_sorting():
    src = _source(_series("/s/0", [
        _episode(vid="OLD", pub="2020-01-01 21:00:00"),
        _episode(vid="NEW", pub="2026-08-31 21:00:00"),
    ]))

    assert [c.id for c in src.enumerate(limit=1)] == ["NEW"]


def test_an_episode_with_no_date_sorts_last_rather_than_exploding():
    src = _source(_series("/s/0", [
        _episode(vid="UNDATED", pub=None),
        _episode(vid="DATED", pub="2026-08-31 21:00:00"),
    ]))

    assert [c.id for c in src.enumerate(limit=40)] == ["DATED", "UNDATED"]


@pytest.mark.parametrize("show_payload", [None, [], {"_embedded": {}}])
def test_a_dead_or_empty_show_response_lists_nothing_and_does_not_raise(show_payload):
    assert _source(show_payload=show_payload).enumerate(limit=40) == []


def test_a_series_that_fails_to_fetch_is_the_whole_listing_failing():
    """A listing short of a season is no listing (test_a_half_listing_is_no_listing)."""
    src = _source(
        _series("/series/gruen/15", [_episode(vid="LE2327H001S00")]),
        _series("/series/gruen/16", [_episode(vid="LE2427H001S00")]),
    )
    routes_get = src._get

    def flaky(path):
        return None if path == "/series/gruen/15" else routes_get(path)

    src._get = flaky

    assert src.enumerate(limit=40) == []
    assert src.short is True


# ── the runner half: a date off the listing is a date, and costs no probe ────


def test_a_listing_supplied_date_matches_without_spending_a_probe(tmp_path, ydl, monkeypatch):
    """iview candidates arrive knowing their broadcast date, so pass 2 has
    nothing to learn by probing them — but they must still be date-matchable."""
    from test_probecache import make_runner
    import reefarr.runner as runner_mod
    from helpers import candidate, episode
    from reefarr.config import SeriesSpec, SourceSpec

    listed = candidate(source="iview", ident="NC2607H025S00", air="2026-08-31",
                       duration=1870, resolved=False, date_authoritative=True)

    class _FakeIview:
        name = "iview"
        ytdl_opts = {}  # every real Source has one; the runner stamps it onto candidates

        def enumerate(self, limit):
            return [listed]

        def resolve(self, cand):
            raise AssertionError("pass 2 probed a candidate whose date it already had")

    monkeypatch.setattr(runner_mod, "build", lambda kind, opts, creds=None, defaults=None: _FakeIview())

    runner = make_runner(tmp_path)
    spec = SeriesSpec(tvdb_id=1, sources=[SourceSpec(type="iview", options={"show": "planet-america"})])
    ep = episode(season=2026, number=25, title="Anything At All", air="2026-08-31")

    plan = runner._plan(spec, [ep])

    assert plan.assignments[ep.id][1] == "air-date"
    assert runner.probes_used == 0


# ── the three shapes an iview subtitle comes in ─────────────────────────────
#
# All three are live on the API right now, and which one a show uses decides
# which key it can be joined on. The strings below are copied from real
# responses; getting this wrong reported 25 matchable Inbestigators episodes as
# "no source has it" for as long as the source has existed.


def test_a_date_subtitle_is_not_a_title_and_the_date_is_the_broadcast():
    """planet-america, media-watch: "Monday 31/8/2026" and nothing else."""
    cand = _source(_series("/s/0", [_episode(displaySubtitle="Monday 31/8/2026")])).enumerate(limit=40)[0]

    assert cand.title is None
    assert cand.date_authoritative is True


@pytest.mark.parametrize("subtitle", ["31/8/2026", "Monday 31/8/2026", "Tuesday 1-9-2026"])
def test_date_subtitles_are_recognised_with_or_without_the_weekday(subtitle):
    cand = _source(_series("/s/0", [_episode(displaySubtitle=subtitle)])).enumerate(limit=40)[0]
    assert cand.title is None


def test_a_real_subtitle_is_the_episode_title():
    """inbestigators, bluey, four-corners. This is the key the show can be
    matched on, and it used to be thrown away unread."""
    cand = _source(_series("/s/0", [
        _episode(vid="CK1904H036S00", displaySubtitle="The Case of the Distracted Detective"),
    ])).enumerate(limit=40)[0]

    assert cand.title == "The Case of the Distracted Detective"


def test_a_publication_date_is_not_claimed_to_be_a_broadcast_date():
    """CK1904H036S00 really is dated 2026-08-09 — a 30-day catch-up window on a
    series that aired in 2019. Calling that the broadcast date rejects every
    correct match on sight, because confirm() gives an authoritative date no
    slack at all."""
    cand = _source(_series("/s/0", [
        _episode(vid="CK1904H036S00", pub="2026-08-09 07:50:11",
                 displaySubtitle="The Case of the Distracted Detective"),
    ])).enumerate(limit=40)[0]

    assert cand.air_date == dt.date(2026, 8, 9)  # still recorded
    assert cand.date_authoritative is False      # just not believed as a broadcast


def test_a_numbered_subtitle_gives_up_both_a_number_and_a_title():
    """gardening-australia, utopia, spicks-and-specks all title episodes this
    way, and the number is ABC stating the position within the season."""
    cand = _source(_series("/s/0", [
        _episode(vid="FA1505V036S00",
                 displaySubtitle="Episode 36 Tomato Time, Native Christmas Trees"),
    ])).enumerate(limit=40)[0]

    assert cand.title == "Tomato Time, Native Christmas Trees"
    assert cand.episode_hint == 36


def test_a_stated_number_beats_the_one_in_the_house_code():
    """The house code counts something — sometimes the season, sometimes the
    whole show. A number ABC printed doesn't need guessing about."""
    cand = _source(_series("/s/0", [
        _episode(vid="CO1211V007S00", displaySubtitle="Episode 3 Very Fast Turnover"),
    ])).enumerate(limit=40)[0]

    assert cand.episode_hint == 3


def test_a_subtitle_that_is_only_a_number_is_not_a_title():
    """"Episode 11" would fuzzy-match "Episode 11" of every other show on
    earth. Take the number, leave the title empty."""
    cand = _source(_series("/s/0", [_episode(displaySubtitle="Episode 11")])).enumerate(limit=40)[0]

    assert cand.title is None
    assert cand.episode_hint == 11


def test_the_series_prefix_comes_off_the_fallback_title():
    """`title` is the subtitle with the series number stuck on the front. Only
    used when displaySubtitle is missing, but then it has to be usable."""
    cand = _source(_series("/s/0", [
        _episode(title="S1 The Case of the Burgled Bags", displaySubtitle=""),
    ])).enumerate(limit=40)[0]

    assert cand.title == "The Case of the Burgled Bags"


def test_a_row_with_no_subtitle_at_all_has_no_title_and_claims_no_authority():
    cand = _source(_series("/s/0", [_episode(title="", displaySubtitle="")])).enumerate(limit=40)[0]

    assert cand.title is None
    assert cand.date_authoritative is False
