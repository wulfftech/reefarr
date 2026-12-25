"""The four caches, against every hostile shape the matrix has.

.status.json and .cutoff.json are read by pages (the tracked-series list and
Manage shows); .probe-cache.json and .catalogue-cache.json are read by the
Runner every cycle, and Runner.__init__ loads all four before anything else,
so a load that raises is a loop that cannot start. All four are plain JSON in
the shared volume that anybody can edit. See hostile.py for what the matrix
does and what it holds each reader to.

The probe and catalogue caches are held to what the Runner does with an entry,
which is to run a plan over it: a cached listing is matched against Sonarr's
missing episodes and a cached probe is a candidate's air date, duration and
codecs.
"""

from __future__ import annotations

import datetime as dt

import pytest

from helpers import candidate, episode
from hostile import Family, assert_holds, is_int, is_number, run_matrix, shape
from test_cataloguecache import asked_with, make_cfg, youtube_spec
from test_web import (_alternate, _FakeSonarr, _in_sonarr, _manage_state, _result,
                      web_client)  # noqa: F401  (web_client is a fixture, used by name)
from reefarr import cutoffcache
from reefarr.cataloguecache import CatalogueCache, catalogue_key
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.probecache import ProbeCache
from reefarr.runner import Runner
from reefarr.statuscache import StatusStore


def _text(value) -> bool:
    return value is None or isinstance(value, str)


def _get_ok(client, *urls) -> None:
    for url in urls:
        resp = client.get(url)
        assert resp.status_code == 200, f"GET {url} answered {resp.status_code}"
        resp.data.decode("utf-8")  # a lone surrogate in the page would already have raised


def _date(value) -> bool:
    try:
        dt.date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    return True


# ── the status cache ─────────────────────────────────────────────────────────


def _write_status(path):
    store = StatusStore(path)
    for tvdb_id in (1, 2):
        store.record(tvdb_id, [
            _result("grabbed", 1, 1, "Pilot"),
            _result("failed", 1, 2, "Second", detail="download failed", strategy="date-match",
                    release="Some Show - S01E02 - Second [720p]", requeued=True),
            _result("no-match", 2, 1, "Third"),
        ])
    store.record(3, [], skip_reason="not in sonarr")
    store.record_staging([{"file": "Some Show - S01E02 [720p]-youtube.mkv", "detail": "Sonarr won't take it"},
                          {"file": "Other - S01E01 [720p]-youtube.mkv", "detail": "still there"}])
    store.save()


def _status_entry(entry) -> None:
    """What web._summarize does with one series' entry."""
    if entry is None:
        return
    assert isinstance(entry, dict)
    assert _text(entry.get("last_run")) and _text(entry.get("skip_reason"))
    results = entry.get("results", [])
    assert isinstance(results, list)
    for r in results:
        assert isinstance(r, dict)
        assert is_int(r.get("season")) and is_int(r.get("number")), f"{r.get('season')!r} {r.get('number')!r}"
        assert isinstance(r.get("status"), str) and r["status"]
        for key in ("episode_title", "strategy", "detail", "release", "since"):
            assert _text(r.get(key)), f"{key} {r.get(key)!r}"
        assert r.get("requeued") in (None, True, False)


def _status_contract(out) -> None:
    for tvdb_id in (1, 2, 3):
        _status_entry(out["entries"][tvdb_id])
    stuck = out["staging"]
    assert isinstance(stuck, list)
    for row in stuck:
        assert isinstance(row, dict)
        assert _text(row.get("file")) and _text(row.get("detail"))


def _status_use(out, path) -> None:
    """The Runner's own use: it loads the store in __init__, records over it and
    saves it whole. A save that raises is a run that ends in its finally."""
    store = StatusStore(path)
    store.record(9, [_result("grabbed", 1, 1, "New")])
    store.save()
    assert StatusStore(path).get(9) is not None
    # and what was written is what the next run reads: nothing that was read is lost or changed by the save
    assert StatusStore(path)._data == store._data


