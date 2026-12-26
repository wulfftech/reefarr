"""10 (10.com.au): reading a show's listing, and knowing when not to claim a number.

The listing is public, so all of it is testable without a network or a login.
The recorded fixtures are every request the source made of 10 on 2026-10-08 and
the answer it got (see each fixture's note); the small cases are built here in
the same shapes.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import zlib
from pathlib import Path

import pytest

from reefarr.sources import tenplay
from reefarr.sources.tenplay import TenplaySource, show_slug

FIXTURES = Path(__file__).parent / "fixtures"


def replaying(name: str) -> TenplaySource:
    """The source, answered from a recording: a request it didn't make then fails."""
    fx = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    src = TenplaySource(fx["show"])

    def get(path, params=None, text=False):
        for r in fx["responses"]:
            if (r["path"], r["params"], r["text"]) == (path, params, text):
                return r["body"]
        raise AssertionError(f"not a request the recording made: {path} {params}")
    src._get = get
    return src


def card(vid, title, link=None, published="2026-10-02T22:55:00", duration="22 mins", ident=None, kind="video"):
    return {"contentType": kind, "cardLink": link or f"/show/episodes/season-1/episode-1/{vid}",
            "cardTitle": title, "datePublished": published, "videoDuration": duration,
            "urlCode": vid, "id": ident if ident is not None else zlib.crc32(vid.encode())}


def season(*components):
    return {"content": [{"components": list(components)}]}


def carousel(title, *slides, more=None, has_more=False):
    return {"title": title, "slides": list(slides), "hasMore": has_more, "loadMoreUrl": more}


def page(seasons=("season-1",), title="The Show"):
    data = {"show": {"title": title, "slug": "show"},
            "seasonList": [{"title": s, "slug": s} for s in seasons]}
    return f"<html><script>\n{tenplay._PAGE_DATA}{json.dumps(data)};\n</script></html>"


def source(answers: dict, show="show", logged_in=False) -> TenplaySource:
    """The source, answered from {path: answer}; a carousel's later pages are
    keyed by (path, how many ids it was asked to skip)."""
    src = TenplaySource(show)
    asked = []

    def get(path, params=None, text=False):
        asked.append((path, params))
        key = (path, len(params["skipIds[]"])) if params else path
        return answers.get(key)
    src._get = get
    src.asked = asked
    if logged_in:
        src.ytdl_opts = {"username": "viewer@example.com", "password": "hunter2"}
    return src


# ── what people actually paste ─────────────────────────────────────────────


@pytest.mark.parametrize("given", [
    "the-loud-house",
    " the-loud-house ",
    "The-Loud-House",
    "https://10.com.au/the-loud-house",
    "https://10.com.au/the-loud-house/episodes/season-1",
    "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok",
    "https://www.10play.com.au/the-loud-house?utm_source=x",
    "https://10.com.au/show/the-loud-house",
    "https://10.com.au/show/the-loud-house/season-1/episodes/video/tpv220616upbok",
    "https://10.com.au/news/the-loud-house",
    "HTTPS://10.COM.AU/The-Loud-House",
])
def test_a_slug_is_found_in_whatever_was_pasted(given):
    assert show_slug(given) == "the-loud-house"


@pytest.mark.parametrize("slug", ["../api/user", "a/b", "show?x=1", "", "-x", "x" * 101])
def test_a_slug_that_isnt_one_is_never_put_in_a_path(slug):
    src = source({})
    src.show = slug
    assert src.enumerate(40) == []
    assert src.asked == []


# ── the three shapes, as recorded ──────────────────────────────────────────


def test_a_half_hour_of_segments_is_one_candidate_per_segment():
    """10's "S1 Ep. 1 - Left In The Dark / Get The Message" is two episodes in
    Sonarr, S01E01 and S01E02, so it is two candidates, each under its own name,
    both at the half-hour's address."""
    cands = {c.id: c for c in replaying("tenplay_the_loud_house_2026_10_08.json").enumerate(10_000)}
    first, second = cands["tpv220616upbok-1"], cands["tpv220616upbok-2"]
    assert (first.title, second.title) == ("Left In The Dark", "Get The Message")
    assert first.url == second.url == (
        "https://10.com.au/the-loud-house/episodes/season-1/the-loud-house-s1-ep-1/tpv220616upbok")
    assert "tpv220616upbok" not in cands, "the half-hour is its segments, not a third candidate"
    assert len(cands) == 120


