"""A "no source has it" row says what came nearest, and the title_strip that would fix it.

fuzzy_threshold (0.82) is a ratio over the whole length of both titles, so words a
channel puts on every title sink the short ones under it. The classic Mr Men series has
@mrmenofficial as a source, and the channel calls its episodes "Mr Men, Mr Happy": against
TVDB's "Mr Happy" that scores 0.696. For every episode the channel holds, the right video
was the nearest title, every one fell short of the bar, and every row said "no source has
it" and nothing more. A title_strip of "Mr Men, " makes 26 of the 28 exact titles. That
channel's whole listing and the series' episodes are
tests/fixtures/mrmen_classic_channel_2026_09_28.json.

So such a row names the nearest title still listed that holds the episode's whole title,
with its score against fuzzy_threshold, and when one literal taken out of a YouTube
source's titles would make several of a series' unmatched episodes exact titles, the log
says so once for that source and the rows it would fix say so too. Words and nothing else:
how videos are matched is not changed, and the plan is the same with them and without.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import unicodedata
from pathlib import Path

import pytest
from helpers import candidate, episode

import reefarr.runner as runner_mod
from test_cataloguecache import make_runner
from test_queue_runner import TVDB as QUEUE_TVDB
from test_queue_runner import FakeQueue, dead
from reefarr.cataloguecache import catalogue_key, listing_digest
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.matcher import title_ratio
from reefarr.probecache import cache_key
from reefarr.runner import Runner
from reefarr.sources import Source
from reefarr.sources.youtube import YoutubeSource

FIXTURES = Path(__file__).parent / "fixtures"
CHANNEL = FIXTURES / "mrmen_classic_channel_2026_09_28.json"
SHOW = "Some Show"
# what every row the recorded channel's suggestion would fix ends with
FIXES = "; a title_strip of 'Mr Men, ' on youtube would make 26 of these exact titles"
# long enough that no title in the small worlds below comes near the bar
TAIL = " | Some Long Channel Name"


def _recorded() -> dict:
    return json.loads(CHANNEL.read_text(encoding="utf-8"))


def _classics(recorded: dict) -> list:
    """The series' 28 episodes as Sonarr's wanted() hands them over: none has a file."""
    return [episode(season=e["season"], number=e["number"], title=e["title"], air=e["air_date"],
                    ident=e["season"] * 100 + e["number"]) for e in recorded["episodes"]]


def _strip_lines(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if "title_strip" in r.getMessage()]


def _unmatched_rows(runner, spec, plan, wanted, title="Mr Men") -> dict:
    """The row of each episode the plan left unmatched, by its title. Nothing that
    matched is fulfilled: that would probe it."""
    return {ep.title: runner._fulfil(spec, title, ep, plan) for ep in wanted if ep.id not in plan.assignments}


def _plan_the_channel(tmp_path, ydl, caplog, **options):
    """The classic series planned against the whole recorded channel, read to its end
    by the real YouTube source, with `options` on it. (runner, spec, plan, wanted)."""
    recorded = _recorded()
    ydl.queue.append({"entries": [dict(video) for video in recorded["videos"]]})
    spec = SeriesSpec(tvdb_id=recorded["series"]["tvdb_id"], sources=[SourceSpec(
        type="youtube", options={"url": recorded["channel"], "catalogue_limit": 700, **options})])
    runner = make_runner(tmp_path, max_probes_per_run=0)
    wanted = _classics(recorded)
    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, wanted, recorded["series"]["title"])
    return runner, spec, plan, wanted


# ── the channel that showed it ───────────────────────────────────────────────


def test_the_fixture_is_the_channel_and_the_series():
    """27 of the 28 episodes are on the channel as "Mr Men, <episode>", one of them
    spelled the channel's way, and Mr Dizzy is not there at all."""
    recorded = _recorded()
    titles = [video["title"] for video in recorded["videos"]]
    held = {t.removeprefix("Mr Men, ") for t in titles if t.startswith("Mr Men, ")}
    wanted = [e["title"] for e in recorded["episodes"]]

    assert len(titles) == 215 and len(wanted) == 28
    assert [t for t in wanted if t not in held] == ["Mr Dizzy", "Mr Topsy Turvy"]
    assert "Mr Topsy Turvey" in held
    assert not any("Dizzy" in t for t in titles)


def test_without_a_title_strip_every_episode_reads_no_source_has_it(tmp_path, ydl, caplog):
    runner, spec, plan, wanted = _plan_the_channel(tmp_path, ydl, caplog)

    assert plan.assignments == {}
    rows = _unmatched_rows(runner, spec, plan, wanted)
    assert len(rows) == 28
    assert all(row.status == "no-match" and row.detail.startswith("no source has it") for row in rows.values())


def test_each_row_names_the_title_that_holds_its_episode_and_its_score(tmp_path, ydl, caplog):
    """Every score is under the bar, which is why the row says "no source has it",
    and each is cut to two places rather than rounded: Mr Snow is 0.667."""
    runner, spec, plan, wanted = _plan_the_channel(tmp_path, ydl, caplog)
    rows = _unmatched_rows(runner, spec, plan, wanted)

    scores = {}
    for title, row in rows.items():
        if title in ("Mr Dizzy", "Mr Topsy Turvy"):
            continue
        said = f"no source has it; nearest listed title 'Mr Men, {title}' scored "
        assert row.detail.startswith(said), row.detail
        score, rest = row.detail[len(said):].split(" ", 1)
        assert rest.startswith("against fuzzy_threshold 0.82"), row.detail
        scores[title] = score
    assert len(scores) == 26
    assert all("0.66" <= score < "0.82" for score in scores.values()), scores
    assert (scores["Mr Happy"], scores["Mr Snow"], scores["Mr Forgetful"], scores["Mr Chatterbox"]) == (
        "0.69", "0.66", "0.77", "0.78")


def test_of_the_titles_that_hold_an_episode_the_nearest_is_named(tmp_path, ydl, caplog):
    """Mini Adventures holds the same names: 'Mr. Happy 😃 - Mr. Men Little Miss
    Mini Adventures - Season 2' holds "Mr Happy" (0.26), and Mr Tickle is held by four
    titles. And 'Mr Men, Mr Fussy' scores as much against "Mr Messy" as the right
    video does, 0.696, and is listed first, but does not hold its title."""
    runner, spec, plan, wanted = _plan_the_channel(tmp_path, ydl, caplog)
    rows = _unmatched_rows(runner, spec, plan, wanted)

    assert "nearest listed title 'Mr Men, Mr Happy' scored 0.69 " in rows["Mr Happy"].detail
    assert "nearest listed title 'Mr Men, Mr Tickle' scored 0.72 " in rows["Mr Tickle"].detail
    assert "nearest listed title 'Mr Men, Mr Messy' scored 0.69 " in rows["Mr Messy"].detail


def test_a_title_nothing_holds_is_not_handed_one(tmp_path, ydl, caplog):
    """Mr Dizzy is not on the channel, and the nearest title by score is a different
    episode, 'Mr Men, Mr Lazy' at 0.455. Mr Topsy Turvy is there as "Mr Topsy Turvey",
    which does not hold the title whole. Neither row names a title, and the
    title_strip would make neither of them an exact title, so neither says that."""
    runner, spec, plan, wanted = _plan_the_channel(tmp_path, ydl, caplog)
    rows = _unmatched_rows(runner, spec, plan, wanted)

    assert rows["Mr Dizzy"].detail == "no source has it"
    assert rows["Mr Topsy Turvy"].detail == "no source has it"


