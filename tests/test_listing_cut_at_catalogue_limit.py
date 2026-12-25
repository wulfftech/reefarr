"""A listing that comes back as long as its catalogue_limit says so.

catalogue_limit is how far into a source's listing a cycle reads: yt-dlp's
playlistend on YouTube, and the slice iview and CuriosityStream take of what
their APIs hand back. No listing is longer than it, so one exactly that long may
have stopped there with more behind it, and an episode further in reads "no
source has it" every cycle with nothing to say why. On a real channel the 28
wanted episodes sat at positions 125 to 214 of 215, the listing stopped at 40,
and the series read 28 of 28 "no source has it" for weeks. That channel's
listing, trimmed, is tests/fixtures/mrmenofficial_videos_2026_09_28.json.

So the log warns, naming the source by its label, and that series' "no source
has it" rows say which listing stopped at its limit and that raising the limit
looks further. "May", because a playlist of exactly that many videos looks the
same as a longer one cut short. Words and nothing else: what is listed,
matched, cached and probed is the same either way, which the last test pins.
"""

from __future__ import annotations

import dataclasses
import json
import logging
from pathlib import Path

from helpers import candidate, episode

import reefarr.runner as runner_mod
from test_cataloguecache import make_runner
from reefarr.cataloguecache import catalogue_key, listing_digest
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.probecache import cache_key
from reefarr.sources import Source

SHOW = "Some Show"
NOBODY = episode(season=1, number=9, title="Not In Any Listing", air="2020-03-04", ident=109)
FIXTURE = Path(__file__).parent / "fixtures" / "mrmenofficial_videos_2026_09_28.json"


def _spec(*sources: tuple[str, dict]) -> SeriesSpec:
    """A series of YouTube sources, each a (label, options) pair. The address says
    nothing about the label, so a line that names the source can only have got it
    from the label."""
    return SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="youtube", options={"url": f"https://www.youtube.com/playlist?list=PL{n}",
                                            "label": label, **options})
        for n, (label, options) in enumerate(sources)])


def _listing(label: str, count: int) -> dict:
    """yt-dlp's flat listing of `count` videos, none of them anything NOBODY is called."""
    return {"entries": [{"id": f"{label}{i}", "title": f"{label} upload {i}",
                         "url": f"https://www.youtube.com/watch?v={label}{i}"} for i in range(count)]}


def _cached(label: str, count: int) -> list:
    """The same listing as the catalogue cache keeps it."""
    return [candidate(source="youtube", ident=f"{label}{i}", title=f"{label} upload {i}")
            for i in range(count)]


def _warnings(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


def _kept_with(runner, spec, label: str, limit: int | None = None) -> str:
    """The listing_digest the runner asks the catalogue cache with for the source
    labelled `label`, at its own catalogue_limit, or at `limit` for a listing kept
    under another one. The cache serves a listing only to the settings it was
    listed with, so one stored with anything else is never served."""
    source = next(s for s in spec.sources if s.label == label)
    if limit is None:
        limit = int(source.options.get("catalogue_limit", runner.cfg.catalogue_limit))
    return listing_digest(source.type, source.options, limit, runner.cfg.provider(source.type).ytdl)


def _plan_and_row(tmp_path, spec, caplog, *, cached=()):
    """Plan NOBODY's series and return (the runner, NOBODY's row), with what the
    log said in caplog. No probes, so the fake yt-dlp answers the listings alone
    and in order. `cached` is what the catalogue cache holds first, as (label,
    how many videos, the catalogue_limit it was listed at, None for the
    source's own)."""
    runner = make_runner(tmp_path, max_probes_per_run=0)
    for label, count, limit in cached:
        runner.catalogue.store(catalogue_key(spec.tvdb_id, label), _cached(label, count),
                               _kept_with(runner, spec, label, limit))
    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, [NOBODY], SHOW)
    return runner, runner._fulfil(spec, SHOW, NOBODY, plan)


# ── the log ──────────────────────────────────────────────────────────────────


def test_a_listing_as_long_as_its_limit_is_warned_about_by_its_label(tmp_path, ydl, caplog):
    """By label, because two YouTube sources on one series are told apart by
    nothing else; with the limit, and the way out."""
    ydl.queue.append(_listing("official", 7))

    _plan_and_row(tmp_path, _spec(("official", {"catalogue_limit": 7})), caplog)

    assert ydl.opts_seen[0]["playlistend"] == 7, "the listing was read with the limit the line names"
    [said] = _warnings(caplog)
    assert said.startswith("  official: stopped at its catalogue_limit of 7 ")
    assert "may have more" in said
    assert "raise catalogue_limit on this source" in said
    assert "catalogue_ttl_hours" in said