def test_a_show_in_segments_states_no_numbers():
    """10's number for a half-hour of segments isn't Sonarr's for either
    segment: S1 Ep. 2 holds Sonarr's S01E03 and S01E04. Its cards with one name
    ("Relative Chaos", "Camped!") state none either, because the show is in
    segments."""
    cands = replaying("tenplay_the_loud_house_2026_10_08.json").enumerate(10_000)
    assert all(c.numbering is None for c in cands)
    assert any(len([d for d in cands if d.url == c.url]) == 1 for c in cands), \
        "the recording has single-name cards too, or this proves nothing about them"


def test_a_bare_slash_lowercases_nothing_on_the_row():
    cands = {c.id: c for c in replaying("tenplay_the_loud_house_2026_10_08.json").enumerate(10_000)}
    assert cands["tpv231006dunsr-2"].title == "Training Day"   # 10: "Rumor Has It/training Day"


def test_a_date_title_is_the_broadcast_day():
    """"Tue 09 Dec" is the day it went out, so that is the date, and the one
    case where the date is authoritative. It states 10's number as well: the
    date pass gives it to no other episode."""
    cands = {c.id: c for c in replaying("tenplay_neighbours_2026_10_08.json").enumerate(10_000)}
    one = cands["tpv251204kvisa"]
    assert one.title is None
    assert one.air_date == dt.date(2025, 12, 9)
    assert one.date_authoritative is True
    assert one.numbering == (42, 9361)


def test_two_cards_on_one_day_each_keep_the_day_and_their_number():
    """Neighbours has two "Thu 11 Dec", 9362 and 9363. Each did air that day;
    which one is which is for the matcher to settle with Sonarr's own list."""
    cands = {c.id: c for c in replaying("tenplay_neighbours_2026_10_08.json").enumerate(10_000)}
    for vid, number in (("tpv251127osyqp", 9363), ("tpv251127zgvmd", 9362)):
        assert cands[vid].air_date == dt.date(2025, 12, 11)
        assert cands[vid].date_authoritative is True
        assert cands[vid].numbering == (42, number)


def test_the_title_s_day_beats_the_utc_publish_time():
    """10 publishes in UTC. Bold & Beautiful's "Thu 08 Oct" went up at
    2026-10-07T22:00Z, which is the 8th in Australia."""
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv261005ipvcg", "Thu 08 Oct", published="2026-10-07T22:00:00")))})
    [cand] = src.enumerate(40)
    assert cand.air_date == dt.date(2026, 10, 8)


@pytest.mark.parametrize("title, published, aired", [
    ("Wed 31 Dec", "2027-01-01T03:00:00", dt.date(2026, 12, 31)),     # last year's
    ("Mon 05 Jan", "2026-09-10T00:00:00", dt.date(2026, 1, 5)),       # put up again months later
    ("Thu 08 Oct", "2026-10-07T09:00:00", dt.date(2026, 10, 8)),      # fast-tracked, the evening before
])
def test_a_date_title_takes_the_latest_year_not_after_its_publish_day(title, published, aired):
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv261231aaaaa", title, published=published)))})
    [cand] = src.enumerate(40)
    assert cand.air_date == aired


def test_a_date_title_with_no_number_anywhere_is_not_listed():
    """Its date would be its only key, and a date alone hands a day of two
    episodes out in order. Listed with no date it would get yt-dlp's upload
    date when probed and be date-matched all the same, so it isn't listed.
    None of the recorded date-titled cards is one."""
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes",
        card("tpv251127osyqp", "Thu 11 Dec", published="2025-12-11T10:41:00",
             link="/show/episodes/season-42/thu-11-dec/tpv251127osyqp"),
        card("tpv251127zgvmd", "Thu 11 Dec", published="2025-12-11T10:40:00",
             link="/show/episodes/season-42/episode-9362/tpv251127zgvmd")))})
    assert [c.id for c in src.enumerate(40)] == ["tpv251127zgvmd"]


