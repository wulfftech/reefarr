"""CatalogueCache: the thing that stops a deep backfill listing from being
re-walked every hour, plus the Runner wiring that actually calls it.
"""

from __future__ import annotations

import datetime
import json

from helpers import candidate, episode

from reefarr.cataloguecache import CatalogueCache, catalogue_key, listing_digest
from reefarr.config import Config, SeriesSpec, SourceSpec
from reefarr.runner import Runner


def make_cfg(tmp_path, **overrides) -> Config:
    kwargs = dict(
        sonarr_url="http://sonarr.invalid",
        sonarr_api_key="key",
        staging_dir=tmp_path / "staging",
        sonarr_staging_dir="/downloads/reefarr",
        series=[],
        probe_cache=tmp_path / "probe-cache.json",
        catalogue_cache=tmp_path / "catalogue-cache.json",
    )
    kwargs.update(overrides)
    return Config(**kwargs)


def make_runner(tmp_path, **cfg_overrides) -> Runner:
    cfg = make_cfg(tmp_path, **cfg_overrides)
    return Runner(cfg, sonarr=None, dry_run=True, verify_parse=False)


def youtube_spec(url="https://example.invalid/playlist", tvdb_id=1, **options) -> SeriesSpec:
    opts = {"url": url, **options}
    return SeriesSpec(tvdb_id=tvdb_id, sources=[SourceSpec(type="youtube", options=opts)])


def queue_listing(ydl, entries: list[dict]) -> None:
    """Queue the flat-listing response that source.enumerate() consumes first."""
    ydl.queue.append({"entries": entries})


def asked_with(cfg: Config, source: SourceSpec) -> str:
    """What Runner._plan asks the catalogue cache for this source's listing with: the
    listing_digest of its entry, its catalogue_limit (its own or the top level's) and its
    provider's yt_dlp block. A listing stored with it is one _plan is served."""
    limit = int(source.options.get("catalogue_limit", cfg.catalogue_limit))
    return listing_digest(source.type, source.options, limit, cfg.provider(source.type).ytdl)


# ── CatalogueCache on its own ────────────────────────────────────────────────


def test_missing_file_degrades_to_empty_cache(tmp_path):
    cache = CatalogueCache(tmp_path / "nope.json")
    assert cache.lookup("1:youtube", ttl_hours=24) is None


def test_corrupt_file_degrades_to_empty_cache(tmp_path):
    path = tmp_path / "catalogue-cache.json"
    path.write_text("{not json at all", encoding="utf-8")
    cache = CatalogueCache(path)
    assert cache.lookup("1:youtube", ttl_hours=24) is None
    # a degraded cache still has to be usable, not just non-crashing
    cache.store("1:youtube", [candidate(ident="vid1")])
    cache.save()
    assert json.loads(path.read_text(encoding="utf-8"))


def test_non_dict_json_degrades_to_empty_cache(tmp_path):
    path = tmp_path / "catalogue-cache.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    cache = CatalogueCache(path)
    assert cache.lookup("1:youtube", ttl_hours=24) is None


def test_save_then_load_round_trips_a_listing(tmp_path):
    path = tmp_path / "catalogue-cache.json"
    cache = CatalogueCache(path)
    cand = candidate(
        ident="vid1", title="Some Title", hint=5, duration=1800,
        air="2026-08-17", height=1080, vcodec="avc1", resolved=True,
    )
    cache.store("1:youtube", [cand])
    cache.save()

    reloaded = CatalogueCache(path)
    hit = reloaded.lookup("1:youtube", ttl_hours=24)
    assert hit is not None
    assert len(hit) == 1
    out = hit[0]
    assert out.id == "vid1"
    assert out.title == "Some Title"
    assert out.episode_hint == 5
    assert out.duration == 1800

    # only enumerate()-time fields are ever cached — resolved-only fields must
    # come back at their defaults even though the original candidate had them
    # set. catching a "cache started saving resolved fields too" regression.
    # air_date is a listing's (the runner stores a listing before it probes
    # anything), and comes back as listed
    assert out.air_date == datetime.date(2026, 8, 17)
    assert out.height is None
    assert out.vcodec is None
    assert out.resolved is False


def test_save_writes_exactly_one_file(tmp_path):
    path = tmp_path / "catalogue-cache.json"
    cache = CatalogueCache(path)
    cache.store("1:youtube", [candidate(ident="vid1")])
    cache.save()

    assert list(tmp_path.iterdir()) == [path]  # no leftover .tmp file after a clean save


def test_ttl_hours_zero_is_always_a_miss(tmp_path):
    cache = CatalogueCache(tmp_path / "catalogue-cache.json")
    cache.store("1:youtube", [candidate(ident="vid1")])
    assert cache.lookup("1:youtube", ttl_hours=0) is None


def test_lookup_expires_after_ttl_hours(tmp_path):
    import time

    cache = CatalogueCache(tmp_path / "catalogue-cache.json")
    cache._data["1:youtube"] = {
        "listed_at": time.time() - (25 * 3600),  # 25h old
        "candidates": [{"source": "youtube", "id": "vid1", "url": "https://y/watch?v=vid1"}],
    }
    assert cache.lookup("1:youtube", ttl_hours=24) is None  # past the boundary

    cache._data["1:youtube"]["listed_at"] = time.time() - (23 * 3600)  # 23h old
    assert cache.lookup("1:youtube", ttl_hours=24) is not None  # just under it


