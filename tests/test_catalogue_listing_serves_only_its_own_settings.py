"""A cached listing is served only to the source entry, and the settings, it was listed with.

The catalogue cache keeps a source's listing for catalogue_ttl_hours, so that a deep
listing is walked once a day and not every cycle. For that long the listing stands in for
the source: a video that is not in it is a video the source does not have. So it has to be
the listing this entry would make now. One made to another catalogue_limit (the source's own
or the top level's), from another address, with its titles cleaned another way (title_strip,
title_regex), numbered as another season, or under other yt-dlp options leaves an episode
the source has with nothing to match, or matches it to a video the source would not list.

Each entry under a series' sources: has a slot of its own, label or no label. Two unlabelled
entries of one type are both "youtube" to SourceSpec.label, and the second is served its own
listing, not the first one's.

What a listing was made with is a digest (listing_digest), and the file outlives the process
that wrote it, so the digest has to come out the same in every process that reads it.

tests/fixtures/catalogue_cache_2026_10_04.json is a catalogue cache file as the code at the
branch point of this change writes it: keyed by series and label, with nothing in it saying
what the listing was made with. It was made by running that code's Runner._plan over series
81339 as _cycle runs it below, with the two unlabelled entries A and B, A listed to a
catalogue_limit of 40. A's listing was stored as "81339:youtube", B was served that same
slot, and "Ginger", which only B lists, matched nothing. The tests move its listed_at to a
minute ago, so that what decides is what the file says about the listing and not its age.

Each cycle here is a new Runner over the same files, as each run of the loop is, and every
source lists the channel at its address through a fake whose enumerate() calls are
recorded. Listed again or served from the cache is whether enumerate() ran.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import time
from pathlib import Path

import pytest
from helpers import episode
from test_cataloguecache import make_cfg

import reefarr.runner as runner_mod
from reefarr import cataloguecache
from reefarr.config import ProviderSpec, SeriesSpec, SourceSpec
from reefarr.runner import Runner
from reefarr.sources import REGISTRY, Candidate

FIXTURE = Path(__file__).parent / "fixtures" / "catalogue_cache_2026_10_04.json"

A = "https://www.youtube.com/playlist?list=PL81339a"
B = "https://www.youtube.com/@b81339/videos"

# a word each, so that no two titles are alike enough for the fuzzy pass to pair them, and
# an episode is matched by its exact title or not at all. The fixture's listing is A's first 40
A_TITLES = ("Anchor Bramble Cobalt Dune Ember Fjord Glacier Harbour Iris Juniper Kestrel Lagoon Meadow "
            "Nectar Orchard Pebble Quarry Ridge Saffron Tundra Umber Valley Willow Yarrow Zephyr Acorn "
            "Basalt Canyon Delta Estuary Fern Granite Heath Inlet Jasper Kelp Lichen Marsh Nimbus Oasis "
            "Prairie Quartz Reef Summit Thicket Upland Vale Wharf Yew Zinnia Alder Birch Cedar Driftwood "
            "Elm Flint Gorse Hazel Ivy Jetty").split()
B_TITLES = "Mango Pepper Walnut Ginger Olive Lemon Basil Clove Fennel Nutmeg".split()

# A's 44th video, past a listing of 40
SUMMIT = episode(season=1, number=43, title="Summit")
# B's 4th, and in no listing of A's
GINGER = episode(season=1, number=3, title="Ginger")
# in no listing at all, so that every source of the series is asked
NOWHERE = episode(season=1, number=99, title="Nowhere Near Any Of These")


def _channel(prefix: str, titles: list[str]) -> list[Candidate]:
    return [Candidate(source="youtube", id=f"{prefix}{n:02d}", url=f"https://www.youtube.com/watch?v={prefix}{n:02d}",
                      title=title, duration=1800) for n, title in enumerate(titles)]


CHANNELS = {A: _channel("a", A_TITLES), B: _channel("b", B_TITLES)}
# what any other address lists: one video, which is enough to be stored
ELSEWHERE = _channel("x", ["Solitary"])


class _Listed:
    """A source that lists the channel at its address, as deep as it is asked to, and
    writes down each time it does."""

    name = "youtube"
    ytdl_opts: dict = {}

    def __init__(self, address, listed: list):
        self.address, self.listed = address, listed

    def enumerate(self, limit):
        self.listed.append((self.address, limit))
        return [dataclasses.replace(c) for c in CHANNELS.get(self.address, ELSEWHERE)[:limit]]

    def resolve(self, cand):
        return cand


def _cycle(tmp_path, monkeypatch, sources, wanted=(NOWHERE,), **cfg):
    """One run of the loop over series 81339 with these (type, options) entries: a new
    Runner over the same files, its plan, and the cache saved as the end of a run saves
    it. Every source has catalogue_ttl_hours 24 from the top level unless it says
    otherwise. Returns (the plan, every enumerate() call as (address, limit))."""
    listed: list = []
    monkeypatch.setattr(runner_mod, "build", lambda kind, opts, creds=None, defaults=None: _Listed(
        opts.get("url") or opts.get("show") or opts.get("series"), listed))
    runner = Runner(make_cfg(tmp_path, **{"catalogue_ttl_hours": 24, **cfg}),
                    sonarr=None, dry_run=True, verify_parse=False)
    spec = SeriesSpec(tvdb_id=81339, sources=[SourceSpec(type=kind, options=dict(opts)) for kind, opts in sources])
    plan = runner._plan(spec, list(wanted))
    runner.catalogue.save()
    return plan, listed


def _matched(plan) -> dict:
    return {ep_id: cand.id for ep_id, (cand, _strategy) in plan.assignments.items()}


def _slots(tmp_path) -> set[str]:
    return set(json.loads((tmp_path / "catalogue-cache.json").read_text(encoding="utf-8")))


def _from_before(tmp_path, *keys: str) -> None:
    """The fixture's listing as the catalogue cache file, under each of `keys`, listed a
    minute ago."""
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    entry = recorded["81339:youtube"]
    assert set(recorded) == {"81339:youtube"} and set(entry) == {"listed_at", "candidates"}, \
        "precondition: the file as the code before this wrote it, with nothing saying what it was listed with"
    assert [c["title"] for c in entry["candidates"]] == A_TITLES[:40], "precondition: A's listing, to 40"
    entry["listed_at"] = time.time() - 60
    (tmp_path / "catalogue-cache.json").write_text(json.dumps({key: entry for key in keys}), encoding="utf-8")


# ── a slot for each entry ───────────────────────────────────────────────────


def test_two_unlabelled_entries_of_one_type_are_each_served_their_own_listing(tmp_path, monkeypatch):
    sources = [("youtube", {"url": A, "catalogue_limit": 60}), ("youtube", {"url": B})]

    plan, listed = _cycle(tmp_path, monkeypatch, sources, [SUMMIT, GINGER])

    assert listed == [(A, 60), (B, 40)]
    assert _matched(plan) == {SUMMIT.id: "a43", GINGER.id: "b03"}

    plan, listed = _cycle(tmp_path, monkeypatch, sources, [SUMMIT, GINGER])

    assert listed == [], "both served from the cache"
    assert _matched(plan) == {SUMMIT.id: "a43", GINGER.id: "b03"}


def test_two_entries_that_share_a_label_are_each_served_their_own_listing(tmp_path, monkeypatch):
    """A label is whatever an entry says it is, and two entries of a series can say the same
    one whatever their types. Sharing one slot, each would find the other's listing in it on
    every cycle and list again."""
    sources = [("youtube", {"url": A, "label": "planet"}), ("iview", {"show": "planet-america", "label": "planet"})]
    _plan, listed = _cycle(tmp_path, monkeypatch, sources)
    assert listed == [(A, 40), ("planet-america", 40)]

    _plan, listed = _cycle(tmp_path, monkeypatch, sources)

    assert listed == [], "both served from the cache"


# ── served only to the settings it was listed with ──────────────────────────


def test_a_raised_catalogue_limit_lists_the_source_again(tmp_path, monkeypatch):
    plan, listed = _cycle(tmp_path, monkeypatch, [("youtube", {"url": A, "catalogue_limit": 40})], [SUMMIT])
    assert listed == [(A, 40)] and _matched(plan) == {}, "precondition: Summit is past the 40th"
    _plan, listed = _cycle(tmp_path, monkeypatch, [("youtube", {"url": A, "catalogue_limit": 40})], [SUMMIT])
    assert listed == [], "precondition: the same settings are served from the cache"

    plan, listed = _cycle(tmp_path, monkeypatch, [("youtube", {"url": A, "catalogue_limit": 250})], [SUMMIT])

    assert listed == [(A, 250)]
    assert _matched(plan) == {SUMMIT.id: "a43"}


def test_a_raised_top_level_catalogue_limit_lists_it_again_too(tmp_path, monkeypatch):
    """A source with no catalogue_limit of its own is listed to the top level's, and that
    number is what it was listed with."""
    plan, listed = _cycle(tmp_path, monkeypatch, [("youtube", {"url": A})], [SUMMIT], catalogue_limit=40)
    assert listed == [(A, 40)] and _matched(plan) == {}, "precondition: Summit is past the 40th"
    _plan, listed = _cycle(tmp_path, monkeypatch, [("youtube", {"url": A})], [SUMMIT], catalogue_limit=40)
    assert listed == [], "precondition: the same settings are served from the cache"

    plan, listed = _cycle(tmp_path, monkeypatch, [("youtube", {"url": A})], [SUMMIT], catalogue_limit=250)

    assert listed == [(A, 250)]
    assert _matched(plan) == {SUMMIT.id: "a43"}


# (type, options) before and after a change to one setting that decides what a listing holds
CHANGED = {
    "address": (("youtube", {"url": A}), ("youtube", {"url": B})),
    "title_strip": (("youtube", {"url": A}), ("youtube", {"url": A, "title_strip": " | Planet America"})),
    "title_regex": (("youtube", {"url": A, "title_regex": r"^(.+?) \|"}),
                    ("youtube", {"url": A, "title_regex": r"^(.+) \|"})),
    "the source's yt_dlp block": (("youtube", {"url": A}),
                                  ("youtube", {"url": A, "yt_dlp": {"player_client": "android"}})),
    "catalogue_limit": (("youtube", {"url": A, "catalogue_limit": 40}),
                        ("youtube", {"url": A, "catalogue_limit": 250})),
    "an iview show": (("iview", {"show": "planet-america"}), ("iview", {"show": "media-watch"})),
    "a curiositystream series": (("curiositystream", {"series": "2"}), ("curiositystream", {"series": "3"})),
    "a curiositystream season": (("curiositystream", {"series": "2", "season": 1}),
                                 ("curiositystream", {"series": "2", "season": 2})),
    # season 0 is the specials, stated as a season like any other, and not no season at all
    "a curiositystream season 0, where it had none": (("curiositystream", {"series": "2"}),
                                                      ("curiositystream", {"series": "2", "season": 0})),
    # a slot is keyed by label, and a label is whatever the entry says it is
    "the type, under one label": (("youtube", {"url": A, "label": "same"}),
                                  ("iview", {"url": A, "label": "same"})),
}


@pytest.mark.parametrize("before, after", list(CHANGED.values()), ids=list(CHANGED))
def test_a_change_to_what_decides_a_listing_lists_the_source_again(tmp_path, monkeypatch, before, after):
    _plan, listed = _cycle(tmp_path, monkeypatch, [before])
    assert len(listed) == 1
    _plan, listed = _cycle(tmp_path, monkeypatch, [before])
    assert listed == [], "precondition: the same settings are served from the cache"

    _plan, listed = _cycle(tmp_path, monkeypatch, [after])

    assert len(listed) == 1


def test_a_change_to_the_providers_yt_dlp_block_lists_its_sources_again(tmp_path, monkeypatch):
    """A YouTube listing is made under the provider's block as well as the source's own."""
    android = {"youtube": ProviderSpec(ytdl={"player_client": "android"})}
    _plan, listed = _cycle(tmp_path, monkeypatch, [("youtube", {"url": A})])
    assert len(listed) == 1
    _plan, listed = _cycle(tmp_path, monkeypatch, [("youtube", {"url": A})])
    assert listed == [], "precondition: the same settings are served from the cache"

    _plan, listed = _cycle(tmp_path, monkeypatch, [("youtube", {"url": A})], providers=android)

    assert len(listed) == 1


# (type, options) before and after a change that leaves what is listed as it was
KEPT = {
    # how long a listing is good for, not what is in it
    "catalogue_ttl_hours": (("youtube", {"url": A}), ("youtube", {"url": A, "catalogue_ttl_hours": 48})),
    # whether a listing comes back, not what is in one
    "timeout": (("iview", {"show": "planet-america"}), ("iview", {"show": "planet-america", "timeout": 60})),
}


@pytest.mark.parametrize("before, after", list(KEPT.values()), ids=list(KEPT))
def test_a_change_to_anything_else_keeps_the_listing(tmp_path, monkeypatch, before, after):
    _plan, listed = _cycle(tmp_path, monkeypatch, [before])
    assert len(listed) == 1

    _plan, listed = _cycle(tmp_path, monkeypatch, [after])

    assert listed == []


# ── a file that does not say what its listings were made with ───────────────


def test_a_listing_that_does_not_say_what_it_was_made_with_is_listed_again_once(tmp_path, monkeypatch):
    """Even under the very settings it was in fact listed with: nothing in the file says
    so, and one listing is what a miss costs. What it lists replaces it, in its slot."""
    _from_before(tmp_path, "81339:youtube")
    sources = [("youtube", {"url": A, "catalogue_limit": 40})]

    _plan, listed = _cycle(tmp_path, monkeypatch, sources)
    assert listed == [(A, 40)]
    assert _slots(tmp_path) == {"81339:youtube"}

    _plan, listed = _cycle(tmp_path, monkeypatch, sources)
    assert listed == [], "listed with these settings, and stored saying so"


def test_neither_a_raised_limit_nor_the_second_entry_is_served_a_listing_from_before(tmp_path, monkeypatch):
    _from_before(tmp_path, "81339:youtube")
    sources = [("youtube", {"url": A, "catalogue_limit": 250}), ("youtube", {"url": B})]

    plan, listed = _cycle(tmp_path, monkeypatch, sources, [SUMMIT, GINGER])

    assert listed == [(A, 250), (B, 40)]
    assert _matched(plan) == {SUMMIT.id: "a43", GINGER.id: "b03"}
    # the first entry's listing replaced the one from before, and the second has a slot of its own
    assert "81339:youtube" in _slots(tmp_path) and len(_slots(tmp_path)) == 2


def test_labelled_entries_of_one_type_keep_the_slots_they_had(tmp_path, monkeypatch):
    """An entry that is the only one with its label keeps the slot it had, so what it
    lists replaces the listing from before and leaves nothing of it in the file."""
    _from_before(tmp_path, "81339:playlist", "81339:channel-search")
    sources = [("youtube", {"url": A, "label": "playlist"}), ("youtube", {"url": B, "label": "channel-search"})]

    _plan, listed = _cycle(tmp_path, monkeypatch, sources)

    assert listed == [(A, 40), (B, 40)]
    assert _slots(tmp_path) == {"81339:playlist", "81339:channel-search"}


# ── what a listing is made with ─────────────────────────────────────────────


def test_every_option_a_source_class_reads_has_been_weighed():
    """A source class reads its entry's options as its constructor's arguments. Each one
    either decides what a listing holds, and is in LISTED_WITH, or is named here with why
    it does not. A new one is neither until somebody decides which, and a listing made
    before it was changed would otherwise be served after."""
    left_out = {"timeout": "whether a listing comes back, not what is in one"}
    read = {name for cls in REGISTRY.values()
            for name, param in inspect.signature(cls.__init__).parameters.items()
            if name != "self" and param.kind is not param.VAR_KEYWORD}

    assert read - set(cataloguecache.LISTED_WITH) - set(left_out) == set()
    assert not set(left_out) & set(cataloguecache.LISTED_WITH)


# What listing_digest makes of two entries: config.example.yml's Planet America channel
# search, given a title_regex and a yt_dlp block of its own over its provider's, and a
# CuriosityStream collection pinned to a season. Between them they put text, a number and a
# block into the digest, beside options that are left out of it.
SEARCH = "https://www.youtube.com/@AbcNewsIndepth/search?query=Planet%20America"
KNOWN = {
    "the planet america channel search": (
        ("youtube", {"label": "channel-search", "url": SEARCH, "title_strip": " | Planet America",
                     "title_regex": r"^(.+?) \| Planet America", "yt_dlp": {"player_client": "android"},
                     "catalogue_limit": 500, "catalogue_ttl_hours": 24}, 500, {"format": "bv*+ba/b"}),
        "e68766a86776f4fd"),
    "a curiositystream collection": (
        ("curiositystream", {"series": "2042", "season": 3, "timeout": 30}, 40, {}),
        "3b915fbc951907c5"),
}


@pytest.mark.parametrize("args, digest", list(KNOWN.values()), ids=list(KNOWN))
def test_a_listing_digest_comes_out_the_same_in_every_process(args, digest):
    """The catalogue cache file outlives the process that wrote it: the loop after a restart
    or a deploy, and a one-shot run beside the loop, are served what another process stored.
    So listing_digest has to come out the same in every one of them. Python's own hash() does
    not: it is salted afresh in each process, and a digest taken with it would be a miss in
    every process but the one that listed it, so catalogue_ttl_hours would keep nothing past
    a restart, and a one-shot run and the loop would list again over each other's listings.
    A value pinned here is the same in every process, and a change to what the digest is
    taken over has to be made on purpose, because it lists every source with a
    catalogue_ttl_hours once more."""
    assert cataloguecache.listing_digest(*args) == digest