def test_a_day_no_year_has_is_no_broadcast_date():
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv260228aaaaa", "Mon 31 Feb", published="2026-02-28T09:00:00")))})
    [cand] = src.enumerate(40)
    assert (cand.air_date, cand.date_authoritative) == (dt.date(2026, 2, 28), False)


def test_summer_time_is_eleven_hours_ahead():
    """13:30Z on 1 December is half past midnight on the 2nd in Sydney."""
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv261201aaaaa", "S1 Ep. 1", published="2026-12-01T13:30:00")))})
    [cand] = src.enumerate(40)
    assert cand.air_date == dt.date(2026, 12, 2)


def test_a_date_titled_show_is_matched_by_its_dates():
    """Have You Been Paying Attention?'s cards are all "Mon 05 Oct"-style, each
    with its date and 10's number. Two are the same episode put up twice (both
    "episode-18", both "Mon 08 Sep"): listed once, the newer, and then alone on
    its day. As two they were a coin toss on one number, and never matched."""
    cands = replaying("tenplay_hybpa_2026_10_08.json").enumerate(10_000)
    assert len(cands) == 45
    assert all(c.date_authoritative and c.numbering for c in cands)
    [eighteen] = [c for c in cands if c.numbering == (2025, 18)]
    assert eighteen.id == "tpv250908uhtbo" and eighteen.air_date == dt.date(2025, 9, 8)
    assert cands[0].air_date == dt.date(2026, 10, 5)


@pytest.mark.parametrize("link, stated", [
    ("/show/episodes/2026/show-2026-ep-7/tpv260616ndvos", (2026, 7)),       # a bare year, "-ep-7"
    ("/show/episodes/season-1/the-show-s1-ep-3/tpv260616ndvos", (1, 3)),
    ("/show/episodes/season-42/episode-9363/tpv260616ndvos", (42, 9363)),
    ("/show/episodes/specials/grand-final/tpv260616ndvos", None),
])
def test_a_card_titled_by_name_alone_is_numbered_by_its_address(link, stated):
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv260616ndvos", "Grand Final", link=link)))})
    [cand] = src.enumerate(40)
    assert (cand.title, cand.numbering) == ("Grand Final", stated)


def test_masterchef_is_its_numbers():
    """The recorded newest season: 60 cards, every one "S18 Ep. n", no title,
    and the number is all there is to match it by."""
    cands = replaying("tenplay_masterchef_2026_10_08.json").enumerate(10_000)
    assert len(cands) == 60
    assert all(c.title is None and not c.date_authoritative for c in cands)
    assert sorted(c.numbering for c in cands) == [(18, n) for n in range(1, 61)]


def test_paw_patrol_is_in_segments():
    """Recorded: 95 half-hours, 75 of them two segments, and Sonarr numbers
    Paw Patrol's segments (S01E01 "Pups Make a Splash", S01E02 "Pups Fall
    Festival"). So 170 candidates, and no number on any."""
    src = replaying("tenplay_paw_patrol_2026_10_08.json")
    cands = src.enumerate(10_000)
    assert len(cands) == 170 and len({c.url for c in cands}) == 95
    assert all(c.numbering is None for c in cands)
    titles = {c.title for c in cands}
    assert {"Pups Make A Splash", "Pups Fall Festival"} <= titles


def test_a_placeholder_title_is_no_title_and_its_number_is_stated():
    """MasterChef's "S18 Ep. 60" names nothing; the number is all there is."""
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv260804dnpjr", "S18 Ep. 60", duration="91 mins")))})
    [cand] = src.enumerate(40)
    assert (cand.title, cand.numbering, cand.duration) == (None, (18, 60), 91 * 60)
    assert cand.date_authoritative is False


def test_a_publish_time_is_read_in_australian_time():
    """10 publishes in UTC; 15:00Z on the 9th is the 10th in the eastern states."""
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv260804dnpjr", "S18 Ep. 60", published="2026-08-09T15:00:00")))})
    [cand] = src.enumerate(40)
    assert cand.air_date == dt.date(2026, 8, 10)


def test_a_publish_date_that_isnt_a_title_is_not_authoritative():
    """The Loud House's first season went up on 10 on 2026-07-31; it aired in 2016."""
    cands = replaying("tenplay_the_loud_house_2026_10_08.json").enumerate(10_000)
    assert not any(c.date_authoritative for c in cands)