def test_the_title_strip_that_would_fix_them_is_logged_once(tmp_path, ydl, caplog):
    _plan_the_channel(tmp_path, ydl, caplog)

    [said] = _strip_lines(caplog)
    assert said.levelno == logging.INFO
    assert said.getMessage() == (
        "  youtube: a title_strip of 'Mr Men, ' would make 26 of the 28 unmatched episodes exact titles")


def test_and_each_row_it_would_fix_says_so(tmp_path, ydl, caplog):
    runner, spec, plan, wanted = _plan_the_channel(tmp_path, ydl, caplog)
    rows = _unmatched_rows(runner, spec, plan, wanted)

    assert {t for t, row in rows.items() if row.detail.endswith(FIXES)} == set(rows) - {"Mr Dizzy", "Mr Topsy Turvy"}
    assert rows["Mr Happy"].detail == (
        "no source has it; nearest listed title 'Mr Men, Mr Happy' scored 0.69 against fuzzy_threshold 0.82" + FIXES)


def test_the_title_strip_it_names_makes_exactly_those_rows_exact_titles(tmp_path, ydl, caplog):
    """The suggestion through the real source: with the title_strip it names set,
    the episodes whose rows named it are the ones matched by exact title. The 27th,
    Mr Topsy Turvy, is matched too, by a fuzzy title, which is not what it said."""
    runner, spec, plan, wanted = _plan_the_channel(tmp_path / "before", ydl, caplog)
    named = {ep.id for ep in wanted
             if ep.id not in plan.assignments and runner._fulfil(spec, "Mr Men", ep, plan).detail.endswith(FIXES)}

    _, _, after, _ = _plan_the_channel(tmp_path / "after", ydl, caplog, title_strip="Mr Men, ")

    exact = {ep_id for ep_id, (_cand, how) in after.assignments.items() if how == "title-exact"}
    assert len(named) == 26 and exact == named
    topsy = next(ep for ep in wanted if ep.title == "Mr Topsy Turvy")
    assert after.assignments[topsy.id][1].startswith("title-fuzzy")


def test_a_listing_cut_at_its_limit_says_so_first_and_the_nearest_title_after(tmp_path, ydl, caplog):
    """The same channel read at the default catalogue_limit of 40, as it was set up:
    every classic is further in. Mr Happy is still held by Mini Adventures' short in
    the first 40, which is far, and says so."""
    recorded = json.loads((FIXTURES / "mrmenofficial_videos_2026_09_28.json").read_text(encoding="utf-8"))
    ydl.queue.append({"entries": [dict(video) for video in recorded["first_40"]]})
    wanted = [episode(season=1, number=n, title=video["title"].removeprefix("Mr Men, "), air=None, ident=100 + n)
              for n, video in enumerate(recorded["further_in"], 1)]
    spec = SeriesSpec(tvdb_id=81339, sources=[SourceSpec(type="youtube", options={"url": recorded["channel"]})])
    runner = make_runner(tmp_path, max_probes_per_run=0)

    plan = runner._plan(spec, wanted, "Mr Men")
    rows = _unmatched_rows(runner, spec, plan, wanted)

    cut = ("no source has it; youtube stopped at its catalogue_limit of 40 and may have more further in: "
           "raise it to look further")
    assert rows["Mr Worry"].detail == cut
    assert rows["Mr Snow"].detail == cut
    assert rows["Mr Happy"].detail == cut + (
        "; nearest listed title 'Mr. Happy \U0001f603 - Mr. Men Little Miss Mini Adventures - Season 2' "
        "scored 0.26 against fuzzy_threshold 0.82")


def test_a_listing_cut_at_its_limit_suggests_no_title_strip(tmp_path, ydl, caplog):
    """All 28 episodes against those first 40. Five of Mini Adventures' first-season
    shorts are called "Mr. Bump - Mr. Men Little Miss Mini Adventures" and the like,
    and that literal would make them exact titles for five classic episodes: shorts
    of two and a half minutes, from another show. Read to its end, the channel's
    "Mr Men, " makes 26 and wins, but these 40 hold none of those. So a listing that
    stopped at its limit suggests nothing, and its rows still name what they saw."""
    recorded = json.loads((FIXTURES / "mrmenofficial_videos_2026_09_28.json").read_text(encoding="utf-8"))
    ydl.queue.append({"entries": [dict(video) for video in recorded["first_40"]]})
    spec = SeriesSpec(tvdb_id=81339, sources=[SourceSpec(type="youtube", options={"url": recorded["channel"]})])
    runner = make_runner(tmp_path, max_probes_per_run=0)
    wanted = _classics(_recorded())

    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, wanted, "Mr Men")
    rows = _unmatched_rows(runner, spec, plan, wanted)

    assert len(rows) == 28 and _strip_lines(caplog) == []
    assert ("nearest listed title 'Mr. Bump - Mr. Men Little Miss Mini Adventures' scored 0.28 "
            in rows["Mr Bump"].detail)
    assert not any("title_strip" in row.detail for row in rows.values())


# ── a small world for the rest ───────────────────────────────────────────────


class _Listed(Source):
    """Lists the videos it is given, in order, and probes nothing."""

    name = "youtube"

    def __init__(self, videos):
        self.videos = videos

    def enumerate(self, limit):
        return [dataclasses.replace(video) for video in self.videos[:limit]]

    def resolve(self, cand):
        return None


def _ep(number, title, season=1):
    return episode(season=season, number=number, title=title, air=None, ident=season * 100 + number)


def _video(ident, title, **kw):
    return candidate(source="youtube", ident=ident, title=title, **kw)


def _plan_world(tmp_path, monkeypatch, caplog, sources, wanted, *, tvdb=1, queue=None, spec_kw=None,
                prepare=None, **cfg):
    """Plan `wanted` against `sources`, each (type, label, options, videos), and
    return (plan, every episode's row by its id)."""
    listings = {label: videos for _kind, label, _options, videos in sources}
    monkeypatch.setattr(runner_mod, "build", lambda kind, options, *rest: _Listed(listings[options["label"]]))
    spec = SeriesSpec(tvdb_id=tvdb, **(spec_kw or {}), sources=[
        SourceSpec(type=kind, options={"url": f"https://example.invalid/{label}", "label": label, **options})
        for kind, label, options, _videos in sources])
    runner = make_runner(tmp_path, max_probes_per_run=0, **cfg)
    runner.queue = queue
    if prepare is not None:
        prepare(runner)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, wanted, SHOW)
    return plan, {ep.id: runner._fulfil(spec, SHOW, ep, plan) for ep in wanted}