def _read_status(path):
    store = StatusStore(path)
    return {"entries": {n: store.get(n) for n in (1, 2, 3)}, "staging": store.staging(),
            "data": store._data}


def test_the_status_cache_survives_the_matrix(web_client, tmp_path):  # noqa: F811
    client, _, path = web_client
    from reefarr import web as web_module
    cfg = web_module.Config.load("config.yml")
    cfg.series = [SeriesSpec(tvdb_id=n, sources=[SourceSpec(type="iview", options={"show": f"s{n}"})])
                  for n in (1, 2, 3)]
    _FakeSonarr.series = [{"tvdbId": n, "title": f"Series {n}", "id": 100 + n, "monitored": True}
                          for n in (1, 2, 3)]
    fam = Family(
        name="status cache", path=path,
        write=lambda: _write_status(path),
        read=_read_status,
        check=_status_contract,
        use=lambda out: _status_use(out, path),
        # a save fails on a type it cannot write and on nothing else
        use_snapshot=lambda out: shape(out["data"]),
        pages=lambda: _get_ok(client, "/"),
        snapshot=lambda out: repr((out["entries"], out["staging"])),
        parts=lambda out: {**{str(n): out["entries"][n] for n in (1, 2, 3)},
                           "_staging": out["staging"]},
        keyed=lambda parent: len(parent) == 0,
        deep=lambda p: p[:1] != ("2",),
    )
    assert_holds(run_matrix(fam))


# ── the cutoff cache ─────────────────────────────────────────────────────────

SERIES_ID = 331857  # _in_sonarr(1, 331757) gives the second of these the id 331857


def _write_cutoff(path):
    cutoffcache.write(path, {SERIES_ID: 4, 7: 2, 8: 0})


def _cutoff_contract(cache) -> None:
    assert isinstance(cache, dict)
    if not cache:
        return
    assert _text(cache.get("at"))
    counts = cache.get("counts")
    assert isinstance(counts, dict)
    for sid, n in counts.items():
        assert is_int(sid) and sid >= 0, f"series id {sid!r}"
        assert is_int(n) and n >= 0, f"count {n!r}"


def _cutoff_use(cache) -> None:
    """What /manage does with it: an em dash where nothing is known, otherwise
    the count for the row's series, which is sorted and drawn."""
    unmet = cache.get("counts") or {}
    known = bool(cache.get("at"))
    if known:
        sorted([unmet.get(SERIES_ID, 0), unmet.get(7, 0)])
        f"{unmet.get(SERIES_ID, 0):,}"


def test_the_cutoff_cache_survives_the_matrix(web_client, tmp_path):  # noqa: F811
    client, _, _ = web_client
    path = tmp_path / "cutoff.json"
    _in_sonarr(1, 331757)
    _manage_state(tmp_path / "manage.json",
                  candidates=[_alternate(key="bluey", title="Bluey", platform="iview", tvdb_id=331757)])
    fam = Family(
        name="cutoff cache", path=path,
        write=lambda: _write_cutoff(path),
        read=cutoffcache.read,
        check=_cutoff_contract, use=_cutoff_use,
        pages=lambda: _get_ok(client, "/manage", "/manage?sort=cutoff&dir=desc"),
        parts=lambda cache: {"at": cache.get("at"),
                             **{f"count:{k}": v for k, v in (cache.get("counts") or {}).items()}},
        touches=lambda doc, p: ({"at"} if p[0] == "at"
                                else {f"count:{k}" for k in doc["counts"]} if len(p) == 1
                                else {f"count:{p[1]}"}),
        keyed=lambda parent: parent == ("counts",),
    )
    assert_holds(run_matrix(fam))


# ── the probe cache ──────────────────────────────────────────────────────────

PROBE_KEYS = ("youtube:vid1", "youtube:vid2", "youtube:vid3", "youtube:vid4")