@pytest.mark.parametrize("rest, names", [
    ("Help Wanted/reef Blowers/tea At The Treedome", ["Help Wanted", "Reef Blowers", "Tea At The Treedome"]),
    ("Jellyfishing/plankton", ["Jellyfishing", "Plankton"]),
    ("Him/Her", ["Him", "Her"]),
    ("AC/DC Live", ["AC/DC Live"]),
    ("24/7", ["24/7"]),
    ("Relative Chaos", ["Relative Chaos"]),
])
def test_what_is_a_segment(rest, names):
    assert tenplay._segments(rest) == names


def _show(*titles, seasons=("season-1",)):
    """A one-season show of these card titles, newest first."""
    cards = [card(f"tpv2601{n:02d}aaaaa", t, ident=n, published=f"2026-01-{28 - n:02d}T00:00:00")
             for n, t in enumerate(titles, 1)]
    return source({"/show": page(seasons=seasons),
                   "/api/shows/show/episodes/season-1": season(carousel("Episodes", *cards))})


def test_one_title_with_a_slash_is_a_title_and_its_number_stands():
    """One "Friend/Foe" in a numbered show is not a show in segments: it stays
    one title, and no card loses its number, the placeholders' only key."""
    cands = _show("S1 Ep. 3 - Friend/Foe", "S1 Ep. 2", "S1 Ep. 1 - Pilot").enumerate(40)
    assert [c.title for c in cands] == ["Friend/Foe", None, "Pilot"]
    assert [c.numbering for c in cands] == [(1, 3), (1, 2), (1, 1)]


@pytest.mark.parametrize("second, kept", [
    (dict(published="2026-09-08T10:40:00", duration="47 mins"), 1),    # one episode, put up twice
    (dict(published="2026-09-15T10:40:00", duration="47 mins"), 2),    # another day
    (dict(published="2026-09-08T10:40:00", duration="22 mins"), 2),    # another length
    (dict(published="2026-09-08T10:40:00", duration=None), 1),         # one says no length
])
def test_two_cards_of_one_number_are_one_only_on_one_day_and_of_one_length(second, kept):
    """Same number, same day, same length where both say: one episode put up
    twice. Otherwise two, and the matcher refuses the coin toss."""
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes",
        card("tpv260908aaaaa", "S1 Ep. 18", published="2026-09-08T10:40:00", duration="47 mins"),
        card("tpv260908bbbbb", "S1 Ep. 18", **second)))})
    assert len(src.enumerate(40)) == kept


def test_two_half_hours_10_numbers_alike_in_a_show_in_segments_are_both_listed():
    """A show in segments states no numbers, so two half-hours that 10 gives
    one number are no coin toss, and each segment is an episode of its own."""
    cands = _show("S1 Ep. 2 - Fam Scam/farm To Unstable", "S1 Ep. 2 - Diss The Cook/for Sale By Loner",
                  "S1 Ep. 1 - Heavy Meddle/making The Case").enumerate(40)
    assert len(cands) == 6


def test_two_slashed_titles_in_ten_are_titles():
    """Two of ten is under a quarter: "Friend/Foe" and "Love/Hate" in an
    ordinary numbered show stay titles, and every number stands."""
    titles = ["S1 Ep. 10 - Friend/Foe", "S1 Ep. 9 - Love/Hate"] + [f"S1 Ep. {n} - Plain {n}" for n in range(8, 0, -1)]
    cands = _show(*titles).enumerate(40)
    assert [c.title for c in cands][:2] == ["Friend/Foe", "Love/Hate"]
    assert [c.numbering for c in cands][:2] == [(1, 10), (1, 9)]


def test_a_show_mostly_in_segments_is_in_segments():
    cands = _show("S1 Ep. 3 - Him/Her", "S1 Ep. 2 - Fam Scam/farm To Unstable", "S1 Ep. 1 - Relative Chaos",
                  "S1 Ep. 4 - Making Waves").enumerate(40)
    assert [c.title for c in cands] == ["Him", "Her", "Fam Scam", "Farm To Unstable", "Relative Chaos",
                                        "Making Waves"]
    assert all(c.numbering is None for c in cands)