def test_catalogue_key_includes_tvdb_id():
    # two different series can each configure an unlabelled "youtube" source —
    # the key must not collide just because the label defaults the same way
    assert catalogue_key(1, "youtube") != catalogue_key(2, "youtube")


# ── Runner wiring: _plan's listing step ──────────────────────────────────────


def test_plan_fresh_cache_entry_skips_the_listing_call(tmp_path, ydl):
    runner = make_runner(tmp_path)
    spec = youtube_spec(catalogue_ttl_hours=24)
    key = catalogue_key(spec.tvdb_id, spec.sources[0].label)
    runner.catalogue.store(key, [candidate(ident="vid1", title="Socialist States of America?")],
                           asked_with(runner.cfg, spec.sources[0]))

    ep = episode(air="2026-08-17")
    plan = runner._plan(spec, [ep])

    assert ydl.calls == []  # no listing call at all — served from the cache
    assert ep.id in plan.assignments
    cand, strategy = plan.assignments[ep.id]
    assert strategy == "title-exact"


def test_plan_stale_cache_entry_calls_enumerate_and_persists(tmp_path, ydl):
    runner = make_runner(tmp_path)
    spec = youtube_spec(catalogue_ttl_hours=24)
    key = catalogue_key(spec.tvdb_id, spec.sources[0].label)
    # nothing cached yet

    queue_listing(ydl, [{"id": "vid1", "title": "Socialist States of America?", "url": "https://y/watch?v=vid1"}])
    ep = episode(air="2026-08-17")
    plan = runner._plan(spec, [ep])

    assert len(ydl.calls) == 1
    assert ep.id in plan.assignments

    hit = runner.catalogue.lookup(key, ttl_hours=24, listed_with=asked_with(runner.cfg, spec.sources[0]))
    assert hit is not None
    assert hit[0].id == "vid1"


def test_plan_catalogue_ttl_hours_per_source_overrides_config_default(tmp_path, ydl):
    # Config-level default is 0 (always refresh); the source's own options say 24
    runner = make_runner(tmp_path, catalogue_ttl_hours=0)
    spec = youtube_spec(catalogue_ttl_hours=24)
    key = catalogue_key(spec.tvdb_id, spec.sources[0].label)
    runner.catalogue.store(key, [candidate(ident="vid1", title="Socialist States of America?")],
                           asked_with(runner.cfg, spec.sources[0]))

    ep = episode(air="2026-08-17")
    runner._plan(spec, [ep])

    assert ydl.calls == []  # per-source override won, cache got consulted despite the global default


def test_plan_empty_listing_is_never_cached(tmp_path, ydl):
    runner = make_runner(tmp_path)
    spec = youtube_spec(catalogue_ttl_hours=24)

    queue_listing(ydl, [])  # empty listing, first run
    runner._plan(spec, [episode(air="2026-08-17")])
    assert len(ydl.calls) == 1

    queue_listing(ydl, [])  # still empty, second run
    runner._plan(spec, [episode(air="2026-08-17")])
    assert len(ydl.calls) == 2  # listing fired again — an empty result was never cached


# ── ytdl_stored: stamped by _plan, never written here ─────────────────────────


def test_plan_stamps_the_stored_block_and_the_cache_never_writes_it(tmp_path, ydl):
    """ytdl_stored is a source's own yt_dlp block in the shape config.yml keeps
    it, stamped beside ytdl_opts so it can be written down and resolved again
    elsewhere. Stamped from clean(), not the raw block: the spaced-out client
    list comes back normalised, which the raw mapping would not be. And, like
    ytdl_opts, it's no part of a listing — the catalogue cache is an allowlist
    and has to stay one, so neither the key nor the value may reach its file.
    Served from that cache on the second pass, it's stamped all the same."""
    runner = make_runner(tmp_path)
    spec = youtube_spec(catalogue_ttl_hours=24, yt_dlp={"player_client": " android , ios "})
    queue_listing(ydl, [{"id": "vid1", "title": "Socialist States of America?", "url": "https://y/watch?v=vid1"}])
    ep = episode(air="2026-08-17")

    cand, _ = runner._plan(spec, [ep]).assignments[ep.id]
    assert cand.ytdl_stored == {"player_client": "android,ios"}

    runner.catalogue.save()
    text = runner.cfg.catalogue_cache.read_text(encoding="utf-8")
    assert "vid1" in text, "the listing itself was cached, so the check below means something"
    assert "ytdl_stored" not in text
    assert "android" not in text

    again = make_runner(tmp_path)
    cached, _ = again._plan(spec, [ep]).assignments[ep.id]
    assert len(ydl.calls) == 1, "the second pass came from the cache"
    assert cached.ytdl_stored == {"player_client": "android,ios"}


def test_a_source_with_no_block_stamps_an_empty_one(tmp_path, ydl):
    """Nothing set is nothing stored — not None, which a later .get() would
    trip over."""
    runner = make_runner(tmp_path)
    queue_listing(ydl, [{"id": "vid1", "title": "Socialist States of America?", "url": "https://y/watch?v=vid1"}])
    ep = episode(air="2026-08-17")
    cand, _ = runner._plan(youtube_spec(), [ep]).assignments[ep.id]
    assert cand.ytdl_stored == {}
