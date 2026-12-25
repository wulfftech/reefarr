"""A YouTube listing cut at its catalogue_limit is said to be cut even when fewer
videos come back.

yt-dlp's playlistend cuts a listing to catalogue_limit, and YoutubeSource.enumerate
then drops what isn't a video: the playlists a channel search mixes in, "NA"
placeholder rows and entries with no id. So a channel search cut at 500 with a
dozen playlists in it came back as 488, and nothing said it had stopped: the deep
backfill source the warning matters most for. The count
is taken before anything is dropped (Source.listed_raw), and the catalogue cache
keeps it beside the listing so a kept listing says the same.
"""

from __future__ import annotations

import json
import logging

from reefarr.cataloguecache import CatalogueCache, catalogue_key

from test_listing_cut_at_catalogue_limit import (NOBODY, SHOW, _kept_with, _plan_and_row, _spec,  # noqa: F401
                                                  _warnings)


def _with_playlists(label: str, videos: int, playlists: int) -> dict:
    entries = [{"id": f"{label}{i}", "title": f"{label} upload {i}",
                "url": f"https://www.youtube.com/watch?v={label}{i}"} for i in range(videos)]
    entries += [{"id": f"PL{i}", "_type": "playlist", "title": f"a playlist {i}",
                 "url": f"https://www.youtube.com/playlist?list=PL{i}"} for i in range(playlists)]
    return {"entries": entries}


def test_a_cut_listing_with_playlists_in_it_is_said_to_be_cut(tmp_path, ydl, caplog):
    ydl.queue.append(_with_playlists("search", 5, 2))

    _plan_and_row(tmp_path, _spec(("search", {"catalogue_limit": 7})), caplog)

    [said] = _warnings(caplog)
    assert said.startswith("  search: stopped at its catalogue_limit of 7 ")


def test_a_short_listing_with_playlists_in_it_is_not(tmp_path, ydl, caplog):
    ydl.queue.append(_with_playlists("search", 4, 2))

    _plan_and_row(tmp_path, _spec(("search", {"catalogue_limit": 7})), caplog)

    assert _warnings(caplog) == []


def test_a_kept_listing_keeps_the_count_it_was_cut_from(tmp_path, ydl, caplog):
    spec = _spec(("search", {"catalogue_limit": 7, "catalogue_ttl_hours": 24}))
    ydl.queue.append(_with_playlists("search", 5, 2))
    runner, _ = _plan_and_row(tmp_path, spec, caplog)
    runner.catalogue.save()
    caplog.clear()

    kept = json.loads(runner.catalogue.path.read_text(encoding="utf-8"))
    assert kept[catalogue_key(1, "search")]["listed_raw"] == 7

    # the next cycle serves it from the cache: no listing asked of yt-dlp
    _plan_and_row(tmp_path, spec, caplog)
    assert ydl.queue == []
    [said] = _warnings(caplog)
    assert said.startswith("  search: stopped at its catalogue_limit of 7 ")


def test_a_kept_count_that_isnt_one_is_no_count(tmp_path):
    path = tmp_path / "catalogue.json"
    listing = {"listed_at": 1, "listed_with": "d",
               "candidates": [{"source": "youtube", "id": "v1", "url": "https://example.test/v1",
                               "title": "Ep"}]}
    path.write_text(json.dumps({"1:a": {**listing, "listed_raw": True}, "1:b": {**listing, "listed_raw": 0},
                                "1:c": {**listing, "listed_raw": "7"}, "1:d": {**listing, "listed_raw": 3}}),
                    encoding="utf-8")

    cache = CatalogueCache(path)

    assert [cache.listed_raw(k) for k in ("1:a", "1:b", "1:c", "1:d", "1:none")] == [None, None, None, 3, None]


# ── the progress strip names a source as the rows and the log do ────────────


def test_the_strip_tells_two_unlabelled_sources_of_one_type_apart(tmp_path, ydl, caplog):
    """Two unlabelled YouTube entries read alike on the strip, which used the raw
    label; it now uses the name the rows and the log use."""
    from reefarr.config import SeriesSpec, SourceSpec
    from test_cataloguecache import make_runner

    spec = SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="youtube", options={"url": f"https://www.youtube.com/playlist?list=PL{n}"})
        for n in range(2)])
    ydl.queue.extend([_with_playlists("a", 3, 0), _with_playlists("b", 3, 0)])
    runner = make_runner(tmp_path, max_probes_per_run=0)
    stages = []
    runner.progress.stage = stages.append

    runner._plan(spec, [NOBODY], SHOW)

    listing = [s for s in stages if s.startswith("listing ")]
    assert listing == ["listing source 1 (youtube)", "listing source 2 (youtube)"], stages