def test_a_listing_shorter_than_its_limit_says_no_more_than_it_did(tmp_path, ydl, caplog):
    ydl.queue.append(_listing("official", 6))

    _, row = _plan_and_row(tmp_path, _spec(("official", {"catalogue_limit": 7})), caplog)

    assert _warnings(caplog) == []
    assert (row.status, row.detail) == ("no-match", "no source has it")


# ── the row ──────────────────────────────────────────────────────────────────


def test_the_row_no_source_has_says_which_listing_stopped_at_its_limit(tmp_path, ydl, caplog):
    """The tracked-series page, the one-shot report and the status cache all show
    this detail, once per episode, so it is one short line, and it says what to
    do: the log line with the rest of the way out is not on the page."""
    ydl.queue.append(_listing("official", 7))

    _, row = _plan_and_row(tmp_path, _spec(("official", {"catalogue_limit": 7})), caplog)

    assert row.status == "no-match"
    assert row.detail.startswith("no source has it; ")
    assert "official stopped at its catalogue_limit of 7 " in row.detail
    assert "may have more" in row.detail
    assert row.detail.endswith(": raise it to look further")
    assert "\n" not in row.detail


def test_every_listing_that_stopped_at_its_limit_is_named_in_the_order_read(tmp_path, ydl, caplog):
    """A series with a playlist and a deep channel search can have both stop at
    their limits. Read in an order no sort of them gives, by label or by limit
    either way, so the row can only have it from the reading. The one that came
    back short is not named: it was read to its end."""
    ydl.queue.extend([_listing("search", 5), _listing("uploads", 7), _listing("extras", 3),
                      _listing("official", 6)])
    spec = _spec(("search", {"catalogue_limit": 5}), ("uploads", {"catalogue_limit": 7}),
                 ("extras", {"catalogue_limit": 4}), ("official", {"catalogue_limit": 6}))

    _, row = _plan_and_row(tmp_path, spec, caplog)

    assert [said.split(":")[0].strip() for said in _warnings(caplog)] == ["search", "uploads", "official"]
    assert row.detail.startswith("no source has it; ")
    at = [row.detail.find(f"{label} stopped at its catalogue_limit of {limit} ")
          for label, limit in (("search", 5), ("uploads", 7), ("official", 6))]
    assert -1 not in at and at == sorted(at), row.detail
    assert "extras" not in row.detail


def test_what_no_pass_may_choose_still_counts_toward_the_limit(tmp_path, ydl, caplog):
    """Real channels and playlists carry deleted, private and premiere entries,
    and the download queue holds some of a series' videos. The limit cut the
    listing, not what the passes may choose from, so each one counts: here one
    of the seven is known-dead, one is the queue's and one is a premiere that
    hasn't aired, and the listing still stopped at its limit."""
    from test_queue_runner import FakeQueue, entry

    listing = _listing("official", 7)
    listing["entries"][0]["live_status"] = "is_upcoming"
    ydl.queue.append(listing)
    runner = make_runner(tmp_path, max_probes_per_run=0)
    runner.cache.record_failure(cache_key("youtube", "official1"))
    runner.queue = FakeQueue().add(entry(video="official2", state="running"))
    waits = episode(season=1, number=8, title="official upload 0", air="2020-03-05", ident=108)
    spec = _spec(("official", {"catalogue_limit": 7}))

    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, [waits, NOBODY], SHOW)
    row = runner._fulfil(spec, SHOW, NOBODY, plan)

    said = [r.getMessage() for r in caplog.records]
    # each of the three was taken for what it is
    assert "  official: 7 candidate(s), 1 known-dead" in said
    assert "  official: 1 excluded by the download queue" in said
    assert plan.assignments[waits.id][0].id == "official0", "the premiere is what that episode waits on"
    [warned] = _warnings(caplog)
    assert warned.startswith("  official: stopped at its catalogue_limit of 7 ")
    assert "official stopped at its catalogue_limit of 7 " in row.detail


# ── a listing from the catalogue cache ───────────────────────────────────────