def _write_probe(path):
    cache = ProbeCache(path)
    cache.record_success("youtube:vid1", candidate(ident="vid1", air="2026-08-17", duration=1800,
                                                   height=1080, vcodec="avc1", acodec="mp4a"))
    cache.record_success("youtube:vid2", candidate(ident="vid2", air="2026-08-24", duration=610,
                                                   height=720, vcodec="vp9", acodec="opus"))
    cache.record_failure("youtube:vid3", "This video is DRM protected")
    cache.record_failure("youtube:vid4")
    cache.save()


def _probe_entry(entry) -> None:
    """What Runner._plan and _fulfil do with a cache hit: age it, read its
    reason, hydrate a candidate from it."""
    if entry is None:
        return
    assert isinstance(entry, dict)
    assert entry.get("failed") in (None, True, False)
    assert _date(entry.get("probed")) or (not entry.get("failed") and "probed" not in entry)
    if entry.get("failed"):
        # lookup() ages a failure by the days since it was probed, so one dated
        # ahead is served for as long as it is ahead: it has to be one that a
        # clock or a time zone can have written
        assert dt.date.fromisoformat(entry["probed"]) <= dt.date.today() + dt.timedelta(days=1), \
            f"a failure dated {entry['probed']} is not one that ages out"
        reason = entry.get("reason")
        assert reason is None or (isinstance(reason, str) and len(reason) <= 300)
        return
    assert entry.get("air_date") is None or _date(entry["air_date"]), f"air_date {entry.get('air_date')!r}"
    for key in ("duration", "height"):
        n = entry.get(key)
        assert n is None or (is_number(n) and n >= 0), f"{key} {n!r}"
    for key in ("vcodec", "acodec"):
        assert _text(entry.get(key)), f"{key} {entry.get(key)!r}"
    assert entry.get("has_drm") in (None, True, False), f"has_drm {entry.get('has_drm')!r}"


def _probe_contract(out) -> None:
    for entry in out["entries"].values():
        _probe_entry(entry)


def _probe_use(out, path, tmp_path) -> None:
    """The plan itself, with the probe file as the Runner reads it, over a
    listing of the same four videos."""
    cfg = make_cfg(tmp_path, probe_cache=path, catalogue_cache=tmp_path / "unused-catalogue.json")
    runner = Runner(cfg, sonarr=None, dry_run=True, verify_parse=False)
    spec = youtube_spec(catalogue_ttl_hours=24)
    runner.catalogue.store(catalogue_key(spec.tvdb_id, spec.sources[0].label),
                           [candidate(source="youtube", ident=f"vid{i}", title=f"Title {i}", duration=1800)
                            for i in (1, 2, 3, 4)], asked_with(cfg, spec.sources[0]))
    plan = runner._plan(spec, [episode(number=23, air="2026-08-17"),
                               episode(number=24, air="2026-08-24", title="Another")])
    assert plan is not None
    for key in PROBE_KEYS:
        cached = runner.cache.lookup(key, 7)
        if cached is not None and not cached.get("failed"):
            cand = candidate(source="youtube", ident=key.split(":")[1])
            runner.cache.hydrate(cand, cached)
            str(cand)
            cand.duration is not None and cand.duration < 600
    runner.cache.save()  # what the run ends with
    assert ProbeCache(path).lookup("youtube:nothing", 7) is None


def _read_probe(path):
    cache = ProbeCache(path)
    return {"entries": {key: cache.lookup(key, 7) for key in PROBE_KEYS}, "data": cache._data}


@pytest.mark.usefixtures("ydl")
def test_the_probe_cache_survives_the_matrix(tmp_path):
    path = tmp_path / "probe-cache.json"
    fam = Family(
        name="probe cache", path=path,
        write=lambda: _write_probe(path),
        read=_read_probe,
        check=_probe_contract,
        use=lambda out: _probe_use(out, path, tmp_path),
        parts=lambda out: dict(out["entries"]),
        keyed=lambda parent: len(parent) == 0,
        names=True,
    )
    assert_holds(run_matrix(fam))