def test_only_a_no_source_has_it_row_says_it(tmp_path, monkeypatch, caplog):
    """A titled video holds each of these four episodes. One is matched and rejected
    for its length, one waits for a premiere, and one's only match is one the
    download queue was told to skip: those rows are about something else and say
    only that. The fourth is a "no source has it" row."""
    rejected, waits, nothing, skipped = (_ep(1, "Alpha Bravo"), _ep(2, "Charlie Delta"), _ep(3, "Echo Foxtrot"),
                                         _ep(4, "Golf Hotel"))
    queue = FakeQueue()
    queue.snap.dead["youtube:golf"] = dead("youtube:golf", season=1, number=4, reason="cancelled")
    videos = [_video("alpha", "Alpha Bravo", duration=30, resolved=True), _video("alpha-x", "Alpha Bravo | Extras"),
              _video("charlie", "Charlie Delta", upcoming=True), _video("charlie-x", "Charlie Delta | Extras"),
              _video("golf", "Golf Hotel"), _video("golf-x", "Golf Hotel | Extras"),
              _video("echo-x", "Echo Foxtrot | Extras")]

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)],
                          [rejected, waits, nothing, skipped], tvdb=QUEUE_TVDB, queue=queue,
                          spec_kw={"min_duration": 600})

    assert rows[rejected.id].status == "rejected"
    assert "premiere" in rows[waits.id].detail
    assert rows[skipped.id].detail.startswith("the only match (youtube:golf) was skipped by hand")
    for ep in (rejected, waits, skipped):
        assert "nearest" not in rows[ep.id].detail, rows[ep.id]
    assert rows[nothing.id].detail.startswith("no source has it; nearest listed title 'Echo Foxtrot | Extras' scored ")


def test_the_nearest_title_is_one_the_passes_could_still_have_given_it(tmp_path, monkeypatch, caplog):
    """Not one another episode took, not a known-dead video and not a premiere: each
    of those holds an episode's title here, and none is named. What every pass
    could have chosen and did not is what scored under the bar."""
    taken, romeo, tango, victor, xray = (_ep(1, "Romeo Sierra"), _ep(2, "Romeo"), _ep(3, "Tango Uniform"),
                                         _ep(4, "Victor Whiskey"), _ep(5, "X-ray Yankee"))
    videos = [_video("romeo", "Romeo Sierra"), _video("tango", "Tango Uniform | Extras"),
              _video("victor", "Victor Whiskey | Extras", upcoming=True), _video("xray", "X-ray Yankee | Extras")]

    plan, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)],
                             [taken, romeo, tango, victor, xray],
                             prepare=lambda runner: runner.cache.record_failure(cache_key("youtube", "tango")))

    assert plan.assignments[taken.id][0].id == "romeo"
    for ep in (romeo, tango, victor):
        assert rows[ep.id].detail == "no source has it", rows[ep.id]
    assert "nearest listed title 'X-ray Yankee | Extras' scored " in rows[xray.id].detail


def test_a_video_a_later_source_took_is_not_named(tmp_path, monkeypatch, caplog):
    """A playlist and the channel it came from list one video. The playlist's title
    for it holds "Romeo" and misses "Romeo Sierra" (0.77), and the channel's is
    exactly "Romeo Sierra", which takes it there. The playlist left it over, and it
    is still not "Romeo"'s nearest title."""
    sierra, romeo = _ep(1, "Romeo Sierra"), _ep(2, "Romeo")

    plan, rows = _plan_world(tmp_path, monkeypatch, caplog,
                             [("youtube", "playlist", {}, [_video("v", "Romeo Sierra | Extras")]),
                              ("youtube", "channel", {}, [_video("v", "Romeo Sierra")])], [sierra, romeo])

    assert plan.assignments[sierra.id][0].title == "Romeo Sierra"
    assert rows[romeo.id].detail == "no source has it"


def test_of_two_titles_that_score_alike_the_first_listed_is_named(tmp_path, monkeypatch, caplog):
    sierra = _ep(1, "Sierra Tango")
    videos = [_video("one", "Sierra Tango | Uploads A"), _video("two", "Sierra Tango | Uploads B")]

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], [sierra])

    assert "nearest listed title 'Sierra Tango | Uploads A' scored " in rows[sierra.id].detail


def test_a_title_too_short_or_too_common_to_mean_anything_holds_nothing(tmp_path, monkeypatch, caplog):
    """"Up" is in "Grown Up Stuff" and "On the Show" in "Live on the Show Tonight",
    and neither says those videos are those episodes: a title needs a word of three
    letters or more that isn't one of the matcher's stopwords. "Episode 103" is no
    title at all, and "Part 1" is not "Part 10". "Cow" is long enough."""
    up, common, placeholder, part, cow = (_ep(1, "Up"), _ep(2, "On the Show"), _ep(3, "Episode 103"),
                                         _ep(4, "Part 1"), _ep(5, "Cow"))
    videos = [_video("up", "Grown Up Stuff"), _video("common", "Live on the Show Tonight"),
              _video("placeholder", "Episode 103 | Some Show"), _video("part", "Part 10 | Some Show"),
              _video("cow", "Cow | Get Squiggling")]

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)],
                          [up, common, placeholder, part, cow])

    for ep in (up, common, placeholder, part):
        assert rows[ep.id].detail == "no source has it", rows[ep.id]
    assert rows[cow.id].detail.startswith("no source has it; nearest listed title 'Cow | Get Squiggling' scored ")


def test_a_title_goes_on_a_row_on_one_line_cut_short_and_with_no_address(tmp_path, monkeypatch, caplog):
    """Titles come off other people's pages, and a row is drawn on a page with no
    login and printed as a line of the one-shot report. A control character goes,
    a line break is a space, an address is "<url>", and the whole is cut past 80,
    after the address is taken out: Quebec Romeo's is long, and what follows it
    still fits. A title of exactly 80 is shown whole."""
    kilo, mike, oscar, quebec, sierra = (_ep(1, "Kilo Lima"), _ep(2, "Mike November"), _ep(3, "Oscar Papa"),
                                         _ep(4, "Quebec Romeo"), _ep(5, "Sierra Tango"))
    long_title = "Oscar Papa | " + "a long tail " * 10
    eighty = ("Sierra Tango | " + "a long tail " * 6)[:80]
    assert len(eighty) == 80 and not eighty.endswith(" ")
    videos = [_video("kilo", "Kilo Lima\x07 | Some\nChannel\u202e"),
              _video("mike", "Mike November | more at https://user:secret@example.com/watch?token=abc"),
              _video("oscar", long_title),
              _video("quebec", "Quebec Romeo | see https://example.com/" + "p" * 60 + " after the address"),
              _video("sierra", eighty)]

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)],
                          [kilo, mike, oscar, quebec, sierra])

    assert "nearest listed title 'Kilo Lima | Some Channel' scored " in rows[kilo.id].detail
    assert "nearest listed title 'Mike November | more at <url>' scored " in rows[mike.id].detail
    shown = " ".join(long_title.split())[:80].rstrip() + "…"
    assert f"nearest listed title {shown!r} scored " in rows[oscar.id].detail
    assert "nearest listed title 'Quebec Romeo | see <url> after the address' scored " in rows[quebec.id].detail
    assert f"nearest listed title {eighty!r} scored " in rows[sierra.id].detail
    for row in rows.values():
        assert not any(c in row.detail for c in "\x07\n\r\u202e"), row.detail
        assert "secret" not in row.detail and "example.com" not in row.detail and "token" not in row.detail


def test_the_score_is_cut_not_rounded_and_the_bar_is_the_one_set(tmp_path, monkeypatch, caplog):
    """'Mr Bounce two' scores 0.818 against "Mr Bounce". Rounded, that reads 0.82,
    which is the default bar it missed; cut, it reads 0.81. The bar is the one
    set, as it was set: 0.825 rounded to two places would read 0.82."""
    bounce = _ep(1, "Mr Bounce")

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, [_video("b", "Mr Bounce two")])],
                          [bounce], fuzzy_threshold=0.825)

    assert rows[bounce.id].detail == (
        "no source has it; nearest listed title 'Mr Bounce two' scored 0.81 against fuzzy_threshold 0.825")