def test_a_listing_from_the_catalogue_cache_was_cut_when_it_was_made(tmp_path, ydl, caplog):
    spec = _spec(("official", {"catalogue_limit": 7, "catalogue_ttl_hours": 24}))

    _, row = _plan_and_row(tmp_path, spec, caplog, cached=[("official", 7, None)])

    assert ydl.calls == [], "served from the cache, not listed"
    [said] = _warnings(caplog)
    assert "official" in said
    assert "official stopped at its catalogue_limit of 7 " in row.detail


def test_a_listing_kept_under_another_limit_is_read_again_at_this_one(tmp_path, ydl, caplog):
    """A listing the catalogue cache kept under a catalogue_limit of 9 is not
    served once the limit is 7: the cache serves a listing only to the settings
    it was listed with, the limit among them. So the source is listed again at
    7, and what is said is about that listing, which stopped there."""
    ydl.queue.append(_listing("official", 7))
    spec = _spec(("official", {"catalogue_limit": 7, "catalogue_ttl_hours": 24}))

    _, row = _plan_and_row(tmp_path, spec, caplog, cached=[("official", 9, 9)])

    assert len(ydl.calls) == 1, "listed again, not served from the cache"
    assert ydl.opts_seen[0]["playlistend"] == 7
    [said] = _warnings(caplog)
    assert said.startswith("  official: stopped at its catalogue_limit of 7 ")
    assert "official stopped at its catalogue_limit of 7 " in row.detail


# ── the channel that showed it ───────────────────────────────────────────────


def test_the_channel_that_showed_it_says_its_listing_stopped_at_40(tmp_path, ydl, caplog):
    """The classic Mr Men series as it was set up while it read 28 of 28 "no
    source has it": one YouTube source on @mrmenofficial, with no label and no
    catalogue_limit of its own, so it is named by its type. The forty newest
    videos are all from the newer shows, and every episode the series wanted
    is a classic further in. Three of those classics stand for the wanted
    episodes here, each named as its video is less the "Mr Men, " in front,
    with season and episode numbers of this test's own."""
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    ydl.queue.append({"entries": [dict(video) for video in recorded["first_40"]]})
    wanted = [episode(season=1, number=n, title=video["title"].removeprefix("Mr Men, "), air=None,
                      ident=100 + n)
              for n, video in enumerate(recorded["further_in"], 1)]
    spec = SeriesSpec(tvdb_id=81339, sources=[SourceSpec(type="youtube",
                                                         options={"url": recorded["channel"]})])
    runner = make_runner(tmp_path, max_probes_per_run=0)

    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, wanted, "Mr. Men")
    rows = [runner._fulfil(spec, "Mr. Men", ep, plan) for ep in wanted]

    assert ydl.calls[0][0] == "https://www.youtube.com/@mrmenofficial/videos", "the videos tab, newest first"
    assert ydl.opts_seen[0]["playlistend"] == 40, "read at the default catalogue_limit"
    assert min(video["index"] for video in recorded["further_in"]) >= 40, "every classic is past that"
    [said] = _warnings(caplog)
    assert said.startswith("  youtube: stopped at its catalogue_limit of 40 ")
    for row in rows:
        assert row.status == "no-match", row
        assert row.detail.startswith("no source has it; youtube stopped at its catalogue_limit of 40 "), row
        # the way out, and then, on Mr Happy's row, the nearest title in the
        # 40 that were read (tests/test_no_source_has_it_near_miss.py)
        assert "may have more further in: raise it to look further" in row.detail, row


# ── words only ───────────────────────────────────────────────────────────────


class _Cuts(Source):
    """Lists the first `limit` of its videos, as every real source cuts its
    listing, gives what it probes the date in `dates`, and writes down every
    request it is asked to make."""

    name = "youtube"

    def __init__(self, label, videos, dates, asked):
        self.label, self.videos, self.dates, self.asked = label, videos, dates, asked

    def enumerate(self, limit):
        self.asked.append(("list", self.label))
        return [dataclasses.replace(v) for v in self.videos[:limit]]

    def resolve(self, cand):
        self.asked.append(("probe", cand.id))
        cand.resolved = True
        cand.air_date = self.dates.get(cand.id)
        return cand


def _ep(number, title, air):
    return episode(season=1, number=number, title=title, air=air, ident=100 + number)


def _video(ident, title, *, upcoming=False):
    return candidate(source="youtube", ident=ident, title=title, upcoming=upcoming)