def test_whether_a_show_is_in_segments_is_decided_over_all_of_it():
    """The newest cards hold one name each and the limit keeps only them; the
    show is in segments, so they still state no numbers."""
    cands = _show("S2 Ep. 2 - Relative Chaos", "S2 Ep. 1 - Making Waves",
                  "S1 Ep. 2 - Heavy Meddle/making The Case", "S1 Ep. 1 - Left In The Dark/get The Message"
                  ).enumerate(2)
    assert [c.title for c in cands] == ["Relative Chaos", "Making Waves"]
    assert [c.numbering for c in cands] == [None, None]


@pytest.mark.parametrize("raw, seconds", [("27 mins", 1620), ("1 hr 5 mins", 3900), ("2 hrs", 7200),
                                          (None, None), ("soon", None)])
def test_a_duration_is_read_in_whole_minutes(raw, seconds):
    assert tenplay._minutes(raw) == seconds


# ── what is not an episode ─────────────────────────────────────────────────


def test_extras_and_articles_are_never_listed():
    """A season's carousels are 10's to name ("Episodes", "Classic Bold
    Episodes", "Video Extras", "Articles"). What decides is the card: a video
    under /episodes/. A clip under /web-extras/ with an episode-shaped title
    would otherwise claim a real episode."""
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(
        carousel("Classic Bold Episodes", card("tpv200101aaaaa", "S1 Ep. 1 - Real")),
        carousel("Video Extras", card("tpv200101bbbbb", "S1 Ep. 2 - Trailer",
                                      link="/show/web-extras/season-1/trailer/tpv200101bbbbb")),
        carousel("Articles", card("tpa200101ccccc", "S1 Ep. 3 - Story",
                                  link="/show/articles/story/tpa200101ccccc", kind=None)),
    )})
    assert [c.id for c in src.enumerate(40)] == ["tpv200101aaaaa"]


def test_a_card_that_says_it_isnt_a_video_is_skipped_wherever_it_points():
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel("Episodes", card(
        "tpv260101aaaaa", "S1 Ep. 1 - A", kind="article")))})
    assert src.enumerate(40) == []


def test_another_shows_episode_in_this_shows_carousel_is_skipped():
    """It would state its numbers against this series."""
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv260101aaaaa", "S1 Ep. 1 - A", link="/other-show/episodes/season-1/episode-1/tpv260101aaaaa"),
        card("tpv260101bbbbb", "S1 Ep. 2 - B")))})
    assert [c.id for c in src.enumerate(40)] == ["tpv260101bbbbb"]


def test_a_season_slug_that_isnt_one_is_never_put_in_a_path():
    src = source({"/show": page(seasons=("../user/auth", "season-1?x=1", "season-1"))})
    src.enumerate(40)
    assert [p for p, _ in src.asked] == ["/show", "/api/shows/show/episodes/season-1"]


def test_a_season_of_only_articles_lists_nothing():
    """Neighbours' season-41 is articles and nothing else."""
    cands = replaying("tenplay_neighbours_2026_10_08.json").enumerate(10_000)
    assert len(cands) == 260 and all("/season-42/" in c.url for c in cands)


# ── reading the whole show ─────────────────────────────────────────────────


def test_every_season_is_read_and_the_newest_comes_first():
    """A catch-up service, like iview, so a limit keeps what is still there."""
    src = source({
        "/show": page(seasons=("season-1", "season-2")),
        "/api/shows/show/episodes/season-1": season(carousel(
            "Episodes", card("tpv130101aaaaa", "S1 Ep. 1 - Old", published="2013-01-01T00:00:00"))),
        "/api/shows/show/episodes/season-2": season(carousel(
            "Episodes", card("tpv260101bbbbb", "S2 Ep. 1 - New", published="2026-01-01T00:00:00"))),
    })
    assert [c.title for c in src.enumerate(40)] == ["New", "Old"]
    assert [c.title for c in src.enumerate(1)] == ["New"]