# ── the catalogue cache ──────────────────────────────────────────────────────

CATALOGUE_KEYS = ("1:youtube", "2:youtube")


def _asked(path) -> str:
    """What the plans in _catalogue_use ask both slots with, so that the listings the
    file holds are the ones they are served."""
    return asked_with(make_cfg(path.parent), youtube_spec(catalogue_ttl_hours=24).sources[0])


def _write_catalogue(path):
    cache = CatalogueCache(path)
    cache.store("1:youtube", [
        candidate(source="youtube", ident="vid1", title="Socialist States of America?", hint=5,
                  duration=1800, numbering=(2026, 23), date_authoritative=True, air="2026-08-17"),
        candidate(source="youtube", ident="vid2", title="Another One", duration=610, upcoming=True)],
        _asked(path))
    cache.store("2:youtube", [candidate(source="youtube", ident="vid3", title="Third", duration=900, half=2)],
                _asked(path))
    cache.save()


def _listing(listing) -> None:
    """What Runner._plan does with a cached listing: floor, match, print."""
    if listing is None:
        return
    assert isinstance(listing, list)
    for c in listing:
        assert isinstance(c.source, str) and c.source and isinstance(c.id, str) and c.id
        assert isinstance(c.url, str) and 0 < len(c.url) <= 2048
        assert _text(c.title)
        assert c.duration is None or (is_number(c.duration) and c.duration >= 0), f"duration {c.duration!r}"
        assert c.episode_hint is None or is_int(c.episode_hint), f"episode_hint {c.episode_hint!r}"
        # a tuple, not merely two ints: the matcher compares it with an episode's
        # (season, number) and Runner._plan looks it up in a set of them, and a
        # list does neither
        assert c.numbering is None or (type(c.numbering) is tuple and len(c.numbering) == 2
                                       and all(is_int(n) for n in c.numbering)), \
            f"numbering {c.numbering!r}"
        assert c.date_authoritative in (True, False) and c.upcoming in (True, False)
        assert c.air_date is None or type(c.air_date) is dt.date, f"air_date {c.air_date!r}"
        # 1 or 2 and never a bool: halves.keep_half reads it as which story to keep
        assert c.half is None or (type(c.half) is int and c.half in (1, 2)), f"half {c.half!r}"


def _catalogue_contract(out) -> None:
    for listing in out["listings"].values():
        _listing(listing)


def _read_catalogue(path):
    cache = CatalogueCache(path)
    return {"listings": {key: cache.lookup(key, 24, _asked(path)) for key in CATALOGUE_KEYS},
            "data": cache._data}


def _catalogue_use(out, path, tmp_path) -> None:
    cfg = make_cfg(tmp_path, catalogue_cache=path, probe_cache=tmp_path / "unused-probe.json")
    runner = Runner(cfg, sonarr=None, dry_run=True, verify_parse=False)
    for tvdb_id in (1, 2):
        spec = youtube_spec(tvdb_id=tvdb_id, catalogue_ttl_hours=24)
        plan = runner._plan(spec, [episode(number=23, air="2026-08-17"),
                                   episode(number=24, air="2026-08-24", title="Another One")])
        assert plan is not None
    runner.catalogue.save()
    assert CatalogueCache(path).lookup("9:youtube", 24) is None


@pytest.mark.usefixtures("ydl")
def test_the_catalogue_cache_survives_the_matrix(tmp_path):
    path = tmp_path / "catalogue-cache.json"
    fam = Family(
        name="catalogue cache", path=path,
        write=lambda: _write_catalogue(path),
        read=_read_catalogue,
        check=_catalogue_contract,
        use=lambda out: _catalogue_use(out, path, tmp_path),
        parts=lambda out: dict(out["listings"]),
        keyed=lambda parent: len(parent) == 0,
        names=True,
        deep=lambda p: p[:1] != ("2:youtube",),
    )
    assert_holds(run_matrix(fam))