def test_the_score_is_the_one_fuzzy_match_compared_with_the_bar(tmp_path, monkeypatch, caplog):
    """difflib's ratio depends on which title goes first once the second is 200
    characters or more, where it starts passing over the characters that title
    uses most. Against this one "Mr Messy" scores 0.046 with the episode first, as
    fuzzy_match has it, and 0.074 the other way round. The row shows the first."""
    messy = _ep(1, "Mr Messy")
    title = "Mr Men Little Miss Messy " * 8 + "| Mr Messy"

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, [_video("m", title)])], [messy])

    assert round(title_ratio(messy.title, title), 3) == 0.046 and round(title_ratio(title, messy.title), 3) == 0.074
    assert "scored 0.04 against fuzzy_threshold 0.82" in rows[messy.id].detail


# ── the title_strip ──────────────────────────────────────────────────────────


def _decorated(label, tail, count, first=1):
    """`count` episodes, and a YouTube source `label` whose videos are their titles
    with `tail` after each."""
    eps = [_ep(first + n, f"{label.title()} Episode Number {first + n}") for n in range(count)]
    return eps, ("youtube", label, {}, [_video(f"{label}{ep.number}", ep.title + tail) for ep in eps])


def _exact_videos_with(tmp_path, monkeypatch, caplog, videos, wanted, literal, **kw):
    """What the suggestion is a claim about: {episode id: the id of the video the plan
    matches it to by exact title} when `videos` are listed by a source with `literal`
    as its title_strip, taken out by YoutubeSource's own code."""
    clean = YoutubeSource("https://example.invalid/uploads", title_strip=literal)._clean
    stripped = [dataclasses.replace(video, title=clean(video.title)) for video in videos]
    plan, _ = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, stripped)], wanted, **kw)
    return {ep_id: cand.id for ep_id, (cand, how) in plan.assignments.items() if how == "title-exact"}


def _exact_with(tmp_path, monkeypatch, caplog, videos, wanted, literal, **kw):
    """The episodes of `wanted` that are matched by exact title then, in order."""
    exact = _exact_videos_with(tmp_path, monkeypatch, caplog, videos, wanted, literal, **kw)
    return [ep for ep in wanted if ep.id in exact]


def test_a_literal_is_suggested_only_if_it_can_be_shown_as_it_must_be_typed(tmp_path, monkeypatch, caplog):
    """A non-breaking space, an address, a backslash, both kinds of quote, or more
    than the 80 characters a row shows: each of these makes three titles exact,
    and none could be copied off a row into config.yml as it reads there, so none
    is suggested. A plain literal is, and so is one of exactly 80."""
    eighty = " | " + ("Some Long Channel Name " * 4)[:77]
    assert len(eighty) == 80
    wanted, sources = [], []
    for n, (label, tail) in enumerate((("nbsp", " |\xa0Some Long Channel Name"),
                                       ("address", " | https://example.com/some/long/path"),
                                       ("backslash", " \\ Some Long Channel Name"),
                                       ("quotes", " | 'Some' \"Long Channel Name\""),
                                       ("long", eighty + "g"),
                                       ("eighty", eighty),
                                       ("plain", TAIL))):
        eps, source = _decorated(label, tail, 3, first=10 * n + 1)
        wanted += eps
        sources.append(source)

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, sources, wanted)

    assert [r.getMessage() for r in _strip_lines(caplog)] == [
        f"  eighty: a title_strip of {eighty!r} would make 3 of the 21 unmatched episodes exact titles",
        f"  plain: a title_strip of {TAIL!r} would make 3 of the 21 unmatched episodes exact titles"]
    fixed = [ep.title for ep in wanted if "title_strip" in rows[ep.id].detail]
    assert fixed == [ep.title for ep in wanted if ep.title.startswith(("Eighty", "Plain"))]
    assert rows[wanted[-1].id].detail.endswith(
        f"; a title_strip of {TAIL!r} on plain would make 3 of these exact titles")


def test_a_title_written_with_other_punctuation_is_still_found(tmp_path, monkeypatch, caplog):
    """TVDB's "Mr Bump" is the channel's "Mr. Bump": the literal beside it is found
    in the title as listed, and what it leaves is an exact title."""
    wanted = [_ep(1, "Mr Bump"), _ep(2, "Mr Tickle"), _ep(3, "Mr Strong")]
    videos = [_video(f"v{ep.number}", ep.title.replace("Mr ", "Mr. ") + TAIL) for ep in wanted]

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert [r.getMessage() for r in _strip_lines(caplog)] == [
        f"  uploads: a title_strip of {TAIL!r} would make 3 of the 3 unmatched episodes exact titles"]


@pytest.mark.parametrize("count", [2, 3])
def test_a_literal_has_to_fix_three_to_be_suggested(tmp_path, monkeypatch, caplog, count):
    wanted, source = _decorated("uploads", TAIL, count)

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [source], wanted)

    said = [r.getMessage() for r in _strip_lines(caplog)]
    suggested = [ep for ep in wanted if "title_strip" in rows[ep.id].detail]
    if count < 3:
        assert said == [] and suggested == []
    else:
        assert said == [f"  uploads: a title_strip of {TAIL!r} would make 3 of the 3 unmatched episodes exact titles"]
        assert suggested == wanted