def test_a_carousel_is_read_to_its_end():
    """The first answer holds ten cards and says it has more. The rest come a
    page at a time, each asked to skip the ids already seen, as 10's page does."""
    first = [card(f"tpv2601{n:02d}aaaaa", f"S1 Ep. {n} - E{n}", ident=n) for n in range(1, 11)]
    second = [card(f"tpv2601{n:02d}aaaaa", f"S1 Ep. {n} - E{n}", ident=n) for n in range(11, 21)]
    third = [card(f"tpv2601{n:02d}aaaaa", f"S1 Ep. {n} - E{n}", ident=n) for n in range(21, 24)]
    more = "/api/carousel/1136649?seasonId=1420270"
    src = source({
        "/show": page(),
        "/api/shows/show/episodes/season-1": season(carousel("Episodes", *first, more=more, has_more=True)),
        (more, 10): {"items": second, "hasMore": True},
        (more, 20): {"items": third, "hasMore": False},
    })
    assert len(src.enumerate(100)) == 23
    assert [p["skipIds[]"] for path, p in src.asked if p] == [list(range(1, 11)), list(range(1, 21))]


def test_a_carousel_that_never_stops_saying_more_is_read_only_so_far():
    more = "/api/carousel/1?seasonId=2"
    pages = {(more, n): {"items": [card(f"tpv{n:06d}aaaaa", "S1 Ep. 1 - X", ident=n + 1000)], "hasMore": True}
             for n in range(0, 200)}
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(
        carousel("Episodes", more=more, has_more=True)), **pages})
    src.enumerate(1000)
    assert len([p for _path, p in src.asked if p]) == tenplay._MAX_PAGES


def test_a_load_more_address_that_isnt_a_carousel_is_never_asked():
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(
        carousel("Episodes", card("tpv260101aaaaa", "S1 Ep. 1 - A"), more="https://evil.invalid/x",
                 has_more=True))})
    src.enumerate(40)
    assert [p for p, _ in src.asked] == ["/show", "/api/shows/show/episodes/season-1"]


def test_a_card_in_two_seasons_is_listed_once():
    one = card("tpv260101aaaaa", "S1 Ep. 1 - A")
    src = source({"/show": page(seasons=("season-1", "season-2")),
                  "/api/shows/show/episodes/season-1": season(carousel("Episodes", one)),
                  "/api/shows/show/episodes/season-2": season(carousel("Episodes", one))})
    assert len(src.enumerate(40)) == 1


# ── when 10 doesn't answer, or changes ─────────────────────────────────────


def test_a_dead_show_page_lists_nothing_rather_than_raising():
    assert source({}).enumerate(40) == []


@pytest.mark.parametrize("html", ["<html>no state here</html>",
                                  f"<script>{tenplay._PAGE_DATA}{{not json</script>",
                                  f"<script>{tenplay._PAGE_DATA}[1, 2];</script>"])
def test_a_page_10_has_changed_lists_nothing_and_says_so(html, caplog):
    """The season list is the one thing read off a web page rather than 10's
    JSON, so it is what a redesign breaks: said, so it isn't a mystery."""
    with caplog.at_level(logging.WARNING, logger="reefarr.sources.tenplay"):
        assert source({"/show": html}).enumerate(40) == []
    assert "no season list" in caplog.text


@pytest.mark.parametrize("answer", [
    None, {}, {"content": None}, {"content": [None]}, {"content": 5},
    {"content": [{"components": 5}]}, {"content": [{"components": True}]},
    {"content": [{"components": [None, {"slides": [None, 5]}]}]},
    {"content": [{"components": [{"slides": 7}]}]},
])
def test_a_season_answer_of_the_wrong_shape_lists_nothing_from_it(answer):
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": answer})
    assert src.enumerate(40) == []
    assert src.validate(40).ok is True


@pytest.mark.parametrize("answer", [{"items": 3, "hasMore": True}, {"items": [5, None]}])
def test_a_carousel_page_of_the_wrong_shape_ends_the_carousel(answer):
    more = "/api/carousel/1?seasonId=2"
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv260101aaaaa", "S1 Ep. 1 - A", ident=1), more=more, has_more=True)),
        (more, 1): answer})
    assert [c.id for c in src.enumerate(40)] == ["tpv260101aaaaa"]


@pytest.mark.parametrize("published", ["9999-12-31T20:00:00", "0001-01-01T00:00:00"])
def test_a_publish_time_no_one_could_have_is_none(published):
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv260101aaaaa", "Thu 08 Oct", published=published)))})
    [cand] = src.enumerate(40)
    assert cand.air_date is None and cand.date_authoritative is False