# one episode for each way a video is matched, each pass in turn: an exact
# title; a number a title states; a premiere's exact title, and a number one
# states; a date only a probe learns; a fuzzy title; a premiere that only a
# fuzzy title names; and an exact title in the second source
WANTED = [_ep(1, "Alpha Adventure", "2020-01-01"), _ep(2, "Bravo Business", "2020-01-08"),
          _ep(3, "Charlie Chases", "2020-01-15"), _ep(4, "Delta Dawn", "2020-01-22"),
          _ep(5, "Hotel Hum", "2020-01-29"), _ep(6, "India Island", "2020-02-05"),
          _ep(7, "Juliet Jungle", "2020-02-12"), _ep(8, "Kilo Kite", "2020-02-19"), NOBODY]
VIDEOS = {
    "official": [_video("o1", "Alpha Adventure"), _video("o2", None), _video("o3", "Charlie Chase"),
                 _video("o4", "Echo Elsewhere"), _video("o5", "Foxtrot Far"),
                 _video("o6", f"{SHOW} S1E5"), _video("o7", "India Island", upcoming=True),
                 _video("o8", "Juliet Jungles", upcoming=True),
                 _video("o9", f"{SHOW} S1E8", upcoming=True)],
    "uploads": [_video("u1", "Delta Dawn"), _video("u2", "Golf Green")],
}
DATES = {"o2": WANTED[1].air_date}
FULL = len(VIDEOS["official"])


def _plan_with(tmp_path, monkeypatch, caplog, limit):
    """Everything a plan decides, and the requests it took, with the first
    source's catalogue_limit at `limit`. Its own state files, so one plan's
    caches can't answer for the other."""
    asked = []
    monkeypatch.setattr(runner_mod, "build", lambda kind, opts, *rest: _Cuts(
        opts["label"], VIDEOS[opts["label"]], DATES, asked))
    runner = make_runner(tmp_path / f"limit-{limit}")
    spec = _spec(("official", {"catalogue_limit": limit, "catalogue_ttl_hours": 24}), ("uploads", {}))
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="reefarr.runner"):
        plan = runner._plan(spec, WANTED, SHOW)
    # read back with the digest the source asks the cache with, the only one it
    # serves a listing to: without it every lookup misses, and two plans that
    # cached different listings would read the same, as nothing
    cached = runner.catalogue.lookup(catalogue_key(spec.tvdb_id, "official"), 24,
                                     _kept_with(runner, spec, "official"))
    assert cached is not None, "the first source's listing was kept"
    decided = {
        "assignments": {ep: (cand.id, how) for ep, (cand, how) in plan.assignments.items()},
        "listed": plan.listed,
        "duration_floor": plan.duration_floor,
        "asked": asked,
        "cached": [(c.id, c.title) for c in cached],
    }
    return decided, runner._fulfil(spec, SHOW, NOBODY, plan).detail


def test_a_full_listing_changes_the_words_and_nothing_else(tmp_path, monkeypatch, caplog):
    """The same series planned twice over the same videos: once with the first
    source's limit at the length of its listing, so the listing is full, and
    once one past it, so it isn't. The same matches by the same keys, the same
    listings and probes in the same order, the second source still listed after
    the full one, and the same listing cached. Only the unmatched episode's row
    differs."""
    full, full_row = _plan_with(tmp_path, monkeypatch, caplog, limit=FULL)
    assert len(_warnings(caplog)) == 1, "the first plan's listing was the full one"
    short, short_row = _plan_with(tmp_path, monkeypatch, caplog, limit=FULL + 1)
    assert _warnings(caplog) == []

    assert full == short
    # and every pass made one of the matches, the second source's included
    number = {ep.id: ep.number for ep in WANTED}
    assert {number[ep]: (vid, how.split(":")[0]) for ep, (vid, how) in full["assignments"].items()} == {
        1: ("o1", "title-exact"),  # pass 1
        5: ("o6", "numbering"),  # 1b
        6: ("o7", "title-exact"),  # 1c, a premiere's exact title
        8: ("o9", "numbering"),  # 1c, a premiere's number
        2: ("o2", "air-date"),  # 2, the date a probe learns
        3: ("o3", "title-fuzzy"),  # 3
        7: ("o8", "title-fuzzy"),  # last, a premiere a fuzzy title names
        4: ("u1", "title-exact"),  # the second source
    }
    assert ("list", "uploads") in full["asked"]

    assert short_row == "no source has it"
    assert full_row.startswith(f"no source has it; official stopped at its catalogue_limit of {FULL} ")
