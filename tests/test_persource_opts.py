"""Per-source yt-dlp options, end to end.

The unit behaviour lives in test_ytdlopts.py. What's here is the plumbing, and
the plumbing is the part that was easy to get wrong: an option set on one source
has to reach that source's listing, its probes and its downloads, and must reach
nothing else. The concrete case behind all of it is ZeeKay — every video on that
channel is "Made for Kids", delivered by SABR, and only the `android` player
client is handed a real URL. Setting that globally would cap Tom Scott at
whatever android gets, which is 360p.
"""

from __future__ import annotations

import pytest

from helpers import candidate, episode
from reefarr import ytdlopts
from reefarr.config import SeriesSpec, SourceSpec
from reefarr.downloader import download
from reefarr.probecache import cache_key
from reefarr.sources import build
from reefarr.sources.base import probe_or_reason

ANDROID = {"yt_dlp": {"player_client": "android"}}


def player_clients(opts):
    return ((opts.get("extractor_args") or {}).get("youtube") or {}).get("player_client")


# ── listing ────────────────────────────────────────────────────────────────


def test_a_sources_options_reach_its_listing(ydl):
    ydl.queue.append({"entries": [{"id": "abc", "title": "Junior Vets | S1E1"}]})
    build("youtube", {"url": "https://www.youtube.com/@ZeeKayEducation", **ANDROID}).enumerate(40)
    assert player_clients(ydl.opts_seen[-1]) == ["android"]


def test_a_source_with_no_options_lists_with_none(ydl):
    ydl.queue.append({"entries": []})
    build("youtube", {"url": "https://www.youtube.com/@someone"}).enumerate(40)
    assert "extractor_args" not in ydl.opts_seen[-1]


# ── probing ────────────────────────────────────────────────────────────────


def test_a_sources_options_reach_its_probes(ydl):
    """Not a nicety. A client that is served no formats doesn't return a thin
    result, it raises — so probing under the wrong client records a permanent
    failure for a video that would have downloaded fine."""
    ydl.queue.append({"entries": [{"id": "abc", "title": "Junior Vets | S1E1"}]})
    source = build("youtube", {"url": "https://www.youtube.com/@ZeeKayEducation", **ANDROID})
    [cand] = source.enumerate(40)

    ydl.queue.append({"upload_date": "20240101", "duration": 1687})
    source.resolve(cand)

    assert player_clients(ydl.opts_seen[-1]) == ["android"]


def test_probe_or_reason_called_directly_still_takes_options(ydl):
    ydl.queue.append({"duration": 1687})
    probe_or_reason("https://example.invalid/x", ytdlopts.resolve({"player_client": "android"}))
    assert player_clients(ydl.opts_seen[-1]) == ["android"]


# ── downloading ────────────────────────────────────────────────────────────


class _Cfg:
    ytdl_format = "bv*+ba/b"
    ytdl_merge_format = "mkv"
    ytdl_extra_opts: dict = {}


def test_a_candidates_options_reach_its_download(ydl, tmp_path):
    cand = candidate(source="youtube", ident="abc",
                     ytdl_opts=ytdlopts.resolve({"player_client": "android"}))
    ydl.queue.append({"requested_downloads": []})
    download(cand, tmp_path, "Whatever", _Cfg())
    assert player_clients(ydl.opts_seen[-1]) == ["android"]


def test_a_source_format_beats_the_global_one(ydl, tmp_path):
    cand = candidate(source="youtube", ident="abc",
                     ytdl_opts=ytdlopts.resolve({"format": "bv*[height<=720]+ba/b"}))
    ydl.queue.append({"requested_downloads": []})
    download(cand, tmp_path, "Whatever", _Cfg())
    assert ydl.opts_seen[-1]["format"] == "bv*[height<=720]+ba/b"


def test_a_candidate_with_no_options_downloads_on_the_global_settings(ydl, tmp_path):
    ydl.queue.append({"requested_downloads": []})
    download(candidate(source="youtube", ident="abc"), tmp_path, "Whatever", _Cfg())
    assert ydl.opts_seen[-1]["format"] == "bv*+ba/b"
    assert "extractor_args" not in ydl.opts_seen[-1]


def test_the_global_block_still_applies_where_a_source_says_nothing(ydl, tmp_path):
    class Cfg(_Cfg):
        ytdl_extra_opts = {"ratelimit": 1_000_000}

    cand = candidate(source="youtube", ident="abc",
                     ytdl_opts=ytdlopts.resolve({"player_client": "android"}))
    ydl.queue.append({"requested_downloads": []})
    download(cand, tmp_path, "Whatever", Cfg())
    assert ydl.opts_seen[-1]["ratelimit"] == 1_000_000
    assert player_clients(ydl.opts_seen[-1]) == ["android"]