def test_a_literal_found_beside_fewer_than_three_episodes_is_not_tried(tmp_path, monkeypatch, caplog):
    """A literal is tried only once it is found beside three episodes' titles, all
    of one side of each with nothing on the other: that is the evidence that it is
    how the channel decorates them. " | Some Show" is beside two here. What stands
    beside Alpha One in "Alpha One | Some Show | Some Show" is the literal twice,
    which is a literal of its own, beside one. So nothing is tried, though taking
    " | Some Show" out would make all three exact."""
    wanted = [_ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three")]
    videos = [_video("a", "Alpha One | Some Show | Some Show"), _video("b", "Bravo Two | Some Show"),
              _video("c", "Charlie Three | Some Show")]

    _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert _strip_lines(caplog) == []


def test_a_literal_is_suggested_for_the_exact_titles_it_makes_not_how_often_it_is_found(
        tmp_path, monkeypatch, caplog):
    """" | Some Show" is around four of these titles and " - Some Show" around three.
    But two of the four are uploaded twice, and a title two videos share is not an
    exact title, so the first makes two and the second makes three."""
    alpha, bravo, charlie, delta, echo, foxtrot, golf = (
        _ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three"), _ep(4, "Delta Four"), _ep(5, "Echo Five"),
        _ep(6, "Foxtrot Six"), _ep(7, "Golf Seven"))
    videos = [_video("a1", "Alpha One | Some Show"), _video("a2", "Alpha One | Some Show"),
              _video("b", "Bravo Two | Some Show"), _video("c", "Charlie Three | Some Show"),
              _video("g1", "Golf Seven | Some Show"), _video("g2", "Golf Seven | Some Show"),
              _video("d", "Delta Four - Some Show"), _video("e", "Echo Five - Some Show"),
              _video("f", "Foxtrot Six - Some Show")]
    wanted = [alpha, bravo, charlie, delta, echo, foxtrot, golf]

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert [r.getMessage() for r in _strip_lines(caplog)] == [
        "  uploads: a title_strip of ' - Some Show' would make 3 of the 7 unmatched episodes exact titles"]
    assert [ep for ep in wanted if "title_strip" in rows[ep.id].detail] == [delta, echo, foxtrot]


def test_of_two_literals_that_make_as_many_the_one_found_more_often_is_suggested(tmp_path, monkeypatch, caplog):
    """" | Some Show" is around four of these titles and makes three exact (Alpha One
    is uploaded twice); " - Some Show" is around three and makes three too."""
    alpha, bravo, charlie, golf, delta, echo, foxtrot = (
        _ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three"), _ep(4, "Golf Seven"),
        _ep(5, "Delta Four"), _ep(6, "Echo Five"), _ep(7, "Foxtrot Six"))
    videos = [_video("a1", "Alpha One | Some Show"), _video("a2", "Alpha One | Some Show"),
              _video("b", "Bravo Two | Some Show"), _video("c", "Charlie Three | Some Show"),
              _video("g", "Golf Seven | Some Show"), _video("d", "Delta Four - Some Show"),
              _video("e", "Echo Five - Some Show"), _video("f", "Foxtrot Six - Some Show")]
    wanted = [alpha, bravo, charlie, golf, delta, echo, foxtrot]

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert [r.getMessage() for r in _strip_lines(caplog)] == [
        "  uploads: a title_strip of ' | Some Show' would make 3 of the 7 unmatched episodes exact titles"]
    assert [ep for ep in wanted if "title_strip" in rows[ep.id].detail] == [bravo, charlie, golf]


def test_a_title_with_something_either_side_of_the_episode_counts_for_no_literal(tmp_path, monkeypatch, caplog):
    """Three literals each make three of these exact titles, and the one found
    first, beside Echo Five, is suggested. "Intro: Delta Four | Some Show" has
    something on both sides of its episode's title, so no one literal could make
    it exact, and it is counted for neither side: counted, it would put " | Some
    Show" or "Intro: " ahead of the other two."""
    wanted = [_ep(1, "Echo Five"), _ep(2, "Foxtrot Six"), _ep(3, "Golf Seven"), _ep(4, "Alpha One"),
              _ep(5, "Bravo Two"), _ep(6, "Charlie Three"), _ep(7, "Hotel Eight"), _ep(8, "India Nine"),
              _ep(9, "Juliet Ten"), _ep(10, "Delta Four")]
    videos = ([_video(f"dash{ep.number}", f"{ep.title} - Some Show") for ep in wanted[:3]]
              + [_video(f"bar{ep.number}", f"{ep.title} | Some Show") for ep in wanted[3:6]]
              + [_video(f"intro{ep.number}", f"Intro: {ep.title}") for ep in wanted[6:9]]
              + [_video("both", "Intro: Delta Four | Some Show")])

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert [r.getMessage() for r in _strip_lines(caplog)] == [
        "  uploads: a title_strip of ' - Some Show' would make 3 of the 10 unmatched episodes exact titles"]
    assert [ep for ep in wanted if "title_strip" in rows[ep.id].detail] == wanted[:3]


def test_a_title_two_videos_share_is_not_an_exact_title(tmp_path, monkeypatch, caplog):
    """Three titles have " | Some Show" after them, and one of the three is uploaded
    twice: taking it out makes two exact titles, not three, and nothing is suggested."""
    wanted = [_ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three")]
    videos = [_video("a1", "Alpha One | Some Show"), _video("a2", "Alpha One | Some Show"),
              _video("b", "Bravo Two | Some Show"), _video("c", "Charlie Three | Some Show")]

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert _strip_lines(caplog) == []
    assert not any("title_strip" in row.detail for row in rows.values())


def test_a_known_dead_video_is_not_counted_and_does_not_share_its_title(tmp_path, monkeypatch, caplog):
    """November Four's only upload is known-dead, and a title_strip can't make an
    exact title of a video no pass will choose, so it is not counted. Kilo One is
    uploaded twice and one of the two is known-dead: the exact-title pass never
    sees that one, so it doesn't stop the other being Kilo One's exact title, and
    Kilo One is counted. Planned again with the title_strip set, the same four are
    matched by exact title."""
    kilo, lima, mike, november, oscar = wanted = [_ep(1, "Kilo One"), _ep(2, "Lima Two"), _ep(3, "Mike Three"),
                                                  _ep(4, "November Four"), _ep(5, "Oscar Five")]
    videos = [_video("k1", "Kilo One | Some Show"), _video("k2", "Kilo One | Some Show"),
              _video("l", "Lima Two | Some Show"), _video("m", "Mike Three | Some Show"),
              _video("n", "November Four | Some Show"), _video("o", "Oscar Five | Some Show")]

    def known_dead(runner):
        for ident in ("k2", "n"):
            runner.cache.record_failure(cache_key("youtube", ident))

    _, rows = _plan_world(tmp_path / "said", monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted,
                          prepare=known_dead)
    said = [r.getMessage() for r in _strip_lines(caplog)]

    assert said == ["  uploads: a title_strip of ' | Some Show' would make 4 of the 5 unmatched episodes exact titles"]
    assert [ep for ep in wanted if "title_strip" in rows[ep.id].detail] == [kilo, lima, mike, oscar]
    assert _exact_with(tmp_path / "set", monkeypatch, caplog, videos, wanted, " | Some Show",
                       prepare=known_dead) == [kilo, lima, mike, oscar]


def test_a_premiere_does_not_share_its_title_with_the_upload_beside_it(tmp_path, monkeypatch, caplog):
    """A re-premiere listed beside the upload it repeats: the exact-title pass never
    sees a premiere, so the upload is Alpha One's exact title once the title_strip
    is out, and the title_strip makes all three exact."""
    wanted = [_ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three")]
    videos = [_video("a-premiere", "Alpha One | Some Show", upcoming=True), _video("a", "Alpha One | Some Show"),
              _video("b", "Bravo Two | Some Show"), _video("c", "Charlie Three | Some Show")]

    _, rows = _plan_world(tmp_path / "said", monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)
    said = [r.getMessage() for r in _strip_lines(caplog)]

    assert said == ["  uploads: a title_strip of ' | Some Show' would make 3 of the 3 unmatched episodes exact titles"]
    assert all(rows[ep.id].detail.endswith("; a title_strip of ' | Some Show' on uploads would make 3 of these "
                                           "exact titles") for ep in wanted)
    assert _exact_with(tmp_path / "set", monkeypatch, caplog, videos, wanted, " | Some Show") == wanted


def test_a_title_shared_with_a_video_another_episode_took_is_not_counted(tmp_path, monkeypatch, caplog):
    """Alpha One is uploaded twice, and Episode 8 takes one of the two by its air
    date. The exact-title pass comes before the date pass and sees both, so once
    the title_strip is out Alpha One has two videos with its title, and it is not
    counted. Planned again with it set, the other three are matched by exact title
    and Alpha One by a fuzzy one."""
    alpha, bravo, charlie, delta, eight = wanted = [
        _ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three"), _ep(4, "Delta Four"),
        episode(season=1, number=8, title="Episode 8", air="2026-01-05", ident=108)]
    videos = [_video("a1", "Alpha One | Some Show"), _video("a2", "Alpha One | Some Show", air="2026-01-05"),
              _video("b", "Bravo Two | Some Show"), _video("c", "Charlie Three | Some Show"),
              _video("d", "Delta Four | Some Show")]

    plan, rows = _plan_world(tmp_path / "said", monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)
    said = [r.getMessage() for r in _strip_lines(caplog)]

    assert (plan.assignments[eight.id][0].id, plan.assignments[eight.id][1]) == ("a2", "air-date")
    assert said == ["  uploads: a title_strip of ' | Some Show' would make 3 of the 4 unmatched episodes exact titles"]
    assert [ep for ep in wanted if "a title_strip of " in rows[ep.id].detail] == [bravo, charlie, delta]
    assert _exact_with(tmp_path / "set", monkeypatch, caplog, videos, wanted, " | Some Show") == [
        bravo, charlie, delta]


def test_an_episode_a_premiere_holds_is_not_one_of_the_unmatched(tmp_path, monkeypatch, caplog):
    """Delta Four's premiere is its exact title, and the episode waits for it: its
    row says so, it is not one of the episodes no source has, and nothing is worked
    out for it, though its aired copy carries the same " | Some Show"."""
    alpha, bravo, charlie, delta = wanted = [_ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three"),
                                             _ep(4, "Delta Four")]
    videos = [_video("a", "Alpha One | Some Show"), _video("b", "Bravo Two | Some Show"),
              _video("c", "Charlie Three | Some Show"), _video("d-premiere", "Delta Four", upcoming=True),
              _video("d", "Delta Four | Some Show")]

    plan, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert plan.assignments[delta.id][0].id == "d-premiere"
    assert rows[delta.id].detail.startswith("matched 'Delta Four' (youtube d-premiere), a premiere that hasn't aired")
    assert [r.getMessage() for r in _strip_lines(caplog)] == [
        "  uploads: a title_strip of ' | Some Show' would make 3 of the 3 unmatched episodes exact titles"]
    assert delta.id not in plan.nearest and all(delta.id not in fixes for _, _, _, fixes in plan.title_strips)
    assert [ep for ep in wanted if "a title_strip of " in rows[ep.id].detail] == [alpha, bravo, charlie]


def test_nothing_the_matcher_reads_on_the_far_side_is_nothing(tmp_path, monkeypatch, caplog):
    """A channel that ends some titles with "!" or an emoji. The exact-title pass
    reads a title through normalise(), which makes nothing of either, so "Mr Men
    Classics, " stands on one side of those episodes' titles with nothing on the
    other, and taking it out makes them exact. " (Full Episode)" is something on
    the other side, and Mr Messy is not counted."""
    happy, bump, tickle, strong, messy = wanted = [_ep(1, "Mr Happy"), _ep(2, "Mr Bump"), _ep(3, "Mr Tickle"),
                                                   _ep(4, "Mr Strong"), _ep(5, "Mr Messy")]
    videos = [_video("h", "Mr Men Classics, Mr Happy!"), _video("b", "Mr Men Classics, Mr Bump \U0001f603"),
              _video("t", "Mr Men Classics, Mr Tickle"), _video("s", "Mr Men Classics, Mr Strong!"),
              _video("m", "Mr Men Classics, Mr Messy (Full Episode)")]

    _, rows = _plan_world(tmp_path / "said", monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)
    said = [r.getMessage() for r in _strip_lines(caplog)]

    assert said == ["  uploads: a title_strip of 'Mr Men Classics, ' would make 4 of the 5 unmatched episodes "
                    "exact titles"]
    assert [ep for ep in wanted if "title_strip" in rows[ep.id].detail] == [happy, bump, tickle, strong]
    assert _exact_with(tmp_path / "set", monkeypatch, caplog, videos, wanted, "Mr Men Classics, ") == [
        happy, bump, tickle, strong]
    assert "title_strip" not in rows[messy.id].detail


def test_nothing_the_matcher_reads_before_the_title_is_nothing_either(tmp_path, monkeypatch, caplog):
    """The same the other way round: a star and an emoji before two of these titles,
    and the literal after all three. normalise() makes nothing of either, so " | Some
    Show" stands after each title with nothing before it, and taking it out makes all
    three exact."""
    wanted = [_ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three")]
    videos = [_video("a", "\u2605 Alpha One | Some Show"), _video("b", "\U0001f603 Bravo Two | Some Show"),
              _video("c", "Charlie Three | Some Show")]

    _plan_world(tmp_path / "said", monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)
    said = [r.getMessage() for r in _strip_lines(caplog)]

    assert said == ["  uploads: a title_strip of ' | Some Show' would make 3 of the 3 unmatched episodes exact titles"]
    assert _exact_with(tmp_path / "set", monkeypatch, caplog, videos, wanted, " | Some Show") == wanted


def _styled(text):
    """`text` in the bold letters (U+1D400 on) some channels write their titles in."""
    return "".join(unicodedata.lookup(f"MATHEMATICAL BOLD {'CAPITAL' if c.isupper() else 'SMALL'} {c.upper()}")
                   if c.isascii() and c.isalpha() else c for c in text)


def test_a_title_with_accents_or_styled_letters_is_found_as_the_matcher_finds_it(tmp_path, monkeypatch, caplog):
    """normalise() takes accents and styled letters off, so the exact-title pass
    finds "Crème Brûlée" in "Crème Brûlée | ...", "Storm Chasers" in it written in
    bold letters, and "Late at the Café" in a title that writes its é as an e and a
    mark (U+0301). The literal is found beside all three the same way, and it is
    the title as listed, the mark staying with its letter."""
    wanted = [_ep(1, "Crème Brûlée"), _ep(2, "Storm Chasers"), _ep(3, "Late at the Café")]
    videos = [_video("c", "Crème Brûlée" + TAIL), _video("s", _styled("Storm Chasers") + TAIL),
              _video("l", "Late at the Cafe\u0301" + TAIL)]

    _, rows = _plan_world(tmp_path / "said", monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)
    said = [r.getMessage() for r in _strip_lines(caplog)]

    assert said == [f"  uploads: a title_strip of {TAIL!r} would make 3 of the 3 unmatched episodes exact titles"]
    assert all("title_strip" in rows[ep.id].detail for ep in wanted)
    assert _exact_with(tmp_path / "set", monkeypatch, caplog, videos, wanted, TAIL) == wanted


def test_a_title_that_starts_with_a_mark_is_read_like_the_others(tmp_path, monkeypatch, caplog):
    """A mark goes with the letter before it, and one at the very start of a title has
    none. It is nothing to the matcher, so it is nothing before the episode's title,
    and " | Some Show" makes all three exact. Read wrong, it would end the series'
    plan with an error, for the sake of words."""
    wanted = [_ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three")]
    videos = [_video("a", "\u0301Alpha One | Some Show"), _video("b", "Bravo Two | Some Show"),
              _video("c", "Charlie Three | Some Show")]

    _plan_world(tmp_path / "said", monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)
    said = [r.getMessage() for r in _strip_lines(caplog)]

    assert said == ["  uploads: a title_strip of ' | Some Show' would make 3 of the 3 unmatched episodes exact titles"]
    assert _exact_with(tmp_path / "set", monkeypatch, caplog, videos, wanted, " | Some Show") == wanted


@pytest.mark.parametrize("show", ["Snowball", "Ballroom"])
def test_the_episode_s_title_is_found_as_a_whole_word(tmp_path, monkeypatch, caplog, show):
    """"Ball" is the end of "Snowball" and the start of "Ballroom", as well as the last
    word of "Snowball: Ball" and "Ballroom: Ball". The word is the episode's title, and
    what stands before it is the show's name and a colon."""
    wanted = [_ep(1, "Ball"), _ep(2, "Sled"), _ep(3, "Igloo")]
    videos = [_video(f"v{ep.number}", f"{show}: {ep.title}") for ep in wanted]

    _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert [r.getMessage() for r in _strip_lines(caplog)] == [
        f"  uploads: a title_strip of '{show}: ' would make 3 of the 3 unmatched episodes exact titles"]


def test_a_title_another_episode_took_is_not_counted_for_a_literal(tmp_path, monkeypatch, caplog):
    """"Alpha One - Some Show" is Episode 8's, taken by its air date, though it holds
    Alpha One's title. A literal is counted beside the titles the passes left over,
    so " - Some Show" is beside three episodes, as " | Some Show" is, and of two that
    make three exact titles each, the one found first is suggested."""
    wanted = [_ep(1, "Bravo Two"), _ep(2, "Charlie Three"), _ep(3, "Delta Four"), _ep(4, "Echo Five"),
              _ep(5, "Foxtrot Six"), _ep(6, "Golf Seven"), _ep(7, "Alpha One"),
              episode(season=1, number=8, title="Episode 8", air="2026-01-05", ident=108)]
    videos = ([_video(f"bar{ep.number}", f"{ep.title} | Some Show") for ep in wanted[:3]]
              + [_video(f"dash{ep.number}", f"{ep.title} - Some Show") for ep in wanted[3:6]]
              + [_video("alpha", "Alpha One - Some Show", air="2026-01-05")])

    plan, _ = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert (plan.assignments[108][0].id, plan.assignments[108][1]) == ("alpha", "air-date")
    assert [r.getMessage() for r in _strip_lines(caplog)] == [
        "  uploads: a title_strip of ' | Some Show' would make 3 of the 7 unmatched episodes exact titles"]


def test_one_video_is_counted_for_one_episode(tmp_path, monkeypatch, caplog):
    """TVDB can call two episodes the same. One video is the exact title of both,
    and the first takes it, as the matcher's first pass would."""
    first, second, juliet, lima = (_ep(1, "Hotel India"), _ep(1, "Hotel India", season=2), _ep(2, "Juliet Kilo"),
                                   _ep(3, "Lima Mike"))
    videos = [_video("h", "Hotel India | Some Show"), _video("j", "Juliet Kilo | Some Show"),
              _video("l", "Lima Mike | Some Show")]

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)],
                          [first, second, juliet, lima])

    assert [r.getMessage() for r in _strip_lines(caplog)] == [
        "  uploads: a title_strip of ' | Some Show' would make 3 of the 4 unmatched episodes exact titles"]
    assert [ep for ep in (first, second, juliet, lima) if "title_strip" in rows[ep.id].detail] == [first, juliet, lima]


def test_iview_and_a_source_with_a_title_regex_get_no_suggestion(tmp_path, monkeypatch, caplog):
    """title_strip is a YouTube source's option, so iview gets none. A YouTube
    source with a title_regex takes a title the pattern matches from its group and
    never strips it, and strips one the pattern doesn't match, but its listing
    doesn't keep which was which. The pattern here matched none of these titles,
    so a title_strip would reach every one, and the listing can't tell them from
    titles it took, so none is suggested. The rows still name their nearest
    titles."""
    on_iview, (_kind, label, options, videos) = _decorated("iview", TAIL, 3)
    iview = ("iview", label, options, videos)
    with_regex, (_kind, label, _options, videos) = _decorated("regex", TAIL, 3, first=11)
    youtube = ("youtube", label, {"title_regex": r"^(.+) \| Other$"}, videos)

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [iview, youtube], on_iview + with_regex)

    assert _strip_lines(caplog) == []
    for ep in on_iview + with_regex:
        assert rows[ep.id].detail.startswith(f"no source has it; nearest listed title '{ep.title}{TAIL}' scored ")
        assert "title_strip" not in rows[ep.id].detail


# ── the title it would make exact ────────────────────────────────────────────

# what follows the episode's title in a Mini Adventures short's
SHORTS = " - Mr. Men Little Miss Mini Adventures"
OFFICIAL = " | Some Long Official Channel Name"


def test_a_row_names_the_title_its_title_strip_would_make_exact_when_that_is_not_the_nearest(
        tmp_path, monkeypatch, caplog):
    """The nearest title is the one that scores highest, and the one a title_strip
    would make the episode's exact title can be another. Mr Happy's nearest is "Mr
    Happy (Full Episode)", at 0.55. But " - Mr. Men Little Miss Mini Adventures"
    stands after three episodes' titles, and taken out it makes a short of another
    show Mr Happy's exact title. A row that named only the full episode would have
    the operator check a video the title_strip leaves alone, so Mr Happy's row names
    the short as well. Mr Bump's nearest is the video it would make exact, and its
    row names that once."""
    happy, bump, tickle = wanted = [_ep(1, "Mr Happy"), _ep(2, "Mr Bump"), _ep(3, "Mr Tickle")]
    videos = [_video("full", "Mr Happy (Full Episode)"), _video("h", "Mr. Happy" + SHORTS),
              _video("b", "Mr. Bump" + SHORTS), _video("t", "Mr. Tickle" + SHORTS)]

    _, rows = _plan_world(tmp_path / "said", monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    fixes = f"; a title_strip of {SHORTS!r} on uploads would make 3 of these exact titles"
    assert rows[happy.id].detail == (
        "no source has it; nearest listed title 'Mr Happy (Full Episode)' scored 0.55 against fuzzy_threshold 0.82"
        + fixes + ", this one 'Mr. Happy - Mr. Men Little Miss Mini Adventures'")
    assert rows[bump.id].detail == (
        "no source has it; nearest listed title 'Mr. Bump - Mr. Men Little Miss Mini Adventures' scored 0.28 "
        "against fuzzy_threshold 0.82" + fixes)
    assert _exact_videos_with(tmp_path / "set", monkeypatch, caplog, videos, wanted, SHORTS) == {
        happy.id: "h", bump.id: "b", tickle.id: "t"}


def test_a_row_names_the_title_its_title_strip_would_make_exact_when_the_nearest_is_another_video(
        tmp_path, monkeypatch, caplog):
    """"Alpha One Song" is Alpha One's nearest title, at 0.78, and the channel's name
    after three episodes' titles makes "Alpha One | Some Long Official Channel Name"
    its exact title. The row names that one too."""
    alpha, bravo, charlie = wanted = [_ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three")]
    videos = [_video("song", "Alpha One Song"), _video("a", "Alpha One" + OFFICIAL),
              _video("b", "Bravo Two" + OFFICIAL), _video("c", "Charlie Three" + OFFICIAL)]

    _, rows = _plan_world(tmp_path / "said", monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert rows[alpha.id].detail == (
        "no source has it; nearest listed title 'Alpha One Song' scored 0.78 against fuzzy_threshold 0.82; "
        f"a title_strip of {OFFICIAL!r} on uploads would make 3 of these exact titles, "
        "this one 'Alpha One | Some Long Official Channel Name'")
    assert _exact_videos_with(tmp_path / "set", monkeypatch, caplog, videos, wanted, OFFICIAL) == {
        alpha.id: "a", bravo.id: "b", charlie.id: "c"}


def test_the_title_it_would_make_exact_goes_on_the_row_as_the_nearest_title_does(tmp_path, monkeypatch, caplog):
    """On one line, with no control character, and cut past 80. A bell and a line
    break before the episode's title are nothing to the matcher, so the literal
    after it is still the only thing beside it, and that literal is 75 characters:
    with "Alpha One" in front of it, the title is 84."""
    tail = " | " + ("Some Long Channel Name " * 4)[:72]
    alpha, bravo, charlie = wanted = [_ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three")]
    videos = [_video("song", "Alpha One Song"), _video("a", "\x07\nAlpha One" + tail),
              _video("b", "Bravo Two" + tail), _video("c", "Charlie Three" + tail)]

    _, rows = _plan_world(tmp_path, monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    shown = ("Alpha One" + tail)[:80].rstrip() + "…"
    assert len("Alpha One" + tail) == 84
    assert rows[alpha.id].detail.endswith(f"; a title_strip of {tail!r} on uploads would make 3 of these exact "
                                          f"titles, this one {shown!r}")


def test_a_row_with_no_nearest_title_names_the_title_it_would_make_exact(tmp_path, monkeypatch, caplog):
    """title_strip takes its literal out wherever it stands in a title, so it can make
    an exact title of one that doesn't hold the episode's title whole: "Delta Fo |
    Some Showur" is "Delta Four" once " | Some Show" is out. Nothing holds "Delta
    Four", so its row names no nearest title, and the one it would make exact is
    the only title it names."""
    alpha, bravo, charlie, delta = wanted = [_ep(1, "Alpha One"), _ep(2, "Bravo Two"), _ep(3, "Charlie Three"),
                                             _ep(4, "Delta Four")]
    videos = [_video("a", "Alpha One | Some Show"), _video("b", "Bravo Two | Some Show"),
              _video("c", "Charlie Three | Some Show"), _video("d", "Delta Fo | Some Showur")]

    _, rows = _plan_world(tmp_path / "said", monkeypatch, caplog, [("youtube", "uploads", {}, videos)], wanted)

    assert rows[delta.id].detail == ("no source has it; a title_strip of ' | Some Show' on uploads would make 4 of "
                                     "these exact titles, this one 'Delta Fo | Some Showur'")
    assert _exact_videos_with(tmp_path / "set", monkeypatch, caplog, videos, wanted, " | Some Show") == {
        alpha.id: "a", bravo.id: "b", charlie.id: "c", delta.id: "d"}


# ── words only ───────────────────────────────────────────────────────────────


def test_never_a_title_for_the_incident_of_the_reboots_numbers(tmp_path, monkeypatch, caplog):
    """tests/fixtures/mrmen_2026_09_28.json: The Mr. Men Show's eight wanted episodes
    against the eight videos that claimed them by number, every claim now refused.
    Every one of those videos is named for a different episode, and none holds a
    wanted episode's title, so every row says "no source has it" and nothing else."""
    recorded = json.loads((FIXTURES / "mrmen_2026_09_28.json").read_text(encoding="utf-8"))
    claimants = [_video(c["id"], c["title"], duration=c["duration"]) for c in recorded["claimants"]]
    every = [episode(season=e["season"], number=e["number"], title=e["title"], air=e["air_date"],
                     ident=e["season"] * 100 + e["number"], monitored=e["monitored"], has_file=e["has_file"])
             for e in recorded["episodes"]]
    wanted = [e for e in every if e.season and e.monitored and not e.has_file]
    monkeypatch.setattr(runner_mod, "build", lambda *args, **kwargs: _Listed(claimants))
    spec = SeriesSpec(tvdb_id=85545,
                      sources=[SourceSpec(type="youtube", options={"url": "https://example.invalid/pl"})])
    runner = make_runner(tmp_path, max_probes_per_run=0)

    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, wanted, recorded["series_title"], lambda: every)

    assert plan.assignments == {} and len(wanted) == 8
    assert [runner._fulfil(spec, recorded["series_title"], ep, plan).detail for ep in wanted] == [
        "no source has it"] * 8
    assert _strip_lines(caplog) == []


def _plan_two_sources(tmp_path, ydl, caplog):
    """The classic series with two sources over the recorded channel: a playlist of
    the classics in its first 170 videos, with the title_strip, which matches twelve
    episodes, and then the whole channel without one, which matches none of the
    other sixteen. Everything the plan decides, the listings it asked for and what
    it cached, and the rows of the sixteen."""
    recorded = _recorded()
    videos = recorded["videos"]
    playlist = [dict(v) for i, v in enumerate(videos) if i < 170 and v["title"].startswith("Mr Men, ")]
    ydl.queue.extend([{"entries": playlist}, {"entries": [dict(v) for v in videos]}])
    asked = len(ydl.calls)
    spec = SeriesSpec(tvdb_id=81339, sources=[
        SourceSpec(type="youtube", options={"url": "https://www.youtube.com/playlist?list=PLclassics",
                                            "label": "classics", "title_strip": "Mr Men, ", "catalogue_ttl_hours": 24}),
        SourceSpec(type="youtube", options={"url": recorded["channel"], "label": "channel", "catalogue_limit": 700,
                                            "catalogue_ttl_hours": 24})])
    runner = make_runner(tmp_path, max_probes_per_run=0)
    wanted = _classics(recorded)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, wanted, "Mr Men")
    decided = {
        "assignments": {ep: (cand.id, how) for ep, (cand, how) in plan.assignments.items()},
        "listed": plan.listed,
        "duration_floor": plan.duration_floor,
        "full_listings": plan.full_listings,
        "asked": ydl.calls[asked:],
        # read back with the digest each source asks the cache with, the only one
        # it serves a listing to (cataloguecache.listing_digest)
        "cached": {s.label: [(c.id, c.title) for c in runner.catalogue.lookup(
                       catalogue_key(81339, s.label), 24,
                       listing_digest(s.type, s.options,
                                      int(s.options.get("catalogue_limit", runner.cfg.catalogue_limit)),
                                      runner.cfg.provider(s.type).ytdl))]
                   for s in spec.sources},
    }
    return decided, _unmatched_rows(runner, spec, plan, wanted)


def test_the_plan_is_the_same_with_the_words_and_without_them(tmp_path, ydl, caplog, monkeypatch):
    """The same series planned twice over the same listings, once as it is and once
    with nothing worked out for its rows: the same matches by the same keys, the
    same listings asked for and the same listings cached. Only the rows differ."""
    said, said_rows = _plan_two_sources(tmp_path / "said", ydl, caplog)
    logged = [r.getMessage() for r in _strip_lines(caplog)]
    monkeypatch.setattr(Runner, "_near_misses", lambda *args, **kwargs: None, raising=False)
    unsaid, unsaid_rows = _plan_two_sources(tmp_path / "unsaid", ydl, caplog)

    assert said == unsaid
    assert len(said["assignments"]) == 12 and len(said_rows) == 16
    assert logged == ["  channel: a title_strip of 'Mr Men, ' would make 15 of the 16 unmatched episodes exact titles"]
    fixes = "; a title_strip of 'Mr Men, ' on channel would make 15 of these exact titles"
    assert said_rows["Mr Happy"].detail == (
        "no source has it; nearest listed title 'Mr Men, Mr Happy' scored 0.69 against fuzzy_threshold 0.82" + fixes)
    assert said_rows["Mr Dizzy"].detail == "no source has it"
    assert {row.detail for row in unsaid_rows.values()} == {"no source has it"}