def test_a_page_nested_past_what_json_can_decode_lists_nothing():
    html = f"<script>{tenplay._PAGE_DATA}" + "[" * 100_000 + "</script>"
    src = source({"/show": html})
    assert src.enumerate(40) == []
    assert src.validate(40).ok is True


@pytest.mark.parametrize("row", [
    {"cardLink": None, "cardTitle": "S1 Ep. 1 - A"},
    {"cardLink": "/show/episodes/season-1/episode-1/tpv260101aaaaa", "contentType": "article"},
    {"cardLink": "https://10.com.au/show/episodes/season-1/episode-1/tpv260101aaaaa"},
    {"cardLink": "/show/episodes/season-1/episode-1/tpv260101aaaaa", "cardTitle": 7,
     "datePublished": "not a date", "videoDuration": 3},
])
def test_a_card_of_the_wrong_shape_is_skipped_or_read_as_far_as_it_goes(row):
    src = source({"/show": page(), "/api/shows/show/episodes/season-1": season(carousel("Episodes", row))})
    cands = src.enumerate(40)
    assert len(cands) <= 1
    for c in cands:
        assert c.title is None and c.air_date is None and c.duration is None


# ── the check on the series form ───────────────────────────────────────────


def test_no_such_show_is_refused():
    verdict = source({}).validate(40)
    assert (verdict.ok, verdict.usable) == (False, False)
    assert "no show with the slug" in verdict.summary


def test_a_page_10_has_changed_saves_and_says_so():
    """A slug that is no show is a 404. A page that loads is a show, and one
    this source can't read is 10's redesign, which must not refuse every save."""
    verdict = source({"/show": "<html>no state here</html>"}).validate(40)
    assert (verdict.ok, verdict.usable) == (True, False)
    assert "can't read its list of seasons" in verdict.summary


def test_a_real_show_with_nothing_in_it_saves_and_warns():
    verdict = source({"/show": page(seasons=())}).validate(40)
    assert (verdict.ok, verdict.usable, verdict.show_title) == (True, False, "The Show")
    assert "lists no episodes" in verdict.summary


def test_a_page_with_no_seasons_says_so(caplog):
    with caplog.at_level(logging.WARNING, logger="reefarr.sources.tenplay"):
        assert source({"/show": page(seasons=())}).enumerate(40) == []
    assert "lists no seasons" in caplog.text


def test_a_page_that_doesnt_say_its_title_is_still_a_show():
    """10 answers a slug that is no show with a 404. A page that loads is a show,
    whatever it no longer says about itself, and it is named by its slug."""
    html = (f"<script>{tenplay._PAGE_DATA}"
            + json.dumps({"seasonList": [{"slug": "season-1"}]}) + ";</script>")
    src = source({"/show": html, "/api/shows/show/episodes/season-1": season(carousel(
        "Episodes", card("tpv260101aaaaa", "S1 Ep. 1 - A")))}, logged_in=True)
    verdict = src.validate(40)
    assert (verdict.ok, verdict.usable, verdict.show_title) == (True, True, None)
    assert "'show'" in verdict.summary


def test_no_login_saves_and_says_nothing_can_download():
    """The listing is public, so a show can be checked before a password is
    typed. Every download would fail, which is what this says."""
    verdict = replaying("tenplay_the_loud_house_2026_10_08.json").validate(40)
    assert (verdict.ok, verdict.usable, verdict.show_title) == (True, False, "The Loud House")
    assert "no 10 login is set" in verdict.summary
    assert verdict.counted == 40 and verdict.truncated is True


def test_with_a_login_it_is_usable_and_shows_what_it_found():
    src = replaying("tenplay_neighbours_2026_10_08.json")
    src.ytdl_opts = {"username": "viewer@example.com", "password": "hunter2"}
    verdict = src.validate(40)
    assert (verdict.ok, verdict.usable) == (True, True)
    assert "(date-titled, 2025-12-09)" in verdict.titles
    assert verdict.titles.count("(date-titled, 2025-12-11)") == 2, "both of the 11th's cards, by their day"
    assert "hunter2" not in verdict.summary and "viewer@example.com" not in verdict.summary