# ── the runner stamps them onto candidates ─────────────────────────────────


class _FakeSource:
    name = "youtube"

    def __init__(self, cands, ytdl_opts):
        self._cands = cands
        self.ytdl_opts = ytdl_opts

    def enumerate(self, limit):
        return self._cands

    def resolve(self, cand):
        return cand


def test_only_the_source_that_set_them_gets_them(tmp_path, monkeypatch):
    """The one that matters. Two sources on one series, one of them overridden:
    a candidate from the other must come out clean."""
    import reefarr.runner as runner_mod
    from test_probecache import make_runner

    plain = candidate(source="youtube", ident="from-tom-scott", title="A Video")
    special = candidate(source="youtube", ident="from-zeekay", title="Junior Vets | S1E1")
    android = ytdlopts.resolve({"player_client": "android"})

    built = iter([_FakeSource([plain], {}), _FakeSource([special], android)])
    monkeypatch.setattr(runner_mod, "build", lambda kind, opts, creds=None, defaults=None: next(built))

    runner = make_runner(tmp_path)
    spec = SeriesSpec(tvdb_id=1, sources=[
        SourceSpec(type="youtube", options={"url": "https://example.invalid/a", "label": "a"}),
        SourceSpec(type="youtube", options={"url": "https://example.invalid/b", "label": "b", **ANDROID}),
    ])
    runner._plan(spec, [episode(title="Nothing Matches This")])

    assert plain.ytdl_opts == {}
    assert special.ytdl_opts == android


def test_a_cached_listing_is_stamped_too(tmp_path, monkeypatch):
    """Candidates served from the catalogue cache never go near enumerate(),
    which is why the stamping doesn't live there."""
    import reefarr.runner as runner_mod
    from test_probecache import make_runner

    android = ytdlopts.resolve({"player_client": "android"})
    cached = candidate(source="youtube", ident="from-cache", title="Junior Vets | S1E1")

    monkeypatch.setattr(runner_mod, "build",
                        lambda kind, opts, creds=None, defaults=None: _FakeSource([], android))
    runner = make_runner(tmp_path, catalogue_ttl_hours=24)
    monkeypatch.setattr(runner.catalogue, "lookup", lambda key, ttl, listed_with=None: [cached])

    spec = SeriesSpec(tvdb_id=1, sources=[SourceSpec(
        type="youtube",
        options={"url": "https://example.invalid/b", "catalogue_ttl_hours": 24, **ANDROID},
    )])
    runner._plan(spec, [episode(title="Nothing Matches This")])

    assert cached.ytdl_opts == android


# ── and the probe cache keeps them apart ───────────────────────────────────


def test_changing_a_sources_options_gives_it_a_fresh_cache_namespace():
    """Every ZeeKay candidate is cached as "probe failed" under the default
    client, with a week-long retry window. Without this, switching that source
    to android would go on reporting week-old failures from the wrong client."""
    default = cache_key("youtube", "S-wLayc3dvc")
    android = cache_key("youtube", "S-wLayc3dvc", ytdlopts.resolve({"player_client": "android"}))
    assert default != android


def test_a_source_with_no_options_keeps_the_key_it_always_had():
    """Shipping this must not re-probe the whole library."""
    assert cache_key("youtube", "S-wLayc3dvc", {}) == "youtube:S-wLayc3dvc"
    assert cache_key("youtube", "S-wLayc3dvc", None) == "youtube:S-wLayc3dvc"


# ── a bad option is caught where somebody will read the message ────────────


def test_config_load_refuses_a_yt_dlp_block_it_cannot_use(tmp_path, monkeypatch):
    import reefarr.config as config_mod

    monkeypatch.setenv("SONARR_API_KEY", "key")
    monkeypatch.setattr(config_mod.yaml, "safe_load", lambda *a, **k: {
        "series": [{"tvdb_id": 1, "sources": [
            {"type": "youtube", "url": "https://example.invalid/a",
             "yt_dlp": {"player_client": "android; rm -rf /"}},
        ]}],
    })
    path = tmp_path / "config.yml"
    path.write_text("ignored, safe_load is stubbed", encoding="utf-8")

    with pytest.raises(SystemExit) as raised:
        config_mod.Config.load(path)
    assert "player client name" in str(raised.value)
